"""The Codex native adapter: OpenAI's Codex CLI, run by the public attempt runner.

Ported from the private harness's adapter, which runs Codex inside a container.
Here Codex runs on the host as the current user, so the adapter confines the
commands Codex runs with Codex's own sandbox, and the arm is the private
harness's admitted Codex profile signed in with a ChatGPT account.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from agent_harness_evals.attempt import MESSAGE_LIMIT_CHARACTERS, PreflightError
from agent_harness_evals.task_source import PublicTask

CODEX_VERSION = "0.144.0"
VERSION_PROBE_SECONDS = 30
MODEL = "gpt-5.6-sol"
REASONING = "high"
# ChatGPT's Codex Responses endpoint, which a ChatGPT sign-in authorizes.
BASE_URL = "https://chatgpt.com/backend-api/codex"
# How Codex words a failed provider exchange. A failed turn's message that
# matches neither is the agent's own failure.
AUTHENTICATION_FAILURE = re.compile(
    r"(?i)\b(?:401|403)\b|unauthori[sz]ed|forbidden|not logged in|(?:log|sign) ?in again"
    r"|access token|refresh token|authenticat")
TRANSPORT_FAILURE = re.compile(
    r"(?i)\b(?:429|5\d\d)\b|usage limit|rate limit|stream disconnected|exceeded retry limit"
    r"|error sending request|connection|timed? ?out|network")


def preflight_codex(executable: Path | None, credential: Path | None) -> CodexAdapter:
    """A Codex adapter, once the executable is the pinned version and the credential is usable.

    With no install path, ``codex`` is looked up on the search path. Neither the
    probe nor the credential check reads anything of the host's own Codex setup:
    the probe runs in an empty private home with only ``PATH`` inherited.
    """
    if executable is None:
        found = shutil.which("codex")
        if found is None:
            raise PreflightError("Codex is not on the search path; set install.codex")
        executable = Path(found)
    _probe_version(executable)
    if credential is None:
        raise PreflightError("a Codex arm needs credentials.codex")
    content, secrets = _read_credential(credential)
    return CodexAdapter(executable, content, secrets)


def parse_codex_version(stdout: str) -> str:
    """The version ``codex --version`` printed; raise unless it is the pinned one."""
    prefix = "codex-cli "
    text = stdout.strip()
    version = text.removeprefix(prefix)
    if not text.startswith(prefix) or not version:
        raise PreflightError("Codex printed an unrecognized version")
    if version != CODEX_VERSION:
        raise PreflightError(f"Codex {CODEX_VERSION} is required; this codex is another version")
    return version


def _probe_version(executable: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="agent-harness-codex-probe-") as home:
        (Path(home) / ".codex").mkdir(mode=0o700)
        environment = {"PATH": os.environ.get("PATH", os.defpath), "HOME": home,
                       "CODEX_HOME": str(Path(home) / ".codex"), "LANG": "C.UTF-8"}
        try:
            probe = subprocess.run([str(executable), "--version"], env=environment, cwd=home,
                                   stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                   errors="replace", timeout=VERSION_PROBE_SECONDS)
        except (OSError, subprocess.TimeoutExpired):
            raise PreflightError("Codex could not report its version") from None
    if probe.returncode != 0:
        raise PreflightError(f"Codex version probe exited with status {probe.returncode}")
    parse_codex_version(probe.stdout)


def _read_credential(path: Path) -> tuple[bytes, frozenset[str]]:
    """The credential's bytes and the values to lease; only a ChatGPT sign-in is accepted."""
    try:
        content = path.read_bytes()
        document = json.loads(content)
    except (OSError, ValueError, RecursionError):
        raise PreflightError("credentials.codex could not be read as a Codex auth.json") from None
    tokens = document.get("tokens") if isinstance(document, dict) else None
    if not (isinstance(tokens, dict) and document.get("auth_mode") == "chatgpt"
            and not document.get("OPENAI_API_KEY")
            and any(isinstance(value, str) and value for value in tokens.values())):
        raise PreflightError(
            "credentials.codex must be a Codex ChatGPT sign-in, without an API key")
    return content, _credential_values(document)


def _credential_values(document: Any) -> frozenset[str]:
    """Every token and API key an auth.json holds, whatever else it says."""
    if not isinstance(document, dict):
        return frozenset()
    tokens = document.get("tokens")
    values = [*(tokens.values() if isinstance(tokens, dict) else ()),
              document.get("OPENAI_API_KEY")]
    return frozenset(value for value in values if isinstance(value, str) and value)


