"""List, stage, and verify public tasks from the command line."""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from agent_harness_evals.fixture_agent import BEHAVIORS
from agent_harness_evals.portable_config import ConfigError, load_config
from agent_harness_evals.security import UnsafeArtifactError
from agent_harness_evals.task_source import TaskSourceError, list_tasks, load_task, stage_task
from agent_harness_evals.task_verifier import verify_candidate

if TYPE_CHECKING:
    from agent_harness_evals.attempt import NativeAdapter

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
    run = commands.add_parser(
        "run", help="run one attempt with the fixture agent or the configured arm, and score it")
    run.add_argument("task_id")
    run.add_argument("output", type=Path, help="private directory for attempt results")
    run.add_argument("--fixture", choices=BEHAVIORS,
                     help="the fixture agent's scripted behavior (default: correct)")
    run.add_argument("--config", type=Path,
                     help="checkout configuration whose run.adapter selects the arm")
    run.add_argument("--agent-seconds", type=float, default=600,
                     help="the native process's deadline in seconds, "
                          "more than 0 and at most a week (default: 600)")
    preflight = commands.add_parser(
        "preflight", help="check that the configured arm's tool and credential are usable")
    preflight.add_argument("--config", type=Path, required=True,
                           help="checkout configuration whose run.adapter selects the arm")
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
        elif args.command == "preflight":
            try:
                probe = subprocess.run(["git", "--version"], capture_output=True,
                                       timeout=10, check=True)
                if not probe.stdout.startswith(b"git version "):
                    parser.error("Git is required")
            except (OSError, subprocess.SubprocessError):
                parser.error("Git is required")
            try:
                public_tasks = list_tasks(args.source)
            except OSError:
                parser.error("task source could not be read")
            if not public_tasks:
                parser.error("task source must contain at least one public task")
            arm = _configured_adapter(parser, args).arm()
            print(json.dumps({key: arm[key] for key in ("arm_id", "harness", "version")},
                             sort_keys=True))
        elif args.command == "run":
            # The runner validates against the published schemas, so it and
            # preflight need the locked environment; list, stage, and verify need
            # the standard library only.
            from agent_harness_evals.attempt import (
                EvidenceRejected,
                check_limit_seconds,
                run_attempt,
            )

            try:
                check_limit_seconds(args.agent_seconds)
            except ValueError as exc:
                parser.error(f"--agent-seconds: {exc}")
            task = load_task(args.source, args.task_id)
            adapter = _configured_adapter(parser, args)
            try:
                record = run_attempt(task, adapter, args.output,
                                     agent_seconds=args.agent_seconds)
            except (EvidenceRejected, UnsafeArtifactError) as exc:  # messages hold no content
                parser.error(f"attempt evidence could not be recorded: {exc}")
            except OSError:
                parser.error("output directory could not be written")
            primary = record.result["outcome_dimensions"]["primary_task_outcome"]
            print(json.dumps({
                "result": str(record.directory / "result.json"),
                "trace": str(record.directory / "trace.json"),
                "primary": {key: primary[key] for key in ("status", "score", "reason")},
                "failures": [{key: failure[key] for key in ("class", "code", "phase")}
                             for failure in record.trace["failures"]],
            }, sort_keys=True))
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


def _configured_adapter(parser: argparse.ArgumentParser,
                        args: argparse.Namespace) -> NativeAdapter:
    """The arm ``run.adapter`` selects, preflighted; the fixture without a configuration."""
    from agent_harness_evals.attempt import FixtureAdapter, PreflightError

    behavior = getattr(args, "fixture", None)
    if args.config is None:
        return FixtureAdapter(behavior or "correct")
    try:
        config = load_config(args.config)
    except ConfigError as exc:
        parser.error(str(exc))
    if config.research_enabled:
        parser.error("research tool wiring is not included in native attempts; "
                     "use the explicit Python research interface")
    if config.adapter == "fixture":
        return FixtureAdapter(behavior or "correct")
    if behavior is not None:
        parser.error(f"--fixture selects the fixture agent, but {config.name('adapter')} "
                     f"is {config.adapter}")
    if config.adapter == "codex":
        from agent_harness_evals.codex_adapter import preflight_codex as preflight
    elif config.adapter == "opencode":
        from agent_harness_evals.opencode_adapter import preflight_opencode as preflight
    elif config.adapter == "claude-code":
        from agent_harness_evals.claude_code_adapter import preflight_claude_code as preflight
    elif config.adapter == "pi":
        from agent_harness_evals.pi_adapter import preflight_pi as preflight
    else:
        parser.error(f"{config.name('adapter')} {config.adapter} has no adapter "
                     "in this edition")
    try:
        return preflight(config.install_paths.get(config.adapter),
                         config.credential_paths.get(config.adapter))
    except PreflightError as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
