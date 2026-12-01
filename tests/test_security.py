from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest

from agent_harness_evals.security import (
    REDACTED,
    SECRET_PATTERNS,
    UnsafeArtifactError,
    assert_safe_for_persistence,
    check_output_directory,
    prepare_output_directory,
    redact_for_persistence,
    redact_status_names,
    write_secure_json,
)

# Synthetic credentials are assembled from fragments at runtime, so the
# committed source holds no credential-shaped literal for the publication
# audit to flag, while every test still sees the full shape.
CANARY_KEY = "AH_CANARY_" + "KEY_0123456789"
OPENAI_KEY = "sk-" + "0123456789abcdefghijklmnop"
GITHUB_PAT = "github_pat_" + "0123456789abcdefghijklmnop"
AWS_KEY_ID = "AKIA" + "0123456789ABCDEF"
AUTHORIZATION = "Authorization: Bearer " + "abcdefghijklmnop"
PEM_HEADER = "-----BEGIN " + "PRIVATE KEY-----"
ACCESS_TOKEN = "access_token=" + "definitely-secret-value"
TRAJECTORY_CANARY = "AH_CANARY_" + "TRAJECTORY_0123456789"
COLLISION_CANARY = "AH_CANARY_" + "COLLISION_0123456789"
SYNTHETIC_CREDENTIALS = (
    CANARY_KEY, OPENAI_KEY, GITHUB_PAT, AWS_KEY_ID, AUTHORIZATION, PEM_HEADER,
    ACCESS_TOKEN, TRAJECTORY_CANARY, COLLISION_CANARY,
)


@pytest.mark.parametrize("value", SYNTHETIC_CREDENTIALS)
def test_synthetic_credentials_keep_their_full_shape_at_runtime(value: str) -> None:
    assert any(pattern.fullmatch(value) for pattern in SECRET_PATTERNS)


def test_every_json_location_is_redacted_before_persistence() -> None:
    exact = "leased-value-not-recognizable-by-shape"
    document = {
        CANARY_KEY: {
            "exact": exact,
            "openai": OPENAI_KEY,
            "github": GITHUB_PAT,
            "aws": AWS_KEY_ID,
            "authorization": AUTHORIZATION,
            "password": "otherwise-unrecognizable-value",
            "pem": PEM_HEADER + "\nvalue",
        }
    }

    cleaned = redact_for_persistence(document, {exact})
    serialized = json.dumps(cleaned)

    assert exact not in serialized
    assert "AH_CANARY" not in serialized
    assert "github_pat_" not in serialized
    assert AWS_KEY_ID not in serialized
    assert "BEGIN PRIVATE KEY" not in serialized
    assert "otherwise-unrecognizable-value" not in serialized
    assert serialized.count(REDACTED) >= 8


def test_redaction_is_idempotent_for_inline_sensitive_assignments() -> None:
    value = {"diagnostic": ACCESS_TOKEN}

    redacted = redact_for_persistence(value)

    assert redacted == {"diagnostic": REDACTED}
    assert_safe_for_persistence(redacted)


def test_safety_scan_does_not_reinterpret_json_escaping_as_a_secret() -> None:
    safe = {
        "diagnostic": 'access_token="[REDACTED]"',
        "nested": [{"authorization": REDACTED}],
    }

    assert_safe_for_persistence(safe)


def test_safety_scan_still_rejects_secrets_in_keys_and_nested_values() -> None:
    with pytest.raises(UnsafeArtifactError, match="leased credential"):
        assert_safe_for_persistence(
            {"nested": ["prefix-real-secret-suffix"]}, {"real-secret"}
        )
    with pytest.raises(UnsafeArtifactError, match="secret-shaped"):
        assert_safe_for_persistence({OPENAI_KEY: "value"})


def test_secure_json_write_is_atomic_private_and_returns_written_value(
    tmp_path: Path,
) -> None:
    output = tmp_path / "private" / "result.json"
    digest, safe = write_secure_json(
        output, {"trajectory": TRAJECTORY_CANARY}
    )

    assert json.loads(output.read_text()) == safe
    assert safe["trajectory"] == REDACTED
    assert len(digest) == 64
    assert stat.S_IMODE(output.stat().st_mode) == 0o600
    assert stat.S_IMODE(output.parent.stat().st_mode) == 0o700
    assert not list(output.parent.glob(".*.tmp"))


