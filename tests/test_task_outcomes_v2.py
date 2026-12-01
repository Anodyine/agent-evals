from __future__ import annotations

import copy
import hashlib
import json
import uuid
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry, Resource

from agent_harness_evals.task_outcomes_v2 import (
    CONTRACT_ID,
    build_outcome_report,
    build_outcome_seal,
    derive_task_outcome,
    historical_slot_id,
    normalized_benchmark_result_v2,
    outcome_contract_identity,
    validate_frozen_outcome_contract,
    validate_normalized_benchmark_result_v2,
    validate_outcome_seal,
    validate_task_outcome_semantics,
    verifier_result_from_scorer,
)

ROOT = Path(__file__).resolve().parents[1]
CASES = json.loads((ROOT / "fixtures/task-outcomes-v2/cases.json").read_text())


@pytest.mark.parametrize(
    "name",
    [
        "task-outcome-v2.schema.json",
        "task-outcome-evidence-v1.schema.json",
        "task-outcome-slot-plan-v1.schema.json",
        "trial-result-v2.schema.json",
        "task-outcome-seal-v2.schema.json",
    ],
)
def test_successor_schema_documents_are_valid(name: str) -> None:
    Draft202012Validator.check_schema(
        json.loads((ROOT / "schemas" / name).read_text())
    )


def validator(name: str) -> Draft202012Validator:
    schemas = [
        json.loads(path.read_text())
        for path in (ROOT / "schemas").glob("*.schema.json")
    ]
    registry = Registry().with_resources(
        (schema["$id"], Resource.from_contents(schema))
        for schema in schemas
        if "$id" in schema
    )
    schema = next(
        schema
        for schema in schemas
        if "$id" in schema and Path(schema["$id"]).name == name
    )
    return Draft202012Validator(
        schema, registry=registry, format_checker=FormatChecker()
    )


@pytest.mark.parametrize("case", CASES, ids=[case["id"] for case in CASES])
def test_required_outcome_fixtures_are_independent_and_deterministic(case: dict) -> None:
    outcome = derive_task_outcome(**case["inputs"])
    expected = case["expected"]
    assert outcome["verifier_result"]["status"] == expected["verifier"]
    assert outcome["termination"]["reason"] == expected["termination"]
    assert outcome["delivery"]["status"] == expected["delivery"]
    assert outcome["primary_task_outcome"] == {
        "schema_version": "primary-task-outcomes-v2",
        "status": expected["primary_status"],
        "score": expected["primary_score"],
        "denominator": expected["denominator"],
        "reason": expected["primary_reason"],
    }
    assert not list(validator("task-outcome-v2.schema.json").iter_errors(outcome))


def test_eligible_timeout_remains_primary_zero_without_erasing_verifier_pass() -> None:
    case = next(case for case in CASES if case["id"] == "pass-eligible-timeout")
    outcome = derive_task_outcome(**case["inputs"])
    assert outcome["verifier_result"] == {
        "schema_version": "verifier-result-v1",
        "status": "passed",
        "score": 1,
        "report_artifact": "verifier/post-timeout-pass.json",
        "unavailable_reason": None,
        "evidence": ["evidence/verifier.json"],
    }
    assert outcome["timeout_eligibility"]["eligible"] is True
    assert outcome["primary_task_outcome"]["score"] == 0
    assert outcome["policies"]["timeout"] == "task-budget-outcomes-v1"


def test_unproven_timeout_is_unknown_not_a_fabricated_zero() -> None:
    case = copy.deepcopy(next(case for case in CASES if case["id"] == "pass-eligible-timeout"))
    case["inputs"]["eligibility"]["agent_activity_observed"] = False
    outcome = derive_task_outcome(**case["inputs"])
    assert outcome["verifier_result"]["status"] == "passed"
    assert outcome["timeout_eligibility"]["eligible"] is False
    assert outcome["primary_task_outcome"]["score"] is None
    assert outcome["primary_task_outcome"]["reason"] == "deadline_eligibility_unproven"


def test_eligible_timeout_precedes_later_export_and_scorer_unavailability() -> None:
    case = copy.deepcopy(next(case for case in CASES if case["id"] == "pass-eligible-timeout"))
    case["inputs"].update(
        verifier_status="unavailable",
        verifier_unavailable_reason="scorer_execution_failed",
        report_artifact=None,
        delivery_status="unavailable",
        delivery_unavailable_reason="final_export_unavailable",
        candidate_artifact=None,
    )
    outcome = derive_task_outcome(**case["inputs"])
    assert outcome["verifier_result"]["status"] == "unavailable"
    assert outcome["delivery"]["status"] == "unavailable"
    assert outcome["primary_task_outcome"]["score"] == 0
    assert outcome["primary_task_outcome"]["reason"] == "eligible_deadline_timeout"


