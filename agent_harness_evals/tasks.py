"""List, stage, and verify public tasks from the command line."""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

from agent_harness_evals.task_source import TaskSourceError, list_tasks, load_task, stage_task
from agent_harness_evals.task_verifier import verify_candidate

BUNDLED_TASKS = Path(__file__).resolve().parents[1] / "tasks"


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m agent_harness_evals.tasks")
    parser.add_argument("--source", type=Path, default=BUNDLED_TASKS,
                        help="task source directory (default: the bundled tasks)")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="print each task's ID, license, and title")
    stage = commands.add_parser("stage", help="stage a task's agent view as a Git workspace")
    stage.add_argument("task_id")
    stage.add_argument("destination", type=Path, help="new directory for the workspace")
    verify = commands.add_parser("verify", help="score a candidate patch with trusted tests")
    verify.add_argument("task_id")
    verify.add_argument("patch", help="diff from the staged base commit, or - for stdin")
    args = parser.parse_args(argv)
    try:
        if args.command == "list":
            for task in list_tasks(args.source):
                print(f"{task.task_id}\t{task.license}\t{task.title}")
        elif args.command == "stage":
            if args.destination.exists():
                parser.error("destination must not exist")
            task = load_task(args.source, args.task_id)
            try:
                staged = stage_task(task, args.destination)
            except FileExistsError:  # a dangling symlink, or made since the check above
                parser.error("destination must not exist")
            except (OSError, subprocess.CalledProcessError):
                shutil.rmtree(args.destination, ignore_errors=True)
                parser.error("destination could not be staged")
            print(json.dumps({"base_commit": staged.base_commit,
                              "workspace": str(staged.workspace)}, sort_keys=True))
        else:
            task = load_task(args.source, args.task_id)
            try:
                patch = (sys.stdin.buffer.read() if args.patch == "-"
                         else Path(args.patch).read_bytes())
            except OSError:
                parser.error("patch could not be read")
            try:
                report = verify_candidate(task, patch)
            except (OSError, subprocess.CalledProcessError):
                parser.error("candidate could not be staged for scoring")
            print(json.dumps(report, sort_keys=True))
    except TaskSourceError as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
