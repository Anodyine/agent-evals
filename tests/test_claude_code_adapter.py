"""The Claude Code native adapter, driven by a deterministic stand-in for the claude executable.

No test calls a model or provider: `claude_code_standin.py` plays Claude Code
2.1.292's version line and stream-json events from a named scenario. Most tests
run it through the pass-through stand-in for `bwrap` that the OpenCode tests
use; the tests at the end that check the sandbox itself use the host's
bubblewrap, and are skipped without it.
"""

import json
import os
import stat
import sys
import time
from pathlib import Path

import pytest

from agent_harness_evals import opencode_adapter
from agent_harness_evals.attempt import PreflightError, run_attempt
from agent_harness_evals.claude_code_adapter import CLAUDE_CODE_VERSION, preflight_claude_code
from agent_harness_evals.task_source import load_task
from agent_harness_evals.task_verifier import verify_candidate
from scripts.validate_json import SCHEMAS, validate
from tests.test_opencode_adapter import (  # noqa: F401  (outside_tmp is a fixture)
    BWRAP,
    _bwrap,
    _executable,
    _running_with,
    needs_bwrap,
    outside_tmp,
)

ROOT = Path(__file__).resolve().parents[1]
TASK = load_task(ROOT / "tasks", "parse-duration-v1")
STANDIN = Path(__file__).with_name("claude_code_standin.py")
# Values no secret-shaped pattern matches: only the adapter's lease redacts them.
ACCESS = "standin-access-token-0344-bbbbbbbb"
REFRESH = "standin-refresh-token-0344-cccccccc"
SERVER_TOKEN = "standin-mcp-server-token-0344-dddddddd"
SECRETS = {ACCESS, REFRESH, SERVER_TOKEN}
TOOLS = ("Bash,Edit,Glob,Grep,NotebookEdit,Read,TaskCreate,TaskGet,TaskList,TaskStop,"
         "TaskUpdate,Write")


def _claude(tmp_path, scenario="correct"):
    """An executable `claude` that runs the stand-in; returns it and its report path."""
    directory = tmp_path / f"bin-{scenario}"
    directory.mkdir(exist_ok=True)
    report = tmp_path / f"report-{scenario}.json"
    return _executable(directory / "claude", sys.executable, "-I", str(STANDIN), scenario,
                       str(report)), report


def _credential(tmp_path, expires_in=3600, **changes):
    record = {"accessToken": ACCESS, "refreshToken": REFRESH,
              "expiresAt": round((time.time() + expires_in) * 1000),
              "scopes": ["user:inference", "user:profile"], "subscriptionType": "max",
              **changes}
    document = {"claudeAiOauth": {key: value for key, value in record.items()
                                  if value is not ...},
                "mcpOAuth": {"some-server": {"accessToken": SERVER_TOKEN, "expiresAt": 1}}}
    path = tmp_path / ".credentials.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    path.chmod(0o600)
    return path


def _preflight(tmp_path, scenario="correct", credential=None, sandbox=None):
    executable, report = _claude(tmp_path, scenario)
    adapter = preflight_claude_code(executable, credential or _credential(tmp_path),
                                    sandbox=sandbox or _bwrap(tmp_path))
    return adapter, report


# Preflight: the pinned version probe in the sandbox, and the credential check.