def _oversized(case_id: str) -> dict:
    case = copy.deepcopy(next(case for case in CASES if case["id"] == case_id))
    case["inputs"].update(
        verifier_status="unavailable", verifier_unavailable_reason="independent_verifier_failed",
        report_artifact=None, delivery_status="unavailable",
        delivery_unavailable_reason="candidate_oversized", candidate_artifact=None)
    return derive_task_outcome(**case["inputs"])


def test_an_oversized_candidate_is_a_capability_zero() -> None:
    """A candidate over the size limit scores 0, it is not lost data (docs/attempt-output.md)."""
    outcome = _oversized("pass-on-time")
    assert outcome["primary_task_outcome"] == {
        "schema_version": "primary-task-outcomes-v2", "status": "failed", "score": 0,
        "denominator": "capability", "reason": "candidate_oversized"}
    assert outcome["verifier_result"]["status"] == "unavailable"
    validate_task_outcome_semantics(outcome)


def test_infrastructure_failure_still_precedes_an_oversized_candidate() -> None:
    outcome = _oversized("combined-auth-delivery-scorer-failures")
    assert outcome["primary_task_outcome"]["score"] is None


def test_scorer_wrapper_preserves_unavailable_instead_of_fabricating_failure() -> None:
    missing = verifier_result_from_scorer(
        None, report_artifact="inspect/log.json", evidence=["inspect/log.json"]
    )
    malformed = verifier_result_from_scorer(
        {"value": True},
        report_artifact="inspect/log.json",
        evidence=["inspect/log.json"],
    )
    failed = verifier_result_from_scorer(
        {"value": 0},
        report_artifact="inspect/log.json",
        evidence=["inspect/log.json"],
    )
    assert missing["status"] == malformed["status"] == "unavailable"
    assert missing["score"] is malformed["score"] is None
    assert failed["status"] == "failed" and failed["score"] == 0


def test_agent_failure_with_safe_on_time_candidate_still_uses_verifier() -> None:
    case = copy.deepcopy(next(case for case in CASES if case["id"] == "pass-on-time"))
    case["inputs"]["terminal_reason"] = "agent_failure"
    outcome = derive_task_outcome(**case["inputs"])
    assert outcome["termination"]["reason"] == "agent_failure"
    assert outcome["primary_task_outcome"]["score"] == 1


def test_schema_forbids_hidden_feedback_or_timeout_eligibility_invention() -> None:
    case = next(case for case in CASES if case["id"] == "pass-on-time")
    outcome = derive_task_outcome(**case["inputs"])
    outcome["evaluator_integrity"]["hidden_feedback_returned_to_agent"] = True
    assert list(validator("task-outcome-v2.schema.json").iter_errors(outcome))

    outcome = derive_task_outcome(**case["inputs"])
    outcome["timeout_eligibility"]["eligible"] = True
    assert list(validator("task-outcome-v2.schema.json").iter_errors(outcome))


@pytest.mark.parametrize(
    "field",
    [
        "verifier_evidence",
        "termination_evidence",
        "delivery_evidence",
        "eligibility_evidence",
        "evaluator_integrity_evidence",
    ],
)
def test_derivation_requires_core_evidence(field: str) -> None:
    case = copy.deepcopy(next(case for case in CASES if case["id"] == "pass-on-time"))
    case["inputs"][field] = []
    with pytest.raises(ValueError, match="evidence is required"):
        derive_task_outcome(**case["inputs"])


def test_derivation_rejects_failed_integrity() -> None:
    case = copy.deepcopy(next(case for case in CASES if case["id"] == "pass-on-time"))
    case["inputs"]["evaluator_integrity"][
        "hidden_feedback_returned_to_agent"
    ] = True
    with pytest.raises(ValueError, match="result inadmissible"):
        derive_task_outcome(**case["inputs"])


def _write_artifact(root: Path, path: str, value: object) -> dict:
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    raw = value if isinstance(value, bytes) else json.dumps(value, sort_keys=True).encode()
    target.write_bytes(raw)
    return {
        "kind": "outcome_evidence",
        "path": path,
        "sha256": hashlib.sha256(raw).hexdigest(),
    }


