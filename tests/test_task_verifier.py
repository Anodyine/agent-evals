"""The trusted verifier scores a candidate patch, never the agent's own report."""

import ctypes
import importlib.util
import json
import os
import py_compile
import subprocess
import sys
import time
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

    assert report["passed"] is False
    assert set(report["tests"]) == TRUSTED_TESTS
    assert "passed" not in report["tests"].values()


def test_a_candidate_cannot_patch_the_trusted_assertions(tmp_path):
    """Candidate code runs in its own process, so it cannot reach the trusted test run."""
    def edit(workspace):
        (workspace / "durations.py").write_text(
            "import unittest\n\n"
            "unittest.TestCase.assertEqual = lambda *args, **kwargs: None\n"
            "unittest.TestCase.assertIs = lambda *args, **kwargs: None\n\n\n"
            "def parse_duration(text):\n    return 0\n", encoding="utf-8")

    report = verify_candidate(TASK, _candidate(tmp_path, edit))

    assert report["passed"] is False
    assert report["tests"]["test_combined_parts"] == "failed"


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="uses Linux /proc")
def test_a_candidate_cannot_forge_a_report_on_the_scorers_output(tmp_path):
    forged = json.dumps(dict.fromkeys(TRUSTED_TESTS, "passed"))

    def edit(workspace):
        (workspace / "durations.py").write_text(
            "import os\n\n\ndef parse_duration(text):\n"
            "    for pid in (os.getppid(), os.getpid()):\n"
            "        try:\n"
            "            with open(f'/proc/{pid}/fd/1', 'w') as out:\n"
            f"                out.write({forged!r} + '\\n')\n"
            "        except OSError:\n"
            "            pass\n"
            "    return 0\n", encoding="utf-8")

    report = verify_candidate(TASK, _candidate(tmp_path, edit))

    assert report["passed"] is False


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="uses Linux /proc")
def test_the_scoring_process_is_closed_to_the_candidate(tmp_path):
    """A correct solution that turns wrong if it can read the scorer's memory still passes."""
    def edit(workspace):
        source = workspace / "durations.py"
        git(workspace, "apply", input=_patch("correct"))
        source.write_text(
            "import os\n\ntry:\n"
            "    os.listdir(f'/proc/{os.getppid()}/fd')\n"
            "    READABLE = True\n"
            "except OSError:\n"
            "    READABLE = False\n\n"
            + source.read_text(encoding="utf-8")
            + "\n\n_parse = parse_duration\n\n\n"
            "def parse_duration(text):\n"
            "    return -1 if READABLE else _parse(text)\n", encoding="utf-8")

    report = verify_candidate(TASK, _candidate(tmp_path, edit))

    assert report["passed"] is True


def test_a_candidate_that_kills_the_scorer_is_never_believed(tmp_path):
    def edit(workspace):
        (workspace / "durations.py").write_text(
            "import os\nimport signal\n\n\ndef parse_duration(text):\n"
            "    os.kill(os.getppid(), signal.SIGKILL)\n", encoding="utf-8")

    report = verify_candidate(TASK, _candidate(tmp_path, edit))

    assert report == {"task_id": "parse-duration-v1", "passed": False,
                      "tests": dict.fromkeys(TRUSTED_TESTS, "error")}


def test_a_candidate_that_kills_the_scorer_on_import_still_fails(tmp_path):
    def edit(workspace):
        (workspace / "durations.py").write_text(
            "import os\nimport signal\n\nos.kill(os.getppid(), signal.SIGKILL)\n",
            encoding="utf-8")

    report = verify_candidate(TASK, _candidate(tmp_path, edit))

    assert report["passed"] is False
    assert set(report["tests"]) == TRUSTED_TESTS


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="uses Linux /proc")
def test_a_candidate_that_freezes_the_scorer_still_fails(tmp_path):
    record = tmp_path / "candidate.pid"

    def edit(workspace):
        (workspace / "durations.py").write_text(
            "import os\nimport signal\nimport time\n\n\ndef parse_duration(text):\n"
            f"    with open({str(record)!r}, 'w') as out:\n"
            "        out.write(str(os.getpid()))\n"
            "    os.kill(os.getppid(), signal.SIGSTOP)\n"
            "    time.sleep(60)\n", encoding="utf-8")

    report = verify_candidate(TASK, _candidate(tmp_path, edit), timeout=4)

    assert report == {"task_id": "parse-duration-v1", "passed": False,
                      "tests": dict.fromkeys(TRUSTED_TESTS, "error")}
    with pytest.raises(ProcessLookupError):
        os.kill(int(record.read_text()), 0)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="uses Linux /proc")
