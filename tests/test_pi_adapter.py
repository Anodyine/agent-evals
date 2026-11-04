"""The Pi native adapter, driven by a deterministic stand-in for the pi executable.

No test calls a model or provider: `pi_standin.py` plays Pi 0.85.0's version
line and JSON events from a named scenario. Most tests run it through the
pass-through stand-in for `bwrap` from `bwrap_helpers`; the tests at the end
that check the sandbox itself use the host's bubblewrap, and are skipped
without it.
"""

import json
import os
import stat
import sys
import threading
import time
from pathlib import Path

import pytest

from agent_harness_evals import bubblewrap
from agent_harness_evals.attempt import PreflightError, run_attempt
from agent_harness_evals import pi_adapter
from agent_harness_evals.pi_adapter import ENTRY_LIMIT_BYTES, PI_VERSION, preflight_pi
from agent_harness_evals.task_source import load_task
from agent_harness_evals.task_verifier import verify_candidate
from scripts.validate_json import SCHEMAS, validate
from tests.bwrap_helpers import (  # noqa: F401  (outside_tmp is a fixture)
    BWRAP,
    _bwrap,
    _executable,
    _running_with,
    needs_bwrap,
    outside_tmp,
)

ROOT = Path(__file__).resolve().parents[1]
TASK = load_task(ROOT / "tasks", "parse-duration-v1")
STANDIN = Path(__file__).with_name("pi_standin.py")
# Values no secret-shaped pattern matches: only the adapter's lease redacts them.
SIGN_IN = {"type": "oauth", "access": "standin-access-token-0345-bbbbbbbb",
           "refresh": "standin-refresh-token-0345-cccccccc",
           "accountId": "standin-account-0345-dddddddd"}
SECRETS = {SIGN_IN["access"], SIGN_IN["refresh"], SIGN_IN["accountId"]}


def _pi(tmp_path, scenario="correct"):
    """An executable `pi` that runs the stand-in; returns it and its report path."""
    directory = tmp_path / f"bin-{scenario}"
    directory.mkdir(exist_ok=True)
    report = tmp_path / f"report-{scenario}.json"
    return _executable(directory / "pi", sys.executable, "-I", str(STANDIN), scenario,
                       str(report)), report


def _credential(tmp_path, expires_in=3600, **changes):
    record = {**SIGN_IN, "expires": round((time.time() + expires_in) * 1000), **changes}
    document = {"openai-codex": {key: value for key, value in record.items()
                                 if value is not ...}}
    path = tmp_path / "auth.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    path.chmod(0o600)
    return path


def _preflight(tmp_path, scenario="correct", credential=None, sandbox=None):
    executable, report = _pi(tmp_path, scenario)
    adapter = preflight_pi(executable, credential or _credential(tmp_path),
                           sandbox=sandbox or _bwrap(tmp_path))
    return adapter, report


# Preflight: the pinned version probe in the sandbox, and the credential check.

def test_preflight_probes_the_pinned_version_in_the_sandbox_without_host_state(
        tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-" + "inherited" * 3)
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(tmp_path / "host-pi"))
    adapter, report = _preflight(tmp_path)

    assert PI_VERSION == "0.85.0"
    assert adapter.arm()["version"] == PI_VERSION
    environment = json.loads(report.read_text())["environment"]
    assert "OPENAI_API_KEY" not in environment
    assert Path(environment["HOME"]) != Path.home()
    assert not Path(environment["HOME"]).exists()
    assert Path(environment["PI_CODING_AGENT_DIR"]).is_relative_to(environment["HOME"])
    probe = (tmp_path / "bwrap.log").read_text().splitlines()
    assert len(probe) == 1 and probe[0].endswith(f"-- {adapter.executable} --version")


@pytest.mark.parametrize(("scenario", "message"), [
    ("wrong-version", r"Pi 0\.85\.0 is required; this pi is another version"),
    ("garbled-version", r"unrecognized version; Pi 0\.85\.0 is required"),
    ("version-fails", r"Pi version probe in its sandbox exited with status 3"),
])
def test_any_other_pi_fails_preflight(tmp_path, scenario, message):
    with pytest.raises(PreflightError, match=message) as error:
        _preflight(tmp_path, scenario)

    assert str(tmp_path) not in str(error.value)


