"""Run provider-free acceptance from a fresh checkout and retain its receipt."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from agent_harness_evals.publication_audit import (
    PRIVATE_REFERENCES_ENV,
    load_private_references,
)

TASK = "parse-duration-v1"
TASKS_CLI = ("run", "--locked", "python", "-m", "agent_harness_evals.tasks")


def private_reference_file() -> Path:
    """The owner's untracked private references, required by the publication audit."""
    value = os.environ.get(PRIVATE_REFERENCES_ENV)
    try:
        if not value:
            raise ValueError
        path = Path(value).resolve()
        # Validate only; the audit step loads the file again inside the clone.
        load_private_references(path)
    except (OSError, ValueError):
        raise ValueError(f"publication-audit requires {PRIVATE_REFERENCES_ENV} to name "
                         "the owner's private reference file") from None
    return path


def resolve_uv() -> str:
    """The absolute path of the uv on PATH."""
    uv = shutil.which("uv")
    if uv is None:
        raise ValueError("uv is required")
    return os.path.abspath(uv)


def prepare_sandbox_env(sandbox: Path, uv: str) -> dict:
    """An allowlisted environment with a fresh home and only the resolved uv added to PATH.

    uv is often installed outside the default PATH (the standard installer uses
    ``~/.local/bin``). Linking just uv keeps that directory's other tools hidden.
    """
    home = sandbox / "home"
    home.mkdir(mode=0o700)
    tools = sandbox / "bin"
    tools.mkdir(mode=0o700)
    (tools / "uv").symlink_to(uv)
    return {
        "PATH": os.pathsep.join([str(tools), os.defpath]), "HOME": str(home),
        "LANG": "C.UTF-8", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_NO_REPLACE_OBJECTS": "1",
    }


def git(cwd: Path, env: dict, *args: str) -> str:
    return subprocess.check_output(
        ["git", "-C", str(cwd), *args], env=env, text=True,
        stdin=subprocess.DEVNULL,
    ).strip()


def inspect_candidate(source: Path, env: dict) -> tuple[str, str]:
    """The exact commit and tree of a clean, complete, graft-free candidate checkout."""
    if git(source, env, "status", "--porcelain"):
        raise ValueError("candidate checkout must be clean")
    if git(source, env, "rev-parse", "--is-shallow-repository") != "false":
        raise ValueError("candidate history must be complete")
    grafts = git(source, env, "rev-parse", "--path-format=absolute", "--git-path", "info/grafts")
    if os.path.lexists(grafts):
        raise ValueError("candidate repository has local grafts")
    commit = git(source, env, "rev-parse", "HEAD")
    return commit, git(source, env, "rev-parse", f"{commit}^{{tree}}")


def clone_candidate(source: Path, commit: str, clone: Path, env: dict) -> Path:
    """A fresh checkout holding only the candidate commit and its ancestors."""
    clone.mkdir()
    git(clone, env, "init", "--quiet")
    git(clone, env, "fetch", "--quiet", "--no-tags", "--no-recurse-submodules",
        str(source), commit)
    git(clone, env, "checkout", "--quiet", "--detach", "FETCH_HEAD")
    if git(clone, env, "rev-parse", "HEAD") != commit:
        raise ValueError("checkout does not match the candidate commit")
    return clone


def run_step(
    name: str, command: tuple[str, ...], clone: Path, env: dict, receipt_dir: Path,
    *, output: str | None = None,
) -> str:
    print(name, flush=True)
    completed = subprocess.run(command, cwd=clone, env=env, check=False,
                               stdin=subprocess.DEVNULL, capture_output=True, text=True)
    (receipt_dir / (output or f"{name}.log")).write_text(completed.stdout)
    if completed.stderr:
        (receipt_dir / f"{name}.stderr.log").write_text(completed.stderr)
    if completed.returncode:
        raise ValueError(f"{name} exited {completed.returncode}")
    return completed.stdout


