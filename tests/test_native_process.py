"""Native stream recovery against the pinned Inspect exec_remote client.

The fake sandbox answers `inspect-sandbox-tools exec` JSON-RPC requests with
the pinned sandbox-tools server semantics (inspect-ai 0.3.261, sandbox tools
1.2.1): a job is retired as soon as a poll reports its terminal state, and a
later poll or kill of that pid answers `No job found with pid N`. A hung exec
is modelled the way the Docker sandbox's compose layer handles it: the server
has already processed the request, the response is lost, and with
`timeout_retry` the exec is silently re-run.
"""
from __future__ import annotations

import contextlib
import json

import anyio
import pytest
import tenacity

from agent_harness_evals import native_process
from agent_harness_evals.native_process import NativeProcessLost, NativeSandboxFailure, execute_native_stream

PID = 428
SERVER = {"pid": 414, "start_id": "1000"}
JOB = {"pid": PID, "start_id": "2000"}


class SandboxServer:
    """One exec_remote job with a scripted sequence of poll answers."""

    def __init__(self, polls, *, hang_on_poll=None, hang_before_server=False, fail_start=False,
                 stopped=True):
        self.polls = list(polls)
        self.fail_start = fail_start
        self.stopped = stopped
        self.probes = []
        self.hang_on_poll = hang_on_poll
        self.hang_before_server = hang_before_server
        self.poll_count = 0
        self.jobs = {}
        self.calls = []
        self.started = None

    def handle(self, request):
        method, params = request["method"], request["params"]
        self.calls.append(method)
        if method == "exec_remote_start":
            self.started = params
            if self.fail_start:
                raise LookupError("sandbox tools server failed to start")
            self.jobs[PID] = list(self.polls)
            return {"pid": PID}
        if params["pid"] not in self.jobs:
            # _get_job never consults retired jobs.
            raise LookupError(f"No job found with pid {params['pid']}")
        if method == "exec_remote_kill":
            del self.jobs[PID]
            return {"seq": params["ack_seq"], "stdout": "", "stderr": ""}
        answer = self.jobs[PID].pop(0)
        if answer["state"] in ("completed", "killed"):
            del self.jobs[PID]
        return answer


class Sandbox:
    """Fake sandbox: one `exec` is one JSON-RPC call, re-run on timeout like Docker."""

    _tools_user = None

    def __init__(self, server):
        self.server = server
        self.timeout_retry = []

    @contextlib.contextmanager
    def no_events(self):
        yield

    async def exec_remote(self, cmd, options):
        from inspect_ai.util._sandbox.exec_remote import exec_remote_streaming
        return await exec_remote_streaming(self, cmd, 0, options)

    def _respond(self, request):
        try:
            result = {"jsonrpc": "2.0", "id": request["id"], "result": self.server.handle(request)}
        except LookupError as error:
            result = {"jsonrpc": "2.0", "id": request["id"],
                      "error": {"code": -32099, "message": str(error)}}
        return json.dumps(result)

    async def exec(self, cmd, input=None, env=None, timeout=None, timeout_retry=True,
                   user=None, concurrency=True, **_):
        from inspect_ai.util import ExecResult
        if cmd[:3] == ["python", "-I", "-c"]:
            # The in-container probe runs over docker exec, not the tools server.
            assert cmd[3] == native_process.PROBE_SOURCE and timeout_retry is False
            self.server.probes.append(cmd[4:])
            answer = {"server": SERVER, "job": JOB} if cmd[4] == "identify" else {
                "server": {"original": {"pid": 414, "alive": False}, "replaced": True},
                "stop": {"epoch": 2000, "signalled": 3, "remaining": [], "confirmed": self.server.stopped}}
            return ExecResult(success=True, returncode=0, stdout=json.dumps(answer), stderr="")
        request = json.loads(input)
        hang = False
        if request["method"] == "exec_remote_poll":
            self.server.poll_count += 1
            self.timeout_retry.append(timeout_retry)
            hang = self.server.poll_count == self.server.hang_on_poll
        if hang:
            if not self.server.hang_before_server:
                # The server answered; the hung exec loses that answer.
                self._respond(request)
            if not timeout_retry:
                raise TimeoutError("Command timed out before completing.")
            # docker compose re-runs the same exec after a TimeoutError.
        return ExecResult(success=True, returncode=0, stdout=self._respond(request), stderr="")


def poll(seq, stdout="", state="running", exit_code=None):
    return {"state": state, "exit_code": exit_code, "seq": seq, "stdout": stdout, "stderr": ""}


