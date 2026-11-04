"""The Codex native adapter, driven by a deterministic stand-in for the codex executable.

No test calls a model or provider: `codex_standin.py` plays Codex 0.144.0's
version line and JSONL events from a named scenario.
"""

import json
import shlex
import stat
import sys
import tomllib
from pathlib import Path

import pytest

from agent_harness_evals.attempt import PreflightError, run_attempt
from agent_harness_evals.codex_adapter import CODEX_VERSION, preflight_codex
from agent_harness_evals.task_source import load_task
from agent_harness_evals.task_verifier import verify_candidate
from scripts.validate_json import SCHEMAS, validate

ROOT = Path(__file__).resolve().parents[1]
TASK = load_task(ROOT / "tasks", "parse-duration-v1")
STANDIN = Path(__file__).with_name("codex_standin.py")
# Values no secret-shaped pattern matches: only the adapter's lease redacts them.
TOKENS = {"id_token": "standin-id-token-0342-aaaaaaaa",
          "access_token": "standin-access-token-0342-bbbbbbbb",
          "refresh_token": "standin-refresh-token-0342-cccccccc",
          "account_id": "standin-account-0342-dddddddd"}


def _codex(tmp_path, scenario="correct", name="codex"):
    """An executable `codex` that runs the stand-in; returns it and its report path."""
    directory = tmp_path / f"bin-{scenario}"
    directory.mkdir(exist_ok=True)
    report = tmp_path / f"report-{scenario}.json"
    executable = directory / name
    executable.write_text(
        "#!/bin/sh\nexec " + " ".join(shlex.quote(part) for part in (
            sys.executable, "-I", str(STANDIN), scenario, str(report))) + ' "$@"\n',
        encoding="utf-8")
    executable.chmod(0o700)
    return executable, report


def _credential(tmp_path, **changes):
    document = {"auth_mode": "chatgpt", "OPENAI_API_KEY": None, "tokens": dict(TOKENS),
                "last_refresh": "2026-11-01T00:00:00Z", **changes}
    path = tmp_path / "auth.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    path.chmod(0o600)
    return path


# Preflight: the pinned version probe and the credential check, before any attempt.

def test_preflight_probes_the_pinned_version_without_private_host_state(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-" + "inherited" * 3)
    executable, report = _codex(tmp_path)

    adapter = preflight_codex(executable, _credential(tmp_path))

    assert CODEX_VERSION == "0.144.0"
    assert adapter.arm()["version"] == CODEX_VERSION
    environment = json.loads(report.read_text())["environment"]
    assert "OPENAI_API_KEY" not in environment
    assert Path(environment["HOME"]) != Path.home()
    assert Path(environment["CODEX_HOME"]).parent == Path(environment["HOME"])
    assert not Path(environment["HOME"]).exists()


@pytest.mark.parametrize("scenario", ["wrong-version", "garbled-version", "version-fails"])
def test_any_other_codex_fails_preflight(tmp_path, scenario):
    executable, _ = _codex(tmp_path, scenario)

    with pytest.raises(PreflightError, match="Codex") as error:
        preflight_codex(executable, _credential(tmp_path))

    assert str(tmp_path) not in str(error.value)


def test_codex_is_found_on_the_search_path_when_no_install_path_is_set(tmp_path, monkeypatch):
    executable, _ = _codex(tmp_path)
    monkeypatch.setenv("PATH", str(executable.parent))

    assert preflight_codex(None, _credential(tmp_path)).executable == executable


def test_a_missing_codex_fails_preflight(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))

    with pytest.raises(PreflightError, match="install.codex"):
        preflight_codex(None, _credential(tmp_path))


def test_a_codex_arm_needs_a_credential(tmp_path):
    executable, _ = _codex(tmp_path)

    with pytest.raises(PreflightError, match="credentials.codex"):
        preflight_codex(executable, None)


@pytest.mark.parametrize("changes", [
    {"auth_mode": "apikey"},
    {"OPENAI_API_KEY": "sk-" + "standin" * 4},
    {"tokens": {}},
    {"tokens": "standin-access-token-0342-bbbbbbbb"},
])
def test_only_chatgpt_sign_in_credentials_pass_preflight(tmp_path, changes):
    executable, _ = _codex(tmp_path)

    with pytest.raises(PreflightError, match="credentials.codex") as error:
        preflight_codex(executable, _credential(tmp_path, **changes))

    assert not any(token in str(error.value) for token in TOKENS.values())


