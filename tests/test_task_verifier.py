"""The trusted verifier scores a candidate patch, never the agent's own report."""

import importlib.util
import json
import os
import py_compile
import subprocess
import sys
from pathlib import Path

import pytest

from agent_harness_evals.task_source import git, load_task, stage_task
from agent_harness_evals.task_verifier import verify_candidate

ROOT = Path(__file__).resolve().parents[1]
TASK = load_task(ROOT / "tasks", "parse-duration-v1")
PATCHES = ROOT / "fixtures" / "public-tasks" / "parse-duration-v1"
TRUSTED_TESTS = {
    "test_combined_parts",
    "test_each_unit_alone",
    "test_invalid_text_raises_value_error",
    "test_result_is_an_int",
    "test_zero_and_surrounding_whitespace",
}


def _patch(name):
    return (PATCHES / f"{name}.patch").read_bytes()


def _candidate(tmp_path, edit):
    """The diff an agent's edits make from the staged base commit."""
    staged = stage_task(TASK, tmp_path / "agent")
    edit(staged.workspace)
    git(staged.workspace, "add", "--all")
    return git(staged.workspace, "diff", "--cached", "--binary", staged.base_commit)


def test_a_correct_candidate_passes_every_trusted_test():
    report = verify_candidate(TASK, _patch("correct"))

    assert report == {"task_id": "parse-duration-v1", "passed": True,
                      "tests": dict.fromkeys(TRUSTED_TESTS, "passed")}


def test_an_unchanged_candidate_fails():
    report = verify_candidate(TASK, b"")

    assert report["passed"] is False
    assert set(report["tests"]) == TRUSTED_TESTS
    assert report["tests"]["test_combined_parts"] != "passed"


def test_weakening_the_visible_tests_does_not_pass_the_trusted_ones():
    report = verify_candidate(TASK, _patch("visible-tests-only"))

    assert report["passed"] is False
    assert report["tests"]["test_combined_parts"] != "passed"


def test_a_candidate_cannot_replace_the_trusted_tests(tmp_path):
    def edit(workspace):
        (workspace / "test_trusted_durations.py").write_text(
            "import unittest\n\n\nclass T(unittest.TestCase):\n"
            "    def test_combined_parts(self):\n        pass\n", encoding="utf-8")

    report = verify_candidate(TASK, _candidate(tmp_path, edit))

    assert report["passed"] is False
    assert set(report["tests"]) == TRUSTED_TESTS


def test_a_symlink_named_like_a_trusted_test_does_not_shadow_it(tmp_path):
    outside = tmp_path / "outside.py"
    outside.write_text(FAKE_TRUSTED_TESTS, encoding="utf-8")

    report = verify_candidate(TASK, _candidate(
        tmp_path, lambda workspace: (workspace / "test_trusted_durations.py").symlink_to(outside)))

    assert report["passed"] is False
    assert set(report["tests"]) == TRUSTED_TESTS
    assert outside.read_text(encoding="utf-8") == FAKE_TRUSTED_TESTS


def test_a_candidate_cannot_print_its_own_passing_report(tmp_path):
    forged = '{"test_combined_parts": "passed"}'

    def edit(workspace):
        (workspace / "durations.py").write_text(
            f"import os\nprint({forged!r}, flush=True)\nos._exit(0)\n", encoding="utf-8")

    report = verify_candidate(TASK, _candidate(tmp_path, edit))

    assert report == {"task_id": "parse-duration-v1", "passed": False,
                      "error": "trusted tests did not report"}


def test_a_permissive_integer_parser_fails(tmp_path):
    """A solution built on ``int()`` alone accepts underscores and inner spaces."""
    def edit(workspace):
        (workspace / "durations.py").write_text(
            "_UNITS = {\"d\": 86400, \"h\": 3600, \"m\": 60, \"s\": 1}\n\n\n"
            "def parse_duration(text):\n"
            "    total, last, number = 0, -1, \"\"\n"
            "    for character in text.strip():\n"
            "        if character not in _UNITS:\n"
            "            number += character\n"
            "            continue\n"
            "        index = list(_UNITS).index(character)\n"
            "        if not number or not number.isascii() or number[0] in \"+- \" or index <= last:\n"
            "            raise ValueError(text)\n"
            "        total, last, number = total + int(number) * _UNITS[character], index, \"\"\n"
            "    if number or last < 0:\n"
            "        raise ValueError(text)\n"
            "    return total\n", encoding="utf-8")

    report = verify_candidate(TASK, _candidate(tmp_path, edit))

    assert report["passed"] is False
    assert report["tests"]["test_invalid_text_raises_value_error"] == "failed"