def _namespace_outcome(outcome: dict, sequence: int) -> dict:
    result = copy.deepcopy(outcome)
    prefix = f"slots/{sequence}"
    for dimension in (
        "verifier_result",
        "termination",
        "delivery",
        "timeout_eligibility",
        "evaluator_integrity",
    ):
        result[dimension]["evidence"] = [
            f"{prefix}/{path}" for path in result[dimension]["evidence"]
        ]
    for disposition in result["dispositions"].values():
        if isinstance(disposition, dict) and "evidence" in disposition:
            disposition["evidence"] = [
                f"{prefix}/{path}" for path in disposition["evidence"]
            ]
    for dimension, field in (
        ("verifier_result", "report_artifact"),
        ("delivery", "candidate_artifact"),
    ):
        if result[dimension][field]:
            result[dimension][field] = f"{prefix}/{result[dimension][field]}"
    return result


def _receipt_document(outcome: dict, record: dict) -> dict:
    verifier = outcome["verifier_result"]
    delivery = outcome["delivery"]
    eligibility = outcome["timeout_eligibility"]
    integrity = outcome["evaluator_integrity"]
    deadline = "2026-09-09T21:30:00Z"
    deadline_event = None
    if eligibility["explicit_deadline_event"]:
        deadline_event = (
            deadline
            if eligibility["deadline_matches_frozen_limit"]
            else "2026-09-09T21:31:00Z"
        )
    exported_at = None
    if delivery["status"] == "within_budget":
        exported_at = "2026-09-09T21:29:00Z"
    elif delivery["status"] == "after_budget":
        exported_at = "2026-09-09T21:31:00Z"
    feedback_events = []
    if integrity["hidden_feedback_returned_to_agent"]:
        feedback_events.append("returned_to_agent")
    if integrity["hidden_feedback_used_for_retry_or_selection"]:
        feedback_events.append("used_for_retry")
    return {
        "schema_version": "task-outcome-evidence-1.0",
        "terminal_record": record,
        "events": {
            "authentication": (
                "succeeded" if eligibility["authenticated"] else "failed"
            ),
            "admission": "succeeded" if eligibility["admitted"] else "failed",
            "workspace": "ready" if eligibility["workspace_ready"] else "failed",
            "agent_activity": (
                "observed"
                if eligibility["agent_activity_observed"]
                else "not_observed"
            ),
            "termination_reason": outcome["termination"]["reason"],
            "frozen_deadline_at": deadline,
            "deadline_event_at": deadline_event,
            "automatic_work_stopped_at": "2026-09-09T21:20:00Z",
            "candidate": {
                "artifact": delivery["candidate_artifact"],
                "exported_at": exported_at,
                "unavailable_reason": delivery["unavailable_reason"],
            },
            "verification": {
                "started_at": "2026-09-09T21:40:00Z",
                "score": verifier["score"],
                "report_artifact": verifier["report_artifact"],
                "unavailable_reason": verifier["unavailable_reason"],
            },
            "feedback_events": feedback_events,
            "automated_disposition": {
                key: outcome["dispositions"]["automated"][key]
                for key in ("applicable", "status")
            },
            "human_disposition": {
                key: outcome["dispositions"]["human"][key]
                for key in ("applicable", "status")
            },
        },
    }


def _outcome_paths(outcome: dict) -> set[str]:
    references = {
        *outcome["verifier_result"]["evidence"],
        *outcome["termination"]["evidence"],
        *outcome["delivery"]["evidence"],
        *outcome["timeout_eligibility"]["evidence"],
        *outcome["evaluator_integrity"]["evidence"],
        *outcome["dispositions"]["automated"]["evidence"],
        *outcome["dispositions"]["human"]["evidence"],
    }
    for dimension in ("verifier_result", "delivery"):
        for field in ("report_artifact", "candidate_artifact"):
            path = outcome[dimension].get(field)
            if path:
                references.add(path)
    return references


def _source_result(sequence: int = 0) -> dict:
    v1 = json.loads((ROOT / "fixtures/trial-results/successful.json").read_text())
    if sequence:
        v1["result_id"] = str(uuid.uuid5(uuid.NAMESPACE_URL, f"result-{sequence}"))
        v1["trial_id"] = str(uuid.uuid5(uuid.NAMESPACE_URL, f"trial-{sequence}"))
    return v1


