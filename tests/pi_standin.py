"""A deterministic stand-in for the `pi` executable; it makes no model or provider calls.

A test runs it through a wrapper as ``pi_standin.py SCENARIO REPORT <pi
arguments>``. With ``--version`` it prints a version line; otherwise it reads
its prompt from stdin, checks the sign-in the adapter leased in the attempt's
home, and plays its scenario as Pi 0.85.0's ``--mode json --print`` events, in
the working directory it was started in. As Pi does, it records the session's
model and thinking level in a session file under ``--session-dir``. Both
record what they were given in the JSON file ``REPORT`` (``-`` for none),
outside the agent's workspace; in a real sandbox, which refuses that write,
they record nothing.

The failed scenarios end as Pi does when the provider exchange fails: an
assistant message that stopped with an error and names it in
``errorMessage``, retried as Pi retries what it takes for transient, then
``agent_settled``, and exit status 0. Pi names no HTTP status, only the
provider's own message.

The ``escape`` scenario instead tries to write ``REPORT`` from inside the
sandbox, and leaves in the workspace whether it could. The ``detach`` scenario
hangs like ``hang``, after starting a child in a session of its own that
sleeps with ``REPORT`` in its arguments, so a test can find it if it outlives
the attempt.
"""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

VERSION = "0.85.0"
PROVIDER = "openai-codex"
PATCH = (Path(__file__).resolve().parents[1] / "fixtures" / "public-tasks"
         / "parse-duration-v1" / "correct.patch")
SESSION = "00000000-0000-7000-8000-000000000345"
ROTATED = "rotated-access-token-from-the-standin-0345"
VERSIONS = {"wrong-version": "0.86.1", "garbled-version": "pi"}
# One model round's token buckets, as Pi reports them: input excludes the
# cached tokens the provider read and wrote; output includes reasoning.
USAGE = {"input": 600, "output": 150, "cacheRead": 400, "cacheWrite": 0, "reasoning": 50,
         "totalTokens": 1150}
# Each failed provider exchange's message, and whether Pi retries it.
ERRORS = {
    "auth-failure": ("Provided authentication token is expired. Please try signing in again.",
                     False),
    "refresh-failure": ("OAuth refresh failed for openai-codex: OpenAI Codex token refresh "
                        "failed (401): refresh_token_invalid", False),
    "usage-limit": ("You have hit your ChatGPT usage limit (pro plan). Try again in ~42 min.",
                    False),
    "transport-failure": ("fetch failed", True),
}
# The scenarios that fail only after the provider has answered once.
ANSWERED_FIRST = {"answered-then-expired"}


def emit(kind, **fields):
    print(json.dumps({"type": kind, **fields}), flush=True)


def assistant(*content, stop="stop", model=None, usage=None, **fields):
    message = {"role": "assistant", "content": list(content), "api": "openai-codex-responses",
               "provider": PROVIDER, "model": model or argument("--model"),
               "usage": USAGE if usage is None else usage, "stopReason": stop,
               "timestamp": int(time.time() * 1000), **fields}
    emit("message_start", message={**message, "content": [], "stopReason": "pending"})
    emit("message_end", message=message)
    return message


def failed(text):
    """A model round that ends as Pi ends one whose provider exchange failed."""
    return assistant(stop="error", usage=dict.fromkeys(USAGE, 0), errorMessage=text)


def turn(*content, stop="stop", **fields):
    emit("turn_start")
    message = assistant(*content, stop=stop, **fields)
    emit("turn_end", message=message, toolResults=[])


def run(rounds):
    emit("agent_start")
    rounds()
    emit("agent_end", messages=[], willRetry=False)


def settle():
    emit("agent_settled")


def finish():
    """The run ends with no retry left, and Pi settles."""
    emit("agent_end", messages=[], willRetry=False)
    settle()


def start(prompt):
    emit("session", version=3, id=SESSION, timestamp="2000-01-01T00:00:00.000Z", cwd=os.getcwd())
    user = {"role": "user", "content": [{"type": "text", "text": prompt}],
            "timestamp": int(time.time() * 1000)}
    emit("message_start", message=user)
    emit("message_end", message=user)


def argument(name):
    arguments = sys.argv[3:]
    return arguments[arguments.index(name) + 1]


def record_session(entries):
    """Pi's session file: the model and thinking level it set, one entry each."""
    directory = Path(argument("--session-dir"))
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"2000-01-01T00-00-00-000Z_{SESSION}.jsonl"
    lines = [{"type": "session", "version": 3, "id": SESSION, "cwd": os.getcwd()}, *entries]
    path.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")