def test_a_credential_that_is_not_json_fails_preflight_without_echoing_it(tmp_path):
    executable, _ = _codex(tmp_path)
    credential = _credential(tmp_path)
    credential.write_text(TOKENS["access_token"], encoding="utf-8")

    with pytest.raises(PreflightError, match="credentials.codex") as error:
        preflight_codex(executable, credential)

    assert TOKENS["access_token"] not in str(error.value)


def test_preflight_leases_every_token_as_a_secret(tmp_path):
    executable, _ = _codex(tmp_path)

    adapter = preflight_codex(executable, _credential(tmp_path))

    assert set(TOKENS.values()) <= adapter.secrets


def _adapter(tmp_path, scenario="correct"):
    executable, report = _codex(tmp_path, scenario)
    return preflight_codex(executable, _credential(tmp_path)), report


# Command construction and request translation.

def test_the_command_runs_codex_exec_in_its_workspace_write_sandbox(tmp_path):
    adapter, _ = _adapter(tmp_path)
    workspace = tmp_path / "workspace"

    assert adapter.command(TASK, workspace, tmp_path / "home") == [
        str(adapter.executable), "exec", "--json", "--strict-config",
        "--sandbox", "workspace-write", "--skip-git-repo-check", "--cd", str(workspace), "-"]


def test_the_arm_is_translated_into_strict_codex_configuration(tmp_path):
    adapter, _ = _adapter(tmp_path)
    home = tmp_path / "home"
    home.mkdir(mode=0o700)

    environment = adapter.environment(home)

    codex_home = home / ".codex"
    assert environment == {"CODEX_HOME": str(codex_home)}
    assert tomllib.loads((codex_home / "config.toml").read_text()) == {
        "model": "gpt-5.6-sol", "model_provider": "experiment_arm",
        "model_reasoning_effort": "high",
        "approval_policy": "never", "cli_auth_credentials_store": "file",
        "model_providers": {"experiment_arm": {
            "name": "openai", "base_url": "https://chatgpt.com/backend-api/codex",
            "wire_api": "responses", "requires_openai_auth": True}},
        "sandbox_workspace_write": {"network_access": False, "exclude_slash_tmp": True}}
    assert stat.S_IMODE(codex_home.stat().st_mode) == 0o700


def test_the_leased_credential_is_placed_privately_in_the_attempts_home(tmp_path):
    adapter, _ = _adapter(tmp_path)
    home = tmp_path / "home"
    home.mkdir(mode=0o700)

    adapter.environment(home)

    leased = home / ".codex" / "auth.json"
    assert leased.read_bytes() == (tmp_path / "auth.json").read_bytes()
    assert stat.S_IMODE(leased.stat().st_mode) == 0o600


# Event parsing and failure classification, from Codex's JSONL events.

STARTED = [{"type": "thread.started", "thread_id": "thread-1"}, {"type": "turn.started"}]
COMPLETED = {"type": "turn.completed",
             "usage": {"input_tokens": 1200, "cached_input_tokens": 200, "output_tokens": 300}}


def _termination(tmp_path, events, exit_status):
    adapter, _ = _adapter(tmp_path)
    stream = adapter.stream(tmp_path / "home")
    for event in events:
        stream.observe(event)
    return stream.termination({"exit_status": exit_status, "timed_out": False})


def _failed(message):
    return [*STARTED, {"type": "error", "message": f"Reconnecting... 1/5 ({message})"},
            {"type": "turn.failed", "error": {"message": message}}]


def test_a_completed_turn_is_a_completed_agent_with_its_reported_usage(tmp_path):
    termination = _termination(tmp_path, [*STARTED, COMPLETED], 0)

    assert termination["reason"] == "completed"
    assert termination["authenticated"] is True
    assert termination["usage"] == {"input_tokens": 1200, "output_tokens": 300,
                                    "provider_reported": True, "unavailable_fields": []}


def test_a_reconnect_that_recovers_does_not_fail_the_turn(tmp_path):
    events = [*STARTED, {"type": "error", "message": "Reconnecting... 1/5 (stream disconnected "
                                                     "before completion)"}, COMPLETED]

    assert _termination(tmp_path, events, 0)["reason"] == "completed"


