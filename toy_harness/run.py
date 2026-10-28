"""Run a synthetic edit through a native process and independently score it."""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from toy_harness.verifier import verify

ROOT = Path(__file__).resolve().parents[1]


def run(submission: str) -> dict:
    if submission not in {"correct", "unchanged"}:
        raise ValueError("unknown submission")
    with tempfile.TemporaryDirectory(prefix="agent-harness-toy-") as temporary:
        workspace = Path(temporary) / "workspace"
        shutil.copytree(ROOT / "toy_task/seed", workspace)
        execution = subprocess.run(
            [sys.executable, str(ROOT / "toy_harness/fixture_agent.py"),
             "--workspace", str(workspace), "--submission", submission],
            text=True, capture_output=True, timeout=10, check=False,
        )
        if execution.returncode:
            raise RuntimeError(f"fixture process exited {execution.returncode}")
        report = verify(workspace / "tag_tools.py")
        return {"task": "normalize-tags-toy-v1", "submission": submission,
                "native_process_exit": execution.returncode,
                "score": int(report["passed"]), "verifier": report}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--submission", choices=("correct", "unchanged"), default="correct")
    args = parser.parse_args()
    print(json.dumps(run(args.submission), sort_keys=True))


if __name__ == "__main__":
    main()
