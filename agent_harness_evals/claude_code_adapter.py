"""The Claude Code native adapter: Anthropic's Claude Code CLI, run by the public attempt runner.

Ported from the private harness's adapter, which runs Claude Code inside a
container. Here Claude Code runs on the host as the current user. Its own
sandbox would confine only the shell commands it runs, not its file tools, so
the adapter runs the whole of Claude Code inside the same bubblewrap sandbox as
OpenCode, which leaves only the workspace, the attempt's home, and a fresh
``/tmp`` writable. The arm is the private harness's admitted Claude Code arm,
signed in with a Claude subscription through Claude Code's own sign-in.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from agent_harness_evals.attempt import MESSAGE_LIMIT_CHARACTERS, PreflightError
from agent_harness_evals.opencode_adapter import sandboxed
from agent_harness_evals.task_source import PublicTask

CLAUDE_CODE_VERSION = "2.1.292"
VERSION_PROBE_SECONDS = 30
MODEL = "claude-opus-5-5"
REASONING = "high"
# The private arm's turn limit: model rounds the session may take.
MAX_TURNS = 200
# The private arm's native tools; its research tools are not part of the edition.
TOOLS = ("Bash", "Edit", "Glob", "Grep", "NotebookEdit", "Read", "TaskCreate", "TaskGet",
         "TaskList", "TaskStop", "TaskUpdate", "Write")
# The fields of a credential file that hold a token or a secret, at any depth;
# every value of them is leased, whichever sign-in it belongs to.
CREDENTIAL_FIELDS = frozenset({"accessToken", "refreshToken", "clientSecret"})
# The scope a subscription sign-in needs to call the model.
INFERENCE_SCOPE = "user:inference"
# Claude Code's own name for each failed provider exchange, on the synthetic
# message that ends the session.
AUTHENTICATION_ERRORS = frozenset({"authentication_failed"})
TRANSPORT_ERRORS = frozenset({"rate_limit", "server_error", "billing_error"})
# How a failed provider exchange is worded when no error name or HTTP status
# says so. A failure that matches neither is the agent's own, or the
# harness's when the model never answered.
AUTHENTICATION_FAILURE = re.compile(
    r"(?i)\b(?:401|403)\b|unauthori[sz]ed|forbidden|not logged in|/login|(?:log|sign) ?in again"
    r"|invalid api key|oauth token|access token|refresh token|authenticat")
TRANSPORT_FAILURE = re.compile(
    r"(?i)\b(?:429|5\d\d)\b|usage limit|rate limit|hit your limit|overloaded|credit balance"
    r"|econn|connection|timed? ?out|network")
# The model name Claude Code gives a message it made up itself, such as an error.
SYNTHETIC_MODEL = "<synthetic>"
# The private arm's settings, without its research server: no memory, no tool
# that reaches outside the session or the declared inventory, and none of the
# plugins Claude Code ships enabled.
SETTINGS = {
    "autoMemoryEnabled": False,
    "permissions": {"deny": [
        "Agent", "AskUserQuestion", "CreateArtifact", "CronCreate", "CronDelete",
        "EnterPlanMode", "EnterWorktree", "ExitPlanMode", "ListMcpResourcesTool",
        "ReadMcpResourceTool", "SendMessage", "Skill", "TeamCreate", "TeamDelete", "TodoWrite",
        "ToolSearch", "UpdateArtifact", "WebFetch", "WebSearch", "Workflow"]},
    "enabledPlugins": {"agents-md@builtin": False, "plugin-authoring@builtin": False},
}
# The private arm's environment controls, without its research output limit.
CONTROLS = {
    "IS_SANDBOX": "1", "DISABLE_AUTOUPDATER": "1",
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
    "CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS": "1", "DISABLE_TELEMETRY": "1",
    "DISABLE_ERROR_REPORTING": "1", "DISABLE_FEEDBACK_COMMAND": "1",
    "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1", "CLAUDE_CODE_DISABLE_BACKGROUND_TASKS": "1",
    "CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS": "0", "CLAUDE_AGENT_SDK_DISABLE_BUILTIN_AGENTS": "1",
    "ENABLE_TOOL_SEARCH": "false", "BASH_DEFAULT_TIMEOUT_MS": "120000",
    "BASH_MAX_TIMEOUT_MS": "600000", "BASH_MAX_OUTPUT_LENGTH": "30000",
}


def preflight_claude_code(executable: Path | None, credential: Path | None, *,
                          sandbox: Path | None = None) -> ClaudeCodeAdapter:
    """A Claude Code adapter, once sandboxed Claude Code is the pinned version and the sign-in usable.

    With no install path, ``claude`` is looked up on the search path, and
    bubblewrap's ``bwrap`` always is unless ``sandbox`` names it. The probe runs
    Claude Code in its sandbox, in an empty private home with only ``PATH``
    inherited, so it checks the sandbox too and reads nothing of the host's own
    Claude Code setup.
    """
    if executable is None:
        found = shutil.which("claude")
        if found is None:
            raise PreflightError("Claude Code is not on the search path; set install.claude-code")
        executable = Path(found)
    if sandbox is None:
        found = shutil.which("bwrap")
        if found is None:
            raise PreflightError(
                "Claude Code runs in bubblewrap, and bwrap is not on the search path")
        sandbox = Path(found)
    _probe_version(executable, sandbox)
    if credential is None:
        raise PreflightError("a Claude Code arm needs credentials.claude-code")
    sign_in, secrets = _read_credential(credential)
    return ClaudeCodeAdapter(executable, sandbox, sign_in, secrets)


def parse_claude_code_version(stdout: str) -> str:
    """The version ``claude --version`` printed; raise unless it is the pinned one."""
    match = re.fullmatch(r"(\d+\.\d+\.\d+) \(Claude Code\)", stdout.strip())
    if match is None:
        raise PreflightError("Claude Code printed an unrecognized version; "
                             f"Claude Code {CLAUDE_CODE_VERSION} is required")
    if match[1] != CLAUDE_CODE_VERSION:
        raise PreflightError(
            f"Claude Code {CLAUDE_CODE_VERSION} is required; this claude is another version")
    return match[1]


def _probe_version(executable: Path, sandbox: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="agent-harness-claude-probe-") as home:
        environment = {"PATH": os.environ.get("PATH", os.defpath), "HOME": home,
                       "CLAUDE_CONFIG_DIR": str(Path(home) / ".claude"), "LANG": "C.UTF-8"}
        command = sandboxed(sandbox, (Path(home),), Path(home), [str(executable), "--version"])
        try:
            probe = subprocess.run(command, env=environment, cwd=home,
                                   stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                   errors="replace", timeout=VERSION_PROBE_SECONDS)
        except (OSError, subprocess.TimeoutExpired):
            raise PreflightError(
                "Claude Code could not report its version in its sandbox") from None
    if probe.returncode != 0:
        raise PreflightError(
            f"Claude Code version probe in its sandbox exited with status {probe.returncode}")
    parse_claude_code_version(probe.stdout)


def _read_credential(path: Path) -> tuple[dict[str, Any], frozenset[str]]:
    """The subscription sign-in and the values to lease from the whole file."""
    try:
        document = json.loads(path.read_bytes())
    except (OSError, ValueError, RecursionError):
        raise PreflightError("credentials.claude-code could not be read as a Claude Code "
                             ".credentials.json") from None
    sign_in = document.get("claudeAiOauth") if isinstance(document, dict) else None
    scopes = sign_in.get("scopes") if isinstance(sign_in, dict) else None
    if not (isinstance(sign_in, dict)
            and isinstance(sign_in.get("accessToken"), str) and sign_in["accessToken"]
            and isinstance(sign_in.get("refreshToken"), str)
            and type(sign_in.get("expiresAt")) is int
            and isinstance(scopes, list) and INFERENCE_SCOPE in scopes):
        raise PreflightError(
            "credentials.claude-code must hold a Claude subscription sign-in (claudeAiOauth)")
    if sign_in["expiresAt"] <= time.time() * 1000:
        raise PreflightError("credentials.claude-code holds an expired sign-in; sign in again")
    return sign_in, _credential_values(document)


def _credential_values(document: Any) -> frozenset[str]:
    """Every token and secret a credential file holds, at any depth."""
    values: set[str] = set()
    pending = [document]
    while pending:
        value = pending.pop()
        if isinstance(value, dict):
            for name, entry in value.items():
                if name in CREDENTIAL_FIELDS and isinstance(entry, str) and entry:
                    values.add(entry)
                else:
                    pending.append(entry)
        elif isinstance(value, list):
            pending.extend(value)
    return frozenset(values)


class ClaudeCodeAdapter:
    """A preflighted Claude Code arm; build it with ``preflight_claude_code``."""

    arm_id = "claude-code-claude-opus-5-5"

    def __init__(self, executable: Path, sandbox: Path, sign_in: dict[str, Any],
                 secrets: frozenset[str]) -> None:
        self.executable = executable
        self.sandbox = sandbox
        self._sign_in = sign_in
        self.secrets = secrets

    def arm(self) -> dict[str, Any]:
        """Identity and provenance as requested; the resolved model is observed per attempt."""
        return {"arm_id": self.arm_id, "harness": "claude-code", "version": CLAUDE_CODE_VERSION,
                "requested_model": MODEL, "resolved_model": None,
                "provider": "anthropic", "endpoint_host": "api.anthropic.com",
                "protocol": "anthropic-messages", "reasoning": REASONING}

    def command(self, task: PublicTask, workspace: Path, home: Path) -> list[str]:
        """Noninteractive Claude Code in the workspace, in its sandbox; the prompt arrives on stdin.

        This is the private arm's invocation without its research server: no
        MCP server takes part, and only the native tools are offered.
        """
        return sandboxed(self.sandbox, (workspace, home), workspace, [
            str(self.executable), "--print", "--verbose", "--output-format", "stream-json",
            "--model", MODEL, "--effort", REASONING, "--max-turns", str(MAX_TURNS),
            "--permission-mode", "bypassPermissions", "--permission-prompts", "none",
            "--no-session-persistence", "--no-chrome", "--disable-slash-commands",
            "--setting-sources", "project", "--strict-mcp-config",
            "--settings", str(_settings(home)), "--tools", ",".join(TOOLS)])

    def environment(self, home: Path) -> dict[str, str]:
        """Write the arm's settings and the leased sign-in into the attempt's home.

        The sign-in's refresh token is left out, as the private arm leases it:
        the attempt can neither mint new tokens nor rotate the one the user's
        own copy relies on.
        """
        config_dir = _config_dir(home)
        config_dir.mkdir(mode=0o700)
        _settings(home).write_text(json.dumps(SETTINGS), encoding="utf-8")
        leased = {name: self._sign_in[name]
                  for name in ("accessToken", "expiresAt", "scopes", "subscriptionType")
                  if name in self._sign_in}
        descriptor = os.open(config_dir / ".credentials.json",
                             os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as file:
            json.dump({"claudeAiOauth": {**leased, "refreshToken": ""}}, file)
        return {"CLAUDE_CONFIG_DIR": str(config_dir), **CONTROLS}

    def stream(self, home: Path) -> ClaudeCodeStream:
        """A fresh reading of one Claude Code process's events."""
        return ClaudeCodeStream(home)