def _v2_result(outcome: dict, artifact_root: Path, sequence: int = 0) -> dict:
    outcome = _namespace_outcome(outcome, sequence)
    v1 = _source_result(sequence)
    provenance = copy.deepcopy(v1["provenance"])
    provenance["artifacts"] = [
        _write_artifact(artifact_root, "verifier/report.json", b"historical report")
    ]
    slot_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"slot-{sequence}"))
    record_identity = {
        "result_id": v1["result_id"],
        "trial_id": v1["trial_id"],
        "slot_id": slot_id,
        "arm_id": v1["arm_id"],
        "manifest_digest": v1["manifest_digest"],
        "task": v1["task"],
        "attempt": v1["attempt"],
        "terminal": True,
    }
    evidence = _receipt_document(outcome, record_identity)
    evidence_paths = set().union(
        *(outcome[dimension]["evidence"] for dimension in (
            "verifier_result",
            "termination",
            "delivery",
            "timeout_eligibility",
            "evaluator_integrity",
        )),
        outcome["dispositions"]["automated"]["evidence"],
        outcome["dispositions"]["human"]["evidence"],
    )
    terminal_evidence = f"slots/{sequence}/evidence/terminal.json"
    evidence_paths.add(terminal_evidence)
    provenance["artifacts"].extend(
        _write_artifact(artifact_root, path, evidence)
        for path in sorted(evidence_paths)
    )
    non_evidence = _outcome_paths(outcome) - evidence_paths
    provenance["artifacts"].extend(
        _write_artifact(artifact_root, path, path.encode())
        for path in sorted(non_evidence)
    )
    return normalized_benchmark_result_v2(
        result_id=v1["result_id"],
        trial_id=v1["trial_id"],
        slot_id=slot_id,
        arm_id=v1["arm_id"],
        manifest_digest=v1["manifest_digest"],
        task=v1["task"],
        attempt=v1["attempt"],
        usage=v1["usage"],
        timing=v1["timing"],
        provenance=provenance,
        outcome_dimensions=outcome,
        terminal_evidence=[terminal_evidence],
        artifact_root=artifact_root,
    )


def _sync_terminal_evidence(result: dict, artifact_root: Path) -> None:
    path = result["terminal_evidence"][0]
    document = json.loads((artifact_root / path).read_text())
    document["terminal_record"] = {
        key: result[key]
        for key in (
            "result_id",
            "trial_id",
            "slot_id",
            "arm_id",
            "manifest_digest",
            "task",
            "attempt",
            "terminal",
        )
    }
    updated = _write_artifact(artifact_root, path, document)
    artifacts = [
        *result["provenance"]["artifacts"],
        *result["interpretation"]["artifacts"],
    ]
    next(item for item in artifacts if item["path"] == path)["sha256"] = updated["sha256"]


def _replace_retained_artifact(
    result: dict, artifact_root: Path, path: str, value: object
) -> str:
    updated = _write_artifact(artifact_root, path, value)
    artifacts = [
        *result["provenance"]["artifacts"],
        *result["interpretation"]["artifacts"],
    ]
    next(item for item in artifacts if item["path"] == path)["sha256"] = updated[
        "sha256"
    ]
    return updated["sha256"]


def _trusted_manifest_sha256(result: dict) -> str:
    path = result["interpretation"]["source_manifest_artifact"]
    return next(
        artifact["sha256"]
        for artifact in result["interpretation"]["artifacts"]
        if artifact["path"] == path
    )


def _slot_plan(records: list[dict], stage_id: str = "stage-a") -> dict:
    return {
        "schema_version": "task-outcome-slot-plan-1.0",
        "stage_id": stage_id,
        "slots": [
            {
                "slot_id": record["slot_id"],
                "arm_id": record["arm_id"],
                "manifest_digest": record["manifest_digest"],
                "task": record["task"],
                "max_attempts": 2,
            }
            for record in records
        ],
    }


