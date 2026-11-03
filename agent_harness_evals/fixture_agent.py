"""A provider-free native agent: a local process that follows a fixed script.

It reads its prompt from stdin like a native CLI, writes one JSON event per
line to stdout, and edits the workspace it runs in. It makes no model or
provider calls; each behavior stands in for one way a native attempt can end.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time

BEHAVIORS = ("correct", "visible-tests-only", "unchanged", "crash", "transport-error",
             "hang", "leak", "report-environment")
# Shaped like a provider key so persistence must redact it; it grants nothing.
FAKE_KEY = "sk-" + "fixture" * 4


def emit(event_type: str, **fields: object) -> None:
    print(json.dumps({"type": event_type, **fields}), flush=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--behavior", choices=BEHAVIORS, required=True)
    parser.add_argument("--patch", help="fixture patch to apply to the workspace")
    args = parser.parse_args(argv)
    prompt = sys.stdin.read()
    emit("started", prompt_bytes=len(prompt.encode()))
    if args.behavior == "hang":
        time.sleep(3600)
    if args.behavior == "transport-error":
        emit("error", error={"kind": "transport", "message": "provider connection reset"})
        return 1
    if args.behavior == "crash":
        emit("error", error={"kind": "agent", "message": "the agent stopped unexpectedly"})
        return 3
    if args.behavior == "report-environment":
        emit("environment", names=sorted(os.environ))
    if args.behavior == "leak":
        emit("message", text=f"using {FAKE_KEY}")
        print(f"debug: key={FAKE_KEY}", file=sys.stderr, flush=True)
    if args.patch:
        with open(args.patch, "rb") as patch:
            subprocess.run(["git", "apply", "--whitespace=nowarn", "-"], stdin=patch, check=True)
        emit("edit", files_changed=True)
    emit("completed", usage={"input_tokens": None, "output_tokens": None})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