class ClaudeCodeStream:
    """Claude Code's ``--output-format stream-json`` events, read as they arrive, in bounded memory.

    A session opens with a ``system`` ``init`` event; ``assistant`` events are
    the model's answers, and ``user`` events carry tool results. A failed
    provider exchange ends the session with a synthetic assistant message that
    names the error. The ``result`` event closes the session, with its token
    usage and whether it failed.
    """

    def __init__(self, home: Path) -> None:
        self.home = home
        self.answered = False
        self.api_error: str | None = None
        self.api_status: int | None = None
        self.message: str | None = None
        self.result_ok = False
        self.last_event: str | None = None
        self.model: str | None = None
        self.mixed_models = False
        self.reasoning: str | None = None
        self.input_tokens: int | None = None
        self.output_tokens: int | None = None

    def observe(self, event: Mapping[str, Any]) -> None:
        kind = event["type"]
        self.last_event = kind
        if kind == "system" and event.get("subtype") == "init":
            effort = event.get("effort")
            self.reasoning = effort if isinstance(effort, str) and effort else None
        elif kind == "assistant":
            self._assistant(event)
        elif kind == "result":
            self._result(event)

    def _assistant(self, event: Mapping[str, Any]) -> None:
        message = event.get("message") if isinstance(event.get("message"), Mapping) else None
        model = None if message is None else message.get("model")
        error = event.get("error")
        if (isinstance(error, str) and error) or model == SYNTHETIC_MODEL:
            self.api_error = error if isinstance(error, str) else None
            self._keep_message(_text(message))
            return
        if message is None:
            return
        self.answered = True
        if not isinstance(model, str) or not model:
            self.mixed_models = True
        elif self.model is None:
            self.model = model
        elif model != self.model:
            self.mixed_models = True

    def _result(self, event: Mapping[str, Any]) -> None:
        subtype = event.get("subtype")
        self.result_ok = subtype == "success" and event.get("is_error") is False
        status = event.get("api_error_status")
        self.api_status = status if type(status) is int else None
        text = event.get("result")
        if not self.result_ok:
            # A failed result's own text, or, without one, its subtype.
            if not (isinstance(text, str) and text):
                text = subtype if isinstance(subtype, str) else None
            self._keep_message(text)
        usage = event.get("usage") if isinstance(event.get("usage"), Mapping) else {}
        # Claude Code reports the input it sent apart from the cached input it
        # wrote and read; the input total is all three.
        self.input_tokens = _total(usage.get("input_tokens"),
                                   usage.get("cache_creation_input_tokens"),
                                   usage.get("cache_read_input_tokens"))
        self.output_tokens = _total(usage.get("output_tokens"))

    def _keep_message(self, text: str | None) -> None:
        if text:
            self.message = text[-MESSAGE_LIMIT_CHARACTERS:]

    def termination(self, native: Mapping[str, Any]) -> dict[str, Any]:
        """How a Claude Code process that ran to exit ended, from its whole event stream.

        A failure's error name or HTTP status decides its class before its
        wording does. Claude Code that reported nothing, or failed before the
        model answered for a reason that is not the provider's, could not run
        the task: the harness's failure, not the agent's. The sign-in is known
        to have succeeded only once the provider answered, and to have failed
        only when it refused.
        """
        message = self.message or ""
        status = self.api_status or 0
        if self.result_ok and self.last_event == "result" and native["exit_status"] == 0:
            reason = "completed"
        elif self.api_error in AUTHENTICATION_ERRORS or status in (401, 403):
            reason = "authentication_failure"
        elif self.api_error in TRANSPORT_ERRORS or status == 429 or 500 <= status < 600:
            reason = "provider_failure"
        elif AUTHENTICATION_FAILURE.search(message):
            reason = "authentication_failure"
        elif TRANSPORT_FAILURE.search(message):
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
                "resolved": {"model": None if self.mixed_models else self.model,
                             "reasoning": self.reasoning},
                "secrets": self.held_secrets()}

    def held_secrets(self) -> frozenset[str]:
        """The values the attempt's ``.credentials.json`` holds at exit, including any Claude Code wrote."""
        try:
            return _credential_values(json.loads(
                (_config_dir(self.home) / ".credentials.json").read_bytes()))
        except (OSError, ValueError, RecursionError):
            return frozenset()


def _config_dir(home: Path) -> Path:
    """Where Claude Code keeps its sign-in, settings, and state in the attempt's home."""
    return home / ".claude"


def _settings(home: Path) -> Path:
    """The arm's settings file, which the command names."""
    return _config_dir(home) / "arm-settings.json"


def _text(message: Mapping[str, Any] | None) -> str | None:
    """The text of a message's first text block, if it has one."""
    content = None if message is None else message.get("content")
    for block in content if isinstance(content, list) else ():
        if isinstance(block, Mapping) and isinstance(block.get("text"), str):
            return block["text"]
    return None


def _total(*buckets: Any) -> int | None:
    """The sum of the buckets; unavailable unless every one is a count."""
    if not all(type(value) is int and value >= 0 for value in buckets):
        return None
    return sum(buckets)