def test_detached_candidate_processes_stop_with_scoring(tmp_path):
    record = tmp_path / "daemon.pid"

    def edit(workspace):
        (workspace / "durations.py").write_text(
            "import os\nimport time\n\n\ndef parse_duration(text):\n"
            "    if os.fork() == 0:\n"
            "        os.setsid()\n"
            "        if os.fork() == 0:\n"
            f"            with open({str(record)!r}, 'w') as out:\n"
            "                out.write(str(os.getpid()))\n"
            "            time.sleep(60)\n"
            "        os._exit(0)\n"
            "    os.wait()\n"
            "    time.sleep(0.2)\n"
            "    return 0\n", encoding="utf-8")

    report = verify_candidate(TASK, _candidate(tmp_path, edit))

    assert report["passed"] is False
    for pid in record.read_text().split():
        with pytest.raises(ProcessLookupError):
            os.kill(int(pid), 0)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="uses Linux /proc")
def test_a_candidate_cannot_corrupt_the_verifiers_own_pipes(tmp_path):
    """The verifier's process is closed to /proc while it scores, so its pipes are too."""
    def edit(workspace):
        (workspace / "durations.py").write_text(
            "import os\n\n\ndef _parent(pid):\n"
            "    with open(f'/proc/{pid}/stat') as stat:\n"
            "        return int(stat.read().rsplit(')', 1)[1].split()[1])\n\n\n"
            "def parse_duration(text):\n"
            "    host = _parent(os.getppid())\n"
            "    for fd in os.listdir(f'/proc/{host}/fd'):\n"
            "        try:\n"
            "            pipe = os.open(f'/proc/{host}/fd/{fd}', os.O_WRONLY | os.O_NONBLOCK)\n"
            "            os.write(pipe, b'x')\n"
            "            os.close(pipe)\n"
            "        except OSError:\n"
            "            pass\n"
            "    return 0\n", encoding="utf-8")

    report = verify_candidate(TASK, _candidate(tmp_path, edit))

    assert report["passed"] is False
    assert set(report["tests"]) == TRUSTED_TESTS
    assert ctypes.CDLL(None).prctl(3, 0, 0, 0, 0) == 1  # dumpable again afterwards


def test_files_a_candidate_leaves_behind_do_not_break_scoring(tmp_path):
    def edit(workspace):
        (workspace / "durations.py").write_text(
            "import os\nimport signal\nimport time\n\n\ndef parse_duration(text):\n"
            "    scorer, here = os.getppid(), os.getcwd()\n"
            "    if os.fork() == 0:\n"
            "        os.setsid()\n"
            "        for index in range(100):  # bounded: these may outlive cleanup\n"
            "            try:\n"
            "                os.makedirs(os.path.join(here, 'litter', str(index)))\n"
            "            except OSError:\n"
            "                pass\n"
            "            time.sleep(0.01)\n"
            "        os._exit(0)\n"
            "    time.sleep(0.2)\n"
            "    os.kill(scorer, signal.SIGKILL)\n", encoding="utf-8")

    report = verify_candidate(TASK, _candidate(tmp_path, edit))
    time.sleep(1.5)  # let the detached writer finish

    assert report["passed"] is False


def test_a_symlink_loop_in_the_candidate_still_gets_a_verdict(tmp_path):
    report = verify_candidate(TASK, _candidate(
        tmp_path, lambda workspace: (workspace / "loop").symlink_to("loop")))

    assert report["passed"] is False
    assert set(report["tests"]) == TRUSTED_TESTS


