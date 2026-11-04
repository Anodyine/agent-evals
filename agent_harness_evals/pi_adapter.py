"""The Pi native adapter: the Pi coding agent CLI, run by the public attempt runner.

Ported from the private harness's adapter, which runs Pi inside a container
and drives one prompt over Pi's RPC mode through a supervisor. The public
runner gives the prompt on stdin, so here Pi runs in its JSON event mode,
which reads the prompt from stdin, streams the same session events as RPC
mode, and exits once the run settles. Pi runs on the host as the current user
and has no sandbox of its own, so the adapter runs it inside the same
bubblewrap sandbox as OpenCode, which leaves only the workspace, the
attempt's home, and a fresh ``/tmp`` writable. The arm is the private
harness's standard Pi arm, signed in with a ChatGPT account through Pi's own
sign-in, without its research tools.
"""

from __future__ import annotations

import itertools
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import time
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any, BinaryIO

from agent_harness_evals.attempt import MESSAGE_LIMIT_CHARACTERS, PreflightError
from agent_harness_evals.bubblewrap import sandboxed
from agent_harness_evals.task_source import PublicTask

PI_VERSION = "0.85.0"
VERSION_PROBE_SECONDS = 30
# Pi's name for the ChatGPT sign-in's provider, and the key of its sign-in in auth.json.
PROVIDER = "openai-codex"
MODEL = "gpt-5.6-sol"
REASONING = "high"
# The private arm's native tools; its research tools are not part of the edition.
TOOLS = ("read", "bash", "edit", "write", "grep", "find", "ls")
# How a failed provider exchange is worded in a round's error. Pi names no
# HTTP status, only the provider's message or its own. An error that matches
# neither is the agent's own failure, or the harness's when the model never
# answered.
AUTHENTICATION_FAILURE = re.compile(
    r"(?i)\b(?:401|403)\b|unauthori[sz]ed|forbidden|oauth|token refresh|refresh token"
    r"|access token|(?:log|sign) ?in again|no api key|authenticat")
TRANSPORT_FAILURE = re.compile(
    r"(?i)\b(?:429|5\d\d)\b|usage limit|rate limit|overloaded|fetch failed|websocket"
    r"|econn|socket hang up|connection|timed? ?out|network")
# The reasons a model round ends that only a provider's answer gives.
ANSWER_STOPS = frozenset({"stop", "length", "toolUse"})
# The most session files read for what Pi resolved; an attempt's session makes one.
SESSION_FILES = 1
# The longest session-file line read as an entry: the model and thinking-level
# entries are short, and a longer line, such as a message, is skipped in pieces.
ENTRY_LIMIT_BYTES = 64 * 1024
# The most read of a file the agent could have left in its home, which it can
# write: a session file past this resolves nothing, and a sign-in past it
# yields no secrets beyond the lease.
SESSION_LIMIT_BYTES = 64 * 1024 * 1024
SIGN_IN_LIMIT_BYTES = 1024 * 1024


def preflight_pi(executable: Path | None, credential: Path | None, *,
                 sandbox: Path | None = None) -> PiAdapter:
    """A Pi adapter, once sandboxed Pi is the pinned version and the sign-in usable.

    With no install path, ``pi`` is looked up on the search path, and
    bubblewrap's ``bwrap`` always is unless ``sandbox`` names it. The probe runs
    Pi in its sandbox, in an empty private home with only ``PATH`` inherited, so
    it checks the sandbox too and reads nothing of the host's own Pi setup.
    """
    if executable is None:
        found = shutil.which("pi")
        if found is None:
            raise PreflightError("Pi is not on the search path; set install.pi")
        executable = Path(found)
    if sandbox is None:
        found = shutil.which("bwrap")
        if found is None:
            raise PreflightError("Pi runs in bubblewrap, and bwrap is not on the search path")
        sandbox = Path(found)
    _probe_version(executable, sandbox)
    if credential is None:
        raise PreflightError("a Pi arm needs credentials.pi")
    sign_in, secrets = _read_credential(credential)
    return PiAdapter(executable, sandbox, sign_in, secrets)