@pytest.fixture(autouse=True)
def instant_retries(monkeypatch):
    from inspect_ai.util._sandbox import exec_remote
    monkeypatch.setattr(exec_remote, "wait_exponential_jitter", lambda **_: tenacity.wait_none())
    monkeypatch.setattr(native_process, "POLL_RECOVERY_WAIT_SECONDS", 0)


def run(server, capture):
    async def exercise():
        return await execute_native_stream(
            Sandbox(server), ["codex", "exec"], prompt="solve", env={}, timeout=60, capture=capture)
    return anyio.run(exercise)


def test_repeated_final_poll_is_a_lost_native_process_not_a_server_error():
    started = '{"type":"thread.started","thread_id":"t"}\n'
    server = SandboxServer([poll(1, started), poll(2, '{"type":"turn.completed"}\n', "completed", 0)],
                           hang_on_poll=2)
    capture = {}
    with pytest.raises(NativeProcessLost) as raised:
        run(server, capture)
    assert raised.value.code == "native_process_lost"
    assert capture["stdout"] == started
    assert capture["stream_records"] == [{"batch": 1, "arrived_ms": capture["stream_records"][0]["arrived_ms"],
                                          "event_type": "thread.started"}]
    assert capture["stream_completed"] is False
    assert capture["poll_timeouts"] == 1
    assert raised.value.poll_timeouts == 1


def test_polls_never_ask_the_transport_to_rerun():
    server = SandboxServer([poll(1, "a\n"), poll(2, "b\n", "completed", 0)])
    sandbox = Sandbox(server)
    async def exercise():
        return await execute_native_stream(sandbox, ["codex"], prompt="", env={}, timeout=60)
    result = anyio.run(exercise)
    assert result["exit_status"] == 0 and result["stdout"] == "a\nb\n"
    assert sandbox.timeout_retry == [False, False]


def test_identifying_the_server_never_delays_the_first_poll():
    """Streaming evidence needs the agent's output polled as it arrives, not after a probe."""
    server = SandboxServer([poll(1, "a\n"), poll(2, "b\n", "completed", 0)])
    polled = anyio.Event()
    observed = {}

    class Watched(Sandbox):
        async def exec(self, cmd, **kwargs):
            if cmd[:3] == ["python", "-I", "-c"] and cmd[4] == "identify":
                with anyio.move_on_after(2):
                    await polled.wait()
                observed["polled_first"] = polled.is_set()
            elif kwargs.get("input") and json.loads(kwargs["input"])["method"] == "exec_remote_poll":
                polled.set()
                await anyio.sleep(.05)  # a poll is a real exec, never instantaneous
            return await super().exec(cmd, **kwargs)

    async def exercise():
        return await execute_native_stream(Watched(server), ["codex"], prompt="", env={}, timeout=60)
    result = anyio.run(exercise)
    assert result["stdout"] == "a\nb\n" and result["exit_status"] == 0
    assert observed == {"polled_first": True}


def test_timed_out_running_poll_is_recovered_without_losing_output():
    # The hung exec never reached the server, so the re-poll replays from ack_seq.
    server = SandboxServer([poll(1, "a\n"), poll(2, "b\n"), poll(3, "", "completed", 0)],
                           hang_on_poll=2, hang_before_server=True)
    capture = {}
    result = run(server, capture)
    assert result["stdout"] == "a\nb\n"
    assert result["exit_status"] == 0 and result["stream_completed"] is True
    assert capture["poll_timeouts"] == 1


def test_unreachable_sandbox_is_a_lost_native_process_after_bounded_recovery(monkeypatch):
    server = SandboxServer([poll(1, "a\n")] + [poll(n, "") for n in range(2, 10)])
    sandbox = Sandbox(server)
    original = sandbox.exec
    async def always_hang(cmd, input=None, timeout_retry=True, **kwargs):
        if json.loads(input)["method"] == "exec_remote_poll" and server.poll_count >= 1:
            server.poll_count += 1
            raise TimeoutError("Command timed out before completing.")
        return await original(cmd, input=input, timeout_retry=timeout_retry, **kwargs)
    monkeypatch.setattr(sandbox, "exec", always_hang)
    capture = {}
    async def exercise():
        return await execute_native_stream(sandbox, ["codex"], prompt="", env={}, timeout=60, capture=capture)
    with pytest.raises(NativeProcessLost):
        anyio.run(exercise)
    assert capture["stdout"] == "a\n"
    assert capture["poll_timeouts"] == native_process.POLL_RECOVERY_ATTEMPTS + 1


# The probe finds the server's state directory itself, as Inspect does.
STOP_LOST_JOB = ["stop", "--job", "428", "--job-start", "2000",
                 "--original-server", "414", "--original-server-start", "1000"]


