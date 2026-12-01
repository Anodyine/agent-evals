"""Validate and independently replay a saved public release attempt."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from agent_harness_evals.attempt import FixtureAdapter, task_revision
from agent_harness_evals.codex_adapter import CODEX_VERSION, CodexAdapter
from agent_harness_evals.task_source import load_task
from agent_harness_evals.task_verifier import verify_candidate
from scripts.validate_json import ROOT, SCHEMAS, validate

TASK = "parse-duration-v1"
CODEX_ARM = CodexAdapter.arm_id
ARTIFACT_SCHEMAS = {
    "result.json": "trial-result-v2",
    "trace.json": "attempt-trace-v1",
    "lifecycle.json": "task-outcome-evidence-v1",
    "verifier.json": "verifier-report-v1",
    "candidate.json": "attempt-candidate-v1",
}


def check(directory: Path, arm: str) -> dict:
    for name, schema in ARTIFACT_SCHEMAS.items():
        if validate(SCHEMAS[schema], directory / name):
            raise ValueError(f"{name} failed schema or artifact validation")

    result = json.loads((directory / "result.json").read_text())
    artifacts = {entry["path"] for entry in result["provenance"]["artifacts"]}
    if artifacts != ARTIFACT_SCHEMAS.keys() - {"result.json"}:
        raise ValueError("missing attempt artifact binding")
    trace = json.loads((directory / "trace.json").read_text())
    if (trace["trial_id"], trace["result_id"]) != (result["trial_id"], result["result_id"]):
        raise ValueError("trace belongs to a different attempt")
    dimensions = result["outcome_dimensions"]
    task = load_task(ROOT / "tasks", TASK)
    identity = {"id": TASK, "revision": task_revision(task)}
    if result["arm_id"] != arm or result["task"] != identity:
        raise ValueError("attempt has a different arm or task")
    expected_harness = (
        {"name": "codex", "version": CODEX_VERSION} if arm == CODEX_ARM else
        {"name": FixtureAdapter.harness, "version": FixtureAdapter.version}
    )
    if result["provenance"]["harness"] != expected_harness:
        raise ValueError("attempt has a different harness or version")
    if arm == CODEX_ARM and (
        dimensions["termination"]["reason"] != "completed"
        or dimensions["timeout_eligibility"]["authenticated"] is not True
    ):
        raise ValueError("Codex did not complete an authenticated attempt")

    candidate = json.loads((directory / "candidate.json").read_text())
    patch = candidate["patch"].encode()
    if len(patch) != candidate["bytes"] or (
        "sha256:" + hashlib.sha256(patch).hexdigest() != candidate["sha256"]
    ):
        raise ValueError("retained patch does not reproduce the scored bytes")

    report = verify_candidate(task, patch)
    if report != json.loads((directory / "verifier.json").read_text()):
        raise ValueError("independent replay differs from the retained verifier report")

    primary = dimensions["primary_task_outcome"]
    passed = report["passed"]
    status, reason = ("passed", "verifier_passed") if passed else ("failed", "verifier_failed")
    if (primary["status"], primary["reason"], primary["score"]) != (status, reason, int(passed)):
        raise ValueError("primary outcome does not match the independent verdict")
    if arm == "fixture" and not passed:
        raise ValueError("the correct fixture must score 1")
    return {"arm": arm, "task": TASK, "score": int(passed), "trial_id": result["trial_id"]}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("arm", choices=("fixture", CODEX_ARM))
    parser.add_argument("attempt", type=Path)
    args = parser.parse_args()
    try:
        receipt = check(args.attempt, args.arm)
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")
    print(json.dumps(receipt, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