def qualify(clone: Path, env: dict, receipt_dir: Path, uv: str) -> dict:
    def step(name: str, *args: str, output: str | None = None) -> str:
        return run_step(name, (uv, *args), clone, env, receipt_dir, output=output)

    step("install", "sync", "--locked")
    shutil.copyfile(clone / "config.example.toml", clone / "config.toml")
    preflight = json.loads(step(
        "preflight", *TASKS_CLI, "preflight", "--config", "config.toml",
        output="preflight.json",
    ))
    if preflight != {"arm_id": "fixture", "harness": "fixture", "version": "1"}:
        raise ValueError("preflight did not select the provider-free fixture")

    attempts = Path(".ahe-results/attempts")
    step("fixture", *TASKS_CLI, "run", TASK, str(attempts), "--config", "config.toml")
    trial, = (clone / attempts).iterdir()
    shutil.copytree(trial, receipt_dir / "fixture")
    checked = json.loads(step(
        "replay", "run", "--locked", "python", "-m", "scripts.check_release_attempt",
        "fixture", str(receipt_dir / "fixture"), output="fixture-replay.json",
    ))
    rejected = json.loads(step(
        "visible-tests-only", *TASKS_CLI, "verify", TASK,
        f"fixtures/public-tasks/{TASK}/visible-tests-only.patch",
        output="visible-tests-only.json",
    ))
    if (rejected["task_id"] != TASK or rejected["passed"] is not False
            or not rejected.get("tests")):
        raise ValueError("the trusted tests did not independently reject the visible-tests-only patch")
    return checked


def gate(source: Path, receipt_dir: Path, quickstart_only: bool) -> None:
    # Resolved first so an owner audit cannot run the whole suite and then skip it.
    references = None if quickstart_only else private_reference_file()
    uv = resolve_uv()
    # Native bwrap tests mask /tmp and need the checkout and its tools visible.
    parent = None if quickstart_only else "/var/tmp"
    with tempfile.TemporaryDirectory(prefix="ahe-release-", dir=parent) as scratch:
        sandbox = Path(scratch)
        env = prepare_sandbox_env(sandbox, uv)
        commit, tree = inspect_candidate(source, env)

        receipt_dir.mkdir(mode=0o700)
        receipt = {"commit": commit, "tree": tree, "mode": (
            "quickstart" if quickstart_only else "release"
        ), "status": "failed"}
        try:
            clone = clone_candidate(source, commit, sandbox / "checkout", env)

            receipt["fixture"] = qualify(clone, env, receipt_dir, uv)
            if not quickstart_only:
                if sys.platform != "linux" or os.geteuid() == 0:
                    raise ValueError("the complete suite needs a non-root Linux user")
                run_step("bubblewrap", ("bwrap", "--ro-bind", "/", "/", "--unshare-pid",
                                       "--", "true"), clone, env, receipt_dir)
                run_step("docs", (uv, "run", "--locked", "python", "-m", "scripts.check_docs"),
                         clone, env, receipt_dir, output="docs.json")
                run_step("suite", (uv, "run", "--locked", "pytest", "-q", "tests"),
                         clone, env, receipt_dir)
                run_step("publication-audit", (
                    uv, "run", "--locked", "python", "-m",
                    "agent_harness_evals.publication_audit", "--revision", commit,
                ), clone, {**env, PRIVATE_REFERENCES_ENV: str(references)}, receipt_dir,
                    output="publication-audit.json")
            receipt["status"] = "passed"
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            receipt["failure"] = str(error)
            raise
        finally:
            (receipt_dir / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--quickstart-only", action="store_true",
                        help="run clean-checkout acceptance without the final suite and audit")
    parser.add_argument("receipt_dir", type=Path, help="new directory for the retained receipt")
    args = parser.parse_args()
    try:
        gate(Path.cwd(), args.receipt_dir.resolve(), args.quickstart_only)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, f"{error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