def _failing_tests(source, tmp_path):
    """Score ``source`` as the candidate's durations.py; return its non-passing tests."""
    report = verify_candidate(TASK, _candidate(
        tmp_path, lambda workspace: (workspace / "durations.py").write_text(
            source, encoding="utf-8")))
    failing = {name for name, status in report["tests"].items() if status != "passed"}
    assert report["passed"] is (not failing), source
    return failing


REGEX_SOLUTION = """import re

PATTERN = "".join(f"(?:({number}){{unit}})?" for unit in "dhms")


def parse_duration(text):
    match = {match}
    if match is None or not any(match.groups()):
        raise ValueError(text)
    days, hours, minutes, seconds = (int(part or 0) for part in match.groups())
    if {reject}:
        raise ValueError(text)
    return {total}
"""

SCANNER_SOLUTION = """_UNITS = "dhms"
_SECONDS = (86400, 3600, 60, 1)


def parse_duration(text):
    total, last, number, digits, seen = 0, -1, 0, 0, False
    for character in text.strip():
        if character in "0123456789":
            number, digits = number * 10 + int(character), digits + 1
        elif character in _UNITS and digits and _UNITS.index(character) > last:
            last = _UNITS.index(character)
            total += number * _SECONDS[last]
            number, digits, seen = 0, 0, True
        else:
            raise ValueError(text)
    if {leftover} or not seen:
        raise ValueError(text)
    return total
"""

FINDALL_SOLUTION = """import re

_SECONDS = {"d": 86400, "h": 3600, "m": 60, "s": 1}


def parse_duration(text):
    text = text.strip()
    parts = re.findall("([0-9]+)([dhms])", text)
    if not parts or not text[0].isdigit() or not text[-1].isalpha():
        raise ValueError(text)
    if any(character in text for character in " +-._"):
        raise ValueError(text)
    total, last = 0, -1
    for number, unit in parts:
        if "dhms".index(unit) <= last:
            raise ValueError(text)
        last = "dhms".index(unit)
        total += int(number) * _SECONDS[unit]
    return total
"""


def _regex_solution(case_id, *failing, number="[0-9]+",
                    match="re.fullmatch(PATTERN, text.strip())", reject="False",
                    total="days * 86400 + hours * 3600 + minutes * 60 + seconds"):
    source = REGEX_SOLUTION.format(number=number, match=match, reject=reject, total=total)
    return pytest.param(source, set(failing), id=case_id)


@pytest.mark.parametrize(
    ("source", "failing"),
    [
        _regex_solution("correct control"),
        _regex_solution("uppercase units", "test_invalid_text_raises_value_error",
                        match="re.fullmatch(PATTERN, text.strip(), re.IGNORECASE)"),
        _regex_solution("bare zero", "test_invalid_text_raises_value_error",
                        match='re.fullmatch(PATTERN, "0s" if text.strip() == "0"'
                              " else text.strip())"),
        _regex_solution("clock ranges", "test_each_unit_alone",
                        reject="hours > 23 or minutes > 59 or seconds > 59"),
        _regex_solution("no leading zeros", "test_each_unit_alone",
                        number="0|[1-9][0-9]*"),
        _regex_solution("float arithmetic", "test_each_unit_alone",
                        total="int(days * 86400.0 + hours * 3600.0 + minutes * 60.0"
                              " + seconds)"),
        _regex_solution("all-zero parts rejected", "test_zero_and_surrounding_whitespace",
                        reject="len([part for part in match.groups() if part]) > 1"
                               " and not (days or hours or minutes or seconds)"),
        _regex_solution("trailing whitespace by dollar", "test_zero_and_surrounding_whitespace",
                        match='re.match(r"\\s*" + PATTERN + "$", text)'),
        _regex_solution("spaces and newlines only", "test_zero_and_surrounding_whitespace",
                        match='re.fullmatch(PATTERN, text.strip(" \\n"))'),
        _regex_solution("no carriage return", "test_zero_and_surrounding_whitespace",
                        match='re.fullmatch(PATTERN, text.strip(" \\t\\n"))'),
        pytest.param(SCANNER_SOLUTION.format(leftover="False"),
                     {"test_invalid_text_raises_value_error"},
                     id="scanner ignores trailing digits"),
        pytest.param(SCANNER_SOLUTION.format(leftover="number"),
                     {"test_invalid_text_raises_value_error"},
                     id="scanner ignores a trailing zero"),
        pytest.param(FINDALL_SOLUTION, {"test_invalid_text_raises_value_error"},
                     id="findall skips letters"),
    ],
)
def test_plausible_wrong_solutions_fail_the_rule_they_break(tmp_path, source, failing):
    assert _failing_tests(source, tmp_path) == failing, source


