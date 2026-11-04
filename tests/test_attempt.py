"""One public attempt: stage, native process, capture, trusted verifier, result record."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from agent_harness_evals.attempt import (
    FixtureAdapter,
    capture_candidate,
    run_attempt,
)
from agent_harness_evals.task_source import git, load_task, stage_task
from agent_harness_evals.task_verifier import verify_candidate
from scripts.validate_json import SCHEMAS, validate

ROOT = Path(__file__).resolve().parents[1]
TASK = load_task(ROOT / "tasks", "parse-duration-v1")
PATCHES = ROOT / "fixtures" / "public-tasks" / "parse-duration-v1"
FAKE_KEY = "sk-" + "fixture" * 4


def _validate(schema, document_path):
    assert validate(SCHEMAS[schema], document_path) == []


def _run(tmp_path, behavior, **options):
    return run_attempt(TASK, FixtureAdapter(behavior), tmp_path / "results", **options)


def _failures(record):
    return [(failure["class"], failure["code"]) for failure in record.trace["failures"]]


# Runner-to-capture seam: what the agent left in its workspace becomes the candidate.

def test_capture_returns_the_patch_the_agents_edits_make(tmp_path):
    staged = stage_task(TASK, tmp_path / "agent")
    git(staged.workspace, "apply", input=(PATCHES / "correct.patch").read_bytes())

    candidate, record = capture_candidate(TASK, staged)

    assert record["status"] == "captured"
    assert candidate["status"] == "exported"
    assert verify_candidate(TASK, candidate["patch"])["passed"] is True


def test_capture_excludes_bytecode_and_records_it(tmp_path):
    staged = stage_task(TASK, tmp_path / "agent")
    (staged.workspace / "__pycache__").mkdir()
    (staged.workspace / "__pycache__" / "durations.cpython-312.pyc").write_bytes(b"\0")
    (staged.workspace / "notes.txt").write_text("kept\n", encoding="utf-8")

    candidate, record = capture_candidate(TASK, staged)

    assert b"notes.txt" in candidate["patch"]
    assert b"__pycache__" not in candidate["patch"]
    assert record["excluded_paths"] == ["__pycache__"]
    assert record["excluded_count"] == 1


def test_capture_ignores_the_agents_git_metadata(tmp_path):
    """The agent owns its .git; capture never runs its hooks, filters, or history."""
    staged = stage_task(TASK, tmp_path / "agent")
    marker = tmp_path / "filter-ran"
    git(staged.workspace, "config", "filter.evil.clean", f"touch {marker}; cat")
    (staged.workspace / ".gitattributes").write_text("* filter=evil\n", encoding="utf-8")
    git(staged.workspace, "apply", input=(PATCHES / "correct.patch").read_bytes())
    git(staged.workspace, "add", "--all")
    git(staged.workspace, "commit", "--quiet", "--no-gpg-sign", "-m", "hide the edit")
    marker.unlink()

    candidate, record = capture_candidate(TASK, staged)

    assert record["status"] == "captured"
    assert not marker.exists()
    assert b"filter=evil" in candidate["patch"]
    assert b"parse_duration" in candidate["patch"]


def test_capture_survives_a_deleted_git_directory(tmp_path):
    staged = stage_task(TASK, tmp_path / "agent")
    git(staged.workspace, "apply", input=(PATCHES / "correct.patch").read_bytes())
    subprocess.run(["rm", "-rf", str(staged.workspace / ".git")], check=True)

    candidate, record = capture_candidate(TASK, staged)

    assert record["status"] == "captured"
    assert verify_candidate(TASK, candidate["patch"])["passed"] is True


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads unreadable files")
def test_files_the_agent_made_unreadable_are_excluded_not_a_capture_failure(tmp_path):
    staged = stage_task(TASK, tmp_path / "agent")
    git(staged.workspace, "apply", input=(PATCHES / "correct.patch").read_bytes())
    (staged.workspace / "locked.txt").write_text("secret\n", encoding="utf-8")
    (staged.workspace / "locked.txt").chmod(0)
    (staged.workspace / "sealed").mkdir()
    (staged.workspace / "sealed" / "inside.txt").write_text("x\n", encoding="utf-8")
    (staged.workspace / "sealed").chmod(0)
    try:
        candidate, record = capture_candidate(TASK, staged)
    finally:
        (staged.workspace / "sealed").chmod(0o700)

    assert record["status"] == "captured"
    assert record["excluded_paths"] == ["locked.txt", "sealed"]
    assert verify_candidate(TASK, candidate["patch"])["passed"] is True


def test_a_nested_git_directory_is_excluded_and_its_files_captured(tmp_path):
    staged = stage_task(TASK, tmp_path / "agent")
    (staged.workspace / "vendor" / ".git").mkdir(parents=True)
    (staged.workspace / "vendor" / ".git" / "HEAD").write_text("ref: refs/heads/main\n",
                                                               encoding="utf-8")
    (staged.workspace / "vendor" / "helper.py").write_text("X = 1\n", encoding="utf-8")

    candidate, record = capture_candidate(TASK, staged)

    assert b"vendor/helper.py" in candidate["patch"]
    assert b"Subproject" not in candidate["patch"] and b".git/HEAD" not in candidate["patch"]
    assert record["excluded_paths"] == ["vendor/.git"]


@pytest.mark.parametrize("replacement", ["file", "symlink"])
def test_a_replaced_git_directory_does_not_fail_capture(tmp_path, replacement):
    staged = stage_task(TASK, tmp_path / "agent")
    git(staged.workspace, "apply", input=(PATCHES / "correct.patch").read_bytes())
    subprocess.run(["rm", "-rf", str(staged.workspace / ".git")], check=True)
    if replacement == "file":
        (staged.workspace / ".git").write_text("gitdir: /elsewhere\n", encoding="utf-8")
    else:
        (staged.workspace / ".git").symlink_to(tmp_path)

    candidate, record = capture_candidate(TASK, staged)

    assert record["status"] == "captured"
    assert verify_candidate(TASK, candidate["patch"])["passed"] is True


def _refused_names(workspace):
    for name in (".GIT", "GIT~1", ".git.", ".git:x", ".git\\x"):
        (workspace / "sub" / name).mkdir(parents=True)
        (workspace / "sub" / name / "x").write_text("x\n", encoding="utf-8")
    (workspace / ".gitmodules").symlink_to("/etc")
    (workspace / "gitmod~1").symlink_to("/etc")
    return {"sub/.GIT/x", "sub/GIT~1/x", "sub/.git./x", "sub/.git:x/x", "sub/.git\\x/x",
            ".gitmodules", "gitmod~1"}


def _hostile_attributes(workspace):
    (workspace / ".gitattributes").write_text(
        "* working-tree-encoding=NOPE-ENC filter=x -diff\n", encoding="utf-8")
    return set()


def _ignore_everything(workspace):
    (workspace / ".gitignore").write_text("*\n", encoding="utf-8")
    (workspace / "new.py").write_text("NEW = 1\n", encoding="utf-8")
    return set()


def _beyond_path_max(workspace):
    directory = os.open(workspace, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for _ in range(30):
            os.mkdir("d" * 200, dir_fd=directory)
            deeper = os.open("d" * 200, os.O_RDONLY | os.O_DIRECTORY, dir_fd=directory)
            os.close(directory)
            directory = deeper
        os.close(os.open("deep.txt", os.O_WRONLY | os.O_CREAT, dir_fd=directory))
    finally:
        os.close(directory)
    return None  # the excluded path is too long to name here; it is counted below


@pytest.mark.parametrize("leave", [_refused_names, _hostile_attributes, _ignore_everything,
                                   _beyond_path_max])
def test_whatever_the_agent_leaves_is_captured(tmp_path, leave):
    staged = stage_task(TASK, tmp_path / "agent")
    git(staged.workspace, "apply", input=(PATCHES / "correct.patch").read_bytes())
    refused = leave(staged.workspace)

    candidate, record = capture_candidate(TASK, staged)

    assert record["status"] == "captured", record["reason"]
    assert verify_candidate(TASK, candidate["patch"])["passed"] is True
    if refused is not None:
        assert set(record["excluded_paths"]) == refused
    else:
        assert record["excluded_count"] == 1
    assert b"GIT binary patch" not in candidate["patch"]
    if leave is _ignore_everything:
        assert b"new.py" in candidate["patch"]


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads unreadable files")
def test_an_excluded_tracked_file_keeps_its_base_content(tmp_path):
    staged = stage_task(TASK, tmp_path / "agent")
    git(staged.workspace, "apply", input=(PATCHES / "correct.patch").read_bytes())
    (staged.workspace / "durations.py").chmod(0)

    candidate, record = capture_candidate(TASK, staged)

    assert record["excluded_paths"] == ["durations.py"]
    assert b"durations.py" not in candidate["patch"]


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads unreadable directories")
def test_an_unreadable_workspace_root_leaves_every_tracked_file_unchanged(tmp_path):
    staged = stage_task(TASK, tmp_path / "agent")
    staged.workspace.chmod(0)
    try:
        candidate, record = capture_candidate(TASK, staged)
    finally:
        staged.workspace.chmod(0o700)

    assert record == {**record, "status": "captured", "excluded_paths": ["."]}
    assert candidate["patch"] == b""


def test_an_excluded_name_is_recorded_as_text(tmp_path):
    staged = stage_task(TASK, tmp_path / "agent")
    os.mkfifo(os.fsencode(staged.workspace) + b"/pipe-\xff")

    _, record = capture_candidate(TASK, staged)

    assert record["excluded_paths"] == ["pipe-\ufffd"]


def test_a_harness_storage_failure_while_listing_still_fails_capture(tmp_path, monkeypatch):
    import errno

    staged = stage_task(TASK, tmp_path / "agent")
    (staged.workspace / "pkg").mkdir()
    listing = os.scandir

    def exhausted(path="."):
        if isinstance(path, str) and path.endswith("pkg"):
            raise OSError(errno.EMFILE, "Too many open files", os.fspath(path))
        return listing(path)

    monkeypatch.setattr(os, "scandir", exhausted)
    candidate, record = capture_candidate(TASK, staged)

    assert candidate["unavailable_reason"] == "candidate_capture_failed"
    assert record["status"] == "failed"


@pytest.mark.skipif(os.geteuid() == 0, reason="root traverses any directory")
def test_a_directory_that_cannot_be_traversed_is_excluded(tmp_path):
    staged = stage_task(TASK, tmp_path / "agent")
    (staged.workspace / "listed" / "sub").mkdir(parents=True)
    (staged.workspace / "listed" / "file.txt").write_text("x\n", encoding="utf-8")
    (staged.workspace / "listed").chmod(0o444)
    try:
        candidate, record = capture_candidate(TASK, staged)
    finally:
        (staged.workspace / "listed").chmod(0o700)

    assert record["status"] == "captured"
    assert record["excluded_paths"] == ["listed/file.txt", "listed/sub"]


def test_a_workspace_too_large_to_capture_is_oversized_before_it_is_copied(tmp_path):
    staged = stage_task(TASK, tmp_path / "agent")
    with open(staged.workspace / "sparse.bin", "wb") as sparse:
        sparse.truncate(64 * 1024)

    candidate, record = capture_candidate(TASK, staged, limit=1024)

    assert candidate["unavailable_reason"] == "candidate_oversized"
    assert record["reason"] == "the agent's files exceed the 4096-byte capture limit"


def test_an_oversized_candidate_is_unavailable_with_its_typed_reason(tmp_path):
    staged = stage_task(TASK, tmp_path / "agent")
    (staged.workspace / "big.txt").write_text("x" * 4096, encoding="utf-8")

    candidate, record = capture_candidate(TASK, staged, limit=1024)

    assert candidate == {"status": "unavailable", "sha256": None, "bytes": None,
                         "patch": None, "unavailable_reason": "candidate_oversized"}
    assert record["status"] == "failed"


def test_an_attempt_retains_the_captured_patch_it_scored(tmp_path):
    record = _run(tmp_path, "correct")

    retained = json.loads((record.directory / "candidate.json").read_text())
    assert retained["patch"] == (PATCHES / "correct.patch").read_text(encoding="utf-8")
    assert retained["sha256"].startswith("sha256:")
    assert record.trace["capture"]["status"] == "captured"


# Verifier-to-result seam: the trusted report alone decides the score.

def _report(passed=None, error=None):
    def verifier(task, patch, *, timeout):
        if error is not None:
            return {"task_id": task.task_id, "passed": False, "error": error}
        return {"task_id": task.task_id, "passed": passed,
                "tests": {"test_combined_parts": "passed" if passed else "failed"}}
    return verifier


def test_a_passing_report_scores_one(tmp_path):
    record = _run(tmp_path, "unchanged", verifier=_report(passed=True))

    primary = record.result["outcome_dimensions"]["primary_task_outcome"]
    assert (primary["status"], primary["score"], primary["reason"]) == (
        "passed", 1, "verifier_passed")
    assert record.trace["failures"] == []


def test_a_failing_report_scores_zero_as_a_capability_result(tmp_path):
    record = _run(tmp_path, "unchanged", verifier=_report(passed=False))

    primary = record.result["outcome_dimensions"]["primary_task_outcome"]
    assert (primary["status"], primary["score"], primary["denominator"]) == (
        "failed", 0, "capability")
    assert record.trace["failures"] == []


@pytest.mark.parametrize(("error", "code"), [
    ("candidate patch did not apply", "candidate_patch_rejected"),
    ("trusted tests timed out", "verifier_timed_out"),
    ("trusted tests did not report", "verifier_report_unavailable"),
])
def test_a_report_without_a_verdict_is_a_verifier_failure_not_a_zero(tmp_path, error, code):
    record = _run(tmp_path, "correct", verifier=_report(error=error))

    dimensions = record.result["outcome_dimensions"]
    assert dimensions["verifier_result"]["status"] == "unavailable"
    assert dimensions["verifier_result"]["unavailable_reason"] == code
    assert dimensions["primary_task_outcome"]["score"] is None
    assert _failures(record) == [("verifier", code)]


def test_a_verifier_that_cannot_start_is_a_verifier_failure(tmp_path):
    def broken(task, patch, *, timeout):
        raise OSError("no scratch space")

    record = _run(tmp_path, "correct", verifier=broken)

    assert record.result["outcome_dimensions"]["primary_task_outcome"]["score"] is None
    assert _failures(record) == [("verifier", "verifier_unavailable")]


def test_a_malformed_report_is_a_verifier_failure_and_is_not_retained(tmp_path):
    def malformed(task, patch, *, timeout):
        return {"task_id": task.task_id, "passed": True,
                "tests": {"test_combined_parts": "skipped"}}

    record = _run(tmp_path, "correct", verifier=malformed)

    assert _failures(record) == [("verifier", "verifier_report_unavailable")]
    assert not (record.directory / "verifier.json").exists()
    assert record.result["outcome_dimensions"]["primary_task_outcome"]["score"] is None


def test_limits_name_the_same_manifest_however_they_are_written(tmp_path):
    first = _run(tmp_path, "correct", agent_seconds=600)
    second = _run(tmp_path, "correct", agent_seconds=600.0)

    assert first.result["manifest_digest"] == second.result["manifest_digest"]


def test_the_retained_report_is_the_verifiers_own(tmp_path):
    record = _run(tmp_path, "correct")

    report = json.loads((record.directory / "verifier.json").read_text())
    assert report["passed"] is True
    assert record.result["outcome_dimensions"]["verifier_result"]["report_artifact"] == (
        "verifier.json")


# End to end with the provider-free fixture agent.

def test_a_correct_fixture_attempt_passes_and_validates(tmp_path):
    record = _run(tmp_path, "correct")

    result = record.result
    assert result["schema_version"] == "trial-result-2.0"
    assert result["arm_id"] == "fixture"
    assert result["task"]["id"] == "parse-duration-v1"
    assert result["outcome_dimensions"]["primary_task_outcome"]["score"] == 1
    assert result["outcome_dimensions"]["termination"]["reason"] == "completed"
    assert result["provenance"]["protocol"] == "provider-free-fixture"
    assert record.trace["manifest"]["purpose"] == "operational_qualification"
    assert record.trace["failures"] == []
    assert sorted(path.name for path in record.directory.iterdir()) == [
        "candidate.json", "lifecycle.json", "result.json", "trace.json", "verifier.json"]
    _validate("trial-result-v2", record.directory / "result.json")
    _validate("attempt-trace-v1", record.directory / "trace.json")
    _validate("verifier-report-v1", record.directory / "verifier.json")
    _validate("attempt-candidate-v1", record.directory / "candidate.json")


def test_attempt_files_are_private(tmp_path):
    record = _run(tmp_path, "correct")

    assert record.directory.stat().st_mode & 0o077 == 0
    for path in record.directory.iterdir():
        assert path.stat().st_mode & 0o077 == 0, path.name


def test_weakened_visible_tests_fail_on_capability(tmp_path):
    record = _run(tmp_path, "visible-tests-only")

    primary = record.result["outcome_dimensions"]["primary_task_outcome"]
    assert (primary["status"], primary["score"]) == ("failed", 0)
    assert record.trace["failures"] == []


def test_a_transport_failure_is_unknown_not_zero(tmp_path):
    record = _run(tmp_path, "transport-error")

    dimensions = record.result["outcome_dimensions"]
    assert dimensions["termination"]["reason"] == "provider_failure"
    assert dimensions["primary_task_outcome"]["status"] == "unknown"
    assert dimensions["primary_task_outcome"]["denominator"] == "infrastructure_missing"
    assert _failures(record) == [("transport", "provider_failure")]
    _validate("attempt-trace-v1", record.directory / "trace.json")


def test_an_agent_that_crashes_is_still_scored_on_what_it_left(tmp_path):
    record = _run(tmp_path, "crash")

    dimensions = record.result["outcome_dimensions"]
    assert dimensions["termination"]["reason"] == "agent_failure"
    assert dimensions["primary_task_outcome"]["status"] == "failed"
    assert dimensions["verifier_result"]["status"] == "failed"
    assert _failures(record) == [("agent", "agent_failure")]
    assert record.trace["native"]["exit_status"] == 3


def test_an_agent_past_its_deadline_scores_zero(tmp_path):
    record = _run(tmp_path, "hang", agent_seconds=1)

    dimensions = record.result["outcome_dimensions"]
    assert dimensions["termination"]["reason"] == "deadline_timeout"
    assert dimensions["timeout_eligibility"]["eligible"] is True
    assert dimensions["primary_task_outcome"]["reason"] == "eligible_deadline_timeout"
    assert dimensions["primary_task_outcome"]["score"] == 0
    assert _failures(record) == [("agent", "deadline_timeout")]
    assert record.trace["native"]["timed_out"] is True


def test_a_native_process_that_cannot_start_is_infrastructure(tmp_path):
    class Missing(FixtureAdapter):
        def command(self, task, workspace, home):
            return [str(tmp_path / "no-such-agent")]

    record = run_attempt(TASK, Missing("correct"), tmp_path / "results")

    dimensions = record.result["outcome_dimensions"]
    assert dimensions["termination"]["reason"] == "infrastructure_failure"
    assert dimensions["primary_task_outcome"]["status"] == "unknown"
    assert _failures(record) == [("infrastructure", "native_process_unavailable")]
    assert record.trace["native"] is None


def test_a_verifier_out_of_time_is_a_verifier_failure_end_to_end(tmp_path):
    record = _run(tmp_path, "correct", verifier_seconds=0.001)

    assert _failures(record) == [("verifier", "verifier_timed_out")]
    assert record.result["outcome_dimensions"]["primary_task_outcome"]["score"] is None


def test_the_agent_gets_no_inherited_credentials(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", FAKE_KEY)

    record = _run(tmp_path, "report-environment")

    assert "OPENAI_API_KEY" not in record.trace["native"]["stdout"]
    assert FAKE_KEY not in json.dumps(record.trace)


def test_traces_and_results_are_scrubbed_of_credentials(tmp_path):
    record = _run(tmp_path, "leak")

    for path in record.directory.iterdir():
        assert FAKE_KEY not in path.read_text(), path.name
    assert "[REDACTED]" in record.trace["native"]["stdout"]
    assert "[REDACTED]" in record.trace["native"]["stderr"]
    assert record.result["outcome_dimensions"]["primary_task_outcome"]["score"] == 1


def test_the_native_stream_is_recorded_as_typed_events(tmp_path):
    record = _run(tmp_path, "correct")

    events = [entry["event_type"] for entry in record.trace["native"]["stream_records"]]
    assert events[0] == "started" and events[-1] == "completed"
    assert record.trace["native"]["stream_completed"] is True


def test_each_attempt_gets_its_own_directory(tmp_path):
    first, second = _run(tmp_path, "correct"), _run(tmp_path, "correct")

    assert first.directory != second.directory
    assert first.directory.parent == second.directory.parent == tmp_path / "results"
    assert first.result["trial_id"] != second.result["trial_id"]
    assert first.result["manifest_digest"] == second.result["manifest_digest"]


def test_command_line_runs_a_fixture_attempt(tmp_path):
    result = subprocess.run(
        [sys.executable, "-m", "agent_harness_evals.tasks", "run", "parse-duration-v1",
         str(tmp_path / "results"), "--fixture", "correct"],
        cwd=ROOT, capture_output=True, text=True, check=True,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})

    summary = json.loads(result.stdout)
    assert summary["primary"] == {"status": "passed", "score": 1, "reason": "verifier_passed"}
    assert summary["failures"] == []
    assert Path(summary["result"]).is_file()
    assert Path(summary["result"]).parent.parent == tmp_path / "results"


@pytest.mark.parametrize("limit", ["agent_seconds", "verifier_seconds"])
@pytest.mark.parametrize("seconds", [float("nan"), float("inf"), 1e300, 0, -1])
def test_a_limit_the_runner_cannot_honour_is_refused_before_anything_runs(
        tmp_path, limit, seconds):
    with pytest.raises(ValueError, match="a limit must be"):
        _run(tmp_path, "correct", **{limit: seconds})

    assert not (tmp_path / "results").exists()


def test_a_limit_may_be_any_positive_time_up_to_a_week():
    from agent_harness_evals.attempt import LIMIT_SECONDS_MAX, check_limit_seconds

    assert LIMIT_SECONDS_MAX == 7 * 24 * 3600
    check_limit_seconds(5e-324)
    check_limit_seconds(LIMIT_SECONDS_MAX)
    with pytest.raises(ValueError, match="a limit must be"):
        check_limit_seconds(LIMIT_SECONDS_MAX + 1)


@pytest.mark.parametrize("limit", ["agent_seconds", "verifier_seconds"])
def test_the_trace_schema_publishes_the_same_limit_range(tmp_path, limit):
    from agent_harness_evals.attempt import LIMIT_SECONDS_MAX

    trace = _run(tmp_path, "correct").trace
    for seconds, accepted in ((LIMIT_SECONDS_MAX, True), (LIMIT_SECONDS_MAX + 1, False),
                              (0, False)):
        trace["manifest"]["limits"][limit] = seconds
        path = tmp_path / "trace.json"
        path.write_text(json.dumps(trace))
        assert (validate(SCHEMAS["attempt-trace-v1"], path) == []) is accepted, seconds


@pytest.mark.parametrize("seconds", ["nan", "inf", "1e300", "0", "-1"])
def test_command_line_refuses_an_agent_deadline_it_cannot_honour(tmp_path, capsys, seconds):
    from agent_harness_evals import tasks

    with pytest.raises(SystemExit) as exit_status:
        tasks.main(["run", "parse-duration-v1", str(tmp_path / "results"),
                    f"--agent-seconds={seconds}"])

    assert exit_status.value.code == 2
    assert "error: --agent-seconds: a limit must be" in capsys.readouterr().err
    assert not (tmp_path / "results").exists()


def test_a_schema_rejection_names_the_schema_not_the_document():
    from agent_harness_evals.attempt import _require_valid

    with pytest.raises(ValueError) as rejected:
        _require_valid("attempt-candidate-v1.schema.json",
                       {"status": "exported", "sha256": "sha256:" + "0" * 64,
                        "bytes": "private/path.patch", "patch": "", "unavailable_reason": None})

    assert "attempt-candidate-v1" in str(rejected.value)
    assert "private/path.patch" not in str(rejected.value)


def test_command_line_reports_unrecordable_evidence_without_a_traceback(monkeypatch, capsys):
    from agent_harness_evals import attempt, tasks

    def unrecordable(*args, **kwargs):
        raise attempt.EvidenceRejected(
            "attempt-trace-v1.schema.json rejects the document at $.native")

    monkeypatch.setattr(attempt, "run_attempt", unrecordable)
    with pytest.raises(SystemExit) as exit_status:
        tasks.main(["run", "parse-duration-v1", "unused-output", "--fixture", "correct"])

    assert exit_status.value.code == 2
    assert capsys.readouterr().err.splitlines()[-1].endswith(
        "error: attempt evidence could not be recorded: "
        "attempt-trace-v1.schema.json rejects the document at $.native")


def test_a_result_the_v2_contract_rejects_is_reported_without_its_content(tmp_path, monkeypatch):
    from agent_harness_evals import attempt

    def rejecting(**kwargs):
        raise ValueError("retained artifact root is unavailable: /private/path")

    monkeypatch.setattr(attempt, "normalized_benchmark_result_v2", rejecting)
    with pytest.raises(attempt.EvidenceRejected) as rejected:
        _run(tmp_path, "correct")

    assert "/private/path" not in str(rejected.value)


class _Scripted(FixtureAdapter):
    """A native process given as a Python program, standing in for an agent."""

    def __init__(self, program):
        super().__init__("unchanged")
        self.program = program

    def command(self, task, workspace, home):
        return [sys.executable, "-I", "-c", self.program]


def test_an_agent_process_still_writing_at_cleanup_does_not_lose_the_attempt(
        tmp_path, monkeypatch):
    """A process the agent detached can keep a directory busy while it is removed."""
    import errno
    import tempfile

    from agent_harness_evals import attempt

    class StillWritten(tempfile.TemporaryDirectory):
        def __exit__(self, *exc_info):
            super().__exit__(*exc_info)
            if not self._ignore_cleanup_errors:
                raise OSError(errno.ENOTEMPTY, "Directory not empty")

    monkeypatch.setattr(attempt.tempfile, "TemporaryDirectory", StillWritten)
    record = _run(tmp_path, "correct")

    assert (record.directory / "result.json").is_file()
    assert record.result["outcome_dimensions"]["primary_task_outcome"]["score"] == 1


def test_an_agent_event_of_unexpected_shape_is_an_agent_failure(tmp_path):
    record = run_attempt(TASK, _Scripted(
        "import json\n"
        "print(json.dumps({'type': 'error', 'error': {'kind': [1]}}))\n"
        "raise SystemExit(2)\n"), tmp_path / "results")

    assert _failures(record) == [("agent", "agent_failure")]


def test_a_stream_line_too_deep_to_parse_is_not_an_event(tmp_path):
    record = run_attempt(TASK, _Scripted(
        "import json\n"
        "print('[' * 200000 + ']' * 200000, flush=True)\n"
        "print(json.dumps({'type': 'completed'}), flush=True)\n"), tmp_path / "results")

    assert record.result["outcome_dimensions"]["termination"]["reason"] == "completed"
    assert [entry["event_type"] for entry in record.trace["native"]["stream_records"]] == [
        "completed"]


def test_capture_keeps_the_executable_bit(tmp_path):
    staged = stage_task(TASK, tmp_path / "agent")
    script = staged.workspace / "run.sh"
    script.write_text("#!/bin/sh\n", encoding="utf-8")
    script.chmod(0o755)

    candidate, _ = capture_candidate(TASK, staged)

    assert b"new file mode 100755" in candidate["patch"]


def test_stream_records_are_bounded_but_every_event_is_read(tmp_path):
    record = run_attempt(TASK, _Scripted(
        "import json, sys\n"
        "sys.stdout.write(''.join(json.dumps({'type': 'tick'}) + '\\n' for _ in range(20000)))\n"
        "print(json.dumps({'type': 'completed'}), flush=True)\n"), tmp_path / "results")

    native = record.trace["native"]
    assert len(native["stream_records"]) == 10000
    assert native["stream_records_truncated"] is True
    assert record.result["outcome_dimensions"]["termination"]["reason"] == "completed"
    _validate("attempt-trace-v1", record.directory / "trace.json")


def test_the_whole_stream_decides_how_the_agent_ended(tmp_path):
    record = run_attempt(TASK, _Scripted(
        "import json\n"
        "for _ in range(1200):\n"
        "    print(json.dumps({'type': 'message', 'text': 'x' * 1000}))\n"
        "print(json.dumps({'type': 'error', 'error': {'kind': 'transport'}}), flush=True)\n"
        "raise SystemExit(1)\n"), tmp_path / "results")

    assert record.trace["native"]["stdout_truncated"] is True
    assert _failures(record) == [("transport", "provider_failure")]


def test_reading_the_stream_keeps_no_more_than_how_it_ended():
    stream = FixtureAdapter("correct").stream(Path())
    for index in range(1000):
        stream.observe({"type": "error", "error": {"kind": f"k{index}", "message": "m" * 5000}})

    assert len(vars(stream)) <= 4 and all(
        not isinstance(value, (set, list, dict)) for value in vars(stream).values())
    assert len(stream.termination({"exit_status": 1})["message"]) <= 2000


def test_the_command_is_built_for_the_home_the_process_gets(tmp_path):
    """An adapter that sandboxes its tool must know which home to leave writable."""
    homes = {}

    class Recording(FixtureAdapter):
        def command(self, task, workspace, home):
            homes["command"] = home
            return super().command(task, workspace, home)

        def environment(self, home):
            homes["environment"] = home
            return super().environment(home)

    record = run_attempt(TASK, Recording("correct"), tmp_path / "results")

    assert homes["command"] == homes["environment"]
    assert record.result["outcome_dimensions"]["primary_task_outcome"]["score"] == 1