class CodexAdapter:
    """A preflighted Codex arm; build it with ``preflight_codex``."""

    arm_id = "codex-gpt-5.6-sol"

    def __init__(self, executable: Path, credential: bytes, secrets: frozenset[str]) -> None:
        self.executable = executable
        self._credential = credential
        self.secrets = secrets

    def arm(self) -> dict[str, Any]:
        """Identity and provenance as requested; Codex's resolved model is observed per attempt."""
        return {"arm_id": self.arm_id, "harness": "codex", "version": CODEX_VERSION,
                "requested_model": MODEL, "resolved_model": None,
                "provider": "openai", "endpoint_host": urlsplit(BASE_URL).hostname,
                "protocol": "openai-responses", "reasoning": REASONING}

    def command(self, task: PublicTask, workspace: Path, home: Path) -> list[str]:
        """Noninteractive Codex in the workspace; the prompt arrives on stdin.

        Every command Codex runs is confined by its ``workspace-write`` sandbox.
        """
        return [str(self.executable), "exec", "--json", "--strict-config",
                "--sandbox", "workspace-write", "--skip-git-repo-check",
                "--cd", str(workspace), "-"]

    def environment(self, home: Path) -> dict[str, str]:
        """Write the arm's configuration and the leased credential into the attempt's home."""
        codex_home = home / ".codex"
        codex_home.mkdir(mode=0o700)
        (codex_home / "config.toml").write_text(codex_config(), encoding="utf-8")
        descriptor = os.open(codex_home / "auth.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "wb") as file:
            file.write(self._credential)
        return {"CODEX_HOME": str(codex_home)}

    def stream(self, home: Path) -> CodexStream:
        """A fresh reading of one Codex process's events."""
        return CodexStream(home / ".codex")


class CodexStream:
    """Codex's ``exec --json`` events, read as they arrive, in bounded memory.

    A session starts with ``thread.started``; each turn ends ``turn.completed``
    with its token usage or ``turn.failed`` with an error. ``error`` events report
    retries, which a later completed turn overrides. Items (messages, reasoning,
    commands) and a completed turn are the provider's answers.
    """

    def __init__(self, codex_home: Path) -> None:
        self.codex_home = codex_home
        self.thread_id: str | None = None
        self.answered = False
        self.turn: str | None = None
        self.message: str | None = None
        self.input_tokens: int | None = None
        self.output_tokens: int | None = None

    def observe(self, event: Mapping[str, Any]) -> None:
        kind = event["type"]
        if kind == "thread.started" and isinstance(event.get("thread_id"), str):
            self.thread_id = event["thread_id"]
        elif kind in {"turn.completed", "turn.failed"}:
            self.turn = kind
        self.answered |= kind == "turn.completed" or kind.startswith("item.")
        if kind == "turn.failed":
            error = event.get("error")
        elif kind == "error":
            error = event
        else:
            error = None
        if isinstance(error, Mapping) and isinstance(error.get("message"), str):
            self.message = error["message"][-MESSAGE_LIMIT_CHARACTERS:]
        usage = event.get("usage") if kind == "turn.completed" else None
        if isinstance(usage, Mapping):
            self.input_tokens, self.output_tokens = (
                value if isinstance(value, int) and not isinstance(value, bool) else None
                for value in (usage.get("input_tokens"), usage.get("output_tokens")))

    def termination(self, native: Mapping[str, Any]) -> dict[str, Any]:
        """How a Codex process that ran to exit ended, from its whole event stream.

        Codex that never started a session could not run at all: the harness's
        failure, not the agent's. The sign-in is known to have succeeded only
        once the provider answered, and to have failed only when it refused.
        """
        message = self.message or ""
        if self.thread_id is None:
            reason = "infrastructure_failure"
        elif native["exit_status"] == 0 and self.turn == "turn.completed":
            reason = "completed"
        elif self.turn == "turn.failed" and AUTHENTICATION_FAILURE.search(message):
            reason = "authentication_failure"
        elif self.turn == "turn.failed" and TRANSPORT_FAILURE.search(message):
            reason = "provider_failure"
        else:
            reason = "agent_failure"
        unavailable = [name for name, value in (("input_tokens", self.input_tokens),
                                                ("output_tokens", self.output_tokens))
                       if value is None]
        authenticated: bool | None = None
        if reason == "authentication_failure":
            authenticated = False
        elif self.answered:
            authenticated = True
        return {"reason": reason, "authenticated": authenticated,
                "message": self.message,
                "usage": {"input_tokens": self.input_tokens, "output_tokens": self.output_tokens,
                          "provider_reported": len(unavailable) < 2,
                          "unavailable_fields": unavailable},
                "resolved": self.resolved(), "secrets": self.held_secrets()}

    def held_secrets(self) -> frozenset[str]:
        """The tokens Codex holds at exit, which include any it refreshed during the attempt."""
        try:
            return _credential_values(json.loads((self.codex_home / "auth.json").read_bytes()))
        except (OSError, ValueError, RecursionError):
            return frozenset()

    def resolved(self) -> dict[str, str | None]:
        """The model and reasoning Codex recorded for this session in its own thread state.

        Codex's JSONL events do not carry them; its ``state_*.sqlite`` database
        does. Either is ``None`` when Codex recorded no such session.
        """
        unresolved: dict[str, str | None] = {"model": None, "reasoning": None}
        databases = list(self.codex_home.glob("state_*.sqlite"))
        if self.thread_id is None or len(databases) != 1:
            return unresolved
        try:
            database = sqlite3.connect(f"{databases[0].as_uri()}?mode=ro", uri=True)
            try:
                rows = database.execute("select model, reasoning_effort from threads where id = ?",
                                        (self.thread_id,)).fetchall()
            finally:
                database.close()
        except sqlite3.Error:
            return unresolved
        if len(rows) != 1:
            return unresolved
        return {name: value if isinstance(value, str) and value else None
                for name, value in zip(("model", "reasoning"), rows[0])}


def codex_config() -> str:
    """The arm as strict Codex configuration.

    The provider is pinned to the arm's endpoint, signed in with the leased
    ``auth.json``, never a keyring. Codex's sandbox lets the commands it runs
    write only the workspace and the attempt's temporary directory, with no
    network; approvals are never asked for.
    """
    return (f"model = {json.dumps(MODEL)}\n"
            'model_provider = "experiment_arm"\n'
            f"model_reasoning_effort = {json.dumps(REASONING)}\n"
            'approval_policy = "never"\n'
            'cli_auth_credentials_store = "file"\n'
            "\n[model_providers.experiment_arm]\n"
            'name = "openai"\n'
            f"base_url = {json.dumps(BASE_URL)}\n"
            'wire_api = "responses"\n'
            "requires_openai_auth = true\n"
            "\n[sandbox_workspace_write]\n"
            "network_access = false\n"
            "exclude_slash_tmp = true\n")
