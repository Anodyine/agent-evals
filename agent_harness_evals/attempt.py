"""Run one public attempt: stage, native process, capture, trusted verifier, result.

The lifecycle, its retained evidence, and the result follow the private
harness's prospective v2 contract (``task_outcomes_v2``), so a provider-free
fixture and a native arm are recorded and scored the same way. Every attempt
is operational qualification: it shows the path works, and makes no
comparative benchmark claim.
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

from agent_harness_evals.fixture_agent import BEHAVIORS
from agent_harness_evals.security import (
    prepare_output_directory,
    redact_for_persistence,
    write_secure_json,
)
# The private names are the v2 contract's own digest, receipt, and schema
# helpers; task_outcomes_v2 stays as the private harness has it.
from agent_harness_evals.task_outcomes_v2 import (
    _canonical_sha256,
    _file_sha256,
    _receipt_observations,
    _validator,
    derive_task_outcome,
    normalized_benchmark_result_v2,
)
from agent_harness_evals.task_source import PublicTask, StagedTask, git, stage_task
from agent_harness_evals.task_verifier import ERRORS, verify_candidate

ROOT = Path(__file__).resolve().parents[1]
FIXTURE_PATCHES = ROOT / "fixtures" / "public-tasks"
TRACE_SCHEMA_VERSION = "attempt-trace-1.0"
PURPOSE = "operational_qualification"
CANDIDATE_LIMIT_BYTES = 16 * 1024 * 1024
# The longest agent or verifier limit: a week, well inside what the deadline
# clock and the process timers can represent.
LIMIT_SECONDS_MAX = 7 * 24 * 3600
# Retained native output per stream, and retained stream records; the adapter
# still reads every event as it arrives.
OUTPUT_LIMIT_BYTES = 1024 * 1024
STREAM_RECORD_LIMIT = 10_000
# The end of an agent's own failure message that the trace keeps.
MESSAGE_LIMIT_CHARACTERS = 2000
# Recorded paths per list; `excluded_count` always counts every excluded path.
RECORDED_PATHS = 1000
BUILD_PRODUCTS = frozenset({"__pycache__"})
# The failure class and code of each way a native process can end short of
# completing; an adapter names infrastructure when its tool could not run at all.
TERMINATION_FAILURES = {
    "provider_failure": ("transport", "provider_failure"),
    "authentication_failure": ("transport", "authentication_failure"),
    "agent_failure": ("agent", "agent_failure"),
    "deadline_timeout": ("agent", "deadline_timeout"),
    "infrastructure_failure": ("infrastructure", "native_process_unavailable"),
}
UNAVAILABLE_USAGE = {"input_tokens": None, "output_tokens": None, "provider_reported": False,
                     "unavailable_fields": ["input_tokens", "output_tokens"]}
CAPTURE_FAILED = "the agent's workspace could not be captured"
# Outranks any .gitattributes the agent wrote: files are staged as their bytes,
# and diffed as Git would without attributes.
NEUTRAL_ATTRIBUTES = "* -text -filter -ident -working-tree-encoding !diff\n"
# Failures of the harness's own storage, never of what the agent left.
HARNESS_STORAGE_ERRORS = frozenset({errno.ENOSPC, errno.EDQUOT, errno.EIO, errno.EROFS,
                                    errno.EMFILE, errno.ENFILE, errno.ENOMEM})
_VERIFIER_CODES = {message: code for code, message in ERRORS.items()}


class PreflightError(ValueError):
    """A native arm cannot run here; the message names the setting, never a path or secret."""


class NativeStream(Protocol):
    """An adapter's reading of one native process's events, fed each as it arrives."""

    def observe(self, event: Mapping[str, Any]) -> None: ...

    def termination(self, native: Mapping[str, Any]) -> dict[str, Any]:
        """``reason``, ``authenticated``, ``message``, and ``usage`` once the process stops.

        ``authenticated`` is ``None`` when the stream showed neither a successful
        nor a refused sign-in.

        It may add ``resolved``: the ``model`` and ``reasoning`` the native tool
        was observed to use, each ``None`` when unobserved; and ``secrets``:
        credential values the tool holds at exit, such as a refreshed token,
        which redaction removes as it removes the adapter's lease.
        """
        ...


class NativeAdapter(Protocol):
    """The seam between the runner and a native arm.

    The runner gives the native process a private home and nothing of the
    host's environment but ``PATH``; the adapter supplies what its tool needs
    there, and leases the credential values that redaction must remove. The
    command is built for that home, so an adapter that sandboxes its tool can
    leave the home and the workspace writable. The home lasts until the
    stream's ``termination`` returns: the runner then deletes it, before the
    candidate is captured or verified.
    """

    secrets: frozenset[str]

    def arm(self) -> dict[str, Any]: ...

    def command(self, task: PublicTask, workspace: Path, home: Path) -> list[str]: ...

    def environment(self, home: Path) -> dict[str, str]: ...

    def stream(self, home: Path) -> NativeStream: ...


class FixtureAdapter:
    """The provider-free native agent: a local process that applies a fixture patch."""

    arm_id = "fixture"
    harness = "fixture"
    version = "1"
    secrets: frozenset[str] = frozenset()

    def __init__(self, behavior: str) -> None:
        if behavior not in BEHAVIORS:
            raise ValueError(f"unknown fixture behavior: {behavior}")
        self.behavior = behavior

    def arm(self) -> dict[str, Any]:
        """Identity and provenance; a fixture names no model or provider."""
        return {"arm_id": self.arm_id, "harness": self.harness, "version": self.version,
                "behavior": self.behavior, "requested_model": "none", "resolved_model": "none",
                "provider": "none", "endpoint_host": "localhost",
                "protocol": "provider-free-fixture", "reasoning": "none"}

    def command(self, task: PublicTask, workspace: Path, home: Path) -> list[str]:
        command = [sys.executable, "-I", str(Path(__file__).with_name("fixture_agent.py")),
                   "--behavior", self.behavior]
        patch = {"correct": "correct", "leak": "correct",
                 "visible-tests-only": "visible-tests-only"}.get(self.behavior)
        if patch is not None:
            command += ["--patch", str(FIXTURE_PATCHES / task.task_id / f"{patch}.patch")]
        return command

    def environment(self, home: Path) -> dict[str, str]:
        """Settings the native process needs beyond the attempt's own; none for a fixture."""
        return {}

    def stream(self, home: Path) -> FixtureStream:
        """A fresh reading of one native process's event stream."""
        return FixtureStream()