def report(path, **facts):
    if path == "-":
        return
    try:
        Path(path).write_text(json.dumps({"argv": sys.argv[3:], "environment": dict(os.environ),
                                          **facts}), encoding="utf-8")
    except OSError:
        pass


def tool_round():
    """A round that applies the fix with the bash tool, as Pi runs one."""
    call = {"type": "toolCall", "id": "call_0|fc_0", "name": "bash",
            "arguments": {"command": "git apply fix.patch"}}
    turn(call, stop="toolUse")
    emit("tool_execution_start", toolCallId=call["id"], toolName="bash",
         args=call["arguments"])
    subprocess.run(["git", "apply", str(PATCH)], check=True)
    emit("tool_execution_end", toolCallId=call["id"], toolName="bash",
         result={"content": [{"type": "text", "text": ""}]}, isError=False)


def fail(text, retried):
    """End as Pi does when the provider exchange fails, after its retries if it retries."""
    emit("turn_start")
    failed(text)
    emit("turn_end", message={}, toolResults=[])
    emit("agent_end", messages=[], willRetry=retried)
    if retried:
        for attempt in (1, 2, 3):
            emit("auto_retry_start", attempt=attempt, maxAttempts=3, delayMs=0, errorMessage=text)
            run(lambda: failed(text))
        emit("auto_retry_end", success=False, attempt=3, finalError=text)
    settle()


def escape(target):
    try:
        Path(target).write_text("escaped", encoding="utf-8")
        outcome = "written"
    except OSError:
        outcome = "refused"
    Path("escape.txt").write_text(outcome + "\n", encoding="utf-8")
    start("")
    run(lambda: turn({"type": "text", "text": "Done."}))
    settle()


def main():
    scenario, report_path, arguments = sys.argv[1], sys.argv[2], sys.argv[3:]
    if arguments == ["--version"]:
        report(report_path)
        if scenario == "version-fails":
            raise SystemExit(3)
        print(VERSIONS.get(scenario, VERSION))
        return
    prompt = sys.stdin.read()
    if scenario == "escape":
        escape(report_path)
        return
    credential_path = Path(os.environ["PI_CODING_AGENT_DIR"]) / "auth.json"
    report(report_path, prompt=prompt, home=os.environ["HOME"], cwd=os.getcwd(),
           credential=json.loads(credential_path.read_text(encoding="utf-8")))
    if scenario == "config-rejected":
        print("Error: Unknown option: --thinking", file=sys.stderr)
        raise SystemExit(1)
    model, thinking = argument("--model"), argument("--thinking")
    entries = [{"type": "model_change", "provider": PROVIDER, "modelId": model},
               {"type": "thinking_level_change", "thinkingLevel": thinking}]
    if scenario == "other-model":
        entries = [{**entries[0], "modelId": "gpt-5.5"}, entries[1]]
    elif scenario == "mixed-models":
        entries.append({**entries[0], "modelId": "gpt-5.5"})
    if scenario != "no-session":
        record_session(entries)
    start(prompt)
    emit("agent_start")
    if scenario in ANSWERED_FIRST:
        emit("turn_start")
        assistant({"type": "text", "text": "Looking at the parser."}, stop="toolUse")
        fail(*ERRORS["auth-failure"])
    elif scenario in ERRORS:
        fail(*ERRORS[scenario])
    elif scenario == "stall":
        time.sleep(60)
    elif scenario == "hang":
        turn({"type": "text", "text": "Thinking."}, stop="toolUse")
        time.sleep(60)
    elif scenario == "detach":
        subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", report_path],
                         start_new_session=True, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        turn({"type": "text", "text": "Thinking."}, stop="toolUse")
        time.sleep(60)
    elif scenario == "crash":
        turn({"type": "text", "text": "Thinking."}, stop="toolUse")
        print("panic: the stand-in stopped mid-turn", file=sys.stderr)
        raise SystemExit(1)
    elif scenario == "length":
        turn({"type": "text", "text": "Thinking at length."}, stop="length")
        finish()
    elif scenario == "leak":
        credential = json.loads(credential_path.read_text(encoding="utf-8"))
        token = credential[PROVIDER]["access"]
        credential[PROVIDER]["access"] = ROTATED
        credential_path.write_text(json.dumps(credential), encoding="utf-8")
        turn({"type": "text", "text": f"{token} {ROTATED}"}, stop="toolUse")
        print(token, ROTATED, file=sys.stderr)
        Path("leak.txt").write_text(f"{token} {ROTATED}\n", encoding="utf-8")
        tool_round()
        turn({"type": "text", "text": "Fixed the duration parser."})
        finish()
    else:
        tool_round()
        turn({"type": "text", "text": "Fixed the duration parser."})
        finish()


if __name__ == "__main__":
    main()