def test_preflight_probes_the_pinned_version_in_the_sandbox_without_host_state(
        tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-" + "inherited" * 3)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "host-claude"))
    adapter, report = _preflight(tmp_path)

    assert CLAUDE_CODE_VERSION == "2.1.292"
    assert adapter.arm()["version"] == CLAUDE_CODE_VERSION
    environment = json.loads(report.read_text())["environment"]
    assert "ANTHROPIC_API_KEY" not in environment
    assert Path(environment["HOME"]) != Path.home()
    assert not Path(environment["HOME"]).exists()
    assert Path(environment["CLAUDE_CONFIG_DIR"]).is_relative_to(environment["HOME"])
    probe = (tmp_path / "bwrap.log").read_text().splitlines()
    assert len(probe) == 1 and probe[0].endswith(f"-- {adapter.executable} --version")


@pytest.mark.parametrize(("scenario", "message"), [
    ("wrong-version", r"Claude Code 2\.1\.292 is required; this claude is another version"),
    ("garbled-version", r"unrecognized version; Claude Code 2\.1\.292 is required"),
    ("version-fails", r"Claude Code version probe in its sandbox exited with status 3"),
])
def test_any_other_claude_code_fails_preflight(tmp_path, scenario, message):
    with pytest.raises(PreflightError, match=message) as error:
        _preflight(tmp_path, scenario)

    assert str(tmp_path) not in str(error.value)


def test_claude_and_bwrap_are_found_on_the_search_path_without_install_paths(
        tmp_path, monkeypatch):
    executable, _ = _claude(tmp_path)
    sandbox = _bwrap(tmp_path)
    monkeypatch.setenv("PATH", f"{executable.parent}:{sandbox.parent}")

    adapter = preflight_claude_code(None, _credential(tmp_path))

    assert (adapter.executable, adapter.sandbox) == (executable, sandbox)


def test_a_missing_claude_fails_preflight(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(_bwrap(tmp_path).parent))

    with pytest.raises(PreflightError, match="install.claude-code"):
        preflight_claude_code(None, _credential(tmp_path))


def test_a_missing_bubblewrap_fails_preflight(tmp_path, monkeypatch):
    executable, _ = _claude(tmp_path)
    monkeypatch.setenv("PATH", str(tmp_path))

    with pytest.raises(PreflightError, match="bwrap"):
        preflight_claude_code(executable, _credential(tmp_path))


def test_a_claude_code_arm_needs_a_credential(tmp_path):
    executable, _ = _claude(tmp_path)

    with pytest.raises(PreflightError, match="credentials.claude-code"):
        preflight_claude_code(executable, None, sandbox=_bwrap(tmp_path))


@pytest.mark.parametrize("changes", [
    {"accessToken": ""},
    {"accessToken": ...},
    {"refreshToken": ...},
    {"expiresAt": "tomorrow"},
    {"expiresAt": True},
    {"scopes": ["user:profile"]},
    {"scopes": "user:inference"},
])
def test_only_claude_subscription_sign_ins_pass_preflight(tmp_path, changes):
    with pytest.raises(PreflightError, match="credentials.claude-code") as error:
        _preflight(tmp_path, credential=_credential(tmp_path, **changes))

    assert not any(secret in str(error.value) for secret in SECRETS)


def test_a_credential_without_a_subscription_sign_in_fails_preflight(tmp_path):
    credential = _credential(tmp_path)
    credential.write_text(json.dumps({"mcpOAuth": {}}), encoding="utf-8")

    with pytest.raises(PreflightError, match="credentials.claude-code"):
        _preflight(tmp_path, credential=credential)


def test_an_expired_sign_in_fails_preflight(tmp_path):
    with pytest.raises(PreflightError, match="credentials.claude-code.*expired"):
        _preflight(tmp_path, credential=_credential(tmp_path, expires_in=-60))


def test_a_credential_that_is_not_json_fails_preflight_without_echoing_it(tmp_path):
    credential = _credential(tmp_path)
    credential.write_text(ACCESS, encoding="utf-8")

    with pytest.raises(PreflightError, match="credentials.claude-code") as error:
        _preflight(tmp_path, credential=credential)

    assert ACCESS not in str(error.value)


def test_preflight_leases_every_token_in_the_file_as_a_secret(tmp_path):
    adapter, _ = _preflight(tmp_path)

    assert adapter.secrets == SECRETS


# Command construction and request translation.

def test_the_command_runs_claude_in_bubblewrap_with_only_its_workspace_and_home_writable(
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
        str(adapter.executable), "--print", "--verbose", "--output-format", "stream-json",
        "--model", "claude-opus-5-5", "--effort", "high", "--max-turns", "200",
        "--permission-mode", "bypassPermissions", "--permission-prompts", "none",
        "--no-session-persistence", "--no-chrome", "--disable-slash-commands",
        "--setting-sources", "project", "--strict-mcp-config",
        "--settings", str(home / ".claude" / "arm-settings.json"), "--tools", TOOLS]


def _home(tmp_path):
    home = tmp_path / "home"
    for directory in (home, home / ".config", home / ".cache", home / ".local" / "share",
                      home / "tmp"):
        directory.mkdir(mode=0o700, parents=True)
    return home


def test_the_arm_is_translated_into_claude_code_settings_in_the_attempts_home(tmp_path):
    adapter, _ = _preflight(tmp_path)
    home = _home(tmp_path)

    environment = adapter.environment(home)

    config_dir = home / ".claude"
    assert environment == {
        "CLAUDE_CONFIG_DIR": str(config_dir), "IS_SANDBOX": "1", "DISABLE_AUTOUPDATER": "1",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        "CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS": "1", "DISABLE_TELEMETRY": "1",
        "DISABLE_ERROR_REPORTING": "1", "DISABLE_FEEDBACK_COMMAND": "1",
        "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1", "CLAUDE_CODE_DISABLE_BACKGROUND_TASKS": "1",
        "CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS": "0",
        "CLAUDE_AGENT_SDK_DISABLE_BUILTIN_AGENTS": "1", "ENABLE_TOOL_SEARCH": "false",
        "BASH_DEFAULT_TIMEOUT_MS": "120000", "BASH_MAX_TIMEOUT_MS": "600000",
        "BASH_MAX_OUTPUT_LENGTH": "30000"}
    assert json.loads((config_dir / "arm-settings.json").read_text()) == {
        "autoMemoryEnabled": False,
        "permissions": {"deny": [
            "Agent", "AskUserQuestion", "CreateArtifact", "CronCreate", "CronDelete",
            "EnterPlanMode", "EnterWorktree", "ExitPlanMode", "ListMcpResourcesTool",
            "ReadMcpResourceTool", "SendMessage", "Skill", "TeamCreate", "TeamDelete",
            "TodoWrite", "ToolSearch", "UpdateArtifact", "WebFetch", "WebSearch", "Workflow"]},
        "enabledPlugins": {"agents-md@builtin": False, "plugin-authoring@builtin": False}}
    assert stat.S_IMODE(config_dir.stat().st_mode) == 0o700


def test_the_attempt_gets_the_subscription_sign_in_alone_and_cannot_refresh_it(tmp_path):
    """Refreshing would rotate the user's refresh token and leave their own copy unusable."""
    adapter, _ = _preflight(tmp_path)
    home = _home(tmp_path)

    adapter.environment(home)

    leased = home / ".claude" / ".credentials.json"
    expires = json.loads((tmp_path / ".credentials.json").read_text())[
        "claudeAiOauth"]["expiresAt"]
    assert json.loads(leased.read_text()) == {"claudeAiOauth": {
        "accessToken": ACCESS, "refreshToken": "", "expiresAt": expires,
        "scopes": ["user:inference", "user:profile"], "subscriptionType": "max"}}
    assert stat.S_IMODE(leased.stat().st_mode) == 0o600


# Event parsing and failure classification, from Claude Code's stream-json events.

SESSION = "11111111-2222-4333-8444-555555555555"


def _event(kind, **fields):
    return {"type": kind, "session_id": SESSION, **fields}


def _assistant(text="Done.", model="claude-opus-5-5", **fields):
    return _event("assistant", message={"model": model, "role": "assistant",
                                        "content": [{"type": "text", "text": text}]}, **fields)


def _result(subtype="success", is_error=False, usage=None, **fields):
    return _event("result", subtype=subtype, is_error=is_error,
                  usage=USAGE if usage is None else usage, **fields)


def _api_error(error, text, status=None):
    return [_assistant(text, model="<synthetic>", error=error, is_api_error_message=True),
            _result(is_error=True, terminal_reason="api_error", api_error_status=status,
                    result=text, usage=dict.fromkeys(USAGE, 0))]


USAGE = {"input_tokens": 900, "cache_creation_input_tokens": 300,
         "cache_read_input_tokens": 1200, "output_tokens": 450}
INIT = _event("system", subtype="init", model="claude-opus-5-5", claude_code_version="2.1.292")
ANSWERED = [INIT, _assistant("Thinking.")]
COMPLETED = [*ANSWERED, _result(result="Done.")]


def _termination(tmp_path, events, exit_status):
    adapter, _ = _preflight(tmp_path)
    stream = adapter.stream(tmp_path / "home")
    for event in events:
        stream.observe(event)
    return stream.termination({"exit_status": exit_status, "timed_out": False})


def test_a_successful_final_result_is_a_completed_agent_with_its_usage(tmp_path):
    termination = _termination(tmp_path, COMPLETED, 0)

    assert termination["reason"] == "completed"
    assert termination["authenticated"] is True
    # Input with the cached tokens Claude Code wrote and read.
    assert termination["usage"] == {"input_tokens": 2400, "output_tokens": 450,
                                    "provider_reported": True, "unavailable_fields": []}


@pytest.mark.parametrize(("events", "exit_status"), [
    ([INIT, *_api_error("authentication_failed", "Not logged in · Please run /login")], 0),
    ([*ANSWERED, *_api_error("authentication_failed", "OAuth token has expired.", 401)], 1),
    ([INIT, *_api_error("unknown", "API Error: 403 forbidden", 403)], 1),
    ([INIT, _result(is_error=True, result="Invalid API key · Please run /login")], 1),
])
def test_a_rejected_sign_in_is_an_authentication_failure(tmp_path, events, exit_status):
    termination = _termination(tmp_path, events, exit_status)

    assert termination["reason"] == "authentication_failure"
    assert termination["authenticated"] is False
    assert termination["message"] == events[-1]["result"]


@pytest.mark.parametrize("events", [
    _api_error("server_error", "API Error: Connection refused (ECONNREFUSED)"),
    _api_error("rate_limit", "You've hit your limit · resets 3pm", 429),
    _api_error("server_error", "API Error: 529 Overloaded", 529),
    _api_error("billing_error", "Credit balance is too low"),
    _api_error("unknown", "API Error: 500 Internal server error", 500),
    [_result(is_error=True, result="API Error: Request timed out.")],
])
def test_a_provider_exchange_that_fails_is_a_transport_failure(tmp_path, events):
    termination = _termination(tmp_path, [INIT, *events], 1)

    assert termination["reason"] == "provider_failure"
    assert termination["authenticated"] is None


@pytest.mark.parametrize(("events", "reason"), [
    (_api_error("rate_limit", "Rate limited while refreshing the access token", 429),
     "provider_failure"),
    (_api_error("authentication_failed", "Connection reset while signing in"),
     "authentication_failure"),
    (_api_error("unknown", "Network error: authentication proxy unavailable", 502),
     "provider_failure"),
])
def test_a_named_error_or_status_outranks_its_wording(tmp_path, events, reason):
    assert _termination(tmp_path, [INIT, *events], 1)["reason"] == reason


def test_a_session_that_fails_after_the_provider_answered_is_an_agent_failure(tmp_path):
    events = [*ANSWERED, _result("error_max_turns", is_error=True)]

    termination = _termination(tmp_path, events, 1)

    assert termination["reason"] == "agent_failure"
    assert termination["authenticated"] is True
    assert termination["message"] == "error_max_turns"


@pytest.mark.parametrize(("events", "exit_status"), [
    (COMPLETED, 1),
    (ANSWERED, 0),
    ([*ANSWERED, _result(is_error=True, result="stopped")], 0),
    ([*ANSWERED, _result("error_during_execution")], 0),
    ([*COMPLETED, _assistant("One more thing.")], 0),
])
def test_a_session_that_ends_without_a_final_successful_result_is_an_agent_failure(
        tmp_path, events, exit_status):
    termination = _termination(tmp_path, events, exit_status)

    assert termination["reason"] == "agent_failure"
    assert termination["authenticated"] is True


@pytest.mark.parametrize("events", [
    [],
    [INIT],
    [INIT, _result("error_during_execution", is_error=True, result="unknown option")],
    [INIT, *_api_error("invalid_request", "model: claude-opus-5-5 is not available")],
])
def test_claude_code_that_never_reaches_the_model_is_an_infrastructure_failure(
        tmp_path, events):
    termination = _termination(tmp_path, events, 1)

    assert termination["reason"] == "infrastructure_failure"
    assert termination["authenticated"] is None
    assert termination["usage"]["provider_reported"] is False


def test_events_of_unexpected_shape_are_read_as_unavailable(tmp_path):
    events = [INIT, _event("assistant", message="hello"), _event("assistant", message={
        "model": 3, "content": "x"}), _event("result", subtype=3, is_error="no", usage=[1]),
        _assistant(), _result(usage={"input_tokens": True, "output_tokens": "3"})]

    termination = _termination(tmp_path, events, 0)

    assert termination["reason"] == "completed"
    assert termination["usage"] == {"input_tokens": None, "output_tokens": None,
                                    "provider_reported": False,
                                    "unavailable_fields": ["input_tokens", "output_tokens"]}


def test_a_result_without_one_token_bucket_leaves_that_total_unavailable(tmp_path):
    partial = {**USAGE, "cache_read_input_tokens": None}

    termination = _termination(tmp_path, [*ANSWERED, _result(usage=partial)], 0)

    assert termination["usage"] == {"input_tokens": None, "output_tokens": 450,
                                    "provider_reported": True,
                                    "unavailable_fields": ["input_tokens"]}


def test_reading_claude_codes_stream_keeps_no_more_than_how_it_ended(tmp_path):
    adapter, _ = _preflight(tmp_path)
    stream = adapter.stream(tmp_path / "home")
    stream.observe(INIT)
    for index in range(1000):
        stream.observe(_assistant(f"m{index}" + "m" * 5000, model=f"model-{index}"))
        stream.observe(_result(is_error=True, result=f"r{index}" + "r" * 5000))

    assert all(not isinstance(value, (set, list, dict)) for value in vars(stream).values())
    termination = stream.termination({"exit_status": 1, "timed_out": False})
    assert len(termination["message"]) <= 2000
    assert termination["resolved"]["model"] is None


@pytest.mark.parametrize(("events", "resolved"), [
    (COMPLETED, {"model": "claude-opus-5-5", "reasoning": None}),
    ([*ANSWERED, _assistant(model="claude-sonnet-5"), _result()],
     {"model": None, "reasoning": None}),
    ([{**INIT, "effort": "high"}, _assistant(model="claude-sonnet-5"),
      *_api_error("server_error", "API Error: 529 Overloaded")],
     {"model": "claude-sonnet-5", "reasoning": "high"}),
    ([INIT, *_api_error("authentication_failed", "Not logged in")],
     {"model": None, "reasoning": None}),
])
def test_the_resolved_model_is_the_one_every_real_answer_names(tmp_path, events, resolved):
    assert _termination(tmp_path, events, 0)["resolved"] == resolved


# The adapter on the runner: a Claude Code attempt is staged, run, captured,
# and scored like any native arm.

def _attempt(tmp_path, scenario, **options):
    adapter, report = _preflight(tmp_path, scenario)
    record = run_attempt(TASK, adapter, tmp_path / "results", **options)
    return record, report


def _failures(record):
    return [(failure["class"], failure["code"]) for failure in record.trace["failures"]]


def _primary(record):
    primary = record.result["outcome_dimensions"]["primary_task_outcome"]
    return primary["status"], primary["score"]


def test_a_claude_code_attempt_is_scored_by_the_trusted_verifier_and_validates(tmp_path):
    record, report = _attempt(tmp_path, "correct")

    assert _failures(record) == []
    assert _primary(record) == ("passed", 1)
    seen = json.loads(report.read_text())
    assert seen["prompt"] == TASK.statement
    assert seen["settings"]["autoMemoryEnabled"] is False
    assert record.result["usage"] == {"input_tokens": 2400, "output_tokens": 450,
                                      "provider_reported": True, "unavailable_fields": []}
    assert record.result["provenance"]["harness"] == {"name": "claude-code",
                                                      "version": "2.1.292"}
    assert record.trace["native"]["stream_records"][0]["event_type"] == "system"
    for schema, name in (("trial-result-v2", "result.json"), ("attempt-trace-v1", "trace.json")):
        assert validate(SCHEMAS[schema], record.directory / name) == []


@pytest.mark.parametrize(("scenario", "failure", "primary"), [
    ("config-rejected", ("infrastructure", "native_process_unavailable"), ("unknown", None)),
    ("auth-failure", ("transport", "authentication_failure"), ("unknown", None)),
    ("token-expired", ("transport", "authentication_failure"), ("unknown", None)),
    ("answered-then-expired", ("transport", "authentication_failure"), ("unknown", None)),
    ("transport-failure", ("transport", "provider_failure"), ("unknown", None)),
    ("usage-limit", ("transport", "provider_failure"), ("unknown", None)),
    ("overloaded", ("transport", "provider_failure"), ("unknown", None)),
    ("max-turns", ("agent", "agent_failure"), ("failed", 0)),
    ("crash", ("agent", "agent_failure"), ("failed", 0)),
])
def test_each_way_claude_code_fails_is_recorded_in_its_class(tmp_path, scenario, failure,
                                                             primary):
    record, _ = _attempt(tmp_path, scenario)

    assert _failures(record) == [failure]
    assert _primary(record) == primary
    assert validate(SCHEMAS["trial-result-v2"], record.directory / "result.json") == []


def test_claude_code_past_its_deadline_after_the_provider_answered_scores_zero(tmp_path):
    record, _ = _attempt(tmp_path, "hang", agent_seconds=2)

    assert _failures(record) == [("agent", "deadline_timeout")]
    assert _primary(record) == ("failed", 0)


def test_claude_code_stopped_at_its_deadline_before_any_answer_is_unknown(tmp_path):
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


def test_the_sign_in_reaches_claude_code_alone_and_does_not_outlive_the_attempt(
        tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-" + "inherited" * 3)
    adapter, report = _preflight(tmp_path)

    run_attempt(TASK, adapter, tmp_path / "results")

    seen = json.loads(report.read_text())
    assert seen["credential"] == {"claudeAiOauth": {
        **json.loads((tmp_path / ".credentials.json").read_text())["claudeAiOauth"],
        "refreshToken": ""}}
    shell = {"PWD", "SHLVL", "_"}  # set by the stand-in's /bin/sh wrapper itself
    runner = {"PATH", "HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME", "TMPDIR",
              "LANG"}
    assert set(seen["environment"]) - shell == runner | set(
        adapter.environment(_home(tmp_path / "other")))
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


# Capture: what Claude Code resolved is recorded beside what the arm requested.

def _resolved(record):
    provenance = record.result["provenance"]
    return {name: provenance[name] for name in (
        "requested_model", "resolved_model", "requested_reasoning", "resolved_reasoning")}


def test_the_model_claude_code_resolved_is_read_from_its_answers(tmp_path):
    record, _ = _attempt(tmp_path, "correct")

    assert _resolved(record) == {"requested_model": "claude-opus-5-5",
                                 "resolved_model": "claude-opus-5-5",
                                 "requested_reasoning": "high", "resolved_reasoning": None}


def test_a_different_resolved_model_is_recorded_not_hidden(tmp_path):
    record, _ = _attempt(tmp_path, "other-model")

    assert _resolved(record)["resolved_model"] == "claude-sonnet-5"


@pytest.mark.parametrize("scenario", ["mixed-models", "auth-failure", "config-rejected"])
def test_nothing_is_resolved_without_one_model_for_the_whole_session(tmp_path, scenario):
    record, _ = _attempt(tmp_path, scenario)

    assert _resolved(record)["resolved_model"] is None


# Secrets: the leased sign-in, and any token Claude Code holds at exit, never reach a file.

def test_no_credential_value_reaches_any_attempt_file(tmp_path):
    from tests.claude_code_standin import ROTATED

    record, _ = _attempt(tmp_path, "leak")

    retained = "".join(path.read_text() for path in sorted(record.directory.iterdir()))
    assert [value for value in [*SECRETS, ROTATED] if value in retained] == []
    assert "[REDACTED]" in record.trace["native"]["stderr"]
    assert _primary(record) == ("passed", 1)


# Selection through the public configuration, on the command line.

def _config(tmp_path, monkeypatch, scenario="correct"):
    """A configuration selecting Claude Code, with the stand-in bwrap first on the search path."""
    executable, _ = _claude(tmp_path, scenario)
    credential = _credential(tmp_path)
    monkeypatch.setenv("PATH", f"{_bwrap(tmp_path).parent}:{os.environ['PATH']}")
    path = tmp_path / "config.toml"
    path.write_text(
        f'[paths]\ntask_source = "{ROOT / "tasks"}"\noutput_dir = "unused-results"\n'
        f'[run]\nadapter = "claude-code"\n[install]\nclaude-code = "{executable}"\n'
        f'[credentials]\nclaude-code = "{credential.name}"\n', encoding="utf-8")
    return path


def test_the_configuration_selects_and_preflights_claude_code(tmp_path, monkeypatch, capsys):
    from agent_harness_evals import tasks

    tasks.main(["preflight", "--config", str(_config(tmp_path, monkeypatch))])

    output = capsys.readouterr().out
    assert json.loads(output) == {"arm_id": "claude-code-claude-opus-5-5",
                                  "harness": "claude-code", "version": "2.1.292"}
    assert str(tmp_path) not in output


def test_the_command_line_runs_the_configured_claude_code_arm(tmp_path, monkeypatch, capsys):
    from agent_harness_evals import tasks

    tasks.main(["run", "parse-duration-v1", str(tmp_path / "results"),
                "--config", str(_config(tmp_path, monkeypatch))])

    summary = json.loads(capsys.readouterr().out)
    assert summary["primary"] == {"status": "passed", "score": 1, "reason": "verifier_passed"}
    assert json.loads(Path(summary["result"]).read_text())["provenance"]["harness"]["name"] == (
        "claude-code")


def test_a_failed_claude_code_preflight_is_a_usage_error_before_anything_runs(
        tmp_path, monkeypatch, capsys):
    from agent_harness_evals import tasks

    with pytest.raises(SystemExit) as exit_status:
        tasks.main(["run", "parse-duration-v1", str(tmp_path / "results"),
                    "--config", str(_config(tmp_path, monkeypatch, "wrong-version"))])

    assert exit_status.value.code == 2
    assert "error: Claude Code 2.1.292 is required" in capsys.readouterr().err
    assert not (tmp_path / "results").exists()


# The sandbox itself, with the host's bubblewrap.

@needs_bwrap
def test_claude_code_in_its_sandbox_cannot_write_outside_its_workspace_and_home(outside_tmp):
    adapter, report = _preflight(outside_tmp, "escape", sandbox=BWRAP)

    record = run_attempt(TASK, adapter, outside_tmp / "results")

    assert not report.exists()
    candidate = json.loads((record.directory / "candidate.json").read_text())
    assert "+refused" in candidate["patch"]


@needs_bwrap
def test_the_deadline_stops_claude_code_in_its_sandbox_and_all_it_started(outside_tmp):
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