def parse_pi_version(stdout: str) -> str:
    """The version ``pi --version`` printed; raise unless it is the pinned one."""
    version = stdout.strip()
    if re.fullmatch(r"\d+\.\d+\.\d+", version) is None:
        raise PreflightError(f"Pi printed an unrecognized version; Pi {PI_VERSION} is required")
    if version != PI_VERSION:
        raise PreflightError(f"Pi {PI_VERSION} is required; this pi is another version")
    return version


def _probe_version(executable: Path, sandbox: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="agent-harness-pi-probe-") as home:
        environment = {"PATH": os.environ.get("PATH", os.defpath), "HOME": home,
                       "PI_CODING_AGENT_DIR": str(_agent_dir(Path(home))), "LANG": "C.UTF-8"}
        command = sandboxed(sandbox, (Path(home),), Path(home), [str(executable), "--version"])
        try:
            probe = subprocess.run(command, env=environment, cwd=home,
                                   stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                   errors="replace", timeout=VERSION_PROBE_SECONDS)
        except (OSError, subprocess.TimeoutExpired):
            raise PreflightError("Pi could not report its version in its sandbox") from None
    if probe.returncode != 0:
        raise PreflightError(
            f"Pi version probe in its sandbox exited with status {probe.returncode}")
    parse_pi_version(probe.stdout)


def _read_credential(path: Path) -> tuple[dict[str, Any], frozenset[str]]:
    """The ChatGPT sign-in for ``openai-codex`` and the values to lease from it.

    The file must hold that sign-in alone, as the private arm's does: Pi would
    use any other sign-in it found there.
    """
    try:
        document = json.loads(path.read_bytes())
    except (OSError, ValueError, RecursionError):
        raise PreflightError("credentials.pi could not be read as a Pi auth.json") from None
    if not (isinstance(document, dict) and set(document) == {PROVIDER}):
        raise PreflightError(
            f"credentials.pi must hold only a Pi ChatGPT sign-in for {PROVIDER}")
    sign_in = document[PROVIDER]
    if not (isinstance(sign_in, dict) and sign_in.get("type") == "oauth"
            and isinstance(sign_in.get("access"), str) and sign_in["access"]
            and isinstance(sign_in.get("refresh"), str)
            and type(sign_in.get("expires")) is int):
        raise PreflightError(
            f"credentials.pi must hold only a Pi ChatGPT sign-in for {PROVIDER}")
    if sign_in["expires"] <= time.time() * 1000:
        raise PreflightError("credentials.pi holds an expired sign-in; sign in again")
    return sign_in, _credential_values(document)


def _credential_values(document: Any) -> frozenset[str]:
    """Every string an auth.json holds, at any depth, but the kind of each sign-in."""
    values: set[str] = set()
    pending = [document]
    while pending:
        value = pending.pop()
        if isinstance(value, dict):
            for name, entry in value.items():
                if isinstance(entry, str):
                    if entry and name != "type":
                        values.add(entry)
                else:
                    pending.append(entry)
        elif isinstance(value, list):
            pending.extend(value)
    return frozenset(values)