class FixtureStream:
    """The fixture's reading of its event stream, fed every event as it arrives.

    It keeps only what decides how the process ended, so a stream of any
    length is read whole in bounded memory.
    """

    def __init__(self) -> None:
        self.authentication_failed = False
        self.transport_failed = False
        self.message: str | None = None
        self.last: str | None = None

    def observe(self, event: Mapping[str, Any]) -> None:
        self.last = event["type"]
        error = event.get("error") if event["type"] == "error" else None
        if isinstance(error, dict):
            self.authentication_failed |= error.get("kind") == "authentication"
            self.transport_failed |= error.get("kind") == "transport"
            if error.get("message"):
                self.message = str(error["message"])[-MESSAGE_LIMIT_CHARACTERS:]

    def termination(self, native: Mapping[str, Any]) -> dict[str, Any]:
        """How a native process that ran to exit ended, from its whole event stream."""
        if self.authentication_failed:
            reason = "authentication_failure"
        elif self.transport_failed:
            reason = "provider_failure"
        elif native["exit_status"] == 0 and self.last == "completed":
            reason = "completed"
        else:
            reason = "agent_failure"
        return {"reason": reason, "authenticated": reason != "authentication_failure",
                "message": self.message, "usage": dict(UNAVAILABLE_USAGE)}


def json_event(line: str | bytes) -> dict[str, Any] | None:
    """A native stream line as a typed JSON event, or ``None`` if it is not one."""
    try:
        event = json.loads(line)
    except (ValueError, RecursionError):  # not JSON, or nested past what Python parses
        return None
    return event if isinstance(event, dict) and isinstance(event.get("type"), str) else None


@dataclass(frozen=True)
class AttemptRecord:
    """Where an attempt's files are, with its result and trace as persisted."""

    directory: Path
    result: dict[str, Any]
    trace: dict[str, Any]


def check_limit_seconds(seconds: float) -> None:
    """Raise ``ValueError`` unless ``seconds`` is a limit the runner can honour."""
    if not 0 < seconds <= LIMIT_SECONDS_MAX:  # false for NaN too
        raise ValueError(
            f"a limit must be more than 0 and at most {LIMIT_SECONDS_MAX} seconds")