def test_secure_json_rejects_public_or_symlinked_destination(tmp_path: Path) -> None:
    public = tmp_path / "public"
    public.mkdir(mode=0o755)
    public.chmod(0o755)
    with pytest.raises(UnsafeArtifactError, match="group or others"):
        write_secure_json(public / "result.json", {"safe": True})

    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    target = private / "target.json"
    target.write_text("unchanged")
    link = private / "result.json"
    os.symlink(target, link)
    with pytest.raises(UnsafeArtifactError, match="symlink"):
        write_secure_json(link, {"safe": True})
    assert target.read_text() == "unchanged"


def test_output_directory_check_accepts_absent_or_private_and_never_creates(
    tmp_path: Path,
) -> None:
    absent = tmp_path / "absent"
    check_output_directory(absent)
    assert not absent.exists()
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    check_output_directory(private)

    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o750)
    occupied = tmp_path / "occupied"
    occupied.write_text("file")
    link = tmp_path / "link"
    link.symlink_to(private, target_is_directory=True)
    for path, reason in ((shared, "group or others"), (occupied, "directory"),
                         (link, "symlink")):
        with pytest.raises(UnsafeArtifactError, match=reason):
            check_output_directory(path)


def test_output_directory_creates_missing_parents_private_and_leaves_existing_ones(
    tmp_path: Path,
) -> None:
    existing = tmp_path / "existing"
    existing.mkdir()
    existing.chmod(0o755)
    output = existing / "results" / "attempts"
    previous = os.umask(0o022)
    try:
        prepare_output_directory(output)
    finally:
        os.umask(previous)
    assert stat.S_IMODE((existing / "results").stat().st_mode) == 0o700
    assert stat.S_IMODE(output.stat().st_mode) == 0o700
    assert stat.S_IMODE(existing.stat().st_mode) == 0o755


def test_secure_json_rejects_non_json_values(tmp_path: Path) -> None:
    with pytest.raises(UnsafeArtifactError, match="unsupported value type"):
        write_secure_json(tmp_path / "result.json", {"unsafe": object()})


@pytest.mark.parametrize(
    "document",
    [
        {COLLISION_CANARY: 1, REDACTED: 2},
        {REDACTED: 2, COLLISION_CANARY: 1},
    ],
)
def test_redaction_key_collisions_fail_closed_in_either_order(document: dict) -> None:
    with pytest.raises(UnsafeArtifactError, match="duplicate artifact keys"):
        redact_for_persistence(document)


def test_status_names_that_redact_alike_stay_distinct_and_redacted() -> None:
    """gh-aw's Go subtest names match the GitHub-token pattern."""
    prefix = "github.com/github/gh-aw/pkg/stringutil/TestSpec_PublicAPI_ClassifyPAT/"
    classic, oauth = "ghp_" + "_prefix_yields_classic", "gho_" + "_prefix_yields_oauth"

    def collision_suffixed(number: int) -> str:
        return f"{prefix}{REDACTED}#{number}"

    assert all(any(pattern.search(name) for pattern in SECRET_PATTERNS)
               for name in (classic, oauth))
    statuses = {
        prefix + classic: "pass",
        collision_suffixed(2): "fail",  # a real name that already holds the first free suffix
        prefix + oauth: "fail",
        "plain": "pass",
    }
    persisted = redact_status_names(statuses)
    assert persisted == {
        prefix + REDACTED: "pass",
        collision_suffixed(2): "fail",
        collision_suffixed(3): "fail",
        "plain": "pass",
    }
    assert redact_status_names(statuses) == persisted  # deterministic
    assert_safe_for_persistence(persisted)
    # Every later persistence boundary keeps all four statuses.
    assert redact_for_persistence({"statuses": persisted}) == {"statuses": persisted}


def test_a_candidate_may_carry_secret_shaped_text_but_never_a_leased_credential():
    """A gh-aw agent may write a literal `ghp_…` fixture; redaction handles it, the native run does not stop."""
    from agent_harness_evals.security import assert_no_leased_secret
    fixture = "ghp_" + "Fixture0" * 5  # built at runtime: matches the GitHub-token pattern
    candidate = {"patch": f'+const classic = "{fixture}"\n', "sha256": "sha256:" + "0" * 64}
    assert_no_leased_secret(candidate, {"leased-credential-value"})
    with pytest.raises(UnsafeArtifactError, match="leased credential"):
        assert_no_leased_secret({"patch": "+key = leased-credential-value\n"}, {"leased-credential-value"})