@pytest.mark.parametrize("message", [
    "unexpected status 401 Unauthorized: Missing bearer or basic authentication in header",
    "unexpected status 403 Forbidden",
    "Your access token could not be refreshed because your refresh token has expired. "
    "Please log out and sign in again.",
])
def test_a_rejected_sign_in_is_an_authentication_failure(tmp_path, message):
    termination = _termination(tmp_path, _failed(message), 1)

    assert termination["reason"] == "authentication_failure"
    assert termination["authenticated"] is False
    assert termination["message"] == message


@pytest.mark.parametrize("message", [
    "exceeded retry limit, last status: 503 Service Unavailable",
    "exceeded retry limit, last status: 429 Too Many Requests",
    "stream disconnected before completion: error sending request",
    "You've hit your usage limit. Try again later.",
])
def test_a_provider_exchange_that_fails_is_a_transport_failure(tmp_path, message):
    termination = _termination(tmp_path, _failed(message), 1)

    assert termination["reason"] == "provider_failure"
    assert termination["authenticated"] is None


def test_any_other_failed_turn_is_an_agent_failure(tmp_path):
    termination = _termination(
        tmp_path, _failed("the model produced a tool call this session cannot run"), 1)

    assert termination["reason"] == "agent_failure"


@pytest.mark.parametrize(("events", "exit_status"), [
    ([*STARTED, COMPLETED], 1),
    (STARTED, 0),
    (STARTED, 101),
])
def test_a_session_that_ends_without_a_completed_turn_is_an_agent_failure(
        tmp_path, events, exit_status):
    termination = _termination(tmp_path, events, exit_status)

    assert termination["reason"] == "agent_failure"
    assert termination["usage"]["provider_reported"] == (COMPLETED in events)


def test_codex_that_never_starts_a_session_is_an_infrastructure_failure(tmp_path):
    assert _termination(tmp_path, [], 1)["reason"] == "infrastructure_failure"


def test_events_of_unexpected_shape_are_read_as_unavailable(tmp_path):
    events = [*STARTED, {"type": "error", "message": ["401"]},
              {"type": "turn.failed", "error": "401"},
              {"type": "turn.completed", "usage": {"input_tokens": True, "output_tokens": "3"}}]

    termination = _termination(tmp_path, events, 0)

    assert termination["reason"] == "completed"
    assert termination["usage"] == {"input_tokens": None, "output_tokens": None,
                                    "provider_reported": False,
                                    "unavailable_fields": ["input_tokens", "output_tokens"]}


def test_reading_codexs_stream_keeps_no_more_than_how_it_ended(tmp_path):
    adapter, _ = _adapter(tmp_path)
    stream = adapter.stream(tmp_path / "home")
    for index in range(1000):
        stream.observe({"type": "error", "message": f"m{index}" + "m" * 5000})
        stream.observe({"type": "item.completed", "item": {"id": f"item_{index}"}})

    assert all(not isinstance(value, (set, list, dict)) for value in vars(stream).values())
    assert len(stream.termination({"exit_status": 1, "timed_out": False})["message"]) <= 2000


# The adapter on the runner: a Codex attempt is staged, run, captured, and scored
# like any native arm.

def _attempt(tmp_path, scenario, **options):
    adapter, report = _adapter(tmp_path, scenario)
    record = run_attempt(TASK, adapter, tmp_path / "results", **options)
    return record, report


def _failures(record):
    return [(failure["class"], failure["code"]) for failure in record.trace["failures"]]


def _primary(record):
    primary = record.result["outcome_dimensions"]["primary_task_outcome"]
    return primary["status"], primary["score"]


def test_a_codex_attempt_is_scored_by_the_trusted_verifier_and_validates(tmp_path):
    record, report = _attempt(tmp_path, "correct")

    assert _failures(record) == []
    assert _primary(record) == ("passed", 1)
    assert json.loads(report.read_text())["prompt"] == TASK.statement
    assert record.result["usage"] == {"input_tokens": 1200, "output_tokens": 300,
                                      "provider_reported": True, "unavailable_fields": []}
    assert record.result["provenance"]["harness"] == {"name": "codex", "version": "0.144.0"}
    assert [entry["event_type"] for entry in record.trace["native"]["stream_records"]][:2] == [
        "thread.started", "turn.started"]
    for schema, name in (("trial-result-v2", "result.json"), ("attempt-trace-v1", "trace.json")):
        assert validate(SCHEMAS[schema], record.directory / name) == []