def run_attempt(task: PublicTask, adapter: NativeAdapter, output_dir: Path, *,
                agent_seconds: float = 600, verifier_seconds: float = 60,
                attempt: int = 1,
                verifier: Callable[..., dict] = verify_candidate) -> AttemptRecord:
    """Run ``task`` once with ``adapter`` and persist its evidence under ``output_dir``.

    A failure of the attempt itself is recorded, not raised: the attempt
    directory then holds a result whose outcome is unknown or zero, and a trace
    naming the failure's class. What cannot be recorded raises: an output
    directory that cannot be written (``OSError``), or a document that redaction
    or its schema rejects (``ValueError``). A limit outside what the runner can
    honour raises ``ValueError`` before anything runs or is written.
    """
    for seconds in (agent_seconds, verifier_seconds):
        check_limit_seconds(seconds)
    output = prepare_output_directory(Path(output_dir))
    trial_id = str(uuid.uuid4())
    directory = output / trial_id
    directory.mkdir(mode=0o700)
    manifest = {"purpose": PURPOSE, "arm": adapter.arm(),
                "task": {"id": task.task_id, "revision": task_revision(task)},
                "limits": {"agent_seconds": float(agent_seconds),
                           "verifier_seconds": float(verifier_seconds),
                           "candidate_bytes": CANDIDATE_LIMIT_BYTES}}
    state = _Attempt(directory=directory, manifest=manifest, trial_id=trial_id,
                     secrets=adapter.secrets)
    # A process the agent detached can still be writing here at cleanup, so
    # the evidence is recorded first and cleanup errors are tolerated.
    with tempfile.TemporaryDirectory(prefix="agent-harness-attempt-",
                                     ignore_cleanup_errors=True) as temporary:
        staged = state.phase("stage", lambda: stage_task(task, Path(temporary) / "workspace"))
        if staged is None:
            state.fail("infrastructure", "workspace_unavailable", "stage",
                       "the task could not be staged")
            state.termination_reason = "setup_failure"
            state.deadline = state.now() + timedelta(seconds=agent_seconds)
            state.stopped_at = state.now()
        else:
            _run_agent(state, adapter, task, staged, Path(temporary), agent_seconds)
            _capture(state, task, staged)
        _verify(state, task, verifier, verifier_seconds)
        return state.record(attempt)


def task_revision(task: PublicTask) -> str:
    """A digest of the task's files, so any change to it names a new revision.

    Build products, such as bytecode left by running the task's tests, are not
    part of the task.
    """
    digest = hashlib.sha256()
    for path in sorted(task.root.rglob("*")):
        if path.is_file() and not BUILD_PRODUCTS & set(path.relative_to(task.root).parts):
            relative = path.relative_to(task.root).as_posix().encode()
            digest.update(len(relative).to_bytes(8, "big") + relative)
            content = path.read_bytes()
            digest.update(len(content).to_bytes(8, "big") + content)
    return "sha256:" + digest.hexdigest()


def candidate_from_patch(patch: bytes | None, *, unavailable_reason: str | None = None,
                         limit: int = CANDIDATE_LIMIT_BYTES) -> dict[str, Any]:
    """The candidate an attempt delivers: an exported patch, or a typed reason it has none."""
    if patch is None or len(patch) > limit:
        reason = unavailable_reason if patch is None else "candidate_oversized"
        return {"status": "unavailable", "sha256": None, "bytes": None,
                "patch": None, "unavailable_reason": reason}
    return {"status": "exported", "sha256": "sha256:" + hashlib.sha256(patch).hexdigest(),
            "bytes": len(patch), "patch": patch, "unavailable_reason": None}


class CaptureFailed(Exception):
    """The harness could not turn the agent's workspace into a candidate."""


class _TooLarge(Exception):
    """The agent's files exceed what capture copies."""


class EvidenceRejected(ValueError):
    """An attempt document failed its contract; the message never holds its content."""