class PiAdapter:
    """A preflighted Pi arm; build it with ``preflight_pi``."""

    arm_id = "pi-standard"

    def __init__(self, executable: Path, sandbox: Path, sign_in: dict[str, Any],
                 secrets: frozenset[str]) -> None:
        self.executable = executable
        self.sandbox = sandbox
        self._sign_in = sign_in
        self.secrets = secrets

    def arm(self) -> dict[str, Any]:
        """Identity and provenance as requested; the resolved model is observed per attempt."""
        return {"arm_id": self.arm_id, "harness": "pi", "version": PI_VERSION,
                "requested_model": MODEL, "resolved_model": None,
                "provider": "openai", "endpoint_host": "chatgpt.com",
                "protocol": "openai-responses", "reasoning": REASONING}

    def command(self, task: PublicTask, workspace: Path, home: Path) -> list[str]:
        """Noninteractive Pi in the workspace, in its sandbox; the prompt arrives on stdin.

        This is the private arm's invocation without its research extension, in
        JSON event mode (``--print``) instead of RPC mode, and without the
        trial's session ID, as the session directory is the attempt's own: no
        extension, skill, prompt template, or theme is discovered, only the
        native tools are offered, and Pi makes no network request of its own at
        startup.
        """
        return sandboxed(self.sandbox, (workspace, home), workspace, [
            str(self.executable), "--provider", PROVIDER, "--model", MODEL,
            "--thinking", REASONING, "--mode", "json", "--print",
            "--session-dir", str(_sessions(home)), "--no-extensions", "--no-skills",
            "--no-prompt-templates", "--no-themes", "--tools", ",".join(TOOLS), "--offline"])

    def environment(self, home: Path) -> dict[str, str]:
        """Write the leased sign-in into Pi's directory in the attempt's home.

        The sign-in's refresh token is left out: Pi would rotate it on refresh,
        and the user's own copy would then no longer sign in.
        """
        agent_dir = _agent_dir(home)
        agent_dir.mkdir(mode=0o700, parents=True)
        descriptor = os.open(agent_dir / "auth.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as file:
            json.dump({PROVIDER: {**self._sign_in, "refresh": ""}}, file)
        return {"PI_CODING_AGENT_DIR": str(agent_dir)}

    def stream(self, home: Path) -> PiStream:
        """A fresh reading of one Pi process's events."""
        return PiStream(home)


class PiStream:
    """Pi's ``--mode json`` events, read as they arrive, in bounded memory.

    A ``session`` header opens the stream. Each model round ends with an
    assistant ``message_end`` that carries its token usage and why it stopped;
    a round whose provider exchange failed stopped with an error and names it.
    Pi retries a failure it takes for transient in a new run, which
    ``agent_start`` opens, and ``agent_settled`` says no run is left to come.
    """

    def __init__(self, home: Path) -> None:
        self.home = home
        self.answered = False
        self.settled = False
        self.last_stop: str | None = None
        self.message: str | None = None
        self.input_tokens: int | None = 0
        self.output_tokens: int | None = 0

    def observe(self, event: Mapping[str, Any]) -> None:
        kind = event["type"]
        if kind == "agent_start":
            self.settled = False
        elif kind == "agent_settled":
            self.settled = True
        elif kind == "message_end" and isinstance(event.get("message"), Mapping):
            if event["message"].get("role") == "assistant":
                self._round(event["message"])

    def _round(self, message: Mapping[str, Any]) -> None:
        stop = message.get("stopReason")
        self.last_stop = stop if isinstance(stop, str) else None
        if self.last_stop in ANSWER_STOPS:
            self.answered = True
            self.message = None
        else:
            # A failed round's own error, or, without one, why it stopped.
            text = message.get("errorMessage")
            text = text if isinstance(text, str) and text else self.last_stop
            self.message = None if text is None else text[-MESSAGE_LIMIT_CHARACTERS:]
        usage = message.get("usage") if isinstance(message.get("usage"), Mapping) else {}
        # Pi reports the input it sent apart from the cached input the provider
        # read and wrote; the input total is all three. Output includes reasoning.
        self.input_tokens = _add(self.input_tokens, usage.get("input"), usage.get("cacheRead"),
                                 usage.get("cacheWrite"))
        self.output_tokens = _add(self.output_tokens, usage.get("output"))

    def termination(self, native: Mapping[str, Any]) -> dict[str, Any]:
        """How a Pi process that ran to exit ended, from its whole event stream.

        Pi exits with status 0 whether or not its last round failed, so only a
        settled run whose last round stopped on its own completed. The wording
        of a failed last round decides its class. Pi that reported nothing, or
        failed before the model answered for a reason that is not the
        provider's, could not run the task: the harness's failure, not the
        agent's. The sign-in is known to have succeeded only once the provider
        answered, and to have failed only when it refused.
        """
        failed = self.message is not None
        message = self.message or ""
        if self.settled and self.last_stop == "stop" and native["exit_status"] == 0:
            reason = "completed"
        elif failed and AUTHENTICATION_FAILURE.search(message):
            reason = "authentication_failure"
        elif failed and TRANSPORT_FAILURE.search(message):
            reason = "provider_failure"
        elif not self.answered:
            reason = "infrastructure_failure"
        else:
            reason = "agent_failure"
        totals = {"input_tokens": self.input_tokens, "output_tokens": self.output_tokens}
        if not self.answered:
            totals = dict.fromkeys(totals)
        unavailable = [name for name, value in totals.items() if value is None]
        authenticated: bool | None = None
        if reason == "authentication_failure":
            authenticated = False
        elif self.answered:
            authenticated = True
        return {"reason": reason, "authenticated": authenticated, "message": self.message,
                "usage": {**totals, "provider_reported": len(unavailable) < 2,
                          "unavailable_fields": unavailable},
                "resolved": self.resolved(), "secrets": self.held_secrets()}

    def held_secrets(self) -> frozenset[str]:
        """The values the attempt's ``auth.json`` holds at exit, including any Pi wrote."""
        try:
            with _regular_file(_agent_dir(self.home) / "auth.json") as file:
                document = file.read(SIGN_IN_LIMIT_BYTES + 1)
            if len(document) > SIGN_IN_LIMIT_BYTES:
                return frozenset()
            return _credential_values(json.loads(document))
        except (OSError, ValueError, RecursionError):
            return frozenset()

    def resolved(self) -> dict[str, str | None]:
        """The model and thinking level Pi recorded for the session in its session file.

        Pi's events name only the model it requested, never one the provider
        reports; its session file records the model and the thinking level it
        set. Either is ``None`` unless the attempt's one session file names
        exactly one of it.
        """
        unresolved: dict[str, str | None] = {"model": None, "reasoning": None}
        try:
            files = list(itertools.islice(
                (path for path in _sessions(self.home).iterdir() if path.suffix == ".jsonl"),
                SESSION_FILES + 1))
            if len(files) != SESSION_FILES:
                return unresolved
            observed: dict[str, set[Any]] = {"model": set(), "reasoning": set()}
            with _regular_file(files[0]) as session:
                for line in _entry_lines(session):
                    if b'"model_change"' in line or b'"thinking_level_change"' in line:
                        _observe_entry(json.loads(line), observed)
        except (OSError, ValueError, RecursionError):
            return unresolved
        model = observed["model"].pop() if len(observed["model"]) == 1 else None
        return {"model": model[1] if model is not None and model[0] == PROVIDER else None,
                "reasoning": (observed["reasoning"].pop()
                              if len(observed["reasoning"]) == 1 else None)}


def _entry_lines(session: BinaryIO) -> Iterator[bytes]:
    """Each line of a session file no longer than ``ENTRY_LIMIT_BYTES``, read in bounded memory.

    Raise ``ValueError`` once more than ``SESSION_LIMIT_BYTES`` have been read.
    """
    whole, read = True, 0
    for piece in iter(lambda: session.readline(ENTRY_LIMIT_BYTES), b""):
        read += len(piece)
        if read > SESSION_LIMIT_BYTES:
            raise ValueError("the session file is past its size limit")
        if whole and piece.endswith(b"\n"):
            yield piece
        whole = piece.endswith(b"\n")


def _regular_file(path: Path) -> BinaryIO:
    """``path`` open for reading, if it is a regular file and not a link.

    The agent can write its home, so it could have left a pipe there, which
    would block the read, or a link to a device that never ends.
    """
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise OSError(f"{path.name} is not a regular file")
        return os.fdopen(descriptor, "rb")
    except BaseException:
        os.close(descriptor)
        raise


def _observe_entry(entry: Any, observed: dict[str, set[Any]]) -> None:
    """Note the model or thinking level one session entry sets; an unreadable one is ``None``."""
    if not isinstance(entry, dict):
        return
    if entry.get("type") == "model_change":
        provider, model = entry.get("provider"), entry.get("modelId")
        readable = isinstance(provider, str) and isinstance(model, str) and model
        observed["model"].add((provider, model) if readable else None)
    elif entry.get("type") == "thinking_level_change":
        level = entry.get("thinkingLevel")
        observed["reasoning"].add(level if isinstance(level, str) and level else None)


def _agent_dir(home: Path) -> Path:
    """Where Pi keeps its sign-in and settings in the attempt's home."""
    return home / ".pi" / "agent"


def _sessions(home: Path) -> Path:
    """Where Pi records the attempt's session, which the command names."""
    return home / ".pi" / "sessions"


def _add(total: int | None, *buckets: Any) -> int | None:
    """``total`` plus every bucket; unavailable once any bucket of any round is missing."""
    if total is None or not all(type(value) is int and value >= 0 for value in buckets):
        return None
    return total + sum(buckets)
