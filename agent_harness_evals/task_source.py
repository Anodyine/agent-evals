"""Public task source: list, load, and stage distributable tasks with no private archive."""

from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
import tomllib
from dataclasses import dataclass
from pathlib import Path

MANIFEST = "task.toml"
SCHEMA = "public-task/1"
STATEMENT = "prompt.md"
AGENT_VIEW = "workspace"
GRADER_VIEW = "verifier"
_TEXT_FIELDS = ("title", "license", "provenance")
_TASK_ID = re.compile(r"[a-z0-9][a-z0-9-]*")
# A fixed identity and clock, with no user or system Git configuration, make the
# base commit a function of the task's agent view alone.
_GIT_ENVIRONMENT = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "agent-harness-evals",
    "GIT_AUTHOR_EMAIL": "task-source@invalid",
    "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z",
    "GIT_COMMITTER_NAME": "agent-harness-evals",
    "GIT_COMMITTER_EMAIL": "task-source@invalid",
    "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z",
}


class TaskSourceError(ValueError):
    """A task is missing or malformed; messages name the task, never a path."""


@dataclass(frozen=True)
class PublicTask:
    """A loaded task: its rights, the agent's statement, and its two views."""

    task_id: str
    title: str
    license: str
    provenance: str
    statement: str
    root: Path


def list_tasks(source: Path) -> list[PublicTask]:
    """Load every task directory in ``source``, ordered by task ID."""
    if not Path(source).is_dir():
        raise TaskSourceError("task source is not a directory")
    return [load_task(source, entry.name)
            for entry in sorted(Path(source).iterdir())
            if _TASK_ID.fullmatch(entry.name) and _may_be_task(entry)]


def load_task(source: Path, task_id: str) -> PublicTask:
    """Load and validate one task's manifest, statement, and views."""
    if not _TASK_ID.fullmatch(task_id):
        raise TaskSourceError("task ID must be lowercase letters, digits, and hyphens")
    root = Path(source) / task_id
    if not _may_be_task(root):
        raise TaskSourceError(f"task {task_id} does not exist")

    def invalid(message: str) -> TaskSourceError:
        return TaskSourceError(f"task {task_id}: {message}")

    try:
        if _contains_symlink(root):
            raise invalid("tasks must not contain symlinks")
    except OSError:
        raise invalid("task files could not be read") from None
    try:
        manifest = tomllib.loads((root / MANIFEST).read_text(encoding="utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeError):
        raise invalid(f"{MANIFEST} is not valid TOML") from None
    except OSError:
        raise invalid(f"{MANIFEST} could not be read") from None
    if set(manifest) - {"schema", "id", *_TEXT_FIELDS}:
        raise invalid("manifest contains unsupported keys")
    if manifest.get("schema") != SCHEMA:
        raise invalid(f"manifest schema must be {SCHEMA}")
    if manifest.get("id") != task_id:
        raise invalid("manifest id must match its directory")
    for field in _TEXT_FIELDS:
        value = manifest.get(field)
        if not isinstance(value, str) or not value.strip():
            raise invalid(f"manifest {field} must be a nonempty string")
    if not (root / STATEMENT).is_file():
        raise invalid(f"{STATEMENT} is required")
    if not (root / AGENT_VIEW).is_dir():
        raise invalid(f"{AGENT_VIEW}/ is required")
    if not any((root / GRADER_VIEW).glob("test_*.py")):
        raise invalid(f"{GRADER_VIEW}/ must contain test_*.py files")
    try:
        statement = (root / STATEMENT).read_text(encoding="utf-8")
    except UnicodeError:
        raise invalid(f"{STATEMENT} is not valid UTF-8") from None
    except OSError:
        raise invalid(f"{STATEMENT} could not be read") from None
    return PublicTask(task_id=task_id, title=manifest["title"],
                      license=manifest["license"], provenance=manifest["provenance"],
                      statement=statement, root=root)


def _may_be_task(root: Path) -> bool:
    """Whether ``root`` holds a manifest, or cannot be read to tell, so loading reports it."""
    try:
        return stat.S_ISREG((root / MANIFEST).stat().st_mode)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        return True


def _contains_symlink(root: Path) -> bool:
    """Whether ``root`` or anything under it is a symlink; an unreadable directory raises."""
    def fail(error: OSError) -> None:
        raise error

    if root.is_symlink():
        return True
    return any(Path(directory, name).is_symlink()
               for directory, subdirectories, files in os.walk(root, onerror=fail)
               for name in (*subdirectories, *files))


@dataclass(frozen=True)
class StagedTask:
    """A task's agent view as a Git workspace whose base commit a candidate is measured from."""

    workspace: Path
    base_commit: str


def stage_task(task: PublicTask, destination: Path) -> StagedTask:
    """Copy only the agent view to a new ``destination`` and commit it as the base."""
    workspace = Path(destination)
    shutil.copytree(task.root / AGENT_VIEW, workspace)
    git(workspace, "init", "--quiet", "--initial-branch=main")
    git(workspace, "add", "--all")
    git(workspace, "commit", "--quiet", "--no-gpg-sign", "--message", f"Stage {task.task_id}")
    return StagedTask(workspace=workspace,
                      base_commit=git(workspace, "rev-parse", "HEAD").decode().strip())


def git(workspace: Path, *arguments: str, input: bytes | None = None) -> bytes:
    """Run Git in ``workspace`` with the task source's fixed environment."""
    return subprocess.run(
        ["git", "-C", str(workspace), *arguments], input=input, capture_output=True,
        check=True, env={**os.environ, **_GIT_ENVIRONMENT},
    ).stdout
