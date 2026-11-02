"""The public task source lists, loads, and stages tasks with no private archive."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from agent_harness_evals.task_source import (
    TaskSourceError,
    list_tasks,
    load_task,
    stage_task,
)

TASKS = Path(__file__).resolve().parents[1] / "tasks"


def _git(workspace, *arguments):
    return subprocess.run(["git", "-C", str(workspace), *arguments], check=True,
                          capture_output=True, text=True).stdout


def test_lists_the_bundled_public_task_with_its_rights():
    tasks = list_tasks(TASKS)

    assert [task.task_id for task in tasks] == ["parse-duration-v1"]
    task = tasks[0]
    assert task.title == "Parse compact duration strings"
    assert task.license == "MIT"
    assert "no upstream source" in task.provenance
    assert task.statement.startswith("# Parse compact duration strings")


def test_staging_copies_only_the_agent_view_at_a_clean_base_commit(tmp_path):
    task = load_task(TASKS, "parse-duration-v1")

    staged = stage_task(task, tmp_path / "workspace")

    assert staged.workspace == tmp_path / "workspace"
    files = set(_git(staged.workspace, "ls-files").split())
    assert files == {"durations.py", "test_durations.py"}
    assert not (staged.workspace / "test_trusted_durations.py").exists()
    assert _git(staged.workspace, "rev-parse", "HEAD").strip() == staged.base_commit
    assert _git(staged.workspace, "status", "--porcelain") == ""
    assert (staged.workspace / "durations.py").read_bytes() == (
        TASKS / "parse-duration-v1" / "workspace" / "durations.py").read_bytes()


def test_staging_the_same_task_twice_gives_the_same_base_commit(tmp_path):
    task = load_task(TASKS, "parse-duration-v1")

    first = stage_task(task, tmp_path / "first")
    second = stage_task(task, tmp_path / "second")

    assert first.base_commit == second.base_commit


def _copied_task(tmp_path, task_id="parse-duration-v1"):
    source = tmp_path / "tasks"
    shutil.copytree(TASKS / "parse-duration-v1", source / task_id)
    return source, source / task_id


def _replace_manifest_line(task_root, prefix, line):
    manifest = task_root / "task.toml"
    lines = manifest.read_text(encoding="utf-8").splitlines()
    kept = [existing for existing in lines if not existing.startswith(prefix)]
    manifest.write_text("\n".join(kept + ([line] if line else [])) + "\n", encoding="utf-8")


@pytest.mark.parametrize("task_id", ["../tasks", "Parse", "", "a/b", ".hidden"])
def test_task_ids_are_plain_names(task_id):
    with pytest.raises(TaskSourceError, match="task ID must be lowercase letters, digits, and hyphens"):
        load_task(TASKS, task_id)


def test_a_missing_task_is_named():
    with pytest.raises(TaskSourceError, match="^task absent-task does not exist$"):
        load_task(TASKS, "absent-task")


def test_a_missing_task_source_is_reported_without_its_path(tmp_path):
    with pytest.raises(TaskSourceError, match="^task source is not a directory$"):
        list_tasks(tmp_path / "absent")


@pytest.mark.parametrize(
    ("prefix", "line", "message"),
    [
        ("schema", 'schema = "public-task/2"', "manifest schema must be public-task/1"),
        ("id", 'id = "other-task"', "manifest id must match its directory"),
        ("license", None, "manifest license must be a nonempty string"),
        ("provenance", 'provenance = ""', "manifest provenance must be a nonempty string"),
        ("title", "title = 3", "manifest title must be a nonempty string"),
    ],
)
def test_invalid_manifests_are_rejected_by_task(tmp_path, prefix, line, message):
    source, root = _copied_task(tmp_path)
    _replace_manifest_line(root, prefix, line)

    with pytest.raises(TaskSourceError, match=f"^task parse-duration-v1: {message}$"):
        load_task(source, "parse-duration-v1")


def test_unknown_manifest_keys_are_rejected(tmp_path):
    source, root = _copied_task(tmp_path)
    with (root / "task.toml").open("a", encoding="utf-8") as manifest:
        manifest.write("extra = true\n")

    with pytest.raises(TaskSourceError,
                       match="^task parse-duration-v1: manifest contains unsupported keys$"):
        load_task(source, "parse-duration-v1")


def test_manifest_that_is_not_toml_is_rejected(tmp_path):
    source, root = _copied_task(tmp_path)
    (root / "task.toml").write_text("id = \n", encoding="utf-8")

    with pytest.raises(TaskSourceError, match="^task parse-duration-v1: task.toml is not valid TOML$"):
        load_task(source, "parse-duration-v1")


@pytest.mark.parametrize(
    ("remove", "message"),
    [
        ("prompt.md", "prompt.md is required"),
        ("workspace", "workspace/ is required"),
        ("verifier/test_trusted_durations.py", "verifier/ must contain test_\\*.py files"),
    ],
)
def test_tasks_need_a_statement_and_both_views(tmp_path, remove, message):
    source, root = _copied_task(tmp_path)
    target = root / remove
    shutil.rmtree(target) if target.is_dir() else target.unlink()

    with pytest.raises(TaskSourceError, match=f"^task parse-duration-v1: {message}$"):
        load_task(source, "parse-duration-v1")


def test_a_task_containing_a_symlink_is_rejected(tmp_path):
    source, root = _copied_task(tmp_path)
    (root / "workspace" / "secrets.txt").symlink_to(tmp_path / "elsewhere")

    with pytest.raises(TaskSourceError, match="^task parse-duration-v1: tasks must not contain symlinks$"):
        load_task(source, "parse-duration-v1")


def test_a_statement_that_is_not_utf8_is_rejected_by_task(tmp_path):
    source, root = _copied_task(tmp_path)
    (root / "prompt.md").write_bytes(b"\xff\xfe not text\n")

    with pytest.raises(TaskSourceError, match="^task parse-duration-v1: prompt.md is not valid UTF-8$"):
        load_task(source, "parse-duration-v1")


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads unreadable files")
@pytest.mark.parametrize("name", ["task.toml", "prompt.md"])
def test_an_unreadable_task_file_is_rejected_without_its_path(tmp_path, name):
    source, root = _copied_task(tmp_path)
    (root / name).chmod(0)

    with pytest.raises(TaskSourceError, match=f"^task parse-duration-v1: {name} could not be read$"):
        load_task(source, "parse-duration-v1")


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads unreadable directories")
def test_an_unreadable_task_directory_is_rejected_without_its_path(tmp_path):
    source, root = _copied_task(tmp_path)
    root.chmod(0)
    try:
        for load in (lambda: load_task(source, "parse-duration-v1"), lambda: list_tasks(source)):
            with pytest.raises(TaskSourceError,
                               match="^task parse-duration-v1: task files could not be read$"):
                load()
    finally:
        root.chmod(0o755)


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads unreadable directories")
def test_listing_skips_entries_that_cannot_be_tasks(tmp_path):
    source, _ = _copied_task(tmp_path)
    (source / "lost+found").mkdir(mode=0)
    (source / "notes").mkdir()
    try:
        assert [task.task_id for task in list_tasks(source)] == ["parse-duration-v1"]
    finally:
        (source / "lost+found").chmod(0o755)