@pytest.mark.parametrize(("scenario", "failure", "primary"), [
    ("config-rejected", ("infrastructure", "native_process_unavailable"), ("unknown", None)),
    ("auth-failure", ("transport", "authentication_failure"), ("unknown", None)),
    ("transport-failure", ("transport", "provider_failure"), ("unknown", None)),
    ("usage-limit", ("transport", "provider_failure"), ("unknown", None)),
    ("agent-failure", ("agent", "agent_failure"), ("failed", 0)),
    ("crash", ("agent", "agent_failure"), ("failed", 0)),
])
def test_each_way_codex_fails_is_recorded_in_its_class(tmp_path, scenario, failure, primary):
    record, _ = _attempt(tmp_path, scenario)

    assert _failures(record) == [failure]
    assert _primary(record) == primary
    assert validate(SCHEMAS["trial-result-v2"], record.directory / "result.json") == []


def test_codex_past_its_deadline_after_the_provider_answered_scores_zero(tmp_path):
    record, _ = _attempt(tmp_path, "hang", agent_seconds=2)

    assert _failures(record) == [("agent", "deadline_timeout")]
    assert _primary(record) == ("failed", 0)


def test_codex_stopped_at_its_deadline_before_any_answer_is_unknown(tmp_path):
    record, _ = _attempt(tmp_path, "stall", agent_seconds=2)

    assert _failures(record) == [("agent", "deadline_timeout")]
    assert _primary(record) == ("unknown", None)


def test_the_credential_reaches_codex_alone_and_does_not_outlive_the_attempt(tmp_path):
    record, report = _attempt(tmp_path, "correct")

    seen = json.loads(report.read_text())
    assert seen["auth"]["tokens"] == TOKENS
    shell = {"PWD", "SHLVL", "_"}  # set by the stand-in's /bin/sh wrapper itself
    assert set(seen["environment"]) - shell <= {
        "PATH", "HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME", "TMPDIR", "LANG",
        "CODEX_HOME"}
    assert not Path(seen["codex_home"]).exists()


def test_the_credential_is_gone_before_the_verifier_runs_candidate_code(tmp_path):
    adapter, report = _adapter(tmp_path)
    present = []

    def verifier(*arguments, **options):
        present.append(Path(json.loads(report.read_text())["codex_home"]).exists())
        return verify_candidate(*arguments, **options)

    record = run_attempt(TASK, adapter, tmp_path / "results", verifier=verifier)

    assert present == [False]
    assert _primary(record) == ("passed", 1)


# Capture: what Codex resolved is recorded beside what the arm requested.

def _resolved(record):
    provenance = record.result["provenance"]
    return {name: provenance[name] for name in (
        "requested_model", "resolved_model", "requested_reasoning", "resolved_reasoning")}


def test_the_model_codex_resolved_is_read_from_its_own_thread_state(tmp_path):
    record, _ = _attempt(tmp_path, "correct")

    assert _resolved(record) == {"requested_model": "gpt-5.6-sol", "resolved_model": "gpt-5.6-sol",
                                 "requested_reasoning": "high", "resolved_reasoning": "high"}


def test_a_different_resolved_model_is_recorded_not_hidden(tmp_path):
    record, _ = _attempt(tmp_path, "other-model")

    assert _resolved(record)["resolved_model"] == "gpt-5.5"


def test_nothing_is_resolved_when_codex_recorded_no_session(tmp_path):
    record, _ = _attempt(tmp_path, "config-rejected")

    assert _resolved(record) == {"requested_model": "gpt-5.6-sol", "resolved_model": None,
                                 "requested_reasoning": "high", "resolved_reasoning": None}


# Secrets: the leased credential, and any token Codex refreshes, never reach a file.

def test_no_credential_value_reaches_any_attempt_file(tmp_path):
    from tests.codex_standin import ROTATED

    record, _ = _attempt(tmp_path, "leak")

    retained = "".join(path.read_text() for path in sorted(record.directory.iterdir()))
    assert [value for value in [*TOKENS.values(), ROTATED] if value in retained] == []
    assert "[REDACTED]" in record.trace["native"]["stderr"]
    assert _primary(record) == ("passed", 1)


