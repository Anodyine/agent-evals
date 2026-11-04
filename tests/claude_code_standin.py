"""A deterministic stand-in for the `claude` executable; it makes no model or provider calls.

A test runs it through a wrapper as
``claude_code_standin.py SCENARIO REPORT <claude arguments>``. With
``--version`` it prints a version line; otherwise it reads its prompt from
stdin, checks the files the adapter prepared in the attempt's home, and plays
its scenario as Claude Code 2.1.292's ``--output-format stream-json`` events,
in the working directory it was started in. Both record what they were given
in the JSON file ``REPORT`` (``-`` for none), outside the agent's workspace; in
a real sandbox, which refuses that write, they record nothing.

The failed scenarios end as Claude Code does when the provider exchange fails:
a synthetic assistant message naming the error, then an error result, and
exit status 1.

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

VERSION = "2.1.292"
MODEL = "claude-opus-5-5"
PATCH = (Path(__file__).resolve().parents[1] / "fixtures" / "public-tasks"
         / "parse-duration-v1" / "correct.patch")
SESSION = "00000000-0000-4000-8000-000000000344"
ROTATED = "rotated-access-token-from-the-standin-0344"
VERSIONS = {"wrong-version": "2.1.312 (Claude Code)", "garbled-version": "hello"}
# The token buckets of the final result, as Claude Code reports them: input
# excludes the cached tokens it read and wrote.
USAGE = {"input_tokens": 900, "cache_creation_input_tokens": 300,
         "cache_read_input_tokens": 1200, "output_tokens": 450}
# Each failed provider exchange: the synthetic message's error, its text, the
# result's HTTP status, and Claude Code's exit status.
ERRORS = {
    "auth-failure": ("authentication_failed", "Not logged in · Please run /login", None, 1),
    "token-expired": ("authentication_failed",
                      "OAuth token has expired. Please obtain a new token or refresh your "
                      "existing token.", 401, 1),
    "transport-failure": ("server_error", "API Error: Connection refused — a firewall or "
                                          "proxy may be blocking it (ECONNREFUSED)", None, 1),
    "usage-limit": ("rate_limit", "You've hit your limit · resets 3pm", 429, 1),
    "overloaded": ("server_error", "API Error: 529 Overloaded", 529, 1),
}
# The scenarios that fail only after the provider has answered once.
ANSWERED_FIRST = {"answered-then-expired"}


def emit(kind, **fields):
    print(json.dumps({"type": kind, **fields, "session_id": SESSION}), flush=True)


def init():
    emit("system", subtype="init", cwd=os.getcwd(), model=MODEL,
         permissionMode="bypassPermissions", claude_code_version=VERSION, apiKeySource="none",
         tools=["Bash", "Edit", "Glob", "Grep", "NotebookEdit", "Read", "TaskCreate",
                "TaskGet", "TaskList", "TaskStop", "TaskUpdate", "Write"],
         mcp_servers=[], plugins=[], agents=[])


def assistant(*content, model=MODEL, **fields):
    emit("assistant", message={"id": f"msg_{time.monotonic_ns()}", "type": "message",
                               "role": "assistant", "model": model, "content": list(content),
                               "usage": {"input_tokens": 3, "output_tokens": 7}},
         parent_tool_use_id=None, **fields)


def api_error(error, text, status, exit_status):
    """End as Claude Code does when the provider exchange fails."""
    assistant({"type": "text", "text": text}, model="<synthetic>", error=error,
              is_api_error_message=True)
    emit("result", subtype="success", is_error=True, terminal_reason="api_error",
         api_error_status=status, result=text, num_turns=1,
         usage={name: 0 for name in USAGE})
    raise SystemExit(exit_status)


def report(path, **facts):
    if path == "-":
        return
    try:
        Path(path).write_text(json.dumps({"argv": sys.argv[3:], "environment": dict(os.environ),
                                          **facts}), encoding="utf-8")
    except OSError:
        pass


def complete(models=(MODEL, MODEL)):
    assistant({"type": "tool_use", "id": "toolu_0", "name": "Bash",
               "input": {"command": "git apply fix.patch"}}, model=models[0])
    subprocess.run(["git", "apply", str(PATCH)], check=True)
    emit("user", message={"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "toolu_0", "content": "", "is_error": False}]})
    assistant({"type": "text", "text": "Fixed the duration parser."}, model=models[1])
    emit("result", subtype="success", is_error=False, terminal_reason="completed",
         api_error_status=None, result="Fixed the duration parser.", num_turns=2,
         usage=USAGE, total_cost_usd=0.5)


def escape(target):
    try:
        Path(target).write_text("escaped", encoding="utf-8")
        outcome = "written"
    except OSError:
        outcome = "refused"
    Path("escape.txt").write_text(outcome + "\n", encoding="utf-8")
    init()
    assistant({"type": "text", "text": "Done."})
    emit("result", subtype="success", is_error=False, result="Done.", usage=USAGE)


def main():
    scenario, report_path, arguments = sys.argv[1], sys.argv[2], sys.argv[3:]
    if arguments == ["--version"]:
        report(report_path)
        if scenario == "version-fails":
            raise SystemExit(3)
        print(VERSIONS.get(scenario, f"{VERSION} (Claude Code)"))
        return
    prompt = sys.stdin.read()
    if scenario == "escape":
        escape(report_path)
        return
    config = Path(os.environ["CLAUDE_CONFIG_DIR"])
    credential_path = config / ".credentials.json"
    report(report_path, prompt=prompt, home=os.environ["HOME"], cwd=os.getcwd(),
           settings=json.loads(Path(arguments[arguments.index("--settings") + 1])
                               .read_text(encoding="utf-8")),
           credential=json.loads(credential_path.read_text(encoding="utf-8")))
    if scenario == "config-rejected":
        print("error: unknown option '--permission-prompts'", file=sys.stderr)
        raise SystemExit(1)
    init()
    if scenario in ANSWERED_FIRST:
        assistant({"type": "text", "text": "Looking at the parser."})
        api_error(*ERRORS["token-expired"])
    if scenario in ERRORS:
        emit("system", subtype="api_retry", attempt=1, max_retries=10, retry_delay_ms=500,
             error_status=None, error="unknown")
        api_error(*ERRORS[scenario])
    if scenario == "stall":
        time.sleep(60)
    elif scenario == "hang":
        assistant({"type": "text", "text": "Thinking."})
        time.sleep(60)
    elif scenario == "detach":
        subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", report_path],
                         start_new_session=True, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        assistant({"type": "text", "text": "Thinking."})
        time.sleep(60)
    elif scenario == "crash":
        assistant({"type": "text", "text": "Thinking."})
        print("panic: the stand-in stopped mid-turn", file=sys.stderr)
        raise SystemExit(1)
    elif scenario == "max-turns":
        assistant({"type": "text", "text": "Thinking."})
        emit("result", subtype="error_max_turns", is_error=True, terminal_reason="max_turns",
             num_turns=200, usage=USAGE)
        raise SystemExit(1)
    elif scenario == "leak":
        credential = json.loads(credential_path.read_text(encoding="utf-8"))
        token = credential["claudeAiOauth"]["accessToken"]
        credential["claudeAiOauth"]["accessToken"] = ROTATED
        credential_path.write_text(json.dumps(credential), encoding="utf-8")
        assistant({"type": "text", "text": f"{token} {ROTATED}"})
        print(token, ROTATED, file=sys.stderr)
        Path("leak.txt").write_text(f"{token} {ROTATED}\n", encoding="utf-8")
        complete()
    elif scenario == "other-model":
        complete(models=("claude-sonnet-5", "claude-sonnet-5"))
    elif scenario == "mixed-models":
        complete(models=(MODEL, "claude-sonnet-5"))
    else:
        complete()


if __name__ == "__main__":
    main()
