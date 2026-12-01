"""The release check consumes saved artifacts through its public CLI."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

from agent_harness_evals.attempt import FixtureAdapter, run_attempt
from agent_harness_evals.task_source import load_task

ROOT = Path(__file__).resolve().parents[1]


def test_release_check_replays_the_retained_fixture_candidate(tmp_path):
    task = load_task(ROOT / "tasks", "parse-duration-v1")
    attempt = run_attempt(task, FixtureAdapter("correct"), tmp_path / "attempts")

    checked = subprocess.run(
        [sys.executable, "-m", "scripts.check_release_attempt", "fixture",
         str(attempt.directory)],
        cwd=ROOT, capture_output=True, text=True,
    )

    assert checked.returncode == 0, checked.stderr
    assert json.loads(checked.stdout) == {
        "arm": "fixture", "task": "parse-duration-v1", "score": 1,
        "trial_id": attempt.result["trial_id"],
    }


def test_fixture_artifacts_cannot_qualify_the_live_arm(tmp_path):
    task = load_task(ROOT / "tasks", "parse-duration-v1")
    attempt = run_attempt(task, FixtureAdapter("correct"), tmp_path / "attempts")

    checked = subprocess.run(
        [sys.executable, "-m", "scripts.check_release_attempt", "codex-gpt-5.6-sol",
         str(attempt.directory)],
        cwd=ROOT, capture_output=True, text=True,
    )

    assert checked.returncode == 1
    assert "different arm or task" in checked.stderr


def test_release_check_rejects_a_different_revision_with_the_same_verdict(tmp_path):
    source = tmp_path / "tasks"
    shutil.copytree(ROOT / "tasks", source)
    prompt = source / "parse-duration-v1" / "prompt.md"
    prompt.write_text(prompt.read_text() + "\nKeep the change focused.\n")
    task = load_task(source, "parse-duration-v1")
    attempt = run_attempt(task, FixtureAdapter("correct"), tmp_path / "attempts")

    checked = subprocess.run(
        [sys.executable, "-m", "scripts.check_release_attempt", "fixture",
         str(attempt.directory)],
        cwd=ROOT, capture_output=True, text=True,
    )

    assert checked.returncode == 1
    assert "different arm or task" in checked.stderr


def test_release_check_requires_the_trace_to_belong_to_the_result(tmp_path):
    task = load_task(ROOT / "tasks", "parse-duration-v1")
    attempt = run_attempt(task, FixtureAdapter("correct"), tmp_path / "attempts")
    other = run_attempt(task, FixtureAdapter("correct"), tmp_path / "attempts")
    result = attempt.result
    artifacts = result["provenance"]["artifacts"]
    artifacts[:] = [artifact for artifact in artifacts if artifact["path"] != "trace.json"]
    (attempt.directory / "result.json").write_text(json.dumps(result))
    shutil.copyfile(other.directory / "trace.json", attempt.directory / "trace.json")

    checked = subprocess.run(
        [sys.executable, "-m", "scripts.check_release_attempt", "fixture",
         str(attempt.directory)],
        cwd=ROOT, capture_output=True, text=True,
    )

    assert checked.returncode == 1
    assert "missing attempt artifact binding" in checked.stderr