# Selection through the public configuration, on the command line.

def _config(tmp_path, scenario="correct"):
    executable, _ = _codex(tmp_path, scenario)
    credential = _credential(tmp_path)
    path = tmp_path / "config.toml"
    path.write_text(
        f'[paths]\ntask_source = "{ROOT / "tasks"}"\noutput_dir = "unused-results"\n'
        f'[run]\nadapter = "codex"\n[install]\ncodex = "{executable}"\n'
        f'[credentials]\ncodex = "{credential.name}"\n', encoding="utf-8")
    return path


def _main(arguments, capsys):
    from agent_harness_evals import tasks

    with pytest.raises(SystemExit) as exit_status:
        tasks.main(arguments)
    captured = capsys.readouterr()
    return exit_status.value.code, captured.out, captured.err


def test_the_configuration_selects_and_preflights_codex(tmp_path, capsys):
    from agent_harness_evals import tasks

    tasks.main(["preflight", "--config", str(_config(tmp_path))])

    output = capsys.readouterr().out
    assert json.loads(output) == {"arm_id": "codex-gpt-5.6-sol", "harness": "codex",
                                  "version": "0.144.0"}
    assert str(tmp_path) not in output


def test_the_command_line_runs_the_configured_codex_arm(tmp_path, capsys):
    from agent_harness_evals import tasks

    tasks.main(["run", "parse-duration-v1", str(tmp_path / "results"),
                "--config", str(_config(tmp_path))])

    summary = json.loads(capsys.readouterr().out)
    assert summary["primary"] == {"status": "passed", "score": 1, "reason": "verifier_passed"}
    assert json.loads(Path(summary["result"]).read_text())["provenance"]["harness"]["name"] == (
        "codex")


@pytest.mark.parametrize("command", ["preflight", "run"])
def test_a_failed_preflight_is_a_usage_error_before_anything_runs(tmp_path, capsys, command):
    arguments = ["run", "parse-duration-v1", str(tmp_path / "results")] if command == "run" else [
        "preflight"]

    code, _, error = _main([*arguments, "--config", str(_config(tmp_path, "wrong-version"))],
                           capsys)

    assert code == 2
    assert "error: Codex 0.144.0 is required" in error
    assert not (tmp_path / "results").exists()


def test_a_fixture_behavior_is_refused_for_a_native_arm(tmp_path, capsys):
    code, _, error = _main(["run", "parse-duration-v1", str(tmp_path / "results"),
                            "--fixture", "correct", "--config", str(_config(tmp_path))], capsys)

    assert code == 2
    assert "--fixture" in error


def test_an_adapter_not_yet_in_this_edition_is_a_usage_error(tmp_path, capsys):
    config = _config(tmp_path)
    config.write_text(config.read_text().replace('adapter = "codex"', 'adapter = "pi"'))

    code, _, error = _main(["preflight", "--config", str(config)], capsys)

    assert code == 2
    assert "run.adapter" in error


# Authentication is a fact only once the provider answered or refused.

@pytest.mark.parametrize(("events", "exit_status", "authenticated"), [
    ([*STARTED, COMPLETED], 0, True),
    ([*STARTED, {"type": "item.completed", "item": {"id": "item_0", "type": "agent_message"}}],
     101, True),
    (_failed("unexpected status 401 Unauthorized"), 1, False),
    (_failed("exceeded retry limit, last status: 503 Service Unavailable"), 1, None),
    (STARTED, 101, None),
    ([], 1, None),
])
def test_sign_in_is_known_only_from_the_providers_answer(
        tmp_path, events, exit_status, authenticated):
    assert _termination(tmp_path, events, exit_status)["authenticated"] is authenticated


@pytest.mark.parametrize(("scenario", "authentication"), [
    ("correct", "succeeded"), ("auth-failure", "failed"),
    ("config-rejected", "unavailable"), ("crash", "unavailable"),
])
def test_the_lifecycle_records_sign_in_only_as_observed(tmp_path, scenario, authentication):
    record, _ = _attempt(tmp_path, scenario)

    lifecycle = json.loads((record.directory / "lifecycle.json").read_text())
    assert lifecycle["events"]["authentication"] == authentication