def capture_candidate(task: PublicTask, staged: StagedTask, *,
                      limit: int = CANDIDATE_LIMIT_BYTES) -> tuple[dict, dict]:
    """Return ``(candidate, capture record)``; never raise for a workspace the agent left.

    The agent's files are copied into a fresh harness-owned copy of the staged
    base and diffed there. No hook, filter, configuration, history, attribute,
    or ignore rule the agent wrote takes part, and what Git or the file system
    refuses is excluded and listed, so the workspace's state is the agent's
    candidate, never a harness failure. Files over four times ``limit``
    together are not copied: the candidate is oversized.
    """
    capture_bytes = 4 * limit
    try:
        with tempfile.TemporaryDirectory(prefix="agent-harness-capture-",
                                         ignore_cleanup_errors=True) as temporary:
            capture = stage_task(task, Path(temporary) / "capture")
            if capture.base_commit != staged.base_commit:
                raise CaptureFailed("the staged base commit changed")
            for entry in capture.workspace.iterdir():
                if entry.name != ".git":
                    _remove(entry)
            (capture.workspace / ".git" / "info").mkdir(exist_ok=True)
            (capture.workspace / ".git" / "info" / "attributes").write_text(NEUTRAL_ATTRIBUTES)
            excluded = _copy_agent_files(staged.workspace, capture.workspace,
                                         budget=capture_bytes)
            _restore_base(capture, excluded)
            excluded += _stage_agent_files(capture.workspace)
            patch = _capture_git(capture.workspace, "diff", "--cached", "--binary",
                                 "--no-ext-diff", "--no-textconv", capture.base_commit)
    except _TooLarge:
        return _uncaptured(staged, f"the agent's files exceed the {capture_bytes}-byte "
                                   "capture limit", "candidate_oversized")
    except CaptureFailed as failure:
        return _uncaptured(staged, str(failure))
    except (OSError, subprocess.CalledProcessError):
        return _uncaptured(staged, CAPTURE_FAILED)
    candidate = candidate_from_patch(patch, limit=limit)
    if candidate["status"] != "exported":
        return candidate, _capture_record(
            staged, f"candidate patch exceeds the {limit}-byte candidate limit", excluded)
    return candidate, _capture_record(staged, None, excluded)


def _uncaptured(staged: StagedTask, reason: str,
                code: str = "candidate_capture_failed") -> tuple[dict, dict]:
    """The candidate and capture record when the workspace yields no candidate."""
    return candidate_from_patch(None, unavailable_reason=code), _capture_record(staged, reason)


def _capture_record(staged: StagedTask, reason: str | None,
                    excluded: Sequence[str] = ()) -> dict[str, Any]:
    # A name that is not UTF-8 is recorded readably, never as a lone surrogate.
    shown = sorted(os.fsencode(path).decode(errors="replace") for path in excluded)
    return {"status": "failed" if reason else "captured", "reason": reason,
            "base_commit": staged.base_commit, "excluded_paths": shown[:RECORDED_PATHS],
            "excluded_count": len(shown)}


