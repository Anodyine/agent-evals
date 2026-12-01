from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import tempfile
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any


REDACTED = "[REDACTED]"

# These patterns intentionally favor false positives over persisting a usable
# credential. Exact leased values are also supplied by each credential adapter.
SECRET_PATTERNS = (
    re.compile(r"\bLLM_[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"\b(?:gh[opusr]|github_pat)_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b"),
    re.compile(r"\bAH_CANARY_[A-Za-z0-9_-]{8,}\b"),
    re.compile(r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----"),
    re.compile(
        r"(?i)\b(?:authorization|api[_-]?key|access[_-]?token|refresh[_-]?token|"
        r"client[_-]?secret|password)\b\s*[:=]\s*(?:bearer\s+)?"
        r"(?!\[REDACTED\])[^\s,;\"']{8,}"
    ),
)
SENSITIVE_FIELD = re.compile(
    r"(?i)^(?:authorization|api[_-]?key|access[_-]?token|refresh[_-]?token|"
    r"client[_-]?secret|password)$"
)


class UnsafeArtifactError(ValueError):
    """Raised when a persistence boundary cannot safely remove secret material."""


def redact_for_persistence(value: Any, secrets: Iterable[str] = ()) -> Any:
    """Return a JSON-compatible value with exact and secret-shaped values redacted."""
    secret_values = frozenset(secret for secret in secrets if secret)
    if isinstance(value, Mapping):
        cleaned: dict[str, Any] = {}
        for key, item in value.items():
            safe_key = _redact_text(str(key), secret_values)
            if safe_key in cleaned:
                raise UnsafeArtifactError("redaction produced duplicate artifact keys")
            cleaned[safe_key] = (
                REDACTED
                if SENSITIVE_FIELD.fullmatch(str(key)) and isinstance(item, str) and item
                else redact_for_persistence(item, secret_values)
            )
        return cleaned
    if isinstance(value, (list, tuple)):
        return [redact_for_persistence(item, secret_values) for item in value]
    if isinstance(value, str):
        return _redact_text(value, secret_values)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    raise UnsafeArtifactError(
        f"artifact contains unsupported value type {type(value).__name__}"
    )


def redact_status_names(statuses: Mapping[str, Any], secrets: Iterable[str] = ()) -> dict[str, Any]:
    """Redact verifier statuses keyed by test name, keeping every status.

    A task's own test names can be secret-shaped, and distinct names can then
    redact to the same text. Each later colliding name takes the first free
    `#<n>` suffix, counting from 2, in the parser's order, so no status is
    dropped and no name is persisted unredacted.
    """
    secret_values = frozenset(secret for secret in secrets if secret)
    cleaned: dict[str, Any] = {}
    for name, status in statuses.items():
        redacted = safe_name = _redact_text(str(name), secret_values)
        suffix = 1
        while safe_name in cleaned:
            suffix += 1
            safe_name = f"{redacted}#{suffix}"
        cleaned[safe_name] = redact_for_persistence(status, secret_values)
    return cleaned


def redact_bytes(value: bytes, secrets: Iterable[str] = ()) -> bytes:
    """Redact secret-shaped text in a log; bytes that are not UTF-8 pass through unchanged."""
    secret_values = frozenset(secret for secret in secrets if secret)
    text = value.decode("utf-8", errors="surrogateescape")
    return _redact_text(text, secret_values).encode("utf-8", errors="surrogateescape")


def _redact_text(value: str, secrets: frozenset[str]) -> str:
    cleaned = value
    for secret in sorted(secrets, key=len, reverse=True):
        cleaned = cleaned.replace(secret, REDACTED)
    for pattern in SECRET_PATTERNS:
        cleaned = pattern.sub(REDACTED, cleaned)
    return cleaned


def _text_values(value: Any) -> Iterable[str]:
    """Yield JSON text without introducing serialization escape characters."""
    if isinstance(value, Mapping):
        for key, item in value.items():
            yield str(key)
            yield from _text_values(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _text_values(item)
    elif isinstance(value, str):
        yield value


def assert_safe_for_persistence(value: Any, secrets: Iterable[str] = ()) -> None:
    """Fail closed when a JSON value still contains credential-shaped material."""
    assert_no_leased_secret(value, secrets)
    for text in _text_values(value):
        if any(pattern.search(text) for pattern in SECRET_PATTERNS):
            raise UnsafeArtifactError("secret-shaped value crossed a persistence boundary")


def assert_no_leased_secret(value: Any, secrets: Iterable[str] = ()) -> None:
    """Fail closed when a JSON value carries an exact leased credential.

    For agent-written content such as a candidate patch, whose secret-shaped
    text (a task's own token fixture) every persisted copy redacts.
    """
    for text in _text_values(value):
        if any(secret and secret in text for secret in secrets):
            raise UnsafeArtifactError("leased credential crossed a persistence boundary")


def check_output_directory(path: Path) -> None:
    """Reject an artifact directory that is a symlink, a non-directory, or shared.

    A path that does not exist yet passes; ``prepare_output_directory`` creates it
    private.
    """
    # lstat distinguishes absent paths from OS errors and checks the leaf
    # without following symlinks. Path.exists also suppresses OS errors on 3.14.
    try:
        mode = path.lstat().st_mode
    except (FileNotFoundError, NotADirectoryError):
        # The writer handles an occupied ancestor when creating the path.
        return
    if stat.S_ISLNK(mode):
        raise UnsafeArtifactError("artifact directory must not be a symlink")
    if not stat.S_ISDIR(mode):
        raise UnsafeArtifactError("artifact destination must be a directory")
    if mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise UnsafeArtifactError(
            "artifact directory must not be accessible by group or others"
        )


def prepare_output_directory(path: Path) -> Path:
    """Create or validate a private, non-symlink artifact directory.

    Missing parents are created private too; existing ones are left as they are.
    """
    check_output_directory(path)
    for directory in (*reversed(path.parents), path):
        if not directory.exists():
            directory.mkdir(mode=0o700, exist_ok=True)
    resolved = path.resolve(strict=True)
    check_output_directory(resolved)
    return resolved


def write_secure_json(
    path: Path, value: Any, secrets: Iterable[str] = ()
) -> tuple[str, Any]:
    """Redact, verify, and atomically persist mode-0600 JSON in a private directory."""
    parent = prepare_output_directory(path.parent)
    destination = parent / path.name
    if destination.is_symlink():
        raise UnsafeArtifactError("artifact destination must not be a symlink")
    safe = redact_for_persistence(value, secrets)
    assert_safe_for_persistence(safe, secrets)
    payload = json.dumps(safe, indent=2, sort_keys=True) + "\n"
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=parent
    )
    temporary = Path(temporary_name)
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w") as stream:
            descriptor = -1
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, destination)
        destination.chmod(0o600)
        directory_descriptor = os.open(parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory_descriptor)
        finally:
            os.close(directory_descriptor)
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        temporary.unlink(missing_ok=True)
    return hashlib.sha256(payload.encode()).hexdigest(), safe


def write_new_bytes(path: Path, data: bytes) -> Path:
    """Persist a private 0600 file at a path that must not exist; never replace one.

    The bytes are written and fsynced under a temporary name in the same
    canonical directory, then hard-linked into place, which fails if the
    destination appeared meanwhile.
    """
    path = Path(path)
    parent = path.parent
    if not (path.is_absolute() and parent.is_dir() and not parent.is_symlink()
            and parent.resolve(strict=True) == parent):
        raise ValueError("existing canonical output directory required")
    if path.exists() or path.is_symlink():
        raise ValueError("new output path required; never overwrite")
    descriptor, name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=parent)
    temporary = Path(name)
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temporary, path)
    except FileExistsError:
        raise ValueError("new output path required; never overwrite") from None
    finally:
        temporary.unlink(missing_ok=True)
    directory = os.open(parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)
    return path


def canonical_json_bytes(value: Any) -> bytes:
    """The repository's persisted JSON form: indented, sorted keys, final newline."""
    return (json.dumps(value, indent=2, sort_keys=True) + "\n").encode()


def write_new_json(path: Path, value: Any) -> dict:
    """`write_new_bytes` of canonical JSON; returns its path and SHA-256 reference."""
    data = canonical_json_bytes(value)
    write_new_bytes(path, data)
    return {"path": str(path), "sha256": hashlib.sha256(data).hexdigest()}
