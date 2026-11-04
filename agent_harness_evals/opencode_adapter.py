"""The OpenCode native adapter: the OpenCode CLI, run by the public attempt runner.

Ported from the private harness's adapter, which runs OpenCode inside a
container. Here OpenCode runs on the host as the current user. OpenCode has no
sandbox of its own, so the adapter runs it inside bubblewrap, which leaves only
the workspace, the attempt's home, and a fresh ``/tmp`` writable. The arm is
the private harness's admitted OpenCode/GPT profile, signed in with a ChatGPT
account through OpenCode's own sign-in.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from agent_harness_evals.attempt import MESSAGE_LIMIT_CHARACTERS, PreflightError
from agent_harness_evals.output_limits import OUTPUT_TOKEN_TARGET
from agent_harness_evals.task_source import PublicTask

OPENCODE_VERSION = "1.18.28"
VERSION_PROBE_SECONDS = 30
MODEL = "gpt-5.6-sol"
REASONING = "high"
# The private arm's turn limit: model rounds the build agent may take.
AGENT_STEPS = 30
# The credential fields that hold a token, a key, or an account; every value of
# them in the credential file is leased, whichever provider it signs in to.
CREDENTIAL_FIELDS = ("access", "refresh", "key", "token", "accountId")
# How a failed provider exchange reaches OpenCode's error events, when no HTTP
# status says so. An error that matches neither is the agent's own failure, or
# the harness's when the model never answered.
AUTHENTICATION_FAILURE = re.compile(
    r"(?i)\b(?:401|403)\b|unauthori[sz]ed|forbidden|token refresh|refresh token|access token"
    r"|(?:log|sign) ?in again|authenticat")
TRANSPORT_FAILURE = re.compile(
    r"(?i)\b(?:429|5\d\d)\b|usage limit|rate limit|overloaded|cannot connect|fetch failed"
    r"|econn|socket hang up|connection|timed? ?out|network")
# Where the host's services listen. The sandbox hides it, or a command could
# ask one of them, such as the user's service manager, to run outside it. A
# directory on the search path that holds no socket, pipe, or directory stays,
# read-only, as some hosts keep their commands there; it is checked when the
# command is built, so a socket created there later would be reachable.
SERVICES = Path("/run")
# The resolver configuration, kept with every link it takes into SERVICES.
RESOLVER = Path("/etc/resolv.conf")
# The most links followed from RESOLVER, or through a path's directories, as
# the kernel follows at most 40.
LINK_LIMIT = 40
# The events that only a provider's answer produces.
ANSWER_EVENTS = frozenset({"step_start", "step_finish", "text", "reasoning", "tool_use"})
# The reasons a model round ends the session's work.
FINAL_STEP_REASONS = frozenset({"stop", "end-turn"})


def preflight_opencode(executable: Path | None, credential: Path | None, *,
                       sandbox: Path | None = None) -> OpenCodeAdapter:
    """An OpenCode adapter, once sandboxed OpenCode is the pinned version and the sign-in usable.

    With no install path, ``opencode`` is looked up on the search path, and
    bubblewrap's ``bwrap`` always is unless ``sandbox`` names it. The probe runs
    OpenCode in its sandbox, in an empty private home with only ``PATH``
    inherited, so it checks the sandbox too and reads nothing of the host's own
    OpenCode setup.
    """
    if executable is None:
        found = shutil.which("opencode")
        if found is None:
            raise PreflightError("OpenCode is not on the search path; set install.opencode")
        executable = Path(found)
    if sandbox is None:
        found = shutil.which("bwrap")
        if found is None:
            raise PreflightError("OpenCode runs in bubblewrap, and bwrap is not on the search path")
        sandbox = Path(found)
    _probe_version(executable, sandbox)
    if credential is None:
        raise PreflightError("an OpenCode arm needs credentials.opencode")
    sign_in, secrets = _read_credential(credential)
    return OpenCodeAdapter(executable, sandbox, sign_in, secrets)


def parse_opencode_version(stdout: str) -> str:
    """The version ``opencode --version`` printed; raise unless it is the pinned one."""
    version = stdout.strip()
    if re.fullmatch(r"\d+\.\d+\.\d+", version) is None:
        raise PreflightError(
            f"OpenCode printed an unrecognized version; OpenCode {OPENCODE_VERSION} is required")
    if version != OPENCODE_VERSION:
        raise PreflightError(
            f"OpenCode {OPENCODE_VERSION} is required; this opencode is another version")
    return version


def sandboxed(sandbox: Path, writable: tuple[Path, ...], directory: Path,
              command: list[str]) -> list[str]:
    """``command`` under bubblewrap: the host read-only, ``writable`` and a fresh ``/tmp`` not.

    The host's services under ``SERVICES`` are hidden, but not the resolver
    configuration or a search-path directory without a socket, pipe, or
    directory in it. The command and everything it starts share a new PID
    namespace, which ends when bubblewrap does, so stopping bubblewrap stops
    them all. The network is the host's: the native tool itself must reach
    its provider.
    """
    arguments = [str(sandbox), "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc",
                 "--tmpfs", "/tmp", "--tmpfs", str(SERVICES)]
    arguments += _resolver_under_services()
    for entry in dict.fromkeys(os.environ.get("PATH", os.defpath).split(os.pathsep)):
        tools = _in_services(Path(entry)) if Path(entry).is_absolute() else None
        if tools is not None and _holds_no_socket(tools):
            arguments += ["--ro-bind", str(tools), str(tools)]
    for path in writable:
        arguments += ["--bind", str(path), str(path)]
    return [*arguments, "--unshare-pid", "--die-with-parent", "--new-session",
            "--chdir", str(directory), "--", *command]


def _resolver_under_services() -> list[str]:
    """Bubblewrap arguments that recreate each link ``RESOLVER`` takes into ``SERVICES``."""
    arguments: list[str] = []
    path = RESOLVER
    try:
        for _ in range(LINK_LIMIT):
            hidden = _in_services(path)
            path = path if hidden is None else hidden
            if not path.is_symlink():
                if hidden is not None and path.is_file():
                    arguments += ["--ro-bind", str(path), str(path)]
                break
            if hidden is not None:
                arguments += ["--symlink", os.readlink(path), str(path)]
            path = _link_target(path)
    except OSError:
        pass  # a link this user cannot follow leads nowhere the sandbox must keep
    return arguments


def _in_services(path: Path) -> Path | None:
    """Where absolute ``path`` lies under ``SERVICES``, through the directory links
    that lead there, or ``None`` when it does not lead there.

    Links are followed one at a time, and the first name under ``SERVICES`` is
    kept as it is, with the path's last component, as the sandbox must hold
    each of them at its own name. A directory this user cannot search leads
    nowhere.
    """
    try:
        for _ in range(LINK_LIMIT):
            current, rest = Path(path.anchor), path.parts[1:]
            for index, part in enumerate(rest):
                current = current / part
                if current.is_relative_to(SERVICES):
                    return current.joinpath(*rest[index + 1:])
                if index < len(rest) - 1 and current.is_symlink():
                    path = _link_target(current).joinpath(*rest[index + 1:])
                    break
            else:
                return None
    except OSError:
        return None
    return None


def _link_target(link: Path) -> Path:
    """Where the link ``link`` points, as an absolute path its own links may still lead on from."""
    return Path(os.path.normpath(link.parent / os.readlink(link)))


def _holds_no_socket(directory: Path) -> bool:
    """Whether ``directory`` holds no socket, pipe, or directory that could hold one."""
    try:
        return directory.is_dir() and not any(
            entry.is_dir() or entry.is_socket() or entry.is_fifo()
            for entry in directory.iterdir())
    except OSError:
        return False


def _probe_version(executable: Path, sandbox: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="agent-harness-opencode-probe-") as home:
        environment = {"PATH": os.environ.get("PATH", os.defpath), "HOME": home,
                       "LANG": "C.UTF-8"}
        command = sandboxed(sandbox, (Path(home),), Path(home), [str(executable), "--version"])
        try:
            probe = subprocess.run(command, env=environment, cwd=home,
                                   stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                   errors="replace", timeout=VERSION_PROBE_SECONDS)
        except (OSError, subprocess.TimeoutExpired):
            raise PreflightError("OpenCode could not report its version in its sandbox") from None
    if probe.returncode != 0:
        raise PreflightError(
            f"OpenCode version probe in its sandbox exited with status {probe.returncode}")
    parse_opencode_version(probe.stdout)


def _read_credential(path: Path) -> tuple[dict[str, Any], frozenset[str]]:
    """The ChatGPT sign-in for ``openai`` and the values to lease from the whole file."""
    try:
        document = json.loads(path.read_bytes())
    except (OSError, ValueError, RecursionError):
        raise PreflightError(
            "credentials.opencode could not be read as an OpenCode auth.json") from None
    sign_in = document.get("openai") if isinstance(document, dict) else None
    if not (isinstance(sign_in, dict) and sign_in.get("type") == "oauth"
            and all(isinstance(sign_in.get(name), str) and sign_in[name]
                    for name in ("access", "refresh"))
            and type(sign_in.get("expires")) is int):
        raise PreflightError(
            "credentials.opencode must hold an OpenCode ChatGPT sign-in for openai")
    if sign_in["expires"] <= time.time() * 1000:
        raise PreflightError("credentials.opencode holds an expired sign-in; sign in again")
    return sign_in, _credential_values(document)


def _credential_values(document: Any) -> frozenset[str]:
    """Every token, key, and account an auth.json holds, for any provider."""
    if not isinstance(document, dict):
        return frozenset()
    return frozenset(entry[name] for entry in document.values() if isinstance(entry, dict)
                     for name in CREDENTIAL_FIELDS
                     if isinstance(entry.get(name), str) and entry[name])


class OpenCodeAdapter:
    """A preflighted OpenCode arm; build it with ``preflight_opencode``."""

    arm_id = "opencode-gpt-5.6-sol"

    def __init__(self, executable: Path, sandbox: Path, sign_in: dict[str, Any],
                 secrets: frozenset[str]) -> None:
        self.executable = executable
        self.sandbox = sandbox
        self._sign_in = sign_in
        self.secrets = secrets

    def arm(self) -> dict[str, Any]:
        """Identity and provenance as requested; the resolved model is observed per attempt."""
        return {"arm_id": self.arm_id, "harness": "opencode", "version": OPENCODE_VERSION,
                "requested_model": MODEL, "resolved_model": None,
                "provider": "openai", "endpoint_host": "chatgpt.com",
                "protocol": "openai-responses", "reasoning": REASONING}

    def command(self, task: PublicTask, workspace: Path, home: Path) -> list[str]:
        """Noninteractive OpenCode in the workspace, in its sandbox; the prompt arrives on stdin."""
        return sandboxed(self.sandbox, (workspace, home), workspace, [
            str(self.executable), "run", "--format", "json", "--model", f"openai/{MODEL}",
            "--variant", REASONING, "--agent", "build", "--title", self.arm_id,
            "--dir", str(workspace)])

    def environment(self, home: Path) -> dict[str, str]:
        """Write the arm's configuration and the leased sign-in into the attempt's home.

        The sign-in's refresh token is left out: OpenCode would rotate it on
        refresh, and the user's own copy would then no longer sign in.
        """
        config_dir = home / ".config" / "opencode"
        data = _opencode_data(home)
        config_dir.mkdir(mode=0o700, parents=True)
        (config_dir / "opencode.json").write_text(json.dumps(opencode_config()),
                                                  encoding="utf-8")
        data.mkdir(mode=0o700, parents=True)
        descriptor = os.open(data / "auth.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as file:
            json.dump({"openai": {**self._sign_in, "refresh": ""}}, file)
        return {"XDG_CONFIG_HOME": str(home / ".config"), "XDG_DATA_HOME": str(data.parent),
                "XDG_STATE_HOME": str(home / ".local" / "state"),
                "OPENCODE_CONFIG": str(config_dir / "opencode.json"),
                "OPENCODE_CONFIG_DIR": str(config_dir),
                "OPENCODE_DB": str(data / "opencode.db"),
                "OPENCODE_EXPERIMENTAL_OUTPUT_TOKEN_MAX": str(OUTPUT_TOKEN_TARGET),
                **dict.fromkeys(("OPENCODE_DISABLE_PROJECT_CONFIG", "OPENCODE_DISABLE_AUTOUPDATE",
                                 "OPENCODE_DISABLE_MODELS_FETCH",
                                 "OPENCODE_DISABLE_EXTERNAL_SKILLS",
                                 "OPENCODE_DISABLE_CLAUDE_CODE", "OPENCODE_DISABLE_LSP_DOWNLOAD",
                                 "OPENCODE_DISABLE_TERMINAL_TITLE"), "true")}

    def stream(self, home: Path) -> OpenCodeStream:
        """A fresh reading of one OpenCode process's events."""
        return OpenCodeStream(home)