def test_pi_and_bwrap_are_found_on_the_search_path_without_install_paths(
        tmp_path, monkeypatch):
    executable, _ = _pi(tmp_path)
    sandbox = _bwrap(tmp_path)
    monkeypatch.setenv("PATH", f"{executable.parent}:{sandbox.parent}")

    adapter = preflight_pi(None, _credential(tmp_path))

    assert (adapter.executable, adapter.sandbox) == (executable, sandbox)


def test_a_missing_pi_fails_preflight(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(_bwrap(tmp_path).parent))

    with pytest.raises(PreflightError, match="install.pi"):
        preflight_pi(None, _credential(tmp_path))


def test_a_missing_bubblewrap_fails_preflight(tmp_path, monkeypatch):
    executable, _ = _pi(tmp_path)
    monkeypatch.setenv("PATH", str(tmp_path))

    with pytest.raises(PreflightError, match="bwrap"):
        preflight_pi(executable, _credential(tmp_path))


def test_a_pi_arm_needs_a_credential(tmp_path):
    executable, _ = _pi(tmp_path)

    with pytest.raises(PreflightError, match="credentials.pi"):
        preflight_pi(executable, None, sandbox=_bwrap(tmp_path))


@pytest.mark.parametrize("changes", [
    {"type": "api_key"},
    {"access": ""},
    {"access": ...},
    {"refresh": ...},
    {"refresh": 3},
    {"expires": "tomorrow"},
    {"expires": True},
])
def test_only_chatgpt_sign_ins_pass_preflight(tmp_path, changes):
    with pytest.raises(PreflightError, match="credentials.pi") as error:
        _preflight(tmp_path, credential=_credential(tmp_path, **changes))

    assert not any(secret in str(error.value) for secret in SECRETS)


@pytest.mark.parametrize("document", [
    {},
    {"openai": {**SIGN_IN, "expires": 1}},
    {"openai-codex": "signed in"},
    ["openai-codex"],
])
def test_a_credential_without_a_chatgpt_sign_in_for_openai_codex_fails_preflight(
        tmp_path, document):
    credential = _credential(tmp_path)
    credential.write_text(json.dumps(document), encoding="utf-8")

    with pytest.raises(PreflightError, match="credentials.pi"):
        _preflight(tmp_path, credential=credential)


def test_a_credential_holding_another_sign_in_too_fails_preflight(tmp_path):
    """Pi would use any sign-in it holds, so the file holds the arm's alone."""
    credential = _credential(tmp_path)
    document = json.loads(credential.read_text())
    document["anthropic"] = {"type": "api_key", "key": "standin-other-key-0345-eeeeeeee"}
    credential.write_text(json.dumps(document), encoding="utf-8")

    with pytest.raises(PreflightError, match="credentials.pi must hold only") as error:
        _preflight(tmp_path, credential=credential)

    assert "standin-other-key" not in str(error.value)


def test_an_expired_sign_in_fails_preflight(tmp_path):
    with pytest.raises(PreflightError, match="credentials.pi.*expired"):
        _preflight(tmp_path, credential=_credential(tmp_path, expires_in=-60))


def test_a_credential_that_is_not_json_fails_preflight_without_echoing_it(tmp_path):
    credential = _credential(tmp_path)
    credential.write_text(SIGN_IN["access"], encoding="utf-8")

    with pytest.raises(PreflightError, match="credentials.pi") as error:
        _preflight(tmp_path, credential=credential)

    assert SIGN_IN["access"] not in str(error.value)


def test_preflight_leases_every_value_of_the_sign_in_as_a_secret(tmp_path):
    adapter, _ = _preflight(tmp_path)

    assert adapter.secrets == SECRETS


# Command construction and request translation.

def test_the_command_runs_pi_in_bubblewrap_with_only_its_workspace_and_home_writable(
        tmp_path, monkeypatch):
    adapter, _ = _preflight(tmp_path)
    workspace, home = tmp_path / "workspace", tmp_path / "home"
    (tmp_path / "resolv.conf").write_text("nameserver 192.0.2.53\n")
    monkeypatch.setattr(bubblewrap, "RESOLVER", tmp_path / "resolv.conf")
    monkeypatch.setenv("PATH", os.pathsep.join(["/usr/local/bin", "/usr/bin", "/bin"]))

    assert adapter.command(TASK, workspace, home) == [
        str(adapter.sandbox), "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc",
        "--tmpfs", "/tmp", "--tmpfs", "/run", "--bind", str(workspace), str(workspace),
        "--bind", str(home), str(home),
        "--unshare-pid", "--die-with-parent", "--new-session", "--chdir", str(workspace), "--",
        str(adapter.executable), "--provider", "openai-codex", "--model", "gpt-5.6-sol",
        "--thinking", "high", "--mode", "json", "--print",
        "--session-dir", str(home / ".pi" / "sessions"),
        "--no-extensions", "--no-skills", "--no-prompt-templates", "--no-themes",
        "--tools", "read,bash,edit,write,grep,find,ls", "--offline"]


