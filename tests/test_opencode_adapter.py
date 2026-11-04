"""The OpenCode native adapter, driven by a deterministic stand-in for the opencode executable.

No test calls a model or provider: `opencode_standin.py` plays OpenCode
1.18.28's version line and JSON events from a named scenario. Most tests run it
through a pass-through stand-in for `bwrap`; the tests at the end that check
the sandbox itself use the host's bubblewrap, and are skipped without it.
"""

import json
import os
import shlex
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

from agent_harness_evals import opencode_adapter
from agent_harness_evals.attempt import PreflightError, run_attempt
from agent_harness_evals.opencode_adapter import OPENCODE_VERSION, preflight_opencode, sandboxed
from agent_harness_evals.task_source import load_task
from agent_harness_evals.task_verifier import verify_candidate
from scripts.validate_json import SCHEMAS, validate

ROOT = Path(__file__).resolve().parents[1]
TASK = load_task(ROOT / "tasks", "parse-duration-v1")
STANDIN = Path(__file__).with_name("opencode_standin.py")
# Values no secret-shaped pattern matches: only the adapter's lease redacts them.
SIGN_IN = {"type": "oauth", "access": "standin-access-token-0343-bbbbbbbb",
           "refresh": "standin-refresh-token-0343-cccccccc",
           "accountId": "standin-account-0343-dddddddd"}
OTHER_KEY = "standin-other-provider-key-0343-eeeeeeee"
SECRETS = {SIGN_IN["access"], SIGN_IN["refresh"], SIGN_IN["accountId"], OTHER_KEY}


def _executable(path, *command):
    path.write_text("#!/bin/sh\nexec " + " ".join(shlex.quote(part) for part in command)
                    + ' "$@"\n', encoding="utf-8")
    path.chmod(0o700)
    return path


def _opencode(tmp_path, scenario="correct"):
    """An executable `opencode` that runs the stand-in; returns it and its report path."""
    directory = tmp_path / f"bin-{scenario}"
    directory.mkdir(exist_ok=True)
    report = tmp_path / f"report-{scenario}.json"
    return _executable(directory / "opencode", sys.executable, "-I", str(STANDIN), scenario,
                       str(report)), report


def _bwrap(tmp_path):
    """A stand-in for `bwrap` that logs its arguments and runs the command after `--` unconfined."""
    directory = tmp_path / "sandbox-bin"
    directory.mkdir(exist_ok=True)
    log = tmp_path / "bwrap.log"
    sandbox = directory / "bwrap"
    sandbox.write_text(
        "#!/bin/sh\n"
        f"printf '%s\\n' \"$*\" >> {shlex.quote(str(log))}\n"
        'while [ "$#" -gt 0 ] && [ "$1" != "--" ]; do shift; done\n'
        "shift\n"
        'exec "$@"\n', encoding="utf-8")
    sandbox.chmod(0o700)
    return sandbox


def _credential(tmp_path, expires_in=3600, **changes):
    document = {"openai": {**SIGN_IN, "expires": round((time.time() + expires_in) * 1000),
                           **changes},
                "other-provider": {"type": "api", "key": OTHER_KEY}}
    path = tmp_path / "auth.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    path.chmod(0o600)
    return path


def _preflight(tmp_path, scenario="correct", credential=None, sandbox=None):
    executable, report = _opencode(tmp_path, scenario)
    adapter = preflight_opencode(executable, credential or _credential(tmp_path),
                                 sandbox=sandbox or _bwrap(tmp_path))
    return adapter, report


# Preflight: the pinned version probe in the sandbox, and the credential check.

