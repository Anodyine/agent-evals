"""Trusted verifier: score a candidate patch against a task's grader view.

The candidate is applied to a fresh copy of the agent view, then the grader
view's trusted tests run against it in a separate isolated process, loaded from
their own directory so that no file the candidate adds can stand in for them.
Nothing the agent reports, and no test it wrote or edited, is consulted.
"""

from __future__ import annotations

import json
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path

from agent_harness_evals.task_source import GRADER_VIEW, PublicTask, git, stage_task

STATUSES = frozenset({"passed", "failed", "error"})

# Runs in the scoring process. The trusted tests' directory leads sys.path and
# the standard library is imported before the workspace joins its end, so a
# candidate file shadows neither. The report line starts with a nonce read from
# stdin before any candidate code loads, so a candidate that only prints a
# report and exits is not believed; one that inspects this process can still
# forge it (scoring is not sandboxed). A skip fails a test, and a trusted test
# that reports no other outcome is an error.
PROGRAM = r'''
import json
import sys
import unittest


SEVERITY = ("passed", "failed", "error")


class Result(unittest.TestResult):
    def __init__(self):
        super().__init__()
        self.statuses = {}

    def _record(self, test, status):
        name = _name(test)
        if SEVERITY.index(status) >= SEVERITY.index(self.statuses.get(name, "passed")):
            self.statuses[name] = status

    def addSuccess(self, test):
        self._record(test, "passed")

    def addFailure(self, test, err):
        self._record(test, "failed")

    def addError(self, test, err):
        self._record(test, "error")

    def addSkip(self, test, reason):
        self._record(test, "failed")

    def addSubTest(self, test, subtest, err):
        if err is not None:
            self._record(test, "failed" if issubclass(err[0], test.failureException)
                         else "error")


def _name(test):
    test = getattr(test, "test_case", test)  # a subtest reports under its test
    return getattr(test, "_testMethodName", str(test))


def _tests(suite):
    for test in suite:
        if isinstance(test, unittest.TestSuite):
            yield from _tests(test)
        else:
            yield test


def main():
    nonce = sys.stdin.readline().strip()
    trusted, workspace, modules = sys.argv[1], sys.argv[2], sys.argv[3:]
    sys.path.insert(0, trusted)
    sys.path.append(workspace)
    suite = unittest.defaultTestLoader.loadTestsFromNames(modules)
    expected = [_name(test) for test in _tests(suite)]
    result = Result()
    suite.run(result)
    for name in expected:
        result.statuses.setdefault(name, "error")
    print(nonce, json.dumps(result.statuses))


main()
'''


def verify_candidate(task: PublicTask, patch: bytes, *, timeout: float = 60) -> dict:
    """Score ``patch``, a diff from the staged base commit, with the task's trusted tests."""
    def failure(reason: str) -> dict:
        return {"task_id": task.task_id, "passed": False, "error": reason}

    with tempfile.TemporaryDirectory(prefix="agent-harness-verify-") as temporary:
        grader = stage_task(task, Path(temporary) / "grader").workspace
        if patch.strip():
            try:
                git(grader, "apply", "--whitespace=nowarn", "-", input=patch)
            except subprocess.CalledProcessError:
                return failure("candidate patch did not apply")
        trusted = Path(temporary) / "trusted"
        trusted.mkdir()
        modules = []
        for test in sorted((task.root / GRADER_VIEW).glob("test_*.py")):
            (trusted / test.name).write_bytes(test.read_bytes())
            modules.append(test.stem)
        nonce = secrets.token_hex(16)
        try:
            execution = subprocess.run(
                [sys.executable, "-I", "-c", PROGRAM, str(trusted), str(grader), *modules],
                cwd=grader, input=nonce + "\n", capture_output=True, text=True,
                errors="replace", timeout=timeout, check=False,
            )
        except subprocess.TimeoutExpired:
            return failure("trusted tests timed out")
    reports = [line.removeprefix(nonce + " ") for line in execution.stdout.splitlines()
               if line.startswith(nonce + " ")]
    try:
        statuses = (json.loads(reports[-1])
                    if execution.returncode == 0 and len(reports) == 1 else None)
    except json.JSONDecodeError:
        statuses = None
    if (not isinstance(statuses, dict) or not statuses
            or not all(isinstance(name, str) and status in STATUSES
                       for name, status in statuses.items())):
        return failure("trusted tests did not report")
    return {"task_id": task.task_id,
            "passed": all(status == "passed" for status in statuses.values()),
            "tests": statuses}
