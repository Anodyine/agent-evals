"""A deterministic stand-in for the `opencode` executable; it makes no model or provider calls.

A test runs it through a wrapper as
``opencode_standin.py SCENARIO REPORT <opencode arguments>``. With ``--version``
it prints a version line; with ``run`` it reads its prompt from stdin, checks
the files the adapter prepared in the attempt's home, and plays its scenario as
OpenCode 1.18.28's ``run --format json`` events, recording the session's
assistant messages in OpenCode's own database as OpenCode does. Both record
what they were given in the JSON file ``REPORT`` (``-`` for none), outside the
agent's workspace; in a real sandbox, which refuses that write, they record
nothing.

The ``escape`` scenario instead tries to write ``REPORT`` from inside the
sandbox, and leaves in the workspace whether it could. The ``detach`` scenario
hangs like ``hang``, after starting a child in a session of its own that
sleeps with ``REPORT`` in its arguments, so a test can find it if it outlives
the attempt.
"""

import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

VERSION = "1.18.28"
PATCH = (Path(__file__).resolve().parents[1] / "fixtures" / "public-tasks"
         / "parse-duration-v1" / "correct.patch")
SESSION = "ses_standin0343"
ROTATED = "rotated-access-token-from-the-standin-0343"
VERSIONS = {"wrong-version": "1.20.0", "garbled-version": "hello"}
# The step tokens of each model round, as OpenCode records them: its input
# excludes the cached tokens, and its output excludes the reasoning.
TOKENS = {"total": 1500, "input": 900, "output": 100, "reasoning": 200,
          "cache": {"read": 200, "write": 100}}
ERRORS = {
    "config-rejected": {"name": "UnknownError", "data": {
        "message": "Unexpected server error. Check server logs for details."}},
    "auth-failure": {"name": "APIError", "data": {
        "message": "Your authentication token has expired.", "statusCode": 401,
        "isRetryable": False}},
    "sign-in-refused": {"name": "ProviderAuthError", "data": {
        "providerID": "openai", "message": "Token refresh failed: 400"}},
    "transport-failure": {"name": "APIError", "data": {
        "message": "Service Unavailable", "statusCode": 503, "isRetryable": True}},
    "usage-limit": {"name": "APIError", "data": {
        "message": "You've hit your usage limit. Try again later.", "statusCode": 429,
        "isRetryable": True}},
    "agent-failure": {"name": "UnknownError", "data": {
        "message": "the model produced a tool call this session cannot run"}},
}
# The scenarios that fail only after the provider has answered once.
ANSWERED_FIRST = {"agent-failure"}


def emit(kind, **fields):
    print(json.dumps({"type": kind, "timestamp": round(time.time() * 1000),
                      "sessionID": SESSION, **fields}), flush=True)


def step_start(message):
    emit("step_start", part={"id": f"prt_start_{message}", "messageID": message,
                             "sessionID": SESSION, "type": "step-start"})


def step_finish(message, reason):
    emit("step_finish", part={"id": f"prt_finish_{message}", "reason": reason,
                              "messageID": message, "sessionID": SESSION,
                              "type": "step-finish", "tokens": TOKENS, "cost": 0})


def report(path, **facts):
    if path == "-":
        return
    try:
        Path(path).write_text(json.dumps({"argv": sys.argv[3:], "environment": dict(os.environ),
                                          **facts}), encoding="utf-8")
    except OSError:
        pass


def record_session(database_path, models):
    """OpenCode's own message table: one row per assistant message, as it resolved it."""
    database = sqlite3.connect(database_path)
    database.execute("create table message (id text primary key, session_id text not null, "
                     "time_created integer not null, time_updated integer not null, "
                     "data text not null)")
    for index, model in enumerate(models):
        data = {"role": "assistant", "modelID": model, "providerID": "openai",
                "variant": "high", "mode": "build", "agent": "build"}
        database.execute("insert into message values (?, ?, 0, 0, ?)",
                         (f"msg_{index}", SESSION, json.dumps(data)))
    database.execute("insert into message values ('msg_user', ?, 0, 0, ?)",
                     (SESSION, json.dumps({"role": "user", "agent": "build"})))
    database.commit()
    database.close()