def _remove(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink()


def _capture_git(workspace: Path, *arguments: str, input: bytes | None = None) -> bytes:
    """Git in the harness-owned capture copy: no hooks, no line-ending rewrites, literal paths."""
    return git(workspace, "-c", "core.hooksPath=/dev/null", "-c", "core.autocrlf=false",
               "--literal-pathspecs", *arguments, input=input)


def _restore_base(capture: StagedTask, excluded: list[str]) -> None:
    """Give tracked paths among ``excluded`` back their base content, so the patch leaves them be.

    An excluded ``.`` is the whole workspace, which the agent left unreadable.
    """
    if not excluded:
        return
    everything = "." in excluded
    prefixes = [os.fsencode(path) for path in excluded]
    tracked = [path for path in _capture_git(capture.workspace, "ls-files", "-z").split(b"\0")
               if path and (everything or any(path == prefix or path.startswith(prefix + b"/")
                                              for prefix in prefixes))]
    if tracked:
        _capture_git(capture.workspace, "checkout", capture.base_commit,
                     "--pathspec-from-file=-", "--pathspec-file-nul", input=b"\0".join(tracked))


def _stage_agent_files(workspace: Path) -> list[str]:
    """Stage every copied file Git accepts; return the paths it refuses.

    Git refuses some names outright (``.GIT``, ``.git:x``, a symlinked
    ``.gitmodules``, ...). When it does, tracked changes are staged first and
    the untracked paths are added in halves until each refused one is alone.
    """
    try:
        _capture_git(workspace, "add", "--all", "--force")
        return []
    except subprocess.CalledProcessError:
        pass
    _capture_git(workspace, "add", "--update")
    untracked = [path for path in _capture_git(workspace, "ls-files", "--others", "-z")
                 .split(b"\0") if path]

    def add(paths: list[bytes]) -> list[str]:
        try:
            _capture_git(workspace, "add", "--force", "--pathspec-from-file=-",
                         "--pathspec-file-nul", input=b"\0".join(paths))
            return []
        except subprocess.CalledProcessError:
            if len(paths) == 1:
                return [os.fsdecode(paths[0])]
            middle = len(paths) // 2
            return add(paths[:middle]) + add(paths[middle:])

    return add(untracked) if untracked else []


def _copy_agent_files(source: Path, destination: Path, *, budget: int) -> list[str]:
    """Copy regular files and symlinks, as themselves; return the excluded relative paths.

    Excluded are build products, nested ``.git`` entries (which would otherwise
    become submodule links), special files, and whatever cannot be read or
    recreated, such as an unreadable file or a path past the system's length
    limit. The workspace's own ``.git``, whatever the agent made of it, is
    skipped unrecorded. A failure of the harness's own storage still raises.
    """
    excluded: list[str] = []

    def exclude(path: Path, error: OSError | None = None) -> None:
        if error is not None and error.errno in HARNESS_STORAGE_ERRORS:
            raise error
        excluded.append(path.relative_to(source).as_posix())

    for directory, subdirectories, files in os.walk(
            source, onerror=lambda error: exclude(Path(error.filename), error)):
        top = Path(directory) == source
        for name in sorted([*subdirectories, *files]):
            path = Path(directory, name)
            target = destination / path.relative_to(source)
            descend = False
            if not (top and name == ".git"):
                try:
                    status = os.lstat(path)
                    if name in BUILD_PRODUCTS or name == ".git":
                        exclude(path)
                    elif stat.S_ISLNK(status.st_mode):
                        os.symlink(os.readlink(path), target)
                    elif stat.S_ISDIR(status.st_mode):
                        target.mkdir()
                        descend = True
                    elif stat.S_ISREG(status.st_mode):
                        budget -= status.st_size
                        if budget < 0:
                            raise _TooLarge
                        shutil.copyfile(path, target)
                        # Git records only whether a file is executable.
                        os.chmod(target, 0o755 if status.st_mode & stat.S_IXUSR else 0o644)
                    else:
                        exclude(path)
                except OSError as error:
                    exclude(path, error)
            if not descend and name in subdirectories:
                subdirectories.remove(name)
    return excluded


def run_native(command: list[str], *, prompt: str, cwd: Path, env: Mapping[str, str],
               timeout: float,
               on_event: Callable[[dict[str, Any]], None] = lambda event: None
               ) -> dict[str, Any]:
    """Run a native process with its prompt on stdin, recording each JSON event's arrival.

    The returned capture has the shape of ``native_process.execute_native_stream``
    for a sandboxed native arm. The process gets its own session, which is killed
    whole at the deadline; an executable that cannot start raises ``OSError``.
    """
    started = time.monotonic()
    process = subprocess.Popen(command, cwd=cwd, env=dict(env), stdin=subprocess.PIPE,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               start_new_session=True)
    records: list[dict[str, Any]] = []
    retained = {"stdout": bytearray(), "stderr": bytearray()}
    truncated = {"stdout": False, "stderr": False, "records": False}

    def keep(stream: str, chunk: bytes) -> None:
        room = OUTPUT_LIMIT_BYTES - len(retained[stream])
        retained[stream] += chunk[:max(room, 0)]
        truncated[stream] = truncated[stream] or len(chunk) > room

    def record(line: bytes, batch: int) -> None:
        event = json_event(line)
        if event is None:
            return
        on_event(event)  # every event, though only the first are retained
        if len(records) < STREAM_RECORD_LIMIT:
            records.append({"batch": batch,
                            "arrived_ms": round((time.monotonic() - started) * 1000),
                            "event_type": event["type"]})
        else:
            truncated["records"] = True

    def read_stdout() -> None:
        batch, pending = 0, b""
        for chunk in iter(lambda: process.stdout.read1(65536), b""):
            batch += 1
            keep("stdout", chunk)
            *lines, pending = (pending + chunk).split(b"\n")
            pending = pending[-OUTPUT_LIMIT_BYTES:]
            for line in lines:
                record(line, batch)
        if pending.strip():
            record(pending, batch)

    def read_stderr() -> None:
        for chunk in iter(lambda: process.stderr.read1(65536), b""):
            keep("stderr", chunk)

    def write_prompt() -> None:
        try:
            process.stdin.write(prompt.encode())
            process.stdin.close()
        except OSError:
            pass

    threads = [threading.Thread(target=target, daemon=True)
               for target in (read_stdout, read_stderr, write_prompt)]
    for thread in threads:
        thread.start()
    try:
        exit_status: int | None = process.wait(timeout=timeout)
        timed_out = False
    except subprocess.TimeoutExpired:
        timed_out = True
    try:
        os.killpg(process.pid, signal.SIGKILL)  # the deadline, or descendants left behind
    except OSError:
        pass
    if timed_out:
        process.wait()
        exit_status = None
    for thread in threads:
        thread.join(timeout=5)
    return {"stdout": retained["stdout"].decode(errors="replace"),
            "stderr": retained["stderr"].decode(errors="replace"),
            "stdout_truncated": truncated["stdout"], "stderr_truncated": truncated["stderr"],
            "exit_status": exit_status, "timed_out": timed_out, "stream_records": records,
            "stream_records_truncated": truncated["records"],
            "stream_completed": exit_status is not None}


@dataclass
class _Attempt:
    """The facts one attempt gathers, phase by phase, before they are persisted."""

    directory: Path
    manifest: dict[str, Any]
    trial_id: str
    secrets: frozenset[str]
    result_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    slot_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    phases: dict[str, Any] = field(default_factory=lambda: dict.fromkeys(
        ("stage", "agent", "capture", "verify")))
    failures: list[dict[str, str]] = field(default_factory=list)
    native: dict[str, Any] | None = None
    capture: dict[str, Any] | None = None
    candidate: dict[str, Any] | None = None
    report: dict[str, Any] | None = None
    termination_reason: str = "unknown"
    authentication: str = "unavailable"
    admission: str = "unavailable"
    workspace_ready: bool = False
    usage: dict[str, Any] = field(default_factory=lambda: dict(UNAVAILABLE_USAGE))
    resolved: dict[str, str | None] | None = None
    started_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    deadline: datetime | None = None
    deadline_event: bool = False
    stopped_at: datetime | None = None
    verification_started_at: datetime | None = None
    score: int | None = None
    verifier_unavailable_reason: str | None = None

    @staticmethod
    def now() -> datetime:
        return datetime.now(UTC)

    def phase(self, name: str, work: Callable[[], Any]) -> Any:
        """Time ``work`` as phase ``name``; an OS or Git failure returns ``None``."""
        started = self.now()
        try:
            return work()
        except (OSError, subprocess.CalledProcessError):
            return None
        finally:
            self.phases[name] = {"started_at": started.isoformat(),
                                 "finished_at": self.now().isoformat()}

    def fail(self, kind: str, code: str, phase: str, message: str) -> None:
        self.failures.append({"class": kind, "code": code, "phase": phase, "message": message})

    def write(self, name: str, value: Any, schema: str) -> Any:
        """Persist ``value`` redacted, once ``schema`` accepts what would be written."""
        safe = redact_for_persistence(value, self.secrets)
        _require_valid(schema, safe)
        return write_secure_json(self.directory / name, safe, self.secrets)[1]

    def record(self, attempt: int) -> AttemptRecord:
        """Persist the lifecycle receipt, trace, and v2 result, as the private harness does."""
        arm = self.manifest["arm"]
        manifest_digest = "sha256:" + _canonical_sha256(self.manifest)
        terminal = {"result_id": self.result_id, "trial_id": self.trial_id,
                    "slot_id": self.slot_id, "arm_id": arm["arm_id"],
                    "manifest_digest": manifest_digest, "task": self.manifest["task"],
                    "attempt": attempt, "terminal": True}
        candidate_path = None
        if self.candidate is not None and self.candidate["status"] == "exported":
            candidate_path = "candidate.json"
            # `sha256` and `bytes` name the exact patch scored; the retained text is
            # decoded and redacted like every persisted copy.
            self.write(candidate_path, {**self.candidate,
                                        "patch": self.candidate["patch"].decode(errors="replace")},
                       "attempt-candidate-v1.schema.json")
        report_path = None
        if self.report is not None:
            report_path = "verifier.json"
            self.write(report_path, self.report, "verifier-report-v1.schema.json")
        stopped = self.stopped_at.isoformat()
        deadline = self.deadline.isoformat()
        unavailable = ("workspace_unavailable" if self.candidate is None
                       else self.candidate["unavailable_reason"])
        receipt = {"schema_version": "task-outcome-evidence-1.0", "terminal_record": terminal,
                   "events": {
                       "authentication": self.authentication, "admission": self.admission,
                       "workspace": "ready" if self.workspace_ready else "failed",
                       "agent_activity": (
                           "unavailable" if self.native is None else
                           "observed" if self.native["stream_records"] else "not_observed"),
                       "termination_reason": self.termination_reason,
                       "frozen_deadline_at": deadline,
                       "deadline_event_at": deadline if self.deadline_event else None,
                       "automatic_work_stopped_at": stopped,
                       "candidate": {"artifact": candidate_path,
                                     "exported_at": stopped if candidate_path else None,
                                     "unavailable_reason": None if candidate_path else unavailable},
                       "verification": {
                           "started_at": self.verification_started_at.isoformat(),
                           "score": self.score, "report_artifact": report_path,
                           "unavailable_reason": self.verifier_unavailable_reason},
                       "feedback_events": [],
                       "automated_disposition": {"applicable": False, "status": "not_applicable"},
                       "human_disposition": {"applicable": False, "status": "not_applicable"}}}
        self.write("lifecycle.json", receipt, "task-outcome-evidence-v1.schema.json")
        observed = _receipt_observations(receipt)
        evidence = ["lifecycle.json"]
        try:
            dimensions = derive_task_outcome(
                verifier_status=observed["verifier_result"]["status"],
                terminal_reason=self.termination_reason,
                delivery_status=observed["delivery"]["status"],
                eligibility=observed["timeout_eligibility"],
                verifier_evidence=evidence, termination_evidence=evidence,
                delivery_evidence=evidence, eligibility_evidence=evidence,
                evaluator_integrity=observed["evaluator_integrity"],
                evaluator_integrity_evidence=evidence, report_artifact=report_path,
                candidate_artifact=candidate_path,
                verifier_unavailable_reason=self.verifier_unavailable_reason,
                delivery_unavailable_reason=observed["delivery"]["unavailable_reason"])
        except ValueError:  # its messages can quote the values it rejects
            raise EvidenceRejected("the v2 outcome contract rejects the attempt") from None
        trace = {"schema_version": TRACE_SCHEMA_VERSION, "result_id": self.result_id,
                 "trial_id": self.trial_id, "manifest": self.manifest, "phases": self.phases,
                 "native": self.native, "capture": self.capture, "failures": self.failures}
        trace = self.write("trace.json", trace, "attempt-trace-v1.schema.json")
        paths = ["trace.json", "lifecycle.json", *filter(None, (report_path, candidate_path))]
        resolved = self.resolved
        if resolved is None:
            # An arm that freezes its resolved model, as the fixture does, resolves
            # its reasoning with it; any other arm resolves only what was observed.
            frozen = arm["resolved_model"] is not None
            resolved = {"model": arm["resolved_model"],
                        "reasoning": arm["reasoning"] if frozen else None}
        finished = self.now()
        try:
            result = normalized_benchmark_result_v2(
                **{key: value for key, value in terminal.items() if key != "terminal"},
                usage=self.usage,
                timing={"started_at": self.started_at.isoformat(),
                        "finished_at": finished.isoformat(),
                        "duration_ms": round((finished - self.started_at).total_seconds() * 1000)},
                provenance={"harness": {"name": arm["harness"], "version": arm["version"]},
                            "requested_model": arm["requested_model"],
                            "resolved_model": resolved["model"], "provider": arm["provider"],
                            "endpoint_host": arm["endpoint_host"], "protocol": arm["protocol"],
                            "requested_reasoning": arm["reasoning"],
                            "resolved_reasoning": resolved["reasoning"],
                            "artifacts": [{"kind": path, "path": path,
                                           "sha256": _file_sha256(self.directory / path)}
                                          for path in paths]},
                outcome_dimensions=dimensions, terminal_evidence=evidence,
                artifact_root=self.directory)
        except ValueError:  # as above; it also names the artifact directory
            raise EvidenceRejected("the trial-result v2 contract rejects the result") from None
        result = self.write("result.json", result, "trial-result-v2.schema.json")
        return AttemptRecord(directory=self.directory, result=result, trace=trace)


def _run_agent(state: _Attempt, adapter: NativeAdapter, task: PublicTask, staged: StagedTask,
               temporary: Path, agent_seconds: float) -> None:
    state.workspace_ready = True
    home = temporary / "home"
    for directory in (home, home / ".config", home / ".cache", home / ".local" / "share",
                      home / "tmp"):
        directory.mkdir(mode=0o700, parents=True)
    command = adapter.command(task, staged.workspace, home)
    stream = adapter.stream(home)

    def start() -> dict[str, Any]:
        # Nothing is inherited but the search path: no credential reaches the
        # agent unless its adapter supplies it.
        environment = {"PATH": os.environ.get("PATH", os.defpath), "HOME": str(home),
                       "XDG_CONFIG_HOME": str(home / ".config"),
                       "XDG_CACHE_HOME": str(home / ".cache"),
                       "XDG_DATA_HOME": str(home / ".local" / "share"),
                       "TMPDIR": str(home / "tmp"), "LANG": "C.UTF-8",
                       **adapter.environment(home)}
        return run_native(command, prompt=task.statement, cwd=staged.workspace,
                          env=environment, timeout=agent_seconds, on_event=stream.observe)

    started = state.now()
    state.deadline = started + timedelta(seconds=agent_seconds)
    try:
        native = state.phase("agent", start)
    finally:
        state.stopped_at = state.now()
    termination = None if native is None else stream.termination(native)
    # The home holds what the adapter leased the agent, such as a credential.
    # Once the stream has read it, it goes, before capture and verification.
    shutil.rmtree(home, ignore_errors=True)
    if native is None:
        state.termination_reason = "infrastructure_failure"
        state.fail("infrastructure", "native_process_unavailable", "agent",
                   "the native process could not be started")
        return
    state.native = native
    state.admission = "succeeded"
    state.authentication = {True: "succeeded", False: "failed",
                            None: "unavailable"}[termination["authenticated"]]
    state.usage = termination["usage"]
    state.resolved = termination.get("resolved")
    state.secrets |= frozenset(termination.get("secrets", ()))
    if native["timed_out"]:
        state.stopped_at = max(state.stopped_at, state.deadline)
        state.deadline_event = True
        termination = {**termination, "reason": "deadline_timeout",
                       "message": "the native process was stopped at its deadline"}
    state.termination_reason = termination["reason"]
    failure = TERMINATION_FAILURES.get(termination["reason"])
    if failure is not None:
        state.fail(*failure, "agent",
                   termination["message"] or "the native process did not complete")


def _capture(state: _Attempt, task: PublicTask, staged: StagedTask) -> None:
    captured = state.phase("capture", lambda: capture_candidate(task, staged))
    state.candidate, state.capture = captured or _uncaptured(staged, CAPTURE_FAILED)
    reason = state.candidate["unavailable_reason"]
    if reason == "candidate_oversized":
        state.fail("agent", reason, "capture", state.capture["reason"])
    elif reason is not None:
        state.fail("infrastructure", reason, "capture", state.capture["reason"])


def _verify(state: _Attempt, task: PublicTask, verifier: Callable[..., dict],
            verifier_seconds: float) -> None:
    state.verification_started_at = state.now()
    if state.candidate is None or state.candidate["status"] != "exported":
        state.verifier_unavailable_reason = "candidate_unavailable"
        return
    report = state.phase("verify", lambda: verifier(task, state.candidate["patch"],
                                                    timeout=verifier_seconds))
    if report is None:
        state.verifier_unavailable_reason = "verifier_unavailable"
        state.fail("verifier", "verifier_unavailable", "verify",
                   "the trusted verifier could not run")
        return
    if not _valid("verifier-report-v1.schema.json", report):
        code = "verifier_report_unavailable"
    elif "tests" in report:
        state.report, state.score = report, int(report["passed"])
        return
    else:
        state.report, code = report, _VERIFIER_CODES[report["error"]]
    state.verifier_unavailable_reason = code
    state.fail("verifier", code, "verify", ERRORS[code])


def _valid(schema: str, document: Any) -> bool:
    return _validator(schema).is_valid(document)


def _require_valid(schema: str, document: Any) -> None:
    """Fail closed rather than persist a document its published schema rejects."""
    errors = sorted(_validator(schema).iter_errors(document), key=lambda error: list(error.path))
    if errors:
        # Name where, never what: the rejected value can be agent-written text.
        where = "".join(f"[{part}]" if isinstance(part, int) else f".{part}"
                        for part in errors[0].absolute_path)
        raise EvidenceRejected(f"{schema} rejects the document at ${where}")