def _home(tmp_path):
    home = tmp_path / "home"
    for directory in (home, home / ".config", home / ".cache", home / ".local" / "share",
                      home / "tmp"):
        directory.mkdir(mode=0o700, parents=True)
    return home


def test_pi_keeps_its_state_in_a_private_directory_of_the_attempts_home(tmp_path):
    adapter, _ = _preflight(tmp_path)
    home = _home(tmp_path)

    environment = adapter.environment(home)

    agent_dir = home / ".pi" / "agent"
    assert environment == {"PI_CODING_AGENT_DIR": str(agent_dir)}
    assert stat.S_IMODE(agent_dir.stat().st_mode) == 0o700


def test_the_attempt_gets_the_chatgpt_sign_in_alone_and_cannot_refresh_it(tmp_path):
    """Refreshing would rotate the user's refresh token and leave their own copy unusable."""
    adapter, _ = _preflight(tmp_path)
    home = _home(tmp_path)

    adapter.environment(home)

    leased = home / ".pi" / "agent" / "auth.json"
    expires = json.loads((tmp_path / "auth.json").read_text())["openai-codex"]["expires"]
    assert json.loads(leased.read_text()) == {"openai-codex": {
        **SIGN_IN, "refresh": "", "expires": expires}}
    assert stat.S_IMODE(leased.stat().st_mode) == 0o600


# Event parsing and failure classification, from Pi's JSON events.

USAGE = {"input": 600, "output": 150, "cacheRead": 400, "cacheWrite": 100, "reasoning": 50,
         "totalTokens": 1250}


def _event(kind, **fields):
    return {"type": kind, **fields}


def _assistant(stop="stop", usage=None, **fields):
    return _event("message_end", message={
        "role": "assistant", "content": [{"type": "text", "text": "Done."}],
        "api": "openai-codex-responses", "provider": "openai-codex", "model": "gpt-5.6-sol",
        "usage": USAGE if usage is None else usage, "stopReason": stop, **fields})


def _failed(text):
    return _assistant("error", usage=dict.fromkeys(USAGE, 0), errorMessage=text)


SESSION = _event("session", version=3, id="00000000-0000-7000-8000-000000000345")
USER = _event("message_end", message={"role": "user", "content": [{"type": "text",
                                                                    "text": "Fix it."}]})
STARTED = [SESSION, _event("agent_start"), USER]
ANSWERED = [*STARTED, _assistant("toolUse")]
SETTLED = [_event("agent_end", messages=[]), _event("agent_settled")]
COMPLETED = [*ANSWERED, _assistant(), *SETTLED]


def _termination(tmp_path, events, exit_status):
    adapter, _ = _preflight(tmp_path)
    stream = adapter.stream(tmp_path / "home")
    for event in events:
        stream.observe(event)
    return stream.termination({"exit_status": exit_status, "timed_out": False})


def test_a_settled_run_whose_last_round_stopped_is_a_completed_agent_with_its_usage(tmp_path):
    termination = _termination(tmp_path, COMPLETED, 0)

    assert termination["reason"] == "completed"
    assert termination["authenticated"] is True
    assert termination["message"] is None
    # Both rounds' input with the cached tokens read and written; output with reasoning.
    assert termination["usage"] == {"input_tokens": 2200, "output_tokens": 300,
                                    "provider_reported": True, "unavailable_fields": []}


@pytest.mark.parametrize("text", [
    "Provided authentication token is expired. Please try signing in again.",
    "OAuth refresh failed for openai-codex: OpenAI Codex token refresh error: fetch failed",
    "Your access token could not be verified",
    "401 Unauthorized",
    "No API key found for openai-codex.",
])
def test_a_rejected_sign_in_is_an_authentication_failure(tmp_path, text):
    termination = _termination(tmp_path, [*STARTED, _failed(text), *SETTLED], 0)

    assert termination["reason"] == "authentication_failure"
    assert termination["authenticated"] is False
    assert termination["message"] == text