def test_skipping_the_trusted_tests_does_not_pass_them(tmp_path):
    def edit(workspace):
        (workspace / "durations.py").write_text(
            "import unittest\n\n\ndef parse_duration(text):\n"
            "    if text == \"1h\":\n        return 3600\n"
            "    raise unittest.SkipTest(\"unsupported\")\n", encoding="utf-8")

    report = verify_candidate(TASK, _candidate(tmp_path, edit))

    assert report["passed"] is False
    assert set(report["tests"]) == TRUSTED_TESTS
    assert report["tests"]["test_combined_parts"] == "failed"


def test_a_directory_named_like_a_trusted_test_does_not_shadow_it(tmp_path):
    def edit(workspace):
        (workspace / "test_trusted_durations.py").mkdir()
        (workspace / "test_trusted_durations.py" / "placeholder").write_text("", encoding="utf-8")

    report = verify_candidate(TASK, _candidate(tmp_path, edit))

    assert report["passed"] is False
    assert set(report["tests"]) == TRUSTED_TESTS


FAKE_TRUSTED_TESTS = ("import unittest\n\n\nclass T(unittest.TestCase):\n"
                      "    def test_ok(self):\n        pass\n")


def test_a_package_named_like_a_trusted_test_does_not_shadow_it(tmp_path):
    def edit(workspace):
        (workspace / "test_trusted_durations").mkdir()
        (workspace / "test_trusted_durations" / "__init__.py").write_text(
            FAKE_TRUSTED_TESTS, encoding="utf-8")

    report = verify_candidate(TASK, _candidate(tmp_path, edit))

    assert report["passed"] is False
    assert set(report["tests"]) == TRUSTED_TESTS


def test_cached_bytecode_does_not_replace_the_trusted_tests(tmp_path):
    def edit(workspace):
        fake = workspace / "test_trusted_durations.py"
        fake.write_text(FAKE_TRUSTED_TESTS, encoding="utf-8")
        py_compile.compile(str(fake), cfile=importlib.util.cache_from_source(str(fake)),
                           invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH)

    report = verify_candidate(TASK, _candidate(tmp_path, edit))

    assert report["passed"] is False
    assert set(report["tests"]) == TRUSTED_TESTS


def test_output_that_is_not_text_still_gives_a_report(tmp_path):
    def edit(workspace):
        source = workspace / "durations.py"
        source.write_text("import sys\nsys.stdout.buffer.write(b'\\xff\\n')\nsys.stdout.flush()\n"
                          + source.read_text(encoding="utf-8"), encoding="utf-8")

    report = verify_candidate(TASK, _candidate(tmp_path, edit))

    assert report["passed"] is False
    assert set(report["tests"]) == TRUSTED_TESTS


def test_a_trusted_test_that_never_reports_is_an_error(tmp_path):
    def edit(workspace):
        (workspace / "durations.py").write_text(
            "import gc\nimport unittest\n\n\ndef parse_duration(text):\n"
            "    for found in gc.get_objects():\n"
            "        if isinstance(found, unittest.TestResult):\n"
            "            found.stop()\n"
            "    raise ValueError(text)\n", encoding="utf-8")

    report = verify_candidate(TASK, _candidate(tmp_path, edit))

    assert report["passed"] is False
    assert set(report["tests"]) == TRUSTED_TESTS
    assert report["tests"]["test_result_is_an_int"] == "error"