class OpenCodeStream:
    """OpenCode's ``run --format json`` events, read as they arrive, in bounded memory.

    Every event names its session. Each model round is a ``step_start`` and a
    ``step_finish``, with its token buckets and why it ended; ``text``,
    ``reasoning``, and ``tool_use`` events report its parts. All of them are
    the provider's answers. An ``error`` event ends the session's work.
    """

    def __init__(self, home: Path) -> None:
        self.home = home
        self.session_id: str | None = None
        self.answered = False
        self.failed = False
        self.error_name: str | None = None
        self.status: int | None = None
        self.retryable = False
        self.message: str | None = None
        self.last_reason: str | None = None
        self.steps = 0
        self.input_tokens: int | None = 0
        self.output_tokens: int | None = 0

    def observe(self, event: Mapping[str, Any]) -> None:
        kind = event["type"]
        if self.session_id is None and isinstance(event.get("sessionID"), str):
            self.session_id = event["sessionID"]
        if kind in ANSWER_EVENTS:
            self.answered = True
            self.last_reason = None
        if kind == "error":
            self._fail(event.get("error"))
        elif kind == "step_finish":
            self._finish_step(event.get("part"))

    def _fail(self, error: Any) -> None:
        self.failed = True
        error = error if isinstance(error, Mapping) else {}
        data = error.get("data") if isinstance(error.get("data"), Mapping) else {}
        name = error.get("name") if isinstance(error.get("name"), str) else None
        status = data.get("statusCode")
        self.error_name = name
        self.status = status if type(status) is int else None
        self.retryable = data.get("isRetryable") is True
        message = data.get("message") if isinstance(data.get("message"), str) else name
        self.message = None if message is None else message[-MESSAGE_LIMIT_CHARACTERS:]

    def _finish_step(self, part: Any) -> None:
        part = part if isinstance(part, Mapping) else {}
        self.steps += 1
        self.last_reason = part.get("reason") if isinstance(part.get("reason"), str) else None
        tokens = part.get("tokens") if isinstance(part.get("tokens"), Mapping) else {}
        cache = tokens.get("cache") if isinstance(tokens.get("cache"), Mapping) else {}
        # OpenCode splits the provider's counts: input without the cached tokens
        # it read or wrote, output without the reasoning.
        self.input_tokens = _add(self.input_tokens, tokens.get("input"), cache.get("read"),
                                 cache.get("write"))
        self.output_tokens = _add(self.output_tokens, tokens.get("output"),
                                  tokens.get("reasoning"))

    def termination(self, native: Mapping[str, Any]) -> dict[str, Any]:
        """How an OpenCode process that ran to exit ended, from its whole event stream.

        OpenCode that reported nothing, or failed before the model answered for
        a reason that is not the provider's, could not run the task: the
        harness's failure, not the agent's. The sign-in is known to have
        succeeded only once the provider answered, and to have failed only when
        it refused.
        """
        message = self.message or ""
        status = self.status or 0
        if self.failed and (self.error_name == "ProviderAuthError" or status in (401, 403)
                            or AUTHENTICATION_FAILURE.search(message)):
            reason = "authentication_failure"
        elif self.failed and (status == 429 or 500 <= status < 600 or self.retryable
                              or TRANSPORT_FAILURE.search(message)):
            reason = "provider_failure"
        elif not self.answered:
            reason = "infrastructure_failure"
        elif (not self.failed and native["exit_status"] == 0
              and self.last_reason in FINAL_STEP_REASONS):
            reason = "completed"
        else:
            reason = "agent_failure"
        totals = {"input_tokens": self.input_tokens, "output_tokens": self.output_tokens}
        if self.steps == 0:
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
        """The values the attempt's ``auth.json`` holds at exit, including any OpenCode wrote."""
        try:
            return _credential_values(json.loads(
                (_opencode_data(self.home) / "auth.json").read_bytes()))
        except (OSError, ValueError, RecursionError):
            return frozenset()

    def resolved(self) -> dict[str, str | None]:
        """The model and reasoning variant OpenCode recorded on the session's assistant messages.

        OpenCode's events do not carry them; its own database does, one message
        per model round. Either is ``None`` unless every assistant message of
        the session names the same one.
        """
        unresolved: dict[str, str | None] = {"model": None, "reasoning": None}
        database_path = _opencode_data(self.home) / "opencode.db"
        if self.session_id is None or not database_path.is_file():
            return unresolved
        try:
            database = sqlite3.connect(f"{database_path.as_uri()}?mode=ro", uri=True)
            try:
                rows = database.execute("select data from message where session_id = ?",
                                        (self.session_id,)).fetchall()
            finally:
                database.close()
        except sqlite3.Error:
            return unresolved
        observed: dict[str, set[str | None]] = {"model": set(), "reasoning": set()}
        for (data,) in rows:
            try:
                message = json.loads(data)
            except (TypeError, ValueError, RecursionError):
                return unresolved
            if isinstance(message, dict) and message.get("role") == "assistant":
                for name, field in (("model", "modelID"), ("reasoning", "variant")):
                    value = message.get(field)
                    observed[name].add(value if isinstance(value, str) and value else None)
        return {name: values.pop() if len(values) == 1 else None
                for name, values in observed.items()}