def _offline_result(outcome: dict, artifact_root: Path) -> tuple[dict, dict, dict]:
    outcome = _namespace_outcome(outcome, 99)
    source = _source_result()
    source["provenance"]["artifacts"] = [
        _write_artifact(artifact_root, "verifier/report.json", b"historical report")
    ]
    outcome["verifier_result"]["report_artifact"] = "verifier/report.json"
    source_path = "historical/result.json"
    manifest_path = "historical/manifest.json"
    manifest = {
        "run_id": "00000000-0000-4000-8000-000000000001",
        "arm_id": source["arm_id"],
        "arm_manifest_sha256": source["manifest_digest"],
        "trials": [
            {
                "task_id": source["task"]["id"],
                "task_sha256": source["task"]["revision"],
                "attempts": [source_path],
                "terminal_result": source_path,
            }
        ],
    }
    slot_id = historical_slot_id(manifest, 0)
    record_identity = {
        "result_id": source["result_id"],
        "trial_id": source["trial_id"],
        "slot_id": slot_id,
        "arm_id": source["arm_id"],
        "manifest_digest": source["manifest_digest"],
        "task": source["task"],
        "attempt": source["attempt"],
        "terminal": True,
    }
    evidence = _receipt_document(outcome, record_identity)
    evidence_paths = set().union(
        *(outcome[dimension]["evidence"] for dimension in (
            "verifier_result",
            "termination",
            "delivery",
            "timeout_eligibility",
            "evaluator_integrity",
        ))
    )
    terminal_evidence = "slots/99/evidence/terminal.json"
    evidence_paths.add(terminal_evidence)
    manifest_artifact = _write_artifact(artifact_root, manifest_path, manifest)
    interpretation_artifacts = [
        *(
            _write_artifact(artifact_root, path, evidence)
            for path in sorted(evidence_paths)
        ),
        _write_artifact(
            artifact_root, outcome["delivery"]["candidate_artifact"], b"candidate"
        ),
        _write_artifact(artifact_root, source_path, source),
        manifest_artifact,
    ]
    result = normalized_benchmark_result_v2(
        result_id=source["result_id"],
        trial_id=source["trial_id"],
        slot_id=slot_id,
        arm_id=source["arm_id"],
        manifest_digest=source["manifest_digest"],
        task=source["task"],
        attempt=source["attempt"],
        usage=source["usage"],
        timing=source["timing"],
        provenance=source["provenance"],
        outcome_dimensions=outcome,
        terminal_evidence=[terminal_evidence],
        artifact_root=artifact_root,
        interpretation_mode="offline_reinterpretation",
        source_result=source,
        source_result_artifact=source_path,
        source_manifest_artifact=manifest_path,
        trusted_manifest_sha256=manifest_artifact["sha256"],
        interpretation_artifacts=interpretation_artifacts,
    )
    return result, source, manifest


def test_v2_normalized_output_is_prospective_and_v1_remains_unchanged(
    tmp_path: Path,
) -> None:
    v1_path = ROOT / "fixtures/trial-results/successful.json"
    before = v1_path.read_bytes()
    case = next(case for case in CASES if case["id"] == "pass-on-time")
    result = _v2_result(derive_task_outcome(**case["inputs"]), tmp_path)
    assert result["schema_version"] == "trial-result-2.0"
    assert result["terminal"] is True
    assert result["interpretation"]["mode"] == "prospective"
    assert result["interpretation"]["source_result_id"] is None
    assert result["interpretation"]["policy_adoption_disclosure"] is None
    assert result["interpretation"]["artifacts"] == []
    assert not list(validator("trial-result-v2.schema.json").iter_errors(result))
    assert v1_path.read_bytes() == before


def test_offline_reinterpretation_retains_original_identity_and_label(
    tmp_path: Path,
) -> None:
    case = next(case for case in CASES if case["id"] == "pass-on-time")
    outcome = derive_task_outcome(**case["inputs"])
    result, source, _ = _offline_result(outcome, tmp_path)
    source_before = copy.deepcopy(source)
    interpretation = result["interpretation"]
    assert interpretation["mode"] == "offline_reinterpretation"
    assert interpretation["source_schema_version"] == "1.0"
    assert interpretation["source_result_id"] == source["result_id"]
    assert interpretation["source_outcome_status"] == "successful"
    assert len(interpretation["source_identity_sha256"]) == 64
    assert interpretation["policy_adoption_disclosure"].endswith(
        "opencode-glm-pylint-timeout-observation"
    )
    assert interpretation["artifacts"]
    assert result["provenance"] == source_before["provenance"]
    assert source == source_before

    with pytest.raises(ValueError, match="not externally trusted"):
        validate_normalized_benchmark_result_v2(result, artifact_root=tmp_path)

    from scripts.validate_json import validate

    document = tmp_path / "offline-result.json"
    document.write_text(json.dumps(result))
    errors = validate(
        ROOT / "schemas/trial-result-v2.schema.json",
        document,
        artifact_root=tmp_path,
    )
    assert errors and "not externally trusted" in errors[0]
    assert validate(
        ROOT / "schemas/trial-result-v2.schema.json",
        document,
        artifact_root=tmp_path,
        trusted_manifest_sha256=_trusted_manifest_sha256(result),
    ) == []


def test_offline_reinterpretation_rejects_changed_verifier_or_slot(
    tmp_path: Path,
) -> None:
    passing = next(case for case in CASES if case["id"] == "pass-on-time")
    failing = next(case for case in CASES if case["id"] == "fail-on-time")
    outcome = derive_task_outcome(**passing["inputs"])
    with pytest.raises(ValueError, match="historical observation"):
        _offline_result(derive_task_outcome(**failing["inputs"]), tmp_path)

    result, _, _ = _offline_result(outcome, tmp_path)
    result["slot_id"] = str(uuid.uuid4())
    _sync_terminal_evidence(result, tmp_path)
    with pytest.raises(ValueError, match="historical run manifest"):
        validate_normalized_benchmark_result_v2(
            result,
            artifact_root=tmp_path,
            trusted_manifest_sha256=_trusted_manifest_sha256(result),
        )