def test_a_lost_process_is_stopped_and_its_server_state_kept_before_raising():
    server = SandboxServer([poll(1, "a\n"), poll(2, "", "completed", 0)], hang_on_poll=2)
    capture = {}
    with pytest.raises(NativeProcessLost) as raised:
        run(server, capture)
    assert server.probes == [["identify", "--job", "428"], STOP_LOST_JOB]
    assert raised.value.stopped is True
    assert capture["sandbox_failure"] == {
        "code": "native_process_lost", "phase": "stream", "message": str(raised.value),
        "server_at_start": {"server": SERVER, "job": JOB},
        "server": {"original": {"pid": 414, "alive": False}, "replaced": True},
        "stop": {"epoch": 2000, "signalled": 3, "remaining": [], "confirmed": True}}
    # The stopped job is not killed again through the unreliable server.
    assert "exec_remote_kill" not in server.calls


def test_any_other_stream_error_is_a_recorded_sandbox_failure():
    class Broken(SandboxServer):
        def handle(self, request):
            if request["method"] == "exec_remote_poll" and self.poll_count > 1:
                raise LookupError("sandbox tools crashed")
            return super().handle(request)
    capture = {}
    with pytest.raises(NativeSandboxFailure) as raised:
        run(Broken([poll(1, "a\n"), poll(2, "")]), capture)
    assert not isinstance(raised.value, NativeProcessLost)
    assert raised.value.code == "native_sandbox_failed"
    assert raised.value.phase == "stream"
    assert "sandbox tools crashed" in str(raised.value)
    assert capture["stdout"] == "a\n"
    assert capture["sandbox_failure"]["stop"]["confirmed"] is True


def test_a_start_error_is_a_recorded_sandbox_failure():
    server = SandboxServer([], fail_start=True)
    capture = {}
    with pytest.raises(NativeSandboxFailure) as raised:
        run(server, capture)
    assert raised.value.code == "native_sandbox_failed" and raised.value.phase == "start"
    # No job pid is known: the probe stops whatever job the server started.
    assert server.probes == [["stop"]]
    assert capture["stdout"] == "" and capture["stream_completed"] is False
    assert capture["sandbox_failure"]["phase"] == "start"


def test_an_unconfirmed_stop_is_carried_on_the_failure():
    server = SandboxServer([poll(1, "a\n"), poll(2, "", "completed", 0)], hang_on_poll=2, stopped=False)
    with pytest.raises(NativeProcessLost) as raised:
        run(server, {})
    assert raised.value.stopped is False


def test_an_unanswered_probe_is_recorded_and_the_stop_is_unconfirmed():
    class Silent(Sandbox):
        async def exec(self, cmd, **kwargs):
            if cmd[:3] == ["python", "-I", "-c"]:
                raise TimeoutError("Command timed out before completing.")
            return await super().exec(cmd, **kwargs)
    server = SandboxServer([poll(1, "a\n"), poll(2, "", "completed", 0)], hang_on_poll=2)
    capture = {}
    async def exercise():
        return await execute_native_stream(
            Silent(server), ["codex"], prompt="", env={}, timeout=60, capture=capture)
    with pytest.raises(NativeProcessLost) as raised:
        anyio.run(exercise)
    assert raised.value.stopped is False
    assert capture["sandbox_failure"]["server_at_start"] == {"error": "TimeoutError"}
    assert capture["sandbox_failure"]["stop"] == {"error": "TimeoutError"}


def test_a_native_process_runs_as_the_requested_user_with_the_callers_home():
    # The sandbox-tools server replaces HOME with the passwd home when it switches users.
    server = SandboxServer([poll(1, "", "completed", 0)])
    async def exercise():
        return await execute_native_stream(Sandbox(server), ["codex", "exec"], prompt="", timeout=60,
                                           env={"HOME": "/tmp/harness-home", "CODEX_HOME": "/tmp/c"},
                                           user="agent")
    assert anyio.run(exercise)["exit_status"] == 0
    assert server.started["user"] == "agent"
    assert server.started["command"] == "/usr/bin/env HOME=/tmp/harness-home codex exec"
    assert server.started["env"] == {"HOME": "/tmp/harness-home", "CODEX_HOME": "/tmp/c"}


def test_without_a_user_the_native_process_is_unchanged():
    server = SandboxServer([poll(1, "", "completed", 0)])
    async def exercise():
        return await execute_native_stream(Sandbox(server), ["codex", "exec"], prompt="", timeout=60,
                                           env={"HOME": "/tmp/harness-home"})
    anyio.run(exercise)
    assert "user" not in server.started
    assert server.started["command"] == "codex exec"