def test_a_sign_in_that_expires_after_the_provider_answered_is_an_authentication_failure(
        tmp_path):
    events = [*ANSWERED, _failed("Provided authentication token is expired."), *SETTLED]

    termination = _termination(tmp_path, events, 0)

    assert termination["reason"] == "authentication_failure"
    assert termination["authenticated"] is False


@pytest.mark.parametrize("text", [
    "You have hit your ChatGPT usage limit (pro plan). Try again in ~42 min.",
    "fetch failed",
    "WebSocket error",
    "Rate limit reached for requests",
    "The server is overloaded",
    "503 Service Unavailable",
    "socket hang up",
    "Request timed out",
])
def test_a_provider_exchange_that_fails_is_a_transport_failure(tmp_path, text):
    termination = _termination(tmp_path, [*STARTED, _failed(text), *SETTLED], 0)

    assert termination["reason"] == "provider_failure"
    assert termination["authenticated"] is None
    assert termination["message"] == text


def test_a_failed_round_that_a_retry_recovers_from_is_not_a_failure(tmp_path):
    events = [*STARTED, _failed("fetch failed"),
              _event("auto_retry_start", attempt=1, errorMessage="fetch failed"),
              _assistant("toolUse"), _assistant(), *SETTLED]

    termination = _termination(tmp_path, events, 0)

    assert termination["reason"] == "completed"
    assert termination["message"] is None


@pytest.mark.parametrize(("events", "exit_status"), [
    (COMPLETED, 1),
    (ANSWERED, 0),
    ([*ANSWERED, *SETTLED], 0),
    ([*ANSWERED, _assistant("length"), *SETTLED], 0),
    ([*ANSWERED, _assistant("aborted"), *SETTLED], 0),
    ([*ANSWERED, _assistant(), _event("agent_end", messages=[])], 0),
    ([*COMPLETED, _event("agent_start"), _assistant("toolUse")], 0),
    ([*ANSWERED, _failed("The model returned an invalid tool call"), *SETTLED], 0),
])
def test_a_run_that_ends_without_a_settled_final_answer_is_an_agent_failure(
        tmp_path, events, exit_status):
    termination = _termination(tmp_path, events, exit_status)

    assert termination["reason"] == "agent_failure"
    assert termination["authenticated"] is True


@pytest.mark.parametrize("events", [
    [],
    [SESSION],
    STARTED,
    [*STARTED, _failed("Model gpt-5.6-sol is not supported"), *SETTLED],
])
def test_pi_that_never_reaches_the_model_is_an_infrastructure_failure(tmp_path, events):
    termination = _termination(tmp_path, events, 1)

    assert termination["reason"] == "infrastructure_failure"
    assert termination["authenticated"] is None
    assert termination["usage"]["provider_reported"] is False


def test_events_of_unexpected_shape_are_read_as_unavailable(tmp_path):
    events = [*STARTED, _event("message_end", message="hello"),
              _event("message_end", message={"role": "assistant", "stopReason": 3}),
              _assistant(usage={**USAGE, "input": True}), _assistant(usage=[1]), *SETTLED]

    termination = _termination(tmp_path, events, 0)

    assert termination["reason"] == "completed"
    assert termination["usage"] == {"input_tokens": None, "output_tokens": None,
                                    "provider_reported": False,
                                    "unavailable_fields": ["input_tokens", "output_tokens"]}


def test_a_round_without_one_token_bucket_leaves_that_total_unavailable(tmp_path):
    partial = {key: value for key, value in USAGE.items() if key != "cacheRead"}

    termination = _termination(tmp_path, [*ANSWERED, _assistant(usage=partial), *SETTLED], 0)

    assert termination["usage"] == {"input_tokens": None, "output_tokens": 300,
                                    "provider_reported": True,
                                    "unavailable_fields": ["input_tokens"]}


def test_reading_pis_stream_keeps_no_more_than_how_it_ended(tmp_path):
    adapter, _ = _preflight(tmp_path)
    stream = adapter.stream(tmp_path / "home")
    for event in STARTED:
        stream.observe(event)
    for index in range(1000):
        stream.observe(_assistant("toolUse"))
        stream.observe(_failed(f"e{index}" + "e" * 5000))

    assert all(not isinstance(value, (set, list, dict)) for value in vars(stream).values())
    termination = stream.termination({"exit_status": 0, "timed_out": False})
    assert len(termination["message"]) <= 2000