def test_preflight_probes_the_pinned_version_in_the_sandbox_without_host_state(
        tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-" + "inherited" * 3)
    adapter, report = _preflight(tmp_path)

    assert OPENCODE_VERSION == "1.18.28"
    assert adapter.arm()["version"] == OPENCODE_VERSION
    environment = json.loads(report.read_text())["environment"]
    assert "OPENAI_API_KEY" not in environment
    assert Path(environment["HOME"]) != Path.home()
    assert not Path(environment["HOME"]).exists()
    probe = (tmp_path / "bwrap.log").read_text().splitlines()
    assert len(probe) == 1 and probe[0].endswith(f"-- {adapter.executable} --version")


@pytest.mark.parametrize(("scenario", "message"), [
    ("wrong-version", r"OpenCode 1\.18\.28 is required"),
    ("garbled-version", r"unrecognized version; OpenCode 1\.18\.28 is required"),
    ("version-fails", r"OpenCode version probe in its sandbox exited with status 3"),
])
def test_any_other_opencode_fails_preflight(tmp_path, scenario, message):
    with pytest.raises(PreflightError, match=message) as error:
        _preflight(tmp_path, scenario)

    assert str(tmp_path) not in str(error.value)


def test_opencode_and_bwrap_are_found_on_the_search_path_without_install_paths(
        tmp_path, monkeypatch):
    executable, _ = _opencode(tmp_path)
    sandbox = _bwrap(tmp_path)
    monkeypatch.setenv("PATH", f"{executable.parent}:{sandbox.parent}")

    adapter = preflight_opencode(None, _credential(tmp_path))

    assert (adapter.executable, adapter.sandbox) == (executable, sandbox)


def test_a_missing_opencode_fails_preflight(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(_bwrap(tmp_path).parent))

    with pytest.raises(PreflightError, match="install.opencode"):
        preflight_opencode(None, _credential(tmp_path))


def test_a_missing_bubblewrap_fails_preflight(tmp_path, monkeypatch):
    executable, _ = _opencode(tmp_path)
    monkeypatch.setenv("PATH", str(tmp_path))

    with pytest.raises(PreflightError, match="bwrap"):
        preflight_opencode(executable, _credential(tmp_path))


def test_an_opencode_arm_needs_a_credential(tmp_path):
    executable, _ = _opencode(tmp_path)

    with pytest.raises(PreflightError, match="credentials.opencode"):
        preflight_opencode(executable, None, sandbox=_bwrap(tmp_path))


@pytest.mark.parametrize("changes", [
    {"type": "api"},
    {"access": ""},
    {"refresh": None},
    {"expires": "tomorrow"},
])
def test_only_chatgpt_sign_in_credentials_pass_preflight(tmp_path, changes):
    with pytest.raises(PreflightError, match="credentials.opencode") as error:
        _preflight(tmp_path, credential=_credential(tmp_path, **changes))

    assert not any(secret in str(error.value) for secret in SECRETS)


def test_a_credential_without_an_openai_sign_in_fails_preflight(tmp_path):
    credential = _credential(tmp_path)
    credential.write_text(json.dumps({"other-provider": {"type": "api", "key": OTHER_KEY}}))

    with pytest.raises(PreflightError, match="credentials.opencode"):
        _preflight(tmp_path, credential=credential)


def test_an_expired_sign_in_fails_preflight(tmp_path):
    with pytest.raises(PreflightError, match="credentials.opencode.*expired"):
        _preflight(tmp_path, credential=_credential(tmp_path, expires_in=-60))


def test_a_credential_that_is_not_json_fails_preflight_without_echoing_it(tmp_path):
    credential = _credential(tmp_path)
    credential.write_text(SIGN_IN["access"], encoding="utf-8")

    with pytest.raises(PreflightError, match="credentials.opencode") as error:
        _preflight(tmp_path, credential=credential)

    assert SIGN_IN["access"] not in str(error.value)


def test_preflight_leases_every_credential_value_in_the_file_as_a_secret(tmp_path):
    adapter, _ = _preflight(tmp_path)

    assert SECRETS <= adapter.secrets
    assert "oauth" not in adapter.secrets


# Command construction and request translation.

def test_the_command_runs_opencode_in_bubblewrap_with_only_its_workspace_and_home_writable(
        tmp_path, monkeypatch):
    adapter, _ = _preflight(tmp_path)
    workspace, home = tmp_path / "workspace", tmp_path / "home"
    (tmp_path / "resolv.conf").write_text("nameserver 192.0.2.53\n")
    monkeypatch.setattr(opencode_adapter, "RESOLVER", tmp_path / "resolv.conf")
    monkeypatch.setenv("PATH", os.pathsep.join(["/usr/local/bin", "/usr/bin", "/bin"]))

    assert adapter.command(TASK, workspace, home) == [
        str(adapter.sandbox), "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc",
        "--tmpfs", "/tmp", "--tmpfs", "/run", "--bind", str(workspace), str(workspace),
        "--bind", str(home), str(home),
        "--unshare-pid", "--die-with-parent", "--new-session", "--chdir", str(workspace), "--",
        str(adapter.executable), "run", "--format", "json", "--model", "openai/gpt-5.6-sol",
        "--variant", "high", "--agent", "build", "--title", "opencode-gpt-5.6-sol",
        "--dir", str(workspace)]


def test_the_sandbox_keeps_a_resolver_configuration_that_links_into_the_hidden_services(
        tmp_path, monkeypatch):
    services = tmp_path / "run"
    stub = services / "resolve" / "stub-resolv.conf"
    stub.parent.mkdir(parents=True)
    stub.write_text("nameserver 127.0.0.53\n")
    (tmp_path / "resolv.conf").symlink_to(stub)
    monkeypatch.setattr(opencode_adapter, "SERVICES", services)
    monkeypatch.setattr(opencode_adapter, "RESOLVER", tmp_path / "resolv.conf")

    command = sandboxed(Path("bwrap"), (), tmp_path, ["true"])

    hidden = command.index("--tmpfs", command.index("/tmp"))
    assert command[hidden:hidden + 5] == ["--tmpfs", str(services),
                                          "--ro-bind", str(stub), str(stub)]


def test_the_sandbox_keeps_each_link_the_resolver_configuration_takes_through_them(
        tmp_path, monkeypatch):
    services = tmp_path / "run"
    managed = services / "NetworkManager" / "resolv.conf"
    hop = services / "resolvconf" / "resolv.conf"
    for path in (managed, hop):
        path.parent.mkdir(parents=True)
    managed.write_text("nameserver 192.0.2.53\n")
    hop.symlink_to("../NetworkManager/resolv.conf")
    (tmp_path / "resolv.conf").symlink_to(hop)
    monkeypatch.setattr(opencode_adapter, "SERVICES", services)
    monkeypatch.setattr(opencode_adapter, "RESOLVER", tmp_path / "resolv.conf")

    command = sandboxed(Path("bwrap"), (), tmp_path, ["true"])

    hidden = command.index("--tmpfs", command.index("/tmp"))
    assert command[hidden:hidden + 8] == [
        "--tmpfs", str(services), "--symlink", "../NetworkManager/resolv.conf", str(hop),
        "--ro-bind", str(managed), str(managed)]


def test_the_sandbox_follows_a_resolver_link_through_a_linked_directory_into_the_services(
        tmp_path, monkeypatch):
    services = tmp_path.resolve() / "run"
    managed = services / "NetworkManager" / "resolv.conf"
    managed.parent.mkdir(parents=True)
    managed.write_text("nameserver 192.0.2.53\n")
    (tmp_path / "var").mkdir()
    (tmp_path / "var" / "run").symlink_to("../run")
    (tmp_path / "resolv.conf").symlink_to(tmp_path / "var" / "run" / "NetworkManager" / "resolv.conf")
    tools = services / "bin"
    tools.mkdir()
    monkeypatch.setattr(opencode_adapter, "SERVICES", services)
    monkeypatch.setattr(opencode_adapter, "RESOLVER", tmp_path / "resolv.conf")
    monkeypatch.setenv("PATH", str(tmp_path / "var" / "run" / "bin"))

    command = sandboxed(Path("bwrap"), (), tmp_path, ["true"])

    hidden = command.index("--tmpfs", command.index("/tmp"))
    assert command[hidden:hidden + 8] == ["--tmpfs", str(services),
                                          "--ro-bind", str(managed), str(managed),
                                          "--ro-bind", str(tools), str(tools)]


def test_the_sandbox_stops_at_the_first_link_into_the_services_a_linked_directory_takes(
        tmp_path, monkeypatch):
    base = tmp_path.resolve()
    services = base / "run"
    (services / "c" / "bin").mkdir(parents=True)
    (services / "c" / "resolv.conf").write_text("nameserver 192.0.2.53\n")
    (services / "b").symlink_to("c")
    (base / "alt").symlink_to(services / "b")
    (base / "resolv.conf").symlink_to(base / "alt" / "resolv.conf")
    monkeypatch.setattr(opencode_adapter, "SERVICES", services)
    monkeypatch.setattr(opencode_adapter, "RESOLVER", base / "resolv.conf")
    monkeypatch.setenv("PATH", str(base / "alt" / "bin"))

    command = sandboxed(Path("bwrap"), (), tmp_path, ["true"])

    # Kept at the name the host's links reach first, so /alt still leads there.
    hidden = command.index("--tmpfs", command.index("/tmp"))
    kept, tools = services / "b" / "resolv.conf", services / "b" / "bin"
    assert command[hidden:hidden + 8] == ["--tmpfs", str(services),
                                          "--ro-bind", str(kept), str(kept),
                                          "--ro-bind", str(tools), str(tools)]


@pytest.mark.skipif(os.geteuid() == 0, reason="root searches any directory")
def test_a_search_path_or_resolver_behind_a_directory_it_cannot_search_is_not_kept(
        tmp_path, monkeypatch):
    services, locked = tmp_path / "run", tmp_path / "locked"
    (locked / "x" / "bin").mkdir(parents=True)
    (locked / "x" / "resolv.conf").write_text("nameserver 192.0.2.53\n")
    (tmp_path / "resolv.conf").symlink_to(locked / "x" / "resolv.conf")
    monkeypatch.setattr(opencode_adapter, "SERVICES", services)
    monkeypatch.setattr(opencode_adapter, "RESOLVER", tmp_path / "resolv.conf")
    monkeypatch.setenv("PATH", str(locked / "x" / "bin"))
    locked.chmod(0)
    try:
        command = sandboxed(Path("bwrap"), (), tmp_path, ["true"])
    finally:
        locked.chmod(0o700)

    hidden = command.index("--tmpfs", command.index("/tmp"))
    assert command[hidden + 2] == "--unshare-pid"


@pytest.fixture
def short_directory():
    """A directory with a short path, since a socket's path has a small length limit."""
    with tempfile.TemporaryDirectory(prefix="ahe-", dir="/tmp") as directory:
        yield Path(directory)


def test_the_sandbox_keeps_the_commands_on_the_search_path_under_the_hidden_services(
        tmp_path, short_directory, monkeypatch):
    services, elsewhere = short_directory / "run", tmp_path / "usr" / "bin"
    tools, nested, sockets = (services / "current-system" / "sw" / "bin",
                              services / "nested", services / "u")
    for directory in (tools, nested / "systemd", sockets, elsewhere):
        directory.mkdir(parents=True)
    (tools / "git").write_text("#!/bin/sh\n")
    (tools / "removed").symlink_to(tmp_path / "no-such-command")
    monkeypatch.setattr(opencode_adapter, "SERVICES", services)
    monkeypatch.setattr(opencode_adapter, "RESOLVER", tmp_path / "resolv.conf")
    monkeypatch.setenv("PATH", os.pathsep.join(
        [str(tools), str(elsewhere), str(nested), str(sockets), str(services / "missing"),
         "relative"]))

    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(str(sockets / "bus"))
        command = sandboxed(Path("bwrap"), (), tmp_path, ["true"])

    hidden = command.index("--tmpfs", command.index("/tmp"))
    assert command[hidden:hidden + 5] == ["--tmpfs", str(services),
                                          "--ro-bind", str(tools), str(tools)]
    assert str(elsewhere) not in command
    # A directory that could hold a service's socket is not a directory of commands.
    assert str(nested) not in command and str(sockets) not in command


def _home(tmp_path):
    home = tmp_path / "home"
    for directory in (home, home / ".config", home / ".cache", home / ".local" / "share",
                      home / "tmp"):
        directory.mkdir(mode=0o700, parents=True)
    return home


def test_the_arm_is_translated_into_opencode_configuration_in_the_attempts_home(tmp_path):
    adapter, _ = _preflight(tmp_path)
    home = _home(tmp_path)

    environment = adapter.environment(home)

    config_dir = home / ".config" / "opencode"
    data = home / ".local" / "share"
    assert environment == {
        "XDG_CONFIG_HOME": str(home / ".config"), "XDG_DATA_HOME": str(data),
        "XDG_STATE_HOME": str(home / ".local" / "state"),
        "OPENCODE_CONFIG": str(config_dir / "opencode.json"),
        "OPENCODE_CONFIG_DIR": str(config_dir),
        "OPENCODE_DB": str(data / "opencode" / "opencode.db"),
        "OPENCODE_EXPERIMENTAL_OUTPUT_TOKEN_MAX": "32768",
        "OPENCODE_DISABLE_PROJECT_CONFIG": "true", "OPENCODE_DISABLE_AUTOUPDATE": "true",
        "OPENCODE_DISABLE_MODELS_FETCH": "true", "OPENCODE_DISABLE_EXTERNAL_SKILLS": "true",
        "OPENCODE_DISABLE_CLAUDE_CODE": "true", "OPENCODE_DISABLE_LSP_DOWNLOAD": "true",
        "OPENCODE_DISABLE_TERMINAL_TITLE": "true"}
    assert json.loads((config_dir / "opencode.json").read_text()) == {
        "$schema": "https://opencode.ai/config.json",
        "model": "openai/gpt-5.6-sol", "small_model": "openai/gpt-5.6-sol",
        "enabled_providers": ["openai"],
        "provider": {"openai": {"npm": "@ai-sdk/openai", "options": {}, "models": {
            "gpt-5.6-sol": {"name": "gpt-5.6-sol", "reasoning": True,
                            "limit": {"context": 200000, "output": 32768},
                            "variants": {"high": {"reasoningEffort": "high"}}}}}},
        "default_agent": "build", "agent": {"build": {"steps": 30}},
        "permission": {"*": "allow", "external_directory": "deny", "doom_loop": "deny"},
        "share": "disabled", "autoupdate": False, "plugin": [], "mcp": {},
        "lsp": False, "formatter": False, "instructions": [],
        "compaction": {"auto": False, "prune": False}}
    assert stat.S_IMODE(config_dir.stat().st_mode) == 0o700


def test_the_attempt_gets_the_openai_sign_in_alone_and_cannot_refresh_it(tmp_path):
    """Refreshing would rotate the user's refresh token and leave their own copy unusable."""
    adapter, _ = _preflight(tmp_path)
    home = _home(tmp_path)

    adapter.environment(home)

    leased = home / ".local" / "share" / "opencode" / "auth.json"
    expires = json.loads((tmp_path / "auth.json").read_text())["openai"]["expires"]
    assert json.loads(leased.read_text()) == {"openai": {**SIGN_IN, "refresh": "",
                                                         "expires": expires}}
    assert stat.S_IMODE(leased.stat().st_mode) == 0o600
    assert stat.S_IMODE(leased.parent.stat().st_mode) == 0o700


# Event parsing and failure classification, from OpenCode's JSON events.

def _event(kind, **fields):
    return {"type": kind, "timestamp": 1, "sessionID": "ses_test", **fields}


def _step(message, reason=None, tokens=None):
    if reason is None:
        return _event("step_start", part={"type": "step-start", "messageID": message})
    return _event("step_finish", part={"type": "step-finish", "messageID": message,
                                       "reason": reason, "tokens": tokens or STEP_TOKENS})


STEP_TOKENS = {"total": 1500, "input": 900, "output": 100, "reasoning": 200,
               "cache": {"read": 200, "write": 100}}
ANSWERED = [_step("msg_0"), _step("msg_0", "tool-calls")]
COMPLETED = [*ANSWERED, _step("msg_1"), _event("text", part={"type": "text", "text": "Done."}),
             _step("msg_1", "stop")]


def _error(name, **data):
    return _event("error", error={"name": name, "data": data})


def _termination(tmp_path, events, exit_status):
    adapter, _ = _preflight(tmp_path)
    stream = adapter.stream(tmp_path / "home")
    for event in events:
        stream.observe(event)
    return stream.termination({"exit_status": exit_status, "timed_out": False})


def test_a_final_stop_step_is_a_completed_agent_with_its_summed_usage(tmp_path):
    termination = _termination(tmp_path, COMPLETED, 0)

    assert termination["reason"] == "completed"
    assert termination["authenticated"] is True
    # Each step's input with its cache reads and writes, and output with its reasoning.
    assert termination["usage"] == {"input_tokens": 2400, "output_tokens": 600,
                                    "provider_reported": True, "unavailable_fields": []}


@pytest.mark.parametrize("error", [
    _error("APIError", message="Your authentication token has expired.", statusCode=401,
           isRetryable=False),
    _error("APIError", message="Forbidden", statusCode=403, isRetryable=False),
    _error("ProviderAuthError", providerID="openai", message="Token refresh failed: 400"),
    _error("UnknownError", message="Token refresh failed: 401"),
])
def test_a_rejected_sign_in_is_an_authentication_failure(tmp_path, error):
    termination = _termination(tmp_path, [error], 1)

    assert termination["reason"] == "authentication_failure"
    assert termination["authenticated"] is False
    assert termination["message"] == error["error"]["data"]["message"]


@pytest.mark.parametrize("error", [
    _error("APIError", message="Service Unavailable", statusCode=503, isRetryable=True),
    _error("APIError", message="You've hit your usage limit.", statusCode=429,
           isRetryable=True),
    _error("APIError", message="Overloaded", isRetryable=True),
    _error("UnknownError", message="Cannot connect to API: fetch failed"),
])
def test_a_provider_exchange_that_fails_is_a_transport_failure(tmp_path, error):
    termination = _termination(tmp_path, [error], 1)

    assert termination["reason"] == "provider_failure"
    assert termination["authenticated"] is None


def test_an_error_after_the_provider_answered_is_an_agent_failure(tmp_path):
    error = _error("UnknownError", message="the model produced a tool call this session cannot run")

    termination = _termination(tmp_path, [*ANSWERED, error], 1)

    assert termination["reason"] == "agent_failure"
    assert termination["authenticated"] is True
    assert termination["message"] == "the model produced a tool call this session cannot run"


def test_an_error_named_without_a_message_keeps_its_name(tmp_path):
    termination = _termination(tmp_path, [*ANSWERED, _event("error", error={
        "name": "MessageOutputLengthError", "data": {}})], 1)

    assert (termination["reason"], termination["message"]) == (
        "agent_failure", "MessageOutputLengthError")


@pytest.mark.parametrize(("events", "exit_status"), [
    (COMPLETED, 1),
    (ANSWERED, 0),
    ([_step("msg_0")], 1),
    ([*ANSWERED, _step("msg_1"), _step("msg_1", "length")], 0),
    ([*COMPLETED, _step("msg_2")], 0),
    ([*COMPLETED, _event("text", part={"type": "text", "text": "One more thing."})], 0),
])
def test_a_session_that_ends_without_a_final_stop_step_is_an_agent_failure(
        tmp_path, events, exit_status):
    termination = _termination(tmp_path, events, exit_status)

    assert termination["reason"] == "agent_failure"
    assert termination["authenticated"] is True


@pytest.mark.parametrize("events", [
    [],
    [_error("UnknownError", message="Unexpected server error. Check server logs for details.")],
])
def test_opencode_that_never_reaches_the_model_is_an_infrastructure_failure(tmp_path, events):
    termination = _termination(tmp_path, events, 1)

    assert termination["reason"] == "infrastructure_failure"
    assert termination["authenticated"] is None
    assert termination["usage"]["provider_reported"] is False


def test_events_of_unexpected_shape_are_read_as_unavailable(tmp_path):
    events = [_event("error", error="401"), _event("error", error={"name": 3, "data": [1]}),
              _event("step_start", part="msg_0"),
              _step("msg_0", "tool-calls", {"input": True, "output": "3", "cache": []}),
              _event("step_finish", part={"reason": "stop", "tokens": STEP_TOKENS})]

    termination = _termination(tmp_path, events, 0)

    # An error event ends OpenCode's session whatever its shape.
    assert termination["reason"] == "agent_failure"
    assert termination["usage"] == {"input_tokens": None, "output_tokens": None,
                                    "provider_reported": False,
                                    "unavailable_fields": ["input_tokens", "output_tokens"]}


def test_a_step_without_one_token_bucket_leaves_that_total_unavailable(tmp_path):
    partial = {**STEP_TOKENS, "reasoning": None}

    termination = _termination(tmp_path, [_step("msg_0"), _step("msg_0", "stop", partial)], 0)

    assert termination["usage"] == {"input_tokens": 1200, "output_tokens": None,
                                    "provider_reported": True,
                                    "unavailable_fields": ["output_tokens"]}


def test_reading_opencodes_stream_keeps_no_more_than_how_it_ended(tmp_path):
    adapter, _ = _preflight(tmp_path)
    stream = adapter.stream(tmp_path / "home")
    for index in range(1000):
        stream.observe(_error("UnknownError", message=f"m{index}" + "m" * 5000))
        stream.observe(_step(f"msg_{index}", "tool-calls"))

    assert all(not isinstance(value, (set, list, dict)) for value in vars(stream).values())
    assert len(stream.termination({"exit_status": 1, "timed_out": False})["message"]) <= 2000


# The adapter on the runner: an OpenCode attempt is staged, run, captured, and
# scored like any native arm.

def _attempt(tmp_path, scenario, **options):
    adapter, report = _preflight(tmp_path, scenario)
    record = run_attempt(TASK, adapter, tmp_path / "results", **options)
    return record, report


def _failures(record):
    return [(failure["class"], failure["code"]) for failure in record.trace["failures"]]


def _primary(record):
    primary = record.result["outcome_dimensions"]["primary_task_outcome"]
    return primary["status"], primary["score"]


def test_an_opencode_attempt_is_scored_by_the_trusted_verifier_and_validates(tmp_path):
    record, report = _attempt(tmp_path, "correct")

    assert _failures(record) == []
    assert _primary(record) == ("passed", 1)
    assert json.loads(report.read_text())["prompt"] == TASK.statement
    assert record.result["usage"] == {"input_tokens": 2400, "output_tokens": 600,
                                      "provider_reported": True, "unavailable_fields": []}
    assert record.result["provenance"]["harness"] == {"name": "opencode", "version": "1.18.28"}
    assert record.trace["native"]["stream_records"][0]["event_type"] == "step_start"
    for schema, name in (("trial-result-v2", "result.json"), ("attempt-trace-v1", "trace.json")):
        assert validate(SCHEMAS[schema], record.directory / name) == []


@pytest.mark.parametrize(("scenario", "failure", "primary"), [
    ("config-rejected", ("infrastructure", "native_process_unavailable"), ("unknown", None)),
    ("auth-failure", ("transport", "authentication_failure"), ("unknown", None)),
    ("sign-in-refused", ("transport", "authentication_failure"), ("unknown", None)),
    ("transport-failure", ("transport", "provider_failure"), ("unknown", None)),
    ("usage-limit", ("transport", "provider_failure"), ("unknown", None)),
    ("agent-failure", ("agent", "agent_failure"), ("failed", 0)),
    ("crash", ("agent", "agent_failure"), ("failed", 0)),
])
def test_each_way_opencode_fails_is_recorded_in_its_class(tmp_path, scenario, failure, primary):
    record, _ = _attempt(tmp_path, scenario)

    assert _failures(record) == [failure]
    assert _primary(record) == primary
    assert validate(SCHEMAS["trial-result-v2"], record.directory / "result.json") == []


def test_opencode_past_its_deadline_after_the_provider_answered_scores_zero(tmp_path):
    record, _ = _attempt(tmp_path, "hang", agent_seconds=2)

    assert _failures(record) == [("agent", "deadline_timeout")]
    assert _primary(record) == ("failed", 0)


def test_opencode_stopped_at_its_deadline_before_any_answer_is_unknown(tmp_path):
    record, _ = _attempt(tmp_path, "stall", agent_seconds=2)

    assert _failures(record) == [("agent", "deadline_timeout")]
    assert _primary(record) == ("unknown", None)


@pytest.mark.parametrize(("scenario", "authentication"), [
    ("correct", "succeeded"), ("auth-failure", "failed"),
    ("config-rejected", "unavailable"), ("transport-failure", "unavailable"),
])
def test_the_lifecycle_records_sign_in_only_as_observed(tmp_path, scenario, authentication):
    record, _ = _attempt(tmp_path, scenario)

    lifecycle = json.loads((record.directory / "lifecycle.json").read_text())
    assert lifecycle["events"]["authentication"] == authentication


def test_the_sign_in_reaches_opencode_alone_and_does_not_outlive_the_attempt(tmp_path):
    record, report = _attempt(tmp_path, "correct")

    seen = json.loads(report.read_text())
    assert seen["auth"] == {"openai": {**SIGN_IN, "refresh": "",
                                       "expires": seen["auth"]["openai"]["expires"]}}
    shell = {"PWD", "SHLVL", "_"}  # set by the stand-in's /bin/sh wrapper itself
    assert {name for name in seen["environment"] if not name.startswith("OPENCODE_")} - shell <= {
        "PATH", "HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME",
        "TMPDIR", "LANG"}
    assert not Path(seen["home"]).exists()


def test_the_sign_in_is_gone_before_the_verifier_runs_candidate_code(tmp_path):
    adapter, report = _preflight(tmp_path)
    present = []

    def verifier(*arguments, **options):
        present.append(Path(json.loads(report.read_text())["home"]).exists())
        return verify_candidate(*arguments, **options)

    record = run_attempt(TASK, adapter, tmp_path / "results", verifier=verifier)

    assert present == [False]
    assert _primary(record) == ("passed", 1)


# Capture: what OpenCode resolved is recorded beside what the arm requested.

def _resolved(record):
    provenance = record.result["provenance"]
    return {name: provenance[name] for name in (
        "requested_model", "resolved_model", "requested_reasoning", "resolved_reasoning")}


def test_the_model_opencode_resolved_is_read_from_its_own_session_messages(tmp_path):
    record, _ = _attempt(tmp_path, "correct")

    assert _resolved(record) == {"requested_model": "gpt-5.6-sol", "resolved_model": "gpt-5.6-sol",
                                 "requested_reasoning": "high", "resolved_reasoning": "high"}


def test_a_different_resolved_model_is_recorded_not_hidden(tmp_path):
    record, _ = _attempt(tmp_path, "other-model")

    assert _resolved(record)["resolved_model"] == "gpt-5.5"


@pytest.mark.parametrize("scenario", ["mixed-models", "unreadable-model", "config-rejected"])
def test_nothing_is_resolved_without_one_model_for_the_whole_session(tmp_path, scenario):
    record, _ = _attempt(tmp_path, scenario)

    assert _resolved(record)["resolved_model"] is None


# Secrets: the leased sign-in, and any token OpenCode holds at exit, never reach a file.

def test_no_credential_value_reaches_any_attempt_file(tmp_path):
    from tests.opencode_standin import ROTATED

    record, _ = _attempt(tmp_path, "leak")

    retained = "".join(path.read_text() for path in sorted(record.directory.iterdir()))
    assert [value for value in [*SECRETS, ROTATED] if value in retained] == []
    assert "[REDACTED]" in record.trace["native"]["stderr"]
    assert _primary(record) == ("passed", 1)


# Selection through the public configuration, on the command line.

def _config(tmp_path, monkeypatch, scenario="correct"):
    """A configuration selecting OpenCode, with the stand-in bwrap first on the search path."""
    executable, _ = _opencode(tmp_path, scenario)
    credential = _credential(tmp_path)
    monkeypatch.setenv("PATH", f"{_bwrap(tmp_path).parent}:{os.environ['PATH']}")
    path = tmp_path / "config.toml"
    path.write_text(
        f'[paths]\ntask_source = "{ROOT / "tasks"}"\noutput_dir = "unused-results"\n'
        f'[run]\nadapter = "opencode"\n[install]\nopencode = "{executable}"\n'
        f'[credentials]\nopencode = "{credential.name}"\n', encoding="utf-8")
    return path


def test_the_configuration_selects_and_preflights_opencode(tmp_path, monkeypatch, capsys):
    from agent_harness_evals import tasks

    tasks.main(["preflight", "--config", str(_config(tmp_path, monkeypatch))])

    output = capsys.readouterr().out
    assert json.loads(output) == {"arm_id": "opencode-gpt-5.6-sol", "harness": "opencode",
                                  "version": "1.18.28"}
    assert str(tmp_path) not in output


def test_the_command_line_runs_the_configured_opencode_arm(tmp_path, monkeypatch, capsys):
    from agent_harness_evals import tasks

    tasks.main(["run", "parse-duration-v1", str(tmp_path / "results"),
                "--config", str(_config(tmp_path, monkeypatch))])

    summary = json.loads(capsys.readouterr().out)
    assert summary["primary"] == {"status": "passed", "score": 1, "reason": "verifier_passed"}
    assert json.loads(Path(summary["result"]).read_text())["provenance"]["harness"]["name"] == (
        "opencode")


def test_a_failed_opencode_preflight_is_a_usage_error_before_anything_runs(
        tmp_path, monkeypatch, capsys):
    from agent_harness_evals import tasks

    with pytest.raises(SystemExit) as exit_status:
        tasks.main(["run", "parse-duration-v1", str(tmp_path / "results"),
                    "--config", str(_config(tmp_path, monkeypatch, "wrong-version"))])

    assert exit_status.value.code == 2
    assert "error: OpenCode 1.18.28 is required" in capsys.readouterr().err
    assert not (tmp_path / "results").exists()


# The sandbox itself, with the host's bubblewrap.

def _usable_bwrap():
    found = shutil.which("bwrap")
    if found is None:
        return None
    try:
        probe = subprocess.run([found, "--ro-bind", "/", "/", "--unshare-pid", "--", "true"],
                               capture_output=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return Path(found) if probe.returncode == 0 else None


BWRAP = _usable_bwrap()
needs_bwrap = pytest.mark.skipif(BWRAP is None, reason="needs a usable bubblewrap (bwrap)")


@pytest.fixture
def outside_tmp():
    """A directory outside ``/tmp``, which the sandbox replaces: the stand-in must run from it."""
    with tempfile.TemporaryDirectory(prefix="ahe-", dir="/var/tmp") as directory:
        yield Path(directory)


@needs_bwrap
def test_opencode_in_its_sandbox_cannot_write_outside_its_workspace_and_home(outside_tmp):
    adapter, report = _preflight(outside_tmp, "escape", sandbox=BWRAP)

    record = run_attempt(TASK, adapter, outside_tmp / "results")

    assert not report.exists()
    candidate = json.loads((record.directory / "candidate.json").read_text())
    assert "+refused" in candidate["patch"]


@needs_bwrap
def test_opencode_in_its_sandbox_sees_none_of_the_hosts_services_under_run(tmp_path):
    listing = ("import json, os; print(json.dumps([sorted(os.listdir('/run')),"
               " open('/etc/resolv.conf').read() if os.path.exists('/etc/resolv.conf') else None]))")

    probe = subprocess.run(sandboxed(BWRAP, (tmp_path,), tmp_path, [sys.executable, "-c", listing]),
                           capture_output=True, text=True, timeout=30, check=True)

    services, resolver = json.loads(probe.stdout)
    # At most what the sandbox may keep on purpose: each link of the resolver
    # configuration, the writable directory, and the search path's directories.
    links, link = [], Path("/etc/resolv.conf")
    for _ in range(opencode_adapter.LINK_LIMIT):
        links.append(link)
        if not link.is_symlink():
            break
        link = Path(os.path.normpath(link.parent / os.readlink(link)))
    search_path = [Path(entry) for entry in os.environ["PATH"].split(os.pathsep)]
    allowed = set()
    for path in (*links, tmp_path, *search_path):
        if path.is_absolute():
            for form in (path, Path(os.path.realpath(path.parent)) / path.name):
                if form.is_relative_to("/run"):
                    allowed.update(form.relative_to("/run").parts[:1])
    assert set(services) <= allowed
    if Path("/etc/resolv.conf").is_file():
        assert resolver == Path("/etc/resolv.conf").read_text()


def _running_with(argument):
    """The host's processes with ``argument`` among their command-line arguments."""
    found = []
    for process in Path("/proc").iterdir():
        try:
            arguments = (process / "cmdline").read_bytes().split(b"\0")
        except OSError:
            continue
        if argument.encode() in arguments:
            found.append(process.name)
    return found


@needs_bwrap
def test_the_deadline_stops_opencode_in_its_sandbox_and_all_it_started(outside_tmp):
    adapter, report = _preflight(outside_tmp, "detach", sandbox=BWRAP)

    started = time.monotonic()
    record = run_attempt(TASK, adapter, outside_tmp / "results", agent_seconds=2)

    assert time.monotonic() - started < 30
    assert _failures(record) == [("agent", "deadline_timeout")]
    assert _primary(record) == ("failed", 0)
    for _ in range(50):
        if not _running_with(str(report)):
            break
        time.sleep(0.1)
    assert _running_with(str(report)) == []