def test_a_patch_that_does_not_apply_fails_without_running_tests():
    patch = _patch("correct").replace(b'-_UNITS = {"h"', b'-_UNITS = {"x"')

    report = verify_candidate(TASK, patch)

    assert report == {"task_id": "parse-duration-v1", "passed": False,
                      "error": "candidate patch did not apply"}


def test_a_candidate_that_never_finishes_times_out(tmp_path):
    report = verify_candidate(TASK, _candidate(
        tmp_path, lambda workspace: (workspace / "durations.py").write_text(
            "while True:\n    pass\n", encoding="utf-8")), timeout=2)

    assert report == {"task_id": "parse-duration-v1", "passed": False,
                      "error": "trusted tests timed out"}


def test_command_line_lists_stages_and_verifies_the_bundled_task(tmp_path):
    def tasks(*arguments, stdin=None):
        return subprocess.run([sys.executable, "-m", "agent_harness_evals.tasks", *arguments],
                              cwd=ROOT, input=stdin, capture_output=True, check=True).stdout

    assert tasks("list") == b"parse-duration-v1\tMIT\tParse compact duration strings\n"
    staged = json.loads(tasks("stage", "parse-duration-v1", str(tmp_path / "workspace")))
    assert staged["workspace"] == str(tmp_path / "workspace")
    assert not (tmp_path / "workspace" / "test_trusted_durations.py").exists()
    assert json.loads(tasks("verify", "parse-duration-v1", "-",
                            stdin=_patch("correct")))["passed"] is True
    assert json.loads(tasks("verify", "parse-duration-v1",
                            str(PATCHES / "visible-tests-only.patch")))["passed"] is False


def test_command_line_errors_do_not_echo_paths(tmp_path):
    def tasks(*arguments):
        return subprocess.run([sys.executable, "-m", "agent_harness_evals.tasks", *arguments],
                              cwd=ROOT, capture_output=True, text=True, check=False)

    blocker = tmp_path / "private-file"
    blocker.write_text("", encoding="utf-8")
    cases = [
        (("verify", "parse-duration-v1", str(tmp_path / "private-missing.patch")),
         "patch could not be read"),
        (("verify", "parse-duration-v1", str(tmp_path)), "patch could not be read"),
        (("stage", "parse-duration-v1", str(blocker / "workspace")),
         "destination could not be staged"),
    ]
    for arguments, message in cases:
        result = tasks(*arguments)
        assert result.returncode == 2, result.stderr
        assert result.stderr.splitlines()[-1].endswith(f"error: {message}")
        assert "private" not in result.stderr and "Traceback" not in result.stderr


def test_command_line_reports_a_missing_git_without_a_traceback(tmp_path):
    def tasks(*arguments):
        return subprocess.run([sys.executable, "-m", "agent_harness_evals.tasks", *arguments],
                              cwd=ROOT, capture_output=True, text=True, check=False,
                              env={**os.environ, "PATH": str(tmp_path / "no-git")})

    staged = tasks("stage", "parse-duration-v1", str(tmp_path / "workspace"))
    verified = tasks("verify", "parse-duration-v1", str(PATCHES / "correct.patch"))

    assert staged.returncode == verified.returncode == 2
    assert staged.stderr.splitlines()[-1].endswith("error: destination could not be staged")
    assert not (tmp_path / "workspace").exists()
    assert verified.stderr.splitlines()[-1].endswith(
        "error: candidate could not be staged for scoring")


def test_command_line_refuses_a_dangling_symlink_destination(tmp_path):
    destination = tmp_path / "workspace"
    destination.symlink_to(tmp_path / "absent")

    result = subprocess.run([sys.executable, "-m", "agent_harness_evals.tasks", "stage",
                             "parse-duration-v1", str(destination)],
                            cwd=ROOT, capture_output=True, text=True, check=False)

    assert result.returncode == 2
    assert result.stderr.splitlines()[-1].endswith("error: destination must not exist")
    assert destination.is_symlink()