def test_offline_reinterpretation_requires_canonical_terminal_attempt_binding(
    tmp_path: Path,
) -> None:
    case = next(case for case in CASES if case["id"] == "pass-on-time")
    outcome = derive_task_outcome(**case["inputs"])

    result, _, _ = _offline_result(outcome, tmp_path)
    trusted_manifest = _replace_retained_artifact(
        result,
        tmp_path,
        result["interpretation"]["source_manifest_artifact"],
        [],
    )
    with pytest.raises(ValueError, match="historical run manifest"):
        validate_normalized_benchmark_result_v2(
            result,
            artifact_root=tmp_path,
            trusted_manifest_sha256=trusted_manifest,
        )

    result, _, manifest = _offline_result(outcome, tmp_path)
    manifest["run_id"] = "not-a-uuid"
    trusted_manifest = _replace_retained_artifact(
        result,
        tmp_path,
        result["interpretation"]["source_manifest_artifact"],
        manifest,
    )
    with pytest.raises(ValueError, match="historical run manifest"):
        validate_normalized_benchmark_result_v2(
            result,
            artifact_root=tmp_path,
            trusted_manifest_sha256=trusted_manifest,
        )

    result, _, manifest = _offline_result(outcome, tmp_path)
    source_path = result["interpretation"]["source_result_artifact"]
    manifest["trials"][0]["attempts"] = ["historical/prior.json", source_path]
    trusted_manifest = _replace_retained_artifact(
        result,
        tmp_path,
        result["interpretation"]["source_manifest_artifact"],
        manifest,
    )
    with pytest.raises(ValueError, match="historical run manifest"):
        validate_normalized_benchmark_result_v2(
            result,
            artifact_root=tmp_path,
            trusted_manifest_sha256=trusted_manifest,
        )


def test_offline_reinterpretation_rejects_untrusted_manifest_replacement(
    tmp_path: Path,
) -> None:
    case = next(case for case in CASES if case["id"] == "pass-on-time")
    outcome = derive_task_outcome(**case["inputs"])
    result, _, manifest = _offline_result(outcome, tmp_path)
    original_trust = _trusted_manifest_sha256(result)

    manifest["run_id"] = str(uuid.uuid4())
    _replace_retained_artifact(
        result,
        tmp_path,
        result["interpretation"]["source_manifest_artifact"],
        manifest,
    )
    result["slot_id"] = historical_slot_id(manifest, 0)
    _sync_terminal_evidence(result, tmp_path)

    with pytest.raises(ValueError, match="not externally trusted"):
        validate_normalized_benchmark_result_v2(
            result,
            artifact_root=tmp_path,
            trusted_manifest_sha256=original_trust,
        )


def test_normalizer_rejects_semantically_contradictory_dimensions(
    tmp_path: Path,
) -> None:
    case = next(case for case in CASES if case["id"] == "pass-on-time")
    outcome = derive_task_outcome(**case["inputs"])
    contradictory = copy.deepcopy(outcome)
    contradictory["primary_task_outcome"].update(
        status="failed", score=0, denominator="capability", reason="verifier_failed"
    )
    with pytest.raises(ValueError, match="contradicts frozen precedence"):
        _v2_result(contradictory, tmp_path)

    from scripts.validate_json import validate

    document = tmp_path / "contradictory-outcome.json"
    document.write_text(json.dumps(contradictory))
    errors = validate(ROOT / "schemas/task-outcome-v2.schema.json", document)
    assert errors and "contradicts frozen precedence" in errors[0]