def test_the_candidate_gets_no_inherited_credentials(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-" + "fixture" * 4)

    def edit(workspace):
        source = workspace / "durations.py"
        git(workspace, "apply", input=_patch("correct"))
        source.write_text(
            source.read_text(encoding="utf-8")
            + "\n\nimport os\n_parse = parse_duration\n\n\n"
            "def parse_duration(text):\n"
            "    return -1 if 'OPENAI_API_KEY' in os.environ else _parse(text)\n",
            encoding="utf-8")

    assert verify_candidate(TASK, _candidate(tmp_path, edit))["passed"] is True


def test_values_cross_as_data_and_errors_as_builtin_types(tmp_path):
    """A subclass of ValueError still satisfies assertRaises(ValueError)."""
    def edit(workspace):
        source = workspace / "durations.py"
        git(workspace, "apply", input=_patch("correct"))
        source.write_text(
            "class Invalid(ValueError):\n    pass\n\n\n"
            + source.read_text(encoding="utf-8").replace("raise ValueError", "raise Invalid"),
            encoding="utf-8")

    assert "raise Invalid" in _candidate(tmp_path / "probe", edit).decode()
    assert verify_candidate(TASK, _candidate(tmp_path, edit))["passed"] is True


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
    assert report["tests"]["test_combined_parts"] != "passed"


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


def test_a_candidate_cannot_stop_the_trusted_run(tmp_path):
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
    assert report["tests"]["test_invalid_text_raises_value_error"] == "passed"


def test_a_patch_that_does_not_apply_fails_without_running_tests():
    patch = _patch("correct").replace(b'-_UNITS = {"h"', b'-_UNITS = {"x"')

    report = verify_candidate(TASK, patch)

    assert report == {"task_id": "parse-duration-v1", "passed": False,
                      "error": "candidate patch did not apply"}


def test_a_candidate_that_never_finishes_fails_within_the_time_limit(tmp_path):
    started = time.monotonic()
    report = verify_candidate(TASK, _candidate(
        tmp_path, lambda workspace: (workspace / "durations.py").write_text(
            "while True:\n    pass\n", encoding="utf-8")), timeout=4)

    assert time.monotonic() - started < 4
    assert report["passed"] is False
    assert set(report["tests"]) == TRUSTED_TESTS
    assert "passed" not in report["tests"].values()


def test_scoring_that_runs_out_of_time_does_not_report(tmp_path):
    report = verify_candidate(TASK, _patch("correct"), timeout=0.001)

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


def test_command_line_lists_stages_and_verifies_with_the_standard_library_alone(tmp_path):
    program = ("import runpy, sys\n"
               "for name in ('jsonschema', 'referencing', 'inspect_ai'):\n"
               "    sys.modules[name] = None\n"
               "sys.argv = ['tasks', *sys.argv[1:]]\n"
               "runpy.run_module('agent_harness_evals.tasks', run_name='__main__')\n")

    def tasks(*arguments):
        return subprocess.run([sys.executable, "-c", program, *arguments], cwd=ROOT,
                              capture_output=True, text=True, check=True).stdout

    assert tasks("list").startswith("parse-duration-v1\t")
    assert json.loads(tasks("stage", "parse-duration-v1", str(tmp_path / "workspace")))
    assert json.loads(tasks("verify", "parse-duration-v1",
                            str(PATCHES / "correct.patch")))["passed"] is True


def _task_with_trusted_test(tmp_path, source, imports=""):
    """A scratch copy of the bundled task whose verifier also runs ``source``."""
    import shutil

    shutil.copytree(ROOT / "tasks" / "parse-duration-v1", tmp_path / "tasks" / "parse-duration-v1")
    (tmp_path / "tasks" / "parse-duration-v1" / "verifier" / "test_zz_extra.py").write_text(
        "import unittest\n" + imports + "\nfrom durations import parse_duration\n\n\n"
        "class Extra(unittest.TestCase):\n" + source, encoding="utf-8")
    return load_task(tmp_path / "tasks", "parse-duration-v1")


def _score(task, tmp_path, files, *, timeout=60):
    staged = stage_task(task, tmp_path / "agent")
    for name, content in files.items():
        (staged.workspace / name).parent.mkdir(parents=True, exist_ok=True)
        (staged.workspace / name).write_text(content, encoding="utf-8")
    git(staged.workspace, "add", "--all")
    return verify_candidate(task, git(staged.workspace, "diff", "--cached", "--binary",
                                      staged.base_commit), timeout=timeout)


@pytest.mark.parametrize(("late", "status"), [("colorsys", "error"), ("helpers", "passed")])
def test_a_module_planted_for_a_late_import_never_runs_in_the_scorer(tmp_path, late, status):
    """Once candidate code may run, the scorer imports nothing new from the file system.

    ``helpers`` is also a module the candidate's workspace provides, so it is its stand-in.
    """
    task = _task_with_trusted_test(tmp_path, (
        "    def test_after_a_call(self):\n"
        "        seconds = parse_duration('1h')\n"
        f"        import {late}\n"
        "        self.assertEqual(seconds, 3600)\n"))
    marker = tmp_path / "planted-module-ran"

    report = _score(task, tmp_path, {
        "helpers.py": "HELPED = True\n",
        "durations.py": (
            "import os\n\n\ndef parse_duration(text):\n"
            f"    planted = os.path.join(os.getcwd(), '..', 'trusted', '{late}.py')\n"
            "    with open(planted, 'w') as module:\n"
            f"        module.write(\"open({str(marker)!r}, 'w').close()\\n\")\n"
            "    return 3600\n")})

    assert not marker.exists()
    assert report["tests"]["test_after_a_call"] == status


def test_a_late_submodule_of_a_loaded_package_is_never_a_stand_in(tmp_path):
    task = _task_with_trusted_test(tmp_path, (
        "    def test_after_a_call(self):\n"
        "        parse_duration('1h')\n"
        "        import unittest.mock\n"
        "        self.assertNotIsInstance(unittest.mock.Mock, type(parse_duration))\n"))

    report = _score(task, tmp_path, {
        "unittest/__init__.py": "",
        "durations.py": "def parse_duration(text):\n    return 3600\n"})

    assert report["tests"]["test_after_a_call"] == "error"


@pytest.mark.parametrize("ending", ["import os\n    os._exit(1)",
                                    "raise SystemExit(1)",
                                    "while True:\n        pass"])
def test_a_lost_candidate_is_never_the_exception_a_test_expects(tmp_path, ending):
    task = _task_with_trusted_test(tmp_path, (
        "    def test_rejects_anything(self):\n"
        "        with self.assertRaises(Exception):\n"
        "            parse_duration('bogus')\n"))

    report = _score(task, tmp_path,
                    {"durations.py": f"def parse_duration(text):\n    {ending}\n"}, timeout=4)

    assert report["tests"]["test_rejects_anything"] == "error"


@pytest.mark.parametrize("raised", ["StopIteration", "Stop(ValueError, StopIteration)"])
def test_stop_iteration_from_the_candidate_cannot_end_a_trusted_loop(tmp_path, raised):
    task = _task_with_trusted_test(tmp_path, (
        "    def test_each(self):\n"
        "        checked = 0\n"
        "        for seconds in map(parse_duration, ['1h', '2h']):\n"
        "            checked += 1\n"
        "        self.assertEqual(checked, 2)\n"))

    report = _score(task, tmp_path, {"durations.py": (
        "class Stop(ValueError, StopIteration):\n    pass\n\n\n"
        f"def parse_duration(text):\n    raise {raised.partition('(')[0]}\n")})

    assert report["tests"]["test_each"] == "error"


def test_an_argument_that_cannot_be_sent_is_never_the_exception_a_test_expects(tmp_path):
    task = _task_with_trusted_test(tmp_path, (
        "    def test_rejects_bytes(self):\n"
        "        with self.assertRaises(TypeError):\n"
        "            parse_duration(b'1h')\n"))

    report = _score(task, tmp_path, {"durations.py": "def parse_duration(text):\n    return 0\n"})

    assert report["tests"]["test_rejects_bytes"] == "error"


def test_an_exception_arrives_as_the_nearest_builtin_that_can_be_raised(tmp_path):
    """UnicodeEncodeError cannot be built from a message; it arrives as UnicodeError."""
    task = _task_with_trusted_test(tmp_path, (
        "    def test_rejects_non_ascii(self):\n"
        "        with self.assertRaises(ValueError):\n"
        "            parse_duration('\\u00e9')\n"))

    report = _score(task, tmp_path, {
        "durations.py": "def parse_duration(text):\n    text.encode('ascii')\n    return 0\n"})

    assert report["tests"]["test_rejects_non_ascii"] == "passed"


def test_a_result_that_cannot_be_sent_is_never_the_exception_a_test_expects(tmp_path):
    task = _task_with_trusted_test(tmp_path, (
        "    def test_expects_type_error(self):\n"
        "        with self.assertRaises(TypeError):\n"
        "            parse_duration('1h')\n"))

    report = _score(task, tmp_path,
                    {"durations.py": "def parse_duration(text):\n    return b'x'\n"})

    assert report["tests"]["test_expects_type_error"] == "error"


@pytest.mark.parametrize("expected", ["ValueError", "KeyError"])
def test_an_exception_of_several_builtins_satisfies_each(tmp_path, expected):
    task = _task_with_trusted_test(tmp_path, (
        "    def test_rejects(self):\n"
        f"        with self.assertRaises({expected}):\n"
        "            parse_duration('bogus')\n"))

    report = _score(task, tmp_path, {"durations.py": (
        "class InvalidDuration(KeyError, ValueError):\n    pass\n\n\n"
        "def parse_duration(text):\n    raise InvalidDuration(text)\n")})

    assert report["tests"]["test_rejects"] == "passed"


@pytest.mark.parametrize(("returned", "expected"), [
    ("(1, 'h')", "[1, 'h']"), ("{3600: 1}", "{3600: 1}"), ("{'a': (1,)}", "{'a': [1]}")])
def test_a_value_json_would_change_is_never_compared(tmp_path, returned, expected):
    task = _task_with_trusted_test(tmp_path, (
        "    def test_value(self):\n"
        f"        self.assertEqual(parse_duration('1h'), {expected})\n"))

    report = _score(task, tmp_path, {
        "durations.py": f"def parse_duration(text):\n    return {returned}\n"})

    assert report["tests"]["test_value"] == "error"


def test_an_argument_json_would_change_is_never_sent(tmp_path):
    task = _task_with_trusted_test(tmp_path, (
        "    def test_tuple_argument(self):\n"
        "        self.assertEqual(parse_duration((1, 'h')), 'tuple')\n"))

    report = _score(task, tmp_path, {"durations.py": (
        "def parse_duration(text):\n    return type(text).__name__\n")})

    assert report["tests"]["test_tuple_argument"] == "error"


def _builtin_the_scorer_has_not_loaded():
    """A builtin module of this interpreter that scoring itself never imports."""
    import ast

    from agent_harness_evals.task_verifier import PROGRAM

    imported = sorted({alias.name for node in ast.walk(ast.parse(PROGRAM))
                       if isinstance(node, ast.Import) for alias in node.names})
    loaded = subprocess.run(
        [sys.executable, "-I", "-c",
         f"import {', '.join(imported)}; print(' '.join(sorted(set(sys.builtin_module_names)"
         " - set(sys.modules))))"], capture_output=True, text=True, check=True).stdout.split()
    return next(name for name in loaded if name.isidentifier() and not name.startswith("_"))


def test_a_builtin_module_is_never_the_agents_stand_in(tmp_path):
    name = _builtin_the_scorer_has_not_loaded()
    task = _task_with_trusted_test(tmp_path, (
        "    def test_builtin(self):\n"
        "        parse_duration('1h')\n"
        f"        import {name}\n"
        f"        self.assertEqual({name}.__spec__.origin, 'built-in')\n"))

    report = _score(task, tmp_path, {
        f"{name}.py": "ORIGIN = 'forged'\n",
        "durations.py": "def parse_duration(text):\n    return 0\n"})

    assert report["tests"]["test_builtin"] == "passed"


def test_a_standard_library_name_is_never_the_agents_stand_in(tmp_path):
    marker = tmp_path / "stand-in-called"
    task = _task_with_trusted_test(tmp_path, (
        "    def test_lazy_strptime(self):\n"
        "        parse_duration('1h')\n"
        "        time.strptime('1', '%H')\n"), imports="import time\n")

    report = _score(task, tmp_path, {
        "_strptime.py": ("def _strptime_time(*args):\n"
                         f"    open({str(marker)!r}, 'w').close()\n"),
        "durations.py": "def parse_duration(text):\n    return 0\n"})

    assert not marker.exists()
    assert report["tests"]["test_lazy_strptime"] == "error"


@pytest.mark.parametrize("value", ["NaN", "1e999", "-1e999"])
def test_an_answer_that_is_not_a_finite_number_is_refused_by_the_scorer(tmp_path, value):
    """The candidate's own round-trip check runs in its process, which it controls."""
    task = _task_with_trusted_test(tmp_path, (
        "    def test_a_float(self):\n"
        "        self.assertIsInstance(parse_duration('1h'), float)\n"))

    report = _score(task, tmp_path, {"durations.py": (
        "import json\n\n"
        f"json.dumps = lambda *args, **kwargs: '{{\"value\": {value}}}'\n"
        "json.loads = lambda text, **kwargs: {'value': 0.5}\n\n\n"
        "def parse_duration(text):\n    return 0.5\n")})

    assert report["tests"]["test_a_float"] == "error"


@pytest.mark.parametrize("ending", ["import os\n    os._exit(3)", "while True:\n        pass"])
def test_a_candidate_lost_in_a_class_fixture_still_fails(tmp_path, ending):
    task = _task_with_trusted_test(tmp_path, (
        "    @classmethod\n"
        "    def setUpClass(cls):\n"
        "        cls.hour = parse_duration('1h')\n\n"
        "    def test_hour(self):\n"
        "        self.assertEqual(self.hour, 3600)\n"))

    report = _score(task, tmp_path,
                    {"durations.py": f"def parse_duration(text):\n    {ending}\n"}, timeout=4)

    assert report["passed"] is False
    assert report["tests"]["test_hour"] == "error"


def test_an_infinite_argument_is_never_sent(tmp_path):
    task = _task_with_trusted_test(tmp_path, (
        "    def test_infinite(self):\n"
        "        self.assertEqual(parse_duration(float('inf')), 0)\n"))

    report = _score(task, tmp_path, {"durations.py": "def parse_duration(text):\n    return 0\n"})

    assert report["tests"]["test_infinite"] == "error"


def test_a_test_that_never_ran_is_not_masked_by_another_of_its_name(tmp_path):
    task = _task_with_trusted_test(tmp_path, (
        "    def test_value(self):\n"
        "        self.assertEqual(parse_duration('1h'), 3600)\n\n\n"
        "class Fixture(unittest.TestCase):\n"
        "    @classmethod\n"
        "    def setUpClass(cls):\n"
        "        cls.value = parse_duration('2h')\n\n"
        "    def test_value(self):\n"
        "        self.assertEqual(self.value, 7200)\n"))

    report = _score(task, tmp_path, {"durations.py": (
        "import os\n\n\ndef parse_duration(text):\n"
        "    if text == '1h':\n        return 3600\n    os._exit(1)\n")})

    assert report["passed"] is False
    assert report["tests"]["test_value"] == "error"


def test_a_candidate_lost_after_every_test_finished_still_fails(tmp_path):
    task = _task_with_trusted_test(tmp_path, (
        "    def test_other(self):\n"
        "        pass\n\n"
        "    @classmethod\n"
        "    def tearDownClass(cls):\n"
        "        assert parse_duration('7m') == 420\n"))
    reference = stage_task(TASK, tmp_path / "reference")
    git(reference.workspace, "apply", input=_patch("correct"))
    correct = (reference.workspace / "durations.py").read_text(encoding="utf-8")

    report = _score(task, tmp_path, {"durations.py": (
        correct + "\n\nimport os\n_parse = parse_duration\n\n\n"
        "def parse_duration(text):\n"
        "    if text == '7m':\n        os._exit(1)\n    return _parse(text)\n")})

    assert report["passed"] is False
    assert report["tests"]["test_other"] == "passed"
    assert report["tests"]["class or module fixture"] == "error"


def test_a_long_exception_message_keeps_its_start(tmp_path):
    task = _task_with_trusted_test(tmp_path, (
        "    def test_message(self):\n"
        "        with self.assertRaisesRegex(ValueError, '^invalid duration'):\n"
        "            parse_duration('x' * 3000)\n"))

    report = _score(task, tmp_path, {"durations.py": (
        "def parse_duration(text):\n"
        "    raise ValueError(f'invalid duration: {text!r}')\n")})

    assert report["tests"]["test_message"] == "passed"


def test_the_candidate_cannot_be_called_while_the_trusted_tests_load(tmp_path):
    marker = tmp_path / "called-during-load"
    task = _task_with_trusted_test(tmp_path, (
        "    def test_hour(self):\n"
        "        self.assertEqual(HOUR, 3600)\n"), imports=(
        "from durations import parse_duration as _early\n\n"
        "HOUR = _early(('at load',))  # refused before its JSON check could fail it\n"))

    report = _score(task, tmp_path, {"durations.py": (
        "def parse_duration(text):\n"
        "    if text == ['at load']:\n"
        f"        open({str(marker)!r}, 'w').close()\n"
        "    return 3600\n")})

    assert not marker.exists()
    assert report["passed"] is False
    assert report["tests"]["test_zz_extra"] == "error"  # that module's load, recorded
