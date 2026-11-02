"""Run a synthetic edit through a native process and independently score it."""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from agent_harness_evals.portable_config import ConfigError, PortableConfig, load_config
from agent_harness_evals.security import UnsafeArtifactError, write_secure_json
from toy_harness.verifier import verify

ROOT = Path(__file__).resolve().parents[1]


def run(submission: str, *, config: PortableConfig | None = None) -> dict:
    if submission not in {"correct", "unchanged"}:
        raise ValueError("unknown submission")
    if config is not None and config.adapter != "fixture":
        raise ConfigError(f"{config.name('adapter')} must be fixture for the provider-free toy")
    with tempfile.TemporaryDirectory(prefix="agent-harness-toy-") as temporary:
        workspace = Path(temporary) / "workspace"
        try:
            shutil.copytree(config.task_source if config is not None
                            else ROOT / "toy_task/seed",
                            workspace)
        except OSError:
            if config is None:
                raise
            raise ConfigError(f"{config.name('task_source')} could not be copied") from None
        execution = subprocess.run(
            [sys.executable, str(ROOT / "toy_harness/fixture_agent.py"),
             "--workspace", str(workspace), "--submission", submission],
            text=True, capture_output=True, timeout=10, check=False,
        )
        if execution.returncode:
            raise RuntimeError(f"fixture process exited {execution.returncode}")
        report = verify(workspace / "tag_tools.py")
        result = {"task": "normalize-tags-toy-v1", "submission": submission,
                  "native_process_exit": execution.returncode,
                  "score": int(report["passed"]), "verifier": report}
        if config is not None:
            try:
                write_secure_json(config.output_dir / "toy-result.json", result)
            except (OSError, UnsafeArtifactError):
                raise ConfigError(f"{config.name('output_dir')} could not be written") from None
        return result


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--submission", choices=("correct", "unchanged"), default="correct")
    parser.add_argument("--config", type=Path, help="TOML file with user-owned paths")
    args = parser.parse_args()
    try:
        config = load_config(args.config) if args.config else None
        print(json.dumps(run(args.submission, config=config), sort_keys=True))
    except ConfigError as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