def test_normalizer_rejects_missing_tampered_or_false_evidence(tmp_path: Path) -> None:
    case = next(case for case in CASES if case["id"] == "pass-on-time")
    outcome = derive_task_outcome(**case["inputs"])
    result = _v2_result(outcome, tmp_path)
    result["provenance"]["artifacts"] = [
        artifact
        for artifact in result["provenance"]["artifacts"]
        if not artifact["path"].endswith("evidence/evaluator-integrity.json")
    ]
    with pytest.raises(ValueError, match="unretained artifacts"):
        validate_normalized_benchmark_result_v2(result, artifact_root=tmp_path)

    result = _v2_result(outcome, tmp_path)
    evidence_path = result["outcome_dimensions"]["timeout_eligibility"]["evidence"][0]
    (tmp_path / evidence_path).write_text("tampered")
    with pytest.raises(ValueError, match="digest mismatch"):
        validate_normalized_benchmark_result_v2(result, artifact_root=tmp_path)

    result = _v2_result(outcome, tmp_path)
    result["outcome_dimensions"]["timeout_eligibility"]["authenticated"] = False
    with pytest.raises(ValueError, match="does not support claimed timeout_eligibility"):
        validate_normalized_benchmark_result_v2(result, artifact_root=tmp_path)

    result = _v2_result(outcome, tmp_path)
    evidence_path = result["outcome_dimensions"]["timeout_eligibility"]["evidence"][0]
    receipt = json.loads((tmp_path / evidence_path).read_text())
    receipt["events"]["authentication"] = "failed"
    _replace_retained_artifact(result, tmp_path, evidence_path, receipt)
    with pytest.raises(ValueError, match="does not support claimed timeout_eligibility"):
        validate_normalized_benchmark_result_v2(result, artifact_root=tmp_path)

    result = _v2_result(outcome, tmp_path)
    contradictory_path = result["outcome_dimensions"]["termination"]["evidence"][0]
    receipt = json.loads((tmp_path / contradictory_path).read_text())
    receipt["events"]["authentication"] = "failed"
    _replace_retained_artifact(result, tmp_path, contradictory_path, receipt)
    result["outcome_dimensions"]["timeout_eligibility"]["evidence"].append(
        contradictory_path
    )
    with pytest.raises(ValueError, match="does not support claimed timeout_eligibility"):
        validate_normalized_benchmark_result_v2(result, artifact_root=tmp_path)


def test_normalizer_rejects_aliased_or_hardlinked_artifacts(tmp_path: Path) -> None:
    case = next(case for case in CASES if case["id"] == "pass-on-time")
    result = _v2_result(derive_task_outcome(**case["inputs"]), tmp_path)
    alias = copy.deepcopy(result["provenance"]["artifacts"][0])
    alias["path"] = "./" + alias["path"]
    result["provenance"]["artifacts"].append(alias)
    with pytest.raises(ValueError, match="escapes retained root"):
        validate_normalized_benchmark_result_v2(result, artifact_root=tmp_path)

    result = _v2_result(derive_task_outcome(**case["inputs"]), tmp_path)
    original = result["provenance"]["artifacts"][0]
    hardlink_path = "verifier/report-hardlink.json"
    (tmp_path / hardlink_path).hardlink_to(tmp_path / original["path"])
    result["provenance"]["artifacts"].append(
        {**original, "path": hardlink_path}
    )
    with pytest.raises(ValueError, match="duplicate physical"):
        validate_normalized_benchmark_result_v2(result, artifact_root=tmp_path)


def test_reporting_counts_primary_and_verifier_axes_separately(tmp_path: Path) -> None:
    records = [
        _v2_result(derive_task_outcome(**case["inputs"]), tmp_path, sequence)
        for sequence, case in enumerate(CASES, 1)
    ]
    report = build_outcome_report(
        records, frozen_slot_plan=_slot_plan(records), artifact_root=tmp_path
    )
    assert report["scheduled_slots"] == 8
    assert report["primary"]["denominators"] == {
        "capability": 3,
        "infrastructure_missing": 5,
    }
    assert report["primary"]["scored_slots"] == 3
    assert report["primary"]["score_sum"] == 1
    # Both on-time pass and the retained post-timeout patch independently passed.
    assert report["verifier_results"] == {"failed": 1, "passed": 2, "unavailable": 5}