def _opencode_data(home: Path) -> Path:
    """Where OpenCode keeps its sign-in and its session database in the attempt's home."""
    return home / ".local" / "share" / "opencode"


def _add(total: int | None, *buckets: Any) -> int | None:
    """``total`` plus every bucket; unavailable once any bucket of any step is missing."""
    if total is None or not all(type(value) is int and value >= 0 for value in buckets):
        return None
    return total + sum(buckets)


def opencode_config() -> dict[str, Any]:
    """The arm as OpenCode configuration, as the private harness's profile declares it.

    Only the ``openai`` provider is enabled, with the arm's model declared, and
    the ``build`` agent may take ``AGENT_STEPS`` model rounds. Every tool is
    allowed without asking, except reaching outside the workspace and
    repeating a call in a loop; no plugin, MCP server, language server,
    formatter, instruction file, sharing, update, or compaction takes part.
    OpenCode's own ChatGPT sign-in, a default plugin it ships, sends the
    requests to ChatGPT's Codex endpoint.
    """
    return {"$schema": "https://opencode.ai/config.json",
            "model": f"openai/{MODEL}", "small_model": f"openai/{MODEL}",
            "enabled_providers": ["openai"],
            "provider": {"openai": {"npm": "@ai-sdk/openai", "options": {}, "models": {
                MODEL: {"name": MODEL, "reasoning": True,
                        "limit": {"context": 200000, "output": OUTPUT_TOKEN_TARGET},
                        "variants": {REASONING: {"reasoningEffort": REASONING}}}}}},
            "default_agent": "build", "agent": {"build": {"steps": AGENT_STEPS}},
            "permission": {"*": "allow", "external_directory": "deny", "doom_loop": "deny"},
            "share": "disabled", "autoupdate": False, "plugin": [], "mcp": {},
            "lsp": False, "formatter": False, "instructions": [],
            "compaction": {"auto": False, "prune": False}}
