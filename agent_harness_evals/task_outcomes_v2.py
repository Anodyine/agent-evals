"""Prospective, orthogonal task-outcome normalization.

This module does not replace or reinterpret the historical trial-result v1 wire
format.  It is the post-execution normalizer for future freezes that explicitly
bind ``task-outcome-contract-v2`` before dispatch.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from functools import cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry, Resource

CONTRACT_ID = "task-outcome-contract-v2"
DIMENSIONS_SCHEMA_VERSION = "task-outcome-dimensions-2.0"
RESULT_SCHEMA_VERSION = "trial-result-2.0"
REPORT_SCHEMA_VERSION = "task-outcome-report-2.0"
SEAL_SCHEMA_VERSION = "task-outcome-seal-2.0"
VERIFIER_VERSION = "verifier-result-v1"
TERMINATION_VERSION = "task-termination-v1"
DELIVERY_VERSION = "task-delivery-v1"
PRIMARY_POLICY = "primary-task-outcomes-v2"
TIMEOUT_POLICY = "task-budget-outcomes-v1"
PRECEDENCE_POLICY = "combined-cause-precedence-v1"
DISPOSITION_VERSION = "task-dispositions-v1"
FEEDBACK_POLICY = "hidden-verifier-isolation-v1"
ADOPTION_DISCLOSURE = (
    "task-budget-outcomes-v1-adopted-after-opencode-glm-pylint-timeout-observation"
)
INTEGRITY_FIELDS = (
    "automatic_work_quiescent_before_verification",
    "hidden_feedback_returned_to_agent",
    "hidden_feedback_used_for_retry_or_selection",
)

ELIGIBILITY_FIELDS = (
    "authenticated",
    "admitted",
    "workspace_ready",
    "agent_activity_observed",
    "explicit_deadline_event",
    "deadline_matches_frozen_limit",
)
TERMINAL_REASONS = frozenset(
    {
        "completed",
        "deadline_timeout",
        "manual_cancellation",
        "startup_stall",
        "agent_failure",
        "authentication_failure",
        "setup_failure",
        "provider_failure",
        "infrastructure_failure",
        "unknown",
    }
)
DELIVERY_STATUSES = frozenset({"within_budget", "after_budget", "unavailable"})
VERIFIER_STATUSES = frozenset({"passed", "failed", "unavailable"})
AUTOMATED_DISPOSITIONS = frozenset(
    {"accepted", "rejected", "exhausted", "unavailable", "not_applicable"}
)
HUMAN_DISPOSITIONS = frozenset(
    {"approved", "rejected", "abstained", "unavailable", "not_applicable"}
)

_ROOT = Path(__file__).resolve().parents[1]
_SCHEMAS = _ROOT / "schemas"


def _canonical_sha256(value: Any) -> str:
    encoded = json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode()
    return hashlib.sha256(encoded).hexdigest()


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _safe_artifact_bytes(
    artifact_root: Path, name: str
) -> tuple[Path, tuple[int, int], bytes]:
    """Read one retained regular file without permitting traversal or symlinks."""
    try:
        root = artifact_root.resolve(strict=True)
    except OSError as error:
        raise ValueError(f"retained artifact root is unavailable: {artifact_root}") from error
    relative = Path(name)
    if (
        relative.is_absolute()
        or ".." in relative.parts
        or name != relative.as_posix()
        or name == "."
    ):
        raise ValueError(f"artifact path escapes retained root: {name}")
    candidate = root / relative
    try:
        resolved = candidate.resolve(strict=True)
    except OSError as error:
        raise ValueError(f"retained artifact is unavailable: {name}") from error
    if not resolved.is_relative_to(root) or not resolved.is_file():
        raise ValueError(f"retained artifact is not a safe regular file: {name}")
    current = candidate
    while current != root:
        if current.is_symlink():
            raise ValueError(f"retained artifact path contains a symlink: {name}")
        current = current.parent
    stat = resolved.stat()
    return resolved, (stat.st_dev, stat.st_ino), resolved.read_bytes()


def _artifact_index(
    result: Mapping[str, Any], artifact_root: Path
) -> dict[str, tuple[Mapping[str, Any], bytes]]:
    artifacts = [
        *result["provenance"]["artifacts"],
        *result["interpretation"]["artifacts"],
    ]
    paths = [artifact["path"] for artifact in artifacts]
    if len(paths) != len(set(paths)):
        raise ValueError("normalized result contains duplicate retained artifact paths")
    index: dict[str, tuple[Mapping[str, Any], bytes]] = {}
    physical_paths: set[Path] = set()
    physical_files: set[tuple[int, int]] = set()
    for artifact in artifacts:
        resolved, physical_file, raw = _safe_artifact_bytes(
            artifact_root, artifact["path"]
        )
        if resolved in physical_paths or physical_file in physical_files:
            raise ValueError(
                "normalized result contains duplicate physical retained artifacts"
            )
        if hashlib.sha256(raw).hexdigest() != artifact["sha256"]:
            raise ValueError(f"retained artifact digest mismatch: {artifact['path']}")
        physical_paths.add(resolved)
        physical_files.add(physical_file)
        index[artifact["path"]] = (artifact, raw)
    return index


def _evidence(values: Iterable[str], *, required: bool = False) -> list[str]:
    if isinstance(values, (str, bytes)):
        raise ValueError("evidence must be an iterable of artifact paths")
    result = list(values)
    if any(not isinstance(value, str) or not value for value in result):
        raise ValueError("evidence entries must be non-empty strings")
    if required and not result:
        raise ValueError("evidence is required")
    return result


def _disposition(
    status: str | None,
    *,
    allowed: frozenset[str],
    evidence: Iterable[str],
) -> dict[str, Any]:
    selected = status or "not_applicable"
    if selected not in allowed:
        raise ValueError(f"unsupported disposition: {selected}")
    return {
        "applicable": selected != "not_applicable",
        "status": selected,
        "evidence": _evidence(evidence, required=selected != "not_applicable"),
    }


def verifier_result_from_scorer(
    score: Mapping[str, Any] | None,
    *,
    report_artifact: str | None,
    evidence: Iterable[str],
    unavailable_reason: str = "scorer_output_unavailable",
) -> dict[str, Any]:
    """Normalize a retained scorer value without turning absence into failure.

    This wrapper is intentionally read-only and post-execution.  Its result must
    not be returned to an agent or consulted by retry/candidate selection.
    """
    value = score.get("value") if isinstance(score, Mapping) else None
    if (
        report_artifact
        and not isinstance(value, bool)
        and value in (0, 0.0, 1, 1.0)
    ):
        status = "passed" if value == 1 else "failed"
        return {
            "schema_version": VERIFIER_VERSION,
            "status": status,
            "score": int(value),
            "report_artifact": report_artifact,
            "unavailable_reason": None,
            "evidence": _evidence(evidence, required=True),
        }
    return {
        "schema_version": VERIFIER_VERSION,
        "status": "unavailable",
        "score": None,
        "report_artifact": report_artifact,
        "unavailable_reason": (
            unavailable_reason if report_artifact else "report_artifact_unavailable"
        ),
        "evidence": _evidence(evidence, required=True),
    }


def _primary_outcome(
    *,
    verifier_status: str,
    terminal_reason: str,
    delivery_status: str,
    eligibility: Mapping[str, bool],
    verifier_unavailable_reason: str | None,
    delivery_unavailable_reason: str | None,
) -> tuple[bool, dict[str, Any]]:
    eligible_timeout = terminal_reason == "deadline_timeout" and all(
        eligibility[field] for field in ELIGIBILITY_FIELDS
    )
    pre_capability_reasons = {
        "authentication_failure",
        "setup_failure",
        "provider_failure",
        "infrastructure_failure",
        "startup_stall",
        "manual_cancellation",
    }

    if terminal_reason in pre_capability_reasons:
        status, score, denominator = "unknown", None, "infrastructure_missing"
        reason = terminal_reason
    elif terminal_reason == "deadline_timeout" and not eligible_timeout:
        status, score, denominator = "unknown", None, "infrastructure_missing"
        reason = "deadline_eligibility_unproven"
    elif eligible_timeout:
        status, score, denominator = "failed", 0, "capability"
        reason = "eligible_deadline_timeout"
    elif delivery_status == "after_budget":
        status, score, denominator = "failed", 0, "capability"
        reason = "delivery_after_budget"
    elif delivery_status == "unavailable" and delivery_unavailable_reason == "candidate_oversized":
        # The agent's own output exceeded the candidate limit: a capability zero, not lost data.
        status, score, denominator = "failed", 0, "capability"
        reason = "candidate_oversized"
    elif delivery_status == "unavailable":
        status, score, denominator = "unknown", None, "infrastructure_missing"
        reason = delivery_unavailable_reason
    elif terminal_reason == "unknown":
        status, score, denominator = "unknown", None, "infrastructure_missing"
        reason = terminal_reason
    elif verifier_status == "unavailable":
        status, score, denominator = "unknown", None, "infrastructure_missing"
        reason = verifier_unavailable_reason
    elif verifier_status == "passed":
        status, score, denominator = "passed", 1, "capability"
        reason = "verifier_passed"
    else:
        status, score, denominator = "failed", 0, "capability"
        reason = "verifier_failed"
    return eligible_timeout, {
        "schema_version": PRIMARY_POLICY,
        "status": status,
        "score": score,
        "denominator": denominator,
        "reason": reason,
    }


def derive_task_outcome(
    *,
    verifier_status: str,
    terminal_reason: str,
    delivery_status: str,
    eligibility: Mapping[str, bool],
    verifier_evidence: Iterable[str],
    termination_evidence: Iterable[str],
    delivery_evidence: Iterable[str],
    eligibility_evidence: Iterable[str],
    evaluator_integrity: Mapping[str, bool],
    evaluator_integrity_evidence: Iterable[str],
    report_artifact: str | None = None,
    candidate_artifact: str | None = None,
    verifier_unavailable_reason: str | None = None,
    delivery_unavailable_reason: str | None = None,
    automated_disposition: str | None = None,
    automated_disposition_evidence: Iterable[str] = (),
    human_disposition: str | None = None,
    human_disposition_evidence: Iterable[str] = (),
) -> dict[str, Any]:
    """Derive primary scoring while retaining every independent observation.

    Precedence is deterministic:

    1. pre-capability/infrastructure/manual-stop evidence is primary unknown;
    2. an eligible deadline timeout or other proven late delivery is primary 0;
    3. a candidate over the candidate size limit is primary 0; any other
       unavailable final candidate/export is primary unknown;
    4. only then does a retained verifier pass/fail determine score 1/0.

    Verifier status is never modified by primary scoring.  In particular, a
    passing retained patch after an eligible timeout stays verifier-passed while
    its primary task score remains zero under task-budget-outcomes-v1.
    """
    if verifier_status not in VERIFIER_STATUSES:
        raise ValueError(f"unsupported verifier status: {verifier_status}")
    if terminal_reason not in TERMINAL_REASONS:
        raise ValueError(f"unsupported terminal reason: {terminal_reason}")
    if delivery_status not in DELIVERY_STATUSES:
        raise ValueError(f"unsupported delivery status: {delivery_status}")
    if set(eligibility) != set(ELIGIBILITY_FIELDS):
        raise ValueError(
            "eligibility must contain exactly: " + ", ".join(ELIGIBILITY_FIELDS)
        )
    if any(type(eligibility[field]) is not bool for field in ELIGIBILITY_FIELDS):
        raise ValueError("eligibility values must be booleans")
    if set(evaluator_integrity) != set(INTEGRITY_FIELDS):
        raise ValueError(
            "evaluator integrity must contain exactly: "
            + ", ".join(INTEGRITY_FIELDS)
        )
    expected_integrity = {
        "automatic_work_quiescent_before_verification": True,
        "hidden_feedback_returned_to_agent": False,
        "hidden_feedback_used_for_retry_or_selection": False,
    }
    if dict(evaluator_integrity) != expected_integrity:
        raise ValueError("evaluator integrity evidence makes the result inadmissible")
    if verifier_status == "unavailable" and not verifier_unavailable_reason:
        raise ValueError("unavailable verifier requires a reason")
    if verifier_status != "unavailable" and verifier_unavailable_reason is not None:
        raise ValueError("available verifier cannot have an unavailable reason")
    if verifier_status != "unavailable" and not report_artifact:
        raise ValueError("available verifier requires a report artifact")
    if delivery_status == "unavailable" and not delivery_unavailable_reason:
        raise ValueError("unavailable delivery requires a reason")
    if delivery_status != "unavailable" and delivery_unavailable_reason is not None:
        raise ValueError("available delivery cannot have an unavailable reason")
    if delivery_status != "unavailable" and not candidate_artifact:
        raise ValueError("available delivery requires a candidate artifact")

    eligible_timeout, primary = _primary_outcome(
        verifier_status=verifier_status,
        terminal_reason=terminal_reason,
        delivery_status=delivery_status,
        eligibility=eligibility,
        verifier_unavailable_reason=verifier_unavailable_reason,
        delivery_unavailable_reason=delivery_unavailable_reason,
    )

    dimensions = {
        "schema_version": DIMENSIONS_SCHEMA_VERSION,
        "policies": {
            "primary": PRIMARY_POLICY,
            "timeout": TIMEOUT_POLICY,
            "combined_cause_precedence": PRECEDENCE_POLICY,
            "verifier_feedback": FEEDBACK_POLICY,
        },
        "verifier_result": {
            "schema_version": VERIFIER_VERSION,
            "status": verifier_status,
            "score": {"passed": 1, "failed": 0}.get(verifier_status),
            "report_artifact": report_artifact,
            "unavailable_reason": verifier_unavailable_reason,
            "evidence": _evidence(verifier_evidence, required=True),
        },
        "termination": {
            "schema_version": TERMINATION_VERSION,
            "reason": terminal_reason,
            "evidence": _evidence(termination_evidence, required=True),
        },
        "delivery": {
            "schema_version": DELIVERY_VERSION,
            "status": delivery_status,
            "candidate_artifact": candidate_artifact,
            "unavailable_reason": delivery_unavailable_reason,
            "evidence": _evidence(delivery_evidence, required=True),
        },
        "timeout_eligibility": {
            **{field: eligibility[field] for field in ELIGIBILITY_FIELDS},
            "eligible": eligible_timeout,
            "evidence": _evidence(eligibility_evidence, required=True),
        },
        "primary_task_outcome": primary,
        "dispositions": {
            "schema_version": DISPOSITION_VERSION,
            "automated": _disposition(
                automated_disposition,
                allowed=AUTOMATED_DISPOSITIONS,
                evidence=automated_disposition_evidence,
            ),
            "human": _disposition(
                human_disposition,
                allowed=HUMAN_DISPOSITIONS,
                evidence=human_disposition_evidence,
            ),
        },
        "evaluator_integrity": {
            **{field: evaluator_integrity[field] for field in INTEGRITY_FIELDS},
            "evidence": _evidence(evaluator_integrity_evidence, required=True),
        },
    }
    errors = sorted(
        _validator("task-outcome-v2.schema.json").iter_errors(dimensions),
        key=lambda error: list(error.path),
    )
    if errors:
        raise ValueError(f"derived task outcome violates v2 schema: {errors[0].message}")
    return dimensions


def validate_task_outcome_semantics(dimensions: Mapping[str, Any]) -> None:
    """Reject structurally valid dimensions that contradict the frozen policy."""
    errors = sorted(
        _validator("task-outcome-v2.schema.json").iter_errors(dimensions),
        key=lambda error: list(error.path),
    )
    if errors:
        raise ValueError(f"task outcome violates v2 schema: {errors[0].message}")
    verifier = dimensions["verifier_result"]
    termination = dimensions["termination"]
    delivery = dimensions["delivery"]
    eligibility = dimensions["timeout_eligibility"]
    eligible_timeout, primary = _primary_outcome(
        verifier_status=verifier["status"],
        terminal_reason=termination["reason"],
        delivery_status=delivery["status"],
        eligibility=eligibility,
        verifier_unavailable_reason=verifier["unavailable_reason"],
        delivery_unavailable_reason=delivery["unavailable_reason"],
    )
    if eligibility["eligible"] is not eligible_timeout:
        raise ValueError("timeout eligibility contradicts termination evidence")
    if dimensions["primary_task_outcome"] != primary:
        raise ValueError("primary task outcome contradicts frozen precedence")


def _outcome_artifact_references(dimensions: Mapping[str, Any]) -> set[str]:
    verifier = dimensions["verifier_result"]
    delivery = dimensions["delivery"]
    references = {
        *verifier["evidence"],
        *dimensions["termination"]["evidence"],
        *delivery["evidence"],
        *dimensions["timeout_eligibility"]["evidence"],
        *dimensions["evaluator_integrity"]["evidence"],
        *dimensions["dispositions"]["automated"]["evidence"],
        *dimensions["dispositions"]["human"]["evidence"],
    }
    if verifier["report_artifact"] is not None:
        references.add(verifier["report_artifact"])
    if delivery["candidate_artifact"] is not None:
        references.add(delivery["candidate_artifact"])
    return references


def _receipt_document(raw: bytes, path: str) -> Mapping[str, Any]:
    try:
        document = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError(f"outcome receipt is not valid JSON: {path}") from error
    errors = sorted(
        _validator("task-outcome-evidence-v1.schema.json").iter_errors(document),
        key=lambda error: list(error.path),
    )
    if errors:
        raise ValueError(f"outcome receipt violates schema at {path}: {errors[0].message}")
    return document


def _timestamp(value: str) -> datetime:
    return datetime.fromisoformat(value)


def _receipt_observations(receipt: Mapping[str, Any]) -> dict[str, Any]:
    """Derive normalized observations from raw lifecycle facts in a receipt."""
    events = receipt["events"]
    deadline = _timestamp(events["frozen_deadline_at"])
    deadline_event = events["deadline_event_at"]
    candidate = events["candidate"]
    verification = events["verification"]
    feedback = set(events["feedback_events"])

    if candidate["artifact"] is None:
        delivery = {
            "status": "unavailable",
            "candidate_artifact": None,
            "unavailable_reason": candidate["unavailable_reason"],
        }
    else:
        exported = _timestamp(candidate["exported_at"])
        delivery = {
            "status": "within_budget" if exported <= deadline else "after_budget",
            "candidate_artifact": candidate["artifact"],
            "unavailable_reason": None,
        }

    if verification["score"] is None:
        verifier = {
            "status": "unavailable",
            "score": None,
            "report_artifact": verification["report_artifact"],
            "unavailable_reason": verification["unavailable_reason"],
        }
    else:
        verifier = {
            "status": "passed" if verification["score"] == 1 else "failed",
            "score": verification["score"],
            "report_artifact": verification["report_artifact"],
            "unavailable_reason": None,
        }

    verification_started = verification["started_at"]
    quiescent = verification_started is not None and _timestamp(
        events["automatic_work_stopped_at"]
    ) <= _timestamp(verification_started)
    return {
        "verifier_result": verifier,
        "termination": {"reason": events["termination_reason"]},
        "delivery": delivery,
        "timeout_eligibility": {
            "authenticated": events["authentication"] == "succeeded",
            "admitted": events["admission"] == "succeeded",
            "workspace_ready": events["workspace"] == "ready",
            "agent_activity_observed": events["agent_activity"] == "observed",
            "explicit_deadline_event": deadline_event is not None,
            "deadline_matches_frozen_limit": (
                deadline_event is not None
                and _timestamp(deadline_event) == deadline
            ),
        },
        "evaluator_integrity": {
            "automatic_work_quiescent_before_verification": quiescent,
            "hidden_feedback_returned_to_agent": "returned_to_agent" in feedback,
            "hidden_feedback_used_for_retry_or_selection": bool(
                {"used_for_retry", "used_for_selection"} & feedback
            ),
        },
        "terminal_record": receipt["terminal_record"],
        "automated_disposition": events["automated_disposition"],
        "human_disposition": events["human_disposition"],
    }


def _expected_observations(result: Mapping[str, Any]) -> dict[str, tuple[list[str], Any]]:
    dimensions = result["outcome_dimensions"]
    verifier = dimensions["verifier_result"]
    delivery = dimensions["delivery"]
    dispositions = dimensions["dispositions"]
    return {
        "verifier_result": (
            verifier["evidence"],
            {
                key: verifier[key]
                for key in (
                    "status",
                    "score",
                    "report_artifact",
                    "unavailable_reason",
                )
            },
        ),
        "termination": (
            dimensions["termination"]["evidence"],
            {"reason": dimensions["termination"]["reason"]},
        ),
        "delivery": (
            delivery["evidence"],
            {
                key: delivery[key]
                for key in ("status", "candidate_artifact", "unavailable_reason")
            },
        ),
        "timeout_eligibility": (
            dimensions["timeout_eligibility"]["evidence"],
            {
                field: dimensions["timeout_eligibility"][field]
                for field in ELIGIBILITY_FIELDS
            },
        ),
        "evaluator_integrity": (
            dimensions["evaluator_integrity"]["evidence"],
            {
                field: dimensions["evaluator_integrity"][field]
                for field in INTEGRITY_FIELDS
            },
        ),
        "terminal_record": (
            result["terminal_evidence"],
            {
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
            },
        ),
        "automated_disposition": (
            dispositions["automated"]["evidence"],
            {
                key: dispositions["automated"][key]
                for key in ("applicable", "status")
            },
        ),
        "human_disposition": (
            dispositions["human"]["evidence"],
            {
                key: dispositions["human"][key]
                for key in ("applicable", "status")
            },
        ),
    }


def _validate_observation_bindings(
    result: Mapping[str, Any],
    artifacts: Mapping[str, tuple[Mapping[str, Any], bytes]],
) -> None:
    observations_by_path: dict[str, Mapping[str, Any]] = {}
    for observation, (paths, expected) in _expected_observations(result).items():
        if not paths:
            if observation.endswith("_disposition") and expected["applicable"] is False:
                continue
            raise ValueError(f"retained evidence is required for {observation}")
        for path in paths:
            if path not in artifacts:
                raise ValueError(f"task outcome references unretained artifact: {path}")
            if path not in observations_by_path:
                receipt = _receipt_document(artifacts[path][1], path)
                observations_by_path[path] = _receipt_observations(receipt)
            if observations_by_path[path].get(observation) != expected:
                raise ValueError(
                    f"retained evidence does not support claimed {observation}: {path}"
                )


def historical_slot_id(source_manifest: Mapping[str, Any], trial_index: int) -> str:
    """Derive the stable offline slot identity from an immutable run manifest."""
    identity = ":".join(
        (
            "agent-harness-evals",
            str(source_manifest["run_id"]),
            str(source_manifest["arm_id"]),
            str(trial_index),
            str(source_manifest["trials"][trial_index]["task_id"]),
        )
    )
    return str(uuid.uuid5(uuid.NAMESPACE_URL, identity))


def _validate_offline_source(
    result: Mapping[str, Any],
    artifacts: Mapping[str, tuple[Mapping[str, Any], bytes]],
    trusted_manifest_sha256: str | None,
) -> None:
    interpretation = result["interpretation"]
    source_path = interpretation["source_result_artifact"]
    manifest_path = interpretation["source_manifest_artifact"]
    interpretation_paths = {
        artifact["path"] for artifact in interpretation["artifacts"]
    }
    if not {source_path, manifest_path}.issubset(interpretation_paths):
        raise ValueError(
            "offline source result and manifest must be interpretation artifacts"
        )
    if (
        trusted_manifest_sha256 is None
        or artifacts[manifest_path][0]["sha256"] != trusted_manifest_sha256
    ):
        raise ValueError("offline run manifest is not externally trusted")
    try:
        source = json.loads(artifacts[source_path][1])
        manifest = json.loads(artifacts[manifest_path][1])
    except KeyError as error:
        raise ValueError(f"offline binding references unretained artifact: {error.args[0]}") from error
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError("offline source result or manifest is not valid JSON") from error
    source_errors = sorted(
        _validator("trial-result.schema.json").iter_errors(source),
        key=lambda error: list(error.path),
    )
    if source_errors:
        raise ValueError(
            "offline source violates historical v1 schema: "
            + source_errors[0].message
        )
    if _canonical_sha256(source) != interpretation["source_identity_sha256"]:
        raise ValueError("offline source artifact does not match its retained identity")
    shared = (
        "result_id",
        "trial_id",
        "arm_id",
        "manifest_digest",
        "task",
        "attempt",
        "usage",
        "timing",
        "provenance",
    )
    if any(source.get(key) != result[key] for key in shared):
        raise ValueError("offline result changed historical identity")
    if (
        interpretation["source_schema_version"] != source["schema_version"]
        or interpretation["source_result_id"] != source["result_id"]
        or interpretation["source_outcome_status"] != source["outcome"]["status"]
    ):
        raise ValueError("offline interpretation metadata contradicts source result")
    source_outcome = source["outcome"]
    if source_outcome["status"] in {"successful", "verifier_failed"}:
        verifier = result["outcome_dimensions"]["verifier_result"]
        historical = source_outcome["verifier"]
        expected_status = "passed" if historical["passed"] else "failed"
        if (
            verifier["status"] != expected_status
            or verifier["score"] != historical["score"]
            or verifier["report_artifact"] != historical["report_artifact"]
        ):
            raise ValueError(
                "offline verifier result contradicts historical observation"
            )
    if not isinstance(manifest, Mapping):
        raise ValueError("historical run manifest lacks required slot identity")
    trials = manifest.get("trials")
    run_id = manifest.get("run_id")
    try:
        canonical_run_id = str(uuid.UUID(run_id)) if isinstance(run_id, str) else None
    except ValueError:
        canonical_run_id = None
    if (
        canonical_run_id != run_id
        or manifest.get("arm_id") != source["arm_id"]
        or manifest.get("arm_manifest_sha256") != source["manifest_digest"]
        or not isinstance(trials, list)
    ):
        raise ValueError("historical run manifest lacks required slot identity")
    matches = [
        index
        for index, trial in enumerate(trials)
        if isinstance(trial, Mapping)
        and trial.get("terminal_result") == source_path
        and trial.get("task_id") == source["task"]["id"]
        and trial.get("task_sha256") == source["task"]["revision"]
        and isinstance(trial.get("attempts"), list)
        and bool(trial["attempts"])
        and trial["attempts"][-1] == source_path
        and source["attempt"] == len(trial["attempts"])
    ]
    if len(matches) != 1 or result["slot_id"] != historical_slot_id(
        manifest, matches[0]
    ):
        raise ValueError("offline slot identity does not match historical run manifest")


def validate_normalized_benchmark_result_v2(
    result: Mapping[str, Any],
    *,
    artifact_root: Path,
    trusted_manifest_sha256: str | None = None,
) -> None:
    """Validate wire shape, derivation, and retained-artifact bindings."""
    errors = sorted(
        _validator("trial-result-v2.schema.json").iter_errors(result),
        key=lambda error: list(error.path),
    )
    if errors:
        raise ValueError(
            f"normalized benchmark result violates v2 schema: {errors[0].message}"
        )
    dimensions = result["outcome_dimensions"]
    validate_task_outcome_semantics(dimensions)
    artifacts = _artifact_index(result, artifact_root)
    missing = sorted(_outcome_artifact_references(dimensions) - set(artifacts))
    if missing:
        raise ValueError(
            "task outcome references unretained artifacts: " + ", ".join(missing)
        )
    _validate_observation_bindings(result, artifacts)
    if result["interpretation"]["mode"] == "offline_reinterpretation":
        _validate_offline_source(result, artifacts, trusted_manifest_sha256)


def normalized_benchmark_result_v2(
    *,
    result_id: str,
    trial_id: str,
    slot_id: str,
    arm_id: str,
    manifest_digest: str,
    task: Mapping[str, Any],
    attempt: int,
    usage: Mapping[str, Any],
    timing: Mapping[str, Any],
    provenance: Mapping[str, Any],
    outcome_dimensions: Mapping[str, Any],
    terminal_evidence: Iterable[str],
    artifact_root: Path,
    interpretation_mode: str = "prospective",
    source_result: Mapping[str, Any] | None = None,
    source_result_artifact: str | None = None,
    source_manifest_artifact: str | None = None,
    trusted_manifest_sha256: str | None = None,
    interpretation_artifacts: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """Build the prospective v2 normalized result or a labeled offline view."""
    if interpretation_mode not in {"prospective", "offline_reinterpretation"}:
        raise ValueError("unsupported interpretation mode")
    if (interpretation_mode == "offline_reinterpretation") != (source_result is not None):
        raise ValueError("offline reinterpretation requires exactly one source result")
    if interpretation_mode == "prospective" and interpretation_artifacts:
        raise ValueError("prospective results cannot contain interpretation artifacts")
    offline_paths_supplied = bool(source_result_artifact and source_manifest_artifact)
    if (interpretation_mode == "offline_reinterpretation") != offline_paths_supplied:
        raise ValueError(
            "offline reinterpretation requires source result and manifest artifacts"
        )
    interpretation = {
        "mode": interpretation_mode,
        "source_schema_version": None,
        "source_result_id": None,
        "source_outcome_status": None,
        "source_identity_sha256": None,
        "source_result_artifact": source_result_artifact,
        "source_manifest_artifact": source_manifest_artifact,
        "policy_adoption_disclosure": (
            ADOPTION_DISCLOSURE
            if interpretation_mode == "offline_reinterpretation"
            else None
        ),
        "artifacts": [dict(artifact) for artifact in interpretation_artifacts],
    }
    if source_result is not None:
        source_errors = sorted(
            _validator("trial-result.schema.json").iter_errors(source_result),
            key=lambda error: list(error.path),
        )
        if source_errors:
            raise ValueError(
                "offline source violates historical v1 schema: "
                + source_errors[0].message
            )
        supplied_identity = {
            "result_id": result_id,
            "trial_id": trial_id,
            "arm_id": arm_id,
            "manifest_digest": manifest_digest,
            "task": dict(task),
            "attempt": attempt,
            "usage": dict(usage),
            "timing": dict(timing),
            "provenance": dict(provenance),
        }
        source_identity = {key: source_result.get(key) for key in supplied_identity}
        if supplied_identity != source_identity:
            raise ValueError("offline reinterpretation changed historical identity")
        interpretation.update(
            source_schema_version=source_result.get("schema_version"),
            source_result_id=source_result.get("result_id"),
            source_outcome_status=(source_result.get("outcome") or {}).get("status"),
            source_identity_sha256=_canonical_sha256(source_result),
        )
    result = {
        "schema_version": RESULT_SCHEMA_VERSION,
        "terminal": True,
        "terminal_evidence": _evidence(terminal_evidence, required=True),
        "result_id": result_id,
        "trial_id": trial_id,
        "slot_id": slot_id,
        "arm_id": arm_id,
        "manifest_digest": manifest_digest,
        "task": dict(task),
        "attempt": attempt,
        "outcome_dimensions": dict(outcome_dimensions),
        "usage": dict(usage),
        "timing": dict(timing),
        "provenance": dict(provenance),
        "interpretation": interpretation,
    }
    validate_normalized_benchmark_result_v2(
        result,
        artifact_root=artifact_root,
        trusted_manifest_sha256=trusted_manifest_sha256,
    )
    return result


def validate_frozen_slot_plan(plan: Mapping[str, Any]) -> None:
    """Validate the exact pre-dispatch slot-to-task/arm mapping."""
    errors = sorted(
        _validator("task-outcome-slot-plan-v1.schema.json").iter_errors(plan),
        key=lambda error: list(error.path),
    )
    if errors:
        raise ValueError(f"frozen slot plan violates schema: {errors[0].message}")
    slot_ids = [slot["slot_id"] for slot in plan["slots"]]
    if any(str(uuid.UUID(slot_id)) != slot_id for slot_id in slot_ids):
        raise ValueError("frozen slot plan requires canonical UUID slot identities")
    if len(slot_ids) != len(set(slot_ids)):
        raise ValueError("frozen slot plan contains duplicate slot identities")


def outcome_contract_identity(frozen_slot_plan: Mapping[str, Any]) -> dict[str, Any]:
    """Return the exact identity a future run contract must freeze pre-dispatch."""
    validate_frozen_slot_plan(frozen_slot_plan)
    artifacts = [
        _SCHEMAS / "trial-result.schema.json",
        _SCHEMAS / "task-outcome-evidence-v1.schema.json",
        _SCHEMAS / "task-outcome-slot-plan-v1.schema.json",
        _SCHEMAS / "task-outcome-v2.schema.json",
        _SCHEMAS / "trial-result-v2.schema.json",
        _SCHEMAS / "task-outcome-seal-v2.schema.json",
        Path(__file__).resolve(),
    ]
    identities = [
        {
            "path": str(path.relative_to(_ROOT)),
            "sha256": _file_sha256(path),
        }
        for path in artifacts
    ]
    identity = {
        "contract_id": CONTRACT_ID,
        "primary_policy": PRIMARY_POLICY,
        "timeout_policy": TIMEOUT_POLICY,
        "combined_cause_precedence": PRECEDENCE_POLICY,
        "feedback_policy": FEEDBACK_POLICY,
        "slot_plan_sha256": _canonical_sha256(frozen_slot_plan),
        "artifacts": identities,
    }
    return {**identity, "identity_sha256": _canonical_sha256(identity)}


def validate_frozen_outcome_contract(
    frozen: Mapping[str, Any], frozen_slot_plan: Mapping[str, Any]
) -> None:
    """Reject execution, resume, or sealing after any outcome-contract drift."""
    if dict(frozen) != outcome_contract_identity(frozen_slot_plan):
        raise ValueError("frozen task outcome contract identity changed")


def build_outcome_report(
    records: Sequence[Mapping[str, Any]],
    *,
    frozen_slot_plan: Mapping[str, Any],
    artifact_root: Path,
) -> dict[str, Any]:
    """Aggregate independent dimensions; never substitute verifier for primary."""
    validate_frozen_slot_plan(frozen_slot_plan)
    for record in records:
        interpretation = record.get("interpretation")
        if (
            isinstance(interpretation, Mapping)
            and interpretation.get("mode") == "offline_reinterpretation"
        ):
            raise ValueError(
                "offline reinterpretations cannot enter a prospective outcome report"
            )
        validate_normalized_benchmark_result_v2(record, artifact_root=artifact_root)
    planned = {slot["slot_id"]: slot for slot in frozen_slot_plan["slots"]}
    slot_ids = [record["slot_id"] for record in records]
    trial_ids = [record["trial_id"] for record in records]
    result_ids = [record["result_id"] for record in records]
    if len(slot_ids) != len(set(slot_ids)):
        raise ValueError("outcome report requires one unique terminal record per slot")
    if len(trial_ids) != len(set(trial_ids)):
        raise ValueError("outcome report contains duplicate attempt identities")
    if len(result_ids) != len(set(result_ids)):
        raise ValueError("outcome report contains duplicate result identities")
    if set(slot_ids) != set(planned):
        raise ValueError("terminal outcome records do not match the frozen slot plan")
    for record in records:
        slot = planned[record["slot_id"]]
        expected = {
            key: slot[key] for key in ("arm_id", "manifest_digest", "task")
        }
        if any(record[key] != value for key, value in expected.items()):
            raise ValueError("terminal record identity does not match its frozen slot")
        if record["attempt"] > slot["max_attempts"]:
            raise ValueError("terminal record exceeds its frozen attempt limit")
    dimensions = [record["outcome_dimensions"] for record in records]
    primary = [item["primary_task_outcome"] for item in dimensions]
    scored = [item for item in primary if item["score"] is not None]
    dispositions = ("automated", "human")
    return {
        "schema_version": REPORT_SCHEMA_VERSION,
        "scheduled_slots": len(records),
        "primary": {
            "statuses": dict(sorted(Counter(item["status"] for item in primary).items())),
            "denominators": dict(sorted(Counter(item["denominator"] for item in primary).items())),
            "scored_slots": len(scored),
            "score_sum": sum(item["score"] for item in scored),
        },
        "verifier_results": dict(
            sorted(Counter(item["verifier_result"]["status"] for item in dimensions).items())
        ),
        "terminal_reasons": dict(
            sorted(Counter(item["termination"]["reason"] for item in dimensions).items())
        ),
        "delivery_statuses": dict(
            sorted(Counter(item["delivery"]["status"] for item in dimensions).items())
        ),
        "dispositions": {
            kind: dict(
                sorted(Counter(item["dispositions"][kind]["status"] for item in dimensions).items())
            )
            for kind in dispositions
        },
    }


def build_outcome_seal(
    *,
    stage_id: str,
    sealed_at: str,
    records: Sequence[Mapping[str, Any]],
    frozen_slot_plan: Mapping[str, Any],
    frozen_outcome_contract: Mapping[str, Any],
    artifact_root: Path,
) -> dict[str, Any]:
    """Seal exact contract identity, records, and the dimension-preserving report."""
    validate_frozen_outcome_contract(frozen_outcome_contract, frozen_slot_plan)
    if stage_id != frozen_slot_plan["stage_id"]:
        raise ValueError("outcome seal stage does not match frozen slot plan")
    report = build_outcome_report(
        records, frozen_slot_plan=frozen_slot_plan, artifact_root=artifact_root
    )
    seal = {
        "schema_version": SEAL_SCHEMA_VERSION,
        "stage_id": stage_id,
        "sealed_at": sealed_at,
        "outcome_contract": dict(frozen_outcome_contract),
        "slot_plan_sha256": _canonical_sha256(frozen_slot_plan),
        "records_sha256": _canonical_sha256(records),
        "report": report,
    }
    errors = sorted(
        _validator("task-outcome-seal-v2.schema.json").iter_errors(seal),
        key=lambda error: list(error.path),
    )
    if errors:
        raise ValueError(f"outcome seal violates v2 schema: {errors[0].message}")
    return seal


def validate_outcome_seal(
    seal: Mapping[str, Any],
    *,
    frozen_slot_plan: Mapping[str, Any],
    records: Sequence[Mapping[str, Any]],
    artifact_root: Path,
) -> None:
    """Recompute every semantic seal field from its retained plan and records."""
    errors = sorted(
        _validator("task-outcome-seal-v2.schema.json").iter_errors(seal),
        key=lambda error: list(error.path),
    )
    if errors:
        raise ValueError(f"outcome seal violates v2 schema: {errors[0].message}")
    expected = build_outcome_seal(
        stage_id=seal["stage_id"],
        sealed_at=seal["sealed_at"],
        records=records,
        frozen_slot_plan=frozen_slot_plan,
        frozen_outcome_contract=seal["outcome_contract"],
        artifact_root=artifact_root,
    )
    if dict(seal) != expected:
        raise ValueError("outcome seal contradicts its retained plan or records")


@cache
def _validator(name: str) -> Draft202012Validator:
    schemas = [json.loads(path.read_text()) for path in _SCHEMAS.glob("*.schema.json")]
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
