"""A deterministic stand-in for the `codex` executable; it makes no model or provider calls.

A test runs it through a wrapper as
``codex_standin.py SCENARIO REPORT <codex arguments>``. With ``--version`` it
prints a version line; with ``exec`` it reads its prompt from stdin, checks the
files the adapter prepared in ``CODEX_HOME``, and plays its scenario as Codex
0.144.0's JSONL events. Both record what they were given in the JSON file
``REPORT`` (``-`` for none), outside the agent's workspace.
"""

import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

VERSION = "codex-cli 0.144.0"
PATCH = (Path(__file__).resolve().parents[1] / "fixtures" / "public-tasks"
         / "parse-duration-v1" / "correct.patch")
THREAD = "0199a6f0-0000-7000-8000-000000000342"
ROTATED = "rotated-access-token-from-the-standin-0342"
USAGE = {"input_tokens": 1200, "cached_input_tokens": 200, "output_tokens": 300}
VERSIONS = {"wrong-version": "codex-cli 0.150.0", "garbled-version": "hello"}
FAILURES = {
    "auth-failure": "unexpected status 401 Unauthorized: Missing bearer or basic "
                    "authentication in header, url: "
                    "https://chatgpt.com/backend-api/codex/responses",
    "transport-failure": "exceeded retry limit, last status: 503 Service Unavailable",
    "usage-limit": "You've hit your usage limit. Try again later.",
    "agent-failure": "the model produced a tool call this session cannot run",
}


def emit(**event):
    print(json.dumps(event), flush=True)


def report(path, **facts):
    if path != "-":
        Path(path).write_text(json.dumps({"argv": sys.argv[3:], "environment": dict(os.environ),
                                          **facts}), encoding="utf-8")


def record_thread(home, model="gpt-5.6-sol"):
    """Codex's own thread state: what it resolved for the session."""
    database = sqlite3.connect(home / "state_5.sqlite")
    database.execute("create table threads (id text primary key, model text, "
                     "model_provider text not null, reasoning_effort text)")
    database.execute("insert into threads values (?, ?, 'openai', 'high')", (THREAD, model))
    database.commit()
    database.close()


def complete(workspace, home, model="gpt-5.6-sol"):
    emit(type="item.started", item={"id": "item_0", "type": "command_execution",
                                    "command": "bash -lc 'git apply fix.patch'",
                                    "status": "in_progress"})
    subprocess.run(["git", "apply", str(PATCH)], cwd=workspace, check=True)
    emit(type="item.completed", item={"id": "item_0", "type": "command_execution",
                                      "command": "bash -lc 'git apply fix.patch'",
                                      "aggregated_output": "", "exit_code": 0,
                                      "status": "completed"})
    emit(type="item.completed", item={"id": "item_1", "type": "agent_message",
                                      "text": "Fixed the duration parser."})
    record_thread(home, model)
    emit(type="turn.completed", usage=USAGE)


def main():
    scenario, report_path, arguments = sys.argv[1], sys.argv[2], sys.argv[3:]
    if arguments == ["--version"]:
        report(report_path)
        if scenario == "version-fails":
            raise SystemExit(3)
        print(VERSIONS.get(scenario, VERSION))
        return
    prompt = sys.stdin.read()
    home = Path(os.environ["CODEX_HOME"])
    workspace = Path(arguments[arguments.index("--cd") + 1])
    report(report_path, prompt=prompt, codex_home=str(home),
           config=(home / "config.toml").read_text(encoding="utf-8"),
           auth=json.loads((home / "auth.json").read_text(encoding="utf-8")))
    if scenario == "config-rejected":
        print("Error loading config.toml: unknown configuration field `model`", file=sys.stderr)
        raise SystemExit(1)
    emit(type="thread.started", thread_id=THREAD)
    emit(type="turn.started")
    if scenario == "stall":
        time.sleep(60)
    elif scenario == "hang":
        emit(type="item.completed", item={"id": "item_0", "type": "reasoning",
                                          "text": "Reading the parser."})
        time.sleep(60)
    elif scenario == "crash":
        print("thread 'main' panicked", file=sys.stderr)
        raise SystemExit(101)
    elif scenario in FAILURES:
        emit(type="error", message=f"Reconnecting... 1/5 ({FAILURES[scenario]})")
        emit(type="turn.failed", error={"message": FAILURES[scenario]})
        raise SystemExit(1)
    elif scenario == "reconnect":
        emit(type="error", message="Reconnecting... 1/5 (stream disconnected before completion)")
        complete(workspace, home)
    elif scenario == "leak":
        auth = json.loads((home / "auth.json").read_text(encoding="utf-8"))
        tokens = " ".join(auth["tokens"].values())
        auth["tokens"]["access_token"] = ROTATED
        (home / "auth.json").write_text(json.dumps(auth), encoding="utf-8")
        emit(type="item.completed", item={"id": "item_9", "type": "agent_message",
                                          "text": f"{tokens} {ROTATED}"})
        print(tokens, ROTATED, file=sys.stderr)
        (workspace / "leak.txt").write_text(f"{tokens} {ROTATED}\n", encoding="utf-8")
        complete(workspace, home)
    else:
        complete(workspace, home, model="gpt-5.5" if scenario == "other-model" else "gpt-5.6-sol")


if __name__ == "__main__":
    main()