# The adapter on the runner: a Pi attempt is staged, run, captured, and scored
# like any native arm.

def _attempt(tmp_path, scenario, **options):
    adapter, report = _preflight(tmp_path, scenario)
    record = run_attempt(TASK, adapter, tmp_path / "results", **options)
    return record, report


def _failures(record):
    return [(failure["class"], failure["code"]) for failure in record.trace["failures"]]


def _primary(record):
    primary = record.result["outcome_dimensions"]["primary_task_outcome"]
    return primary["status"], primary["score"]


def test_a_pi_attempt_is_scored_by_the_trusted_verifier_and_validates(tmp_path):
    record, report = _attempt(tmp_path, "correct")

    assert _failures(record) == []
    assert _primary(record) == ("passed", 1)
    seen = json.loads(report.read_text())
    assert seen["prompt"] == TASK.statement
    assert record.result["usage"] == {"input_tokens": 2000, "output_tokens": 300,
                                      "provider_reported": True, "unavailable_fields": []}
    assert record.result["provenance"]["harness"] == {"name": "pi", "version": "0.85.0"}
    assert record.trace["native"]["stream_records"][0]["event_type"] == "session"
    for schema, name in (("trial-result-v2", "result.json"), ("attempt-trace-v1", "trace.json")):
        assert validate(SCHEMAS[schema], record.directory / name) == []


@pytest.mark.parametrize(("scenario", "failure", "primary"), [
    ("config-rejected", ("infrastructure", "native_process_unavailable"), ("unknown", None)),
    ("auth-failure", ("transport", "authentication_failure"), ("unknown", None)),
    ("refresh-failure", ("transport", "authentication_failure"), ("unknown", None)),
    ("answered-then-expired", ("transport", "authentication_failure"), ("unknown", None)),
    ("transport-failure", ("transport", "provider_failure"), ("unknown", None)),
    ("usage-limit", ("transport", "provider_failure"), ("unknown", None)),
    ("length", ("agent", "agent_failure"), ("failed", 0)),
    ("crash", ("agent", "agent_failure"), ("failed", 0)),
])
def test_each_way_pi_fails_is_recorded_in_its_class(tmp_path, scenario, failure, primary):
    record, _ = _attempt(tmp_path, scenario)

    assert _failures(record) == [failure]
    assert _primary(record) == primary
    assert validate(SCHEMAS["trial-result-v2"], record.directory / "result.json") == []


def test_pi_past_its_deadline_after_the_provider_answered_scores_zero(tmp_path):
    record, _ = _attempt(tmp_path, "hang", agent_seconds=2)

    assert _failures(record) == [("agent", "deadline_timeout")]
    assert _primary(record) == ("failed", 0)


def test_pi_stopped_at_its_deadline_before_any_answer_is_unknown(tmp_path):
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