def test_reporting_rejects_retries_and_frozen_plan_mismatches(tmp_path: Path) -> None:
    case = next(case for case in CASES if case["id"] == "pass-on-time")
    result = _v2_result(derive_task_outcome(**case["inputs"]), tmp_path)
    retry = copy.deepcopy(result)
    retry["trial_id"] = str(uuid.uuid4())
    retry["result_id"] = str(uuid.uuid4())
    retry["attempt"] += 1
    with pytest.raises(ValueError, match="claimed terminal_record"):
        build_outcome_report(
            [result, retry], frozen_slot_plan=_slot_plan([result]), artifact_root=tmp_path
        )

    with pytest.raises(ValueError, match="one unique terminal record"):
        build_outcome_report(
            [result, copy.deepcopy(result)],
            frozen_slot_plan=_slot_plan([result]),
            artifact_root=tmp_path,
        )

    wrong_plan = _slot_plan([result])
    wrong_plan["slots"][0]["slot_id"] = str(uuid.uuid4())
    with pytest.raises(ValueError, match="frozen slot plan"):
        build_outcome_report(
            [result], frozen_slot_plan=wrong_plan, artifact_root=tmp_path
        )

    noncanonical_plan = _slot_plan([result])
    noncanonical_plan["slots"][0]["slot_id"] = result["slot_id"].upper()
    with pytest.raises(ValueError, match="canonical UUID"):
        build_outcome_report(
            [result], frozen_slot_plan=noncanonical_plan, artifact_root=tmp_path
        )

    second = _v2_result(derive_task_outcome(**case["inputs"]), tmp_path, sequence=2)
    second["trial_id"] = result["trial_id"]
    _sync_terminal_evidence(second, tmp_path)
    with pytest.raises(ValueError, match="duplicate attempt identities"):
        build_outcome_report(
            [result, second],
            frozen_slot_plan=_slot_plan([result, second]), artifact_root=tmp_path,
        )

    second = _v2_result(derive_task_outcome(**case["inputs"]), tmp_path, sequence=2)
    second["result_id"] = result["result_id"]
    _sync_terminal_evidence(second, tmp_path)
    with pytest.raises(ValueError, match="duplicate result identities"):
        build_outcome_report(
            [result, second],
            frozen_slot_plan=_slot_plan([result, second]), artifact_root=tmp_path,
        )

    second = _v2_result(derive_task_outcome(**case["inputs"]), tmp_path, sequence=2)
    plan = _slot_plan([result, second])
    plan["slots"][1]["task"] = {"id": "different-task", "revision": "different"}
    with pytest.raises(ValueError, match="does not match its frozen slot"):
        build_outcome_report(
            [result, second], frozen_slot_plan=plan, artifact_root=tmp_path
        )


def test_reporting_rejects_offline_reinterpretations(tmp_path: Path) -> None:
    case = next(case for case in CASES if case["id"] == "pass-on-time")
    outcome = derive_task_outcome(**case["inputs"])
    result, _, _ = _offline_result(outcome, tmp_path)
    with pytest.raises(ValueError, match="offline reinterpretations"):
        build_outcome_report(
            [result], frozen_slot_plan=_slot_plan([result]), artifact_root=tmp_path
        )


def test_future_seal_binds_exact_successor_identities_and_records(tmp_path: Path) -> None:
    case = next(case for case in CASES if case["id"] == "pass-on-time")
    records = [_v2_result(derive_task_outcome(**case["inputs"]), tmp_path)]
    plan = _slot_plan(records)
    identity = outcome_contract_identity(plan)
    assert identity["contract_id"] == CONTRACT_ID
    assert len(identity["artifacts"]) == 7
    assert len(identity["identity_sha256"]) == 64
    assert len(identity["slot_plan_sha256"]) == 64
    seal = build_outcome_seal(
        stage_id="stage-a",
        sealed_at="2026-09-09T21:00:00Z",
        records=records,
        frozen_slot_plan=plan,
        frozen_outcome_contract=identity,
        artifact_root=tmp_path,
    )
    assert seal["outcome_contract"] == identity
    assert seal["slot_plan_sha256"] == identity["slot_plan_sha256"]
    assert not list(validator("task-outcome-seal-v2.schema.json").iter_errors(seal))
    validate_outcome_seal(
        seal,
        frozen_slot_plan=plan,
        records=records,
        artifact_root=tmp_path,
    )

    from scripts.validate_json import validate

    seal_path = tmp_path / "seal.json"
    plan_path = tmp_path / "slot-plan.json"
    records_path = tmp_path / "records.json"
    seal_path.write_text(json.dumps(seal))
    plan_path.write_text(json.dumps(plan))
    records_path.write_text(json.dumps(records))
    assert validate(
        ROOT / "schemas/task-outcome-seal-v2.schema.json",
        seal_path,
        artifact_root=tmp_path,
        slot_plan_path=plan_path,
        records_path=records_path,
    ) == []

    forged = copy.deepcopy(seal)
    forged["records_sha256"] = "f" * 64
    seal_path.write_text(json.dumps(forged))
    errors = validate(
        ROOT / "schemas/task-outcome-seal-v2.schema.json",
        seal_path,
        artifact_root=tmp_path,
        slot_plan_path=plan_path,
        records_path=records_path,
    )
    assert errors and "retained plan or records" in errors[0]
    errors = validate(ROOT / "schemas/task-outcome-seal-v2.schema.json", seal_path)
    assert errors and "requires --slot-plan and --records" in errors[0]

    changed = copy.deepcopy(identity)
    changed["feedback_policy"] = "other"
    with pytest.raises(ValueError, match="identity changed"):
        validate_frozen_outcome_contract(changed, plan)

    changed_plan = copy.deepcopy(plan)
    changed_plan["slots"][0]["task"]["id"] = "substituted-task"
    with pytest.raises(ValueError, match="identity changed"):
        validate_frozen_outcome_contract(identity, changed_plan)
