from __future__ import annotations

import json
import re
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import anyio
from inspect_ai.util import ExecCompleted, ExecRemoteStreamingOptions, ExecStderr, ExecStdout

# Inspect's sandbox server retires an exec_remote job as soon as a poll reports
# its terminal state, so a poll is never re-run by the sandbox transport: a lost
# final answer would come back as "No job found". A timed-out poll is re-issued
# here instead, with the same ack_seq, which replays unacknowledged output.
POLL_RECOVERY_ATTEMPTS = 2
POLL_RECOVERY_WAIT_SECONDS = 5
_JOB_NOT_FOUND = re.compile(r"No job found with pid \d+")

# The in-container probe runs over a plain sandbox exec, independent of the
# sandbox-tools server it inspects. Its stop waits at most a few seconds.
PROBE_SOURCE = (Path(__file__).with_name("native_sandbox_probe.py")).read_text()
# It finds the server's state directory the way Inspect does, from the
# container's environment: /tmp/sandbox-tools, or /run/sandbox-tools when the
# agent runs as the agent user (ADR 0026).
PROBE_SECONDS = 60


class NativeSandboxFailure(RuntimeError):
    """The sandbox failed under a native process: a recorded infrastructure outcome.

    By the time it is raised, the probe has recorded the sandbox-tools server's
    state and stopped the agent's process tree; `stopped` says whether that stop
    was confirmed.
    """

    code = "native_sandbox_failed"

    def __init__(self, message: str, *, poll_timeouts: int, phase: str = "stream") -> None:
        super().__init__(message)
        self.poll_timeouts = poll_timeouts
        self.phase = phase
        self.sandbox: dict[str, Any] = {}

    @property
    def stopped(self) -> bool:
        return (self.sandbox.get("stop") or {}).get("confirmed") is True

    def record(self) -> dict[str, Any]:
        return {"code": self.code, "phase": self.phase, "message": str(self), **self.sandbox}


class NativeProcessLost(NativeSandboxFailure):
    """The sandbox no longer knows the native process, so its terminal state is unknown."""

    code = "native_process_lost"


SANDBOX_FAILURE_CODES = frozenset({NativeSandboxFailure.code, NativeProcessLost.code})


def native_process_diagnostics(capture: Mapping[str, Any],
                               failure: NativeSandboxFailure | None = None) -> dict[str, Any]:
    """An adapter's `diagnostics.native_process`: poll timeouts and any sandbox failure."""
    diagnostics = {"lost": isinstance(failure, NativeProcessLost), "poll_timeouts": capture.get("poll_timeouts", 0)}
    if failure is not None:
        diagnostics["sandbox_failure"] = failure.record()
    return diagnostics


def sandbox_failure_code(adapter: Mapping[str, Any]) -> str | None:
    """The native sandbox failure an adapter result records, if any."""
    code = (adapter.get("failure") or {}).get("code")
    return code if code in SANDBOX_FAILURE_CODES else None


async def _probe(environment: Any, *args: str) -> dict[str, Any]:
    """Run the in-container probe; an unanswered probe is recorded, never raised."""
    try:
        result = await environment.exec(["python", "-I", "-c", PROBE_SOURCE, *args],
                                        timeout=PROBE_SECONDS, timeout_retry=False)
    except Exception as error:
        return {"error": type(error).__name__}
    if not result.success:
        return {"error": f"probe exited with status {result.returncode}"}
    try:
        answer = json.loads(result.stdout)
    except ValueError:
        return {"error": "probe output was not JSON"}
    return answer if isinstance(answer, dict) else {"error": "probe output was not an object"}


async def _stop_after_failure(environment: Any, failure: NativeSandboxFailure, *, job: int | None,
                              at_start: Mapping[str, Any] | None) -> None:
    """Keep the server's state, then stop the agent, before the failure is raised."""
    args = ["stop"]
    if job is not None:
        args += ["--job", str(job)]
        start = ((at_start or {}).get("job") or {}).get("start_id")
        if isinstance(start, str):
            args += ["--job-start", start]
    server = (at_start or {}).get("server") or {}
    if isinstance(server.get("pid"), int):
        args += ["--original-server", str(server["pid"])]
        if isinstance(server.get("start_id"), str):
            args += ["--original-server-start", server["start_id"]]
    with anyio.CancelScope(shield=True):
        answer = await _probe(environment, *args)
    if at_start is not None:
        failure.sandbox["server_at_start"] = dict(at_start)
    if "error" in answer:
        failure.sandbox.update(stop=answer)
    else:
        failure.sandbox.update(server=answer.get("server"), stop=answer.get("stop"))