def test_the_sign_in_reaches_pi_alone_and_does_not_outlive_the_attempt(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-" + "inherited" * 3)
    adapter, report = _preflight(tmp_path)

    run_attempt(TASK, adapter, tmp_path / "results")

    seen = json.loads(report.read_text())
    assert seen["credential"] == {"openai-codex": {
        **json.loads((tmp_path / "auth.json").read_text())["openai-codex"], "refresh": ""}}
    shell = {"PWD", "SHLVL", "_"}  # set by the stand-in's /bin/sh wrapper itself
    runner = {"PATH", "HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME", "TMPDIR",
              "LANG"}
    assert set(seen["environment"]) - shell == runner | {"PI_CODING_AGENT_DIR"}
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


# Capture: what Pi resolved is recorded beside what the arm requested.

def _resolved(record):
    provenance = record.result["provenance"]
    return {name: provenance[name] for name in (
        "requested_model", "resolved_model", "requested_reasoning", "resolved_reasoning")}


def test_the_model_and_thinking_level_pi_resolved_are_read_from_its_session_file(tmp_path):
    record, _ = _attempt(tmp_path, "correct")

    assert _resolved(record) == {"requested_model": "gpt-5.6-sol",
                                 "resolved_model": "gpt-5.6-sol",
                                 "requested_reasoning": "high", "resolved_reasoning": "high"}


def test_a_different_resolved_model_is_recorded_not_hidden(tmp_path):
    record, _ = _attempt(tmp_path, "other-model")

    assert _resolved(record)["resolved_model"] == "gpt-5.5"


@pytest.mark.parametrize("scenario", ["mixed-models", "no-session", "config-rejected"])
def test_nothing_is_resolved_without_one_model_for_the_whole_session(tmp_path, scenario):
    record, _ = _attempt(tmp_path, scenario)

    assert _resolved(record)["resolved_model"] is None


def _session_file(home, *entries):
    directory = home / ".pi" / "sessions"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "2000-01-01T00-00-00-000Z_session.jsonl"
    path.write_bytes(b"".join(entries))
    return path


@pytest.mark.parametrize("entries", [
    [b"not json\n"],
    [b'{"type": "model_change", "provider": "openai-codex", "modelId": 3}\n'],
    [b'{"type": "model_change", "provider": "anthropic", "modelId": "gpt-5.6-sol"}\n',
     b'{"type": "model_change", "provider": "openai-codex", "modelId": "gpt-5.6-sol"}\n'],
    [b'{"type": "thinking_level_change", "thinkingLevel": ["high"]}\n'],
])
def test_a_session_file_that_names_no_single_model_resolves_nothing(tmp_path, entries):
    adapter, _ = _preflight(tmp_path)
    home = _home(tmp_path)
    _session_file(home, *entries)

    resolved = adapter.stream(home).termination({"exit_status": 0})["resolved"]

    assert resolved["model"] is None


def test_a_session_line_too_long_to_be_an_entry_is_skipped_whole(tmp_path):
    """A long line, such as a message quoting an entry, is read in bounded pieces and ignored."""
    adapter, _ = _preflight(tmp_path)
    home = _home(tmp_path)
    quoted = b'{"type": "model_change", "provider": "openai-codex", "modelId": "gpt-5.5"}'
    long_line = (b'{"type": "message", "text": "' + b"x" * ENTRY_LIMIT_BYTES
                 + quoted.replace(b'"', b"'") + b" " + quoted + b'"}\n')
    _session_file(
        home, long_line,
        b'{"type": "model_change", "provider": "openai-codex", "modelId": "gpt-5.6-sol"}\n',
        b'{"type": "thinking_level_change", "thinkingLevel": "high"}\n')

    resolved = adapter.stream(home).termination({"exit_status": 0})["resolved"]

    assert resolved == {"model": "gpt-5.6-sol", "reasoning": "high"}


def test_a_session_file_past_its_size_limit_resolves_nothing(tmp_path, monkeypatch):
    adapter, _ = _preflight(tmp_path)
    home = _home(tmp_path)
    entry = b'{"type": "model_change", "provider": "openai-codex", "modelId": "gpt-5.6-sol"}\n'
    _session_file(home, entry, b'{"type": "message"}\n' * 100)
    monkeypatch.setattr(pi_adapter, "SESSION_LIMIT_BYTES", 1000)

    resolved = adapter.stream(home).termination({"exit_status": 0})["resolved"]

    assert resolved == {"model": None, "reasoning": None}


def test_a_sign_in_past_its_size_limit_yields_no_secrets(tmp_path, monkeypatch):
    adapter, _ = _preflight(tmp_path)
    home = _home(tmp_path)
    adapter.environment(home)
    monkeypatch.setattr(pi_adapter, "SIGN_IN_LIMIT_BYTES", 10)

    assert adapter.stream(home).held_secrets() == frozenset()


def _promptly(work, seconds=10):
    """``work()``'s result, failing if it has not returned within ``seconds``."""
    outcome = []
    thread = threading.Thread(target=lambda: outcome.append(work()), daemon=True)
    thread.start()
    thread.join(seconds)
    assert not thread.is_alive(), "the read never returned"
    return outcome[0]


def _replaced(path, kind):
    """Leave at ``path`` what an agent could: a pipe no one writes, or a link to an endless device."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if kind == "pipe":
        os.mkfifo(path)
    else:
        path.symlink_to("/dev/zero")


@pytest.mark.parametrize("kind", ["pipe", "device"])
def test_a_session_file_replaced_with_a_pipe_or_device_resolves_nothing_promptly(tmp_path, kind):
    adapter, _ = _preflight(tmp_path)
    home = _home(tmp_path)
    _replaced(home / ".pi" / "sessions" / "session.jsonl", kind)

    termination = _promptly(lambda: adapter.stream(home).termination({"exit_status": 0}))

    assert termination["resolved"] == {"model": None, "reasoning": None}


@pytest.mark.parametrize("kind", ["pipe", "device"])
def test_a_sign_in_replaced_with_a_pipe_or_device_is_read_promptly(tmp_path, kind):
    adapter, _ = _preflight(tmp_path)
    home = _home(tmp_path)
    _replaced(home / ".pi" / "agent" / "auth.json", kind)

    assert _promptly(lambda: adapter.stream(home).held_secrets()) == frozenset()


def test_two_session_files_resolve_nothing(tmp_path):
    adapter, _ = _preflight(tmp_path)
    home = _home(tmp_path)
    entry = b'{"type": "model_change", "provider": "openai-codex", "modelId": "gpt-5.6-sol"}\n'
    _session_file(home, entry).rename(home / ".pi" / "sessions" / "first.jsonl")
    _session_file(home, entry)

    resolved = adapter.stream(home).termination({"exit_status": 0})["resolved"]

    assert resolved == {"model": None, "reasoning": None}


# Secrets: the leased sign-in, and any token Pi holds at exit, never reach a file.

def test_no_credential_value_reaches_any_attempt_file(tmp_path):
    from tests.pi_standin import ROTATED

    record, _ = _attempt(tmp_path, "leak")

    retained = "".join(path.read_text() for path in sorted(record.directory.iterdir()))
    assert [value for value in [*SECRETS, ROTATED] if value in retained] == []
    assert "[REDACTED]" in record.trace["native"]["stderr"]
    assert _primary(record) == ("passed", 1)


# Selection through the public configuration, on the command line.

def _config(tmp_path, monkeypatch, scenario="correct"):
    """A configuration selecting Pi, with the stand-in bwrap first on the search path."""
    executable, _ = _pi(tmp_path, scenario)
    credential = _credential(tmp_path)
    monkeypatch.setenv("PATH", f"{_bwrap(tmp_path).parent}:{os.environ['PATH']}")
    path = tmp_path / "config.toml"
    path.write_text(
        f'[paths]\ntask_source = "{ROOT / "tasks"}"\noutput_dir = "unused-results"\n'
        f'[run]\nadapter = "pi"\n[install]\npi = "{executable}"\n'
        f'[credentials]\npi = "{credential.name}"\n', encoding="utf-8")
    return path


def test_the_configuration_selects_and_preflights_pi(tmp_path, monkeypatch, capsys):
    from agent_harness_evals import tasks

    tasks.main(["preflight", "--config", str(_config(tmp_path, monkeypatch))])

    output = capsys.readouterr().out
    assert json.loads(output) == {"arm_id": "pi-standard", "harness": "pi", "version": "0.85.0"}
    assert str(tmp_path) not in output


def test_the_command_line_runs_the_configured_pi_arm(tmp_path, monkeypatch, capsys):
    from agent_harness_evals import tasks

    tasks.main(["run", "parse-duration-v1", str(tmp_path / "results"),
                "--config", str(_config(tmp_path, monkeypatch))])

    summary = json.loads(capsys.readouterr().out)
    assert summary["primary"] == {"status": "passed", "score": 1, "reason": "verifier_passed"}
    assert json.loads(Path(summary["result"]).read_text())["provenance"]["harness"]["name"] == (
        "pi")


def test_a_failed_pi_preflight_is_a_usage_error_before_anything_runs(
        tmp_path, monkeypatch, capsys):
    from agent_harness_evals import tasks

    with pytest.raises(SystemExit) as exit_status:
        tasks.main(["run", "parse-duration-v1", str(tmp_path / "results"),
                    "--config", str(_config(tmp_path, monkeypatch, "wrong-version"))])

    assert exit_status.value.code == 2
    assert "error: Pi 0.85.0 is required" in capsys.readouterr().err
    assert not (tmp_path / "results").exists()


# The sandbox itself, with the host's bubblewrap.

@needs_bwrap
def test_pi_in_its_sandbox_cannot_write_outside_its_workspace_and_home(outside_tmp):
    adapter, report = _preflight(outside_tmp, "escape", sandbox=BWRAP)

    record = run_attempt(TASK, adapter, outside_tmp / "results")

    assert not report.exists()
    candidate = json.loads((record.directory / "candidate.json").read_text())
    assert "+refused" in candidate["patch"]


@needs_bwrap
def test_the_deadline_stops_pi_in_its_sandbox_and_all_it_started(outside_tmp):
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