def complete(workspace, database, models=("gpt-5.6-sol", "gpt-5.6-sol")):
    step_start("msg_0")
    subprocess.run(["git", "apply", str(PATCH)], cwd=workspace, check=True)
    emit("tool_use", part={"type": "tool", "tool": "bash", "callID": "call_0",
                           "state": {"status": "completed",
                                     "input": {"command": "git apply fix.patch"},
                                     "output": "", "metadata": {"exit": 0}}})
    step_finish("msg_0", "tool-calls")
    step_start("msg_1")
    emit("text", part={"type": "text", "text": "Fixed the duration parser."})
    record_session(database, models)
    step_finish("msg_1", "stop")


def escape(target, workspace):
    try:
        Path(target).write_text("escaped", encoding="utf-8")
        outcome = "written"
    except OSError:
        outcome = "refused"
    (workspace / "escape.txt").write_text(outcome + "\n", encoding="utf-8")
    step_start("msg_0")
    step_finish("msg_0", "stop")


def main():
    scenario, report_path, arguments = sys.argv[1], sys.argv[2], sys.argv[3:]
    if arguments == ["--version"]:
        report(report_path)
        if scenario == "version-fails":
            raise SystemExit(3)
        print(VERSIONS.get(scenario, VERSION))
        return
    prompt = sys.stdin.read()
    workspace = Path(arguments[arguments.index("--dir") + 1])
    if scenario == "escape":
        escape(report_path, workspace)
        return
    data = Path(os.environ["XDG_DATA_HOME"]) / "opencode"
    auth_path = data / "auth.json"
    report(report_path, prompt=prompt, home=os.environ["HOME"],
           config=json.loads(Path(os.environ["OPENCODE_CONFIG"]).read_text(encoding="utf-8")),
           auth=json.loads(auth_path.read_text(encoding="utf-8")))
    database = os.environ["OPENCODE_DB"]
    if scenario in ANSWERED_FIRST:
        step_start("msg_0")
        step_finish("msg_0", "tool-calls")
    if scenario in ERRORS:
        emit("error", error=ERRORS[scenario])
        raise SystemExit(1)
    if scenario == "stall":
        time.sleep(60)
    elif scenario == "hang":
        step_start("msg_0")
        time.sleep(60)
    elif scenario == "detach":
        subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", report_path],
                         start_new_session=True, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        step_start("msg_0")
        time.sleep(60)
    elif scenario == "crash":
        step_start("msg_0")
        print("panic: the stand-in stopped mid-step", file=sys.stderr)
        raise SystemExit(1)
    elif scenario == "leak":
        auth = json.loads(auth_path.read_text(encoding="utf-8"))
        tokens = " ".join(auth["openai"][name] for name in ("access", "accountId"))
        auth["openai"]["access"] = ROTATED
        auth_path.write_text(json.dumps(auth), encoding="utf-8")
        emit("text", part={"type": "text", "text": f"{tokens} {ROTATED}"})
        print(tokens, ROTATED, file=sys.stderr)
        (workspace / "leak.txt").write_text(f"{tokens} {ROTATED}\n", encoding="utf-8")
        complete(workspace, database)
    elif scenario == "other-model":
        complete(workspace, database, models=("gpt-5.5", "gpt-5.5"))
    elif scenario == "mixed-models":
        complete(workspace, database, models=("gpt-5.6-sol", "gpt-5.5"))
    elif scenario == "unreadable-model":
        complete(workspace, database, models=(["gpt-5.6-sol"], "gpt-5.6-sol"))
    else:
        complete(workspace, database)


if __name__ == "__main__":
    main()