async def execute_native_stream(
    environment: Any,
    command: list[str],
    *,
    prompt: str,
    env: dict[str, str],
    timeout: int,
    working_dir: str = "/workspace",
    capture: dict[str, Any] | None = None,
    user: str | None = None,
) -> dict[str, Any]:
    """Execute a native CLI while retaining independently observed stdout arrival batches.

    With `user`, the sandbox-tools server runs the process tree as that user.
    It then sets HOME from the user's passwd entry, so the caller's HOME is
    passed on the command line instead.
    """
    if user is not None and "HOME" in env:
        command = ["/usr/bin/env", f"HOME={env['HOME']}", *command]
    stdout: list[str] = []
    stderr: list[str] = []
    records: list[dict[str, Any]] = []
    pending = ""
    batch = 0
    exit_status: int | None = None
    poll_timeouts = 0
    failure: NativeSandboxFailure | None = None

    def publish() -> None:
        # The caller can persist these through its normal redacted log boundary.
        if capture is not None:
            capture.update(stdout="".join(stdout), stderr="".join(stderr),
                           exit_status=exit_status, stream_records=list(records),
                           stream_completed=exit_status is not None, poll_timeouts=poll_timeouts)
            if failure is not None:
                capture["sandbox_failure"] = failure.record()

    # Inspect may first install/start its sandbox streaming transport. Preserve
    # the native-process timeout boundary rather than timing that setup as work.
    try:
        process = await environment.exec_remote(
            command,
            ExecRemoteStreamingOptions(input=prompt, cwd=working_dir, env=env, user=user, poll_timeout_retry=False),
        )
    except Exception as error:
        # The server may or may not have started the job; the probe stops any it did.
        failure = NativeSandboxFailure(
            f"the sandbox could not start the native process: {type(error).__name__}: {error}",
            poll_timeouts=0, phase="start")
        await _stop_after_failure(environment, failure, job=None, at_start=None)
        publish()
        raise failure from error
    started = time.monotonic()
    # Identify the server that owns the job, so a later failure can tell
    # whether that server was replaced while the agent ran. It runs beside
    # the polls: output must still be polled as it arrives.
    job = getattr(process, "pid", None)
    at_start: dict[str, Any] = {} if isinstance(job, int) else {"error": "no job pid"}

    async def identify() -> None:
        at_start.update(await _probe(environment, "identify",
                                     "--job", str(job)))

    cause: BaseException | None = None
    try:
        async with anyio.create_task_group() as identifying:
            if isinstance(job, int):
                identifying.start_soon(identify)
            try:
                with anyio.move_on_after(timeout) as timeout_scope:
                    events = process.__aiter__()
                    recovering = 0
                    while True:
                        try:
                            event = await events.__anext__()
                        except StopAsyncIteration:
                            break
                        except TimeoutError as error:
                            poll_timeouts += 1
                            recovering += 1
                            if recovering > POLL_RECOVERY_ATTEMPTS:
                                failure, cause = NativeProcessLost(
                                    "the sandbox stopped answering native process polls",
                                    poll_timeouts=poll_timeouts), error
                                break
                            await anyio.sleep(POLL_RECOVERY_WAIT_SECONDS)
                            continue
                        except Exception as error:
                            if isinstance(error, RuntimeError) and _JOB_NOT_FOUND.fullmatch(str(error)):
                                # The server that answered does not own the job: it was
                                # replaced, and the agent may still be running as an orphan.
                                failure = NativeProcessLost(
                                    "the sandbox-tools server no longer knows the native process; "
                                    "it may still be running", poll_timeouts=poll_timeouts)
                            else:
                                failure = NativeSandboxFailure(
                                    f"the sandbox failed while streaming the native process: "
                                    f"{type(error).__name__}: {error}", poll_timeouts=poll_timeouts)
                            cause = error
                            break
                        recovering = 0
                        if isinstance(event, ExecStdout):
                            batch += 1
                            stdout.append(event.data)
                            combined = pending + event.data
                            lines = combined.splitlines(keepends=True)
                            pending = ""
                            if lines and not lines[-1].endswith(("\n", "\r")):
                                pending = lines.pop()
                            for line in lines:
                                try:
                                    parsed = json.loads(line)
                                except json.JSONDecodeError:
                                    continue
                                if isinstance(parsed, Mapping) and isinstance(
                                    parsed.get("type"), str
                                ):
                                    records.append(
                                        {
                                            "batch": batch,
                                            "arrived_ms": round(
                                                (time.monotonic() - started) * 1000
                                            ),
                                            "event_type": parsed.get("type"),
                                        }
                                    )
                        elif isinstance(event, ExecStderr):
                            stderr.append(event.data)
                        elif isinstance(event, ExecCompleted):
                            exit_status = event.exit_code
                    if pending.strip():
                        try:
                            parsed = json.loads(pending)
                        except json.JSONDecodeError:
                            pass
                        else:
                            if isinstance(parsed, Mapping) and isinstance(parsed.get("type"), str):
                                records.append(
                                    {
                                        "batch": batch,
                                        "arrived_ms": round((time.monotonic() - started) * 1000),
                                        "event_type": parsed["type"],
                                    }
                                )
            finally:
                # Publish collected bytes before cancellation propagates or cleanup awaits.
                publish()
                # Shield cleanup from outer Inspect/user cancellation as well as timeout.
                # After a sandbox failure the probe stops the agent instead of the server.
                if process is not None and exit_status is None and failure is None:
                    with anyio.CancelScope(shield=True):
                        try:
                            await process.kill()
                        except (RuntimeError, ProcessLookupError):
                            pass
            if failure is None:
                # Only a failure needs the identity; never wait for it otherwise.
                identifying.cancel_scope.cancel()
    except BaseExceptionGroup as group:
        # The task group wraps the stream's own errors; identify never raises.
        if len(group.exceptions) != 1:
            raise
        raise group.exceptions[0] from None
    if failure is not None:
        await _stop_after_failure(environment, failure, job=job if isinstance(job, int) else None,
                                  at_start=at_start)
        publish()
        raise failure from cause
    timed_out = timeout_scope.cancel_called
    return {
        "stdout": "".join(stdout),
        "stderr": "".join(stderr),
        "exit_status": exit_status,
        "timed_out": timed_out,
        "stream_records": records,
        "stream_completed": exit_status is not None,
    }
