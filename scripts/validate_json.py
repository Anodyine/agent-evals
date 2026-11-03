#!/usr/bin/env python3
"""Validate JSON documents against the repository's versioned schemas."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry, Resource

ROOT = Path(__file__).resolve().parents[1]
SCHEMAS = {
    "trial-result": ROOT / "schemas" / "trial-result.schema.json",
    "task-outcome-evidence-v1": ROOT / "schemas" / "task-outcome-evidence-v1.schema.json",
    "task-outcome-slot-plan-v1": ROOT / "schemas" / "task-outcome-slot-plan-v1.schema.json",
    "task-outcome-v2": ROOT / "schemas" / "task-outcome-v2.schema.json",
    "trial-result-v2": ROOT / "schemas" / "trial-result-v2.schema.json",
    "task-outcome-seal-v2": ROOT / "schemas" / "task-outcome-seal-v2.schema.json",
    "attempt-trace-v1": ROOT / "schemas" / "attempt-trace-v1.schema.json",
    "attempt-candidate-v1": ROOT / "schemas" / "attempt-candidate-v1.schema.json",
    "verifier-report-v1": ROOT / "schemas" / "verifier-report-v1.schema.json",
}


def json_path(parts: list[object]) -> str:
    path = "$"
    for part in parts:
        path += f"[{part}]" if isinstance(part, int) else f".{part}"
    return path


def local_ref(schema: dict, branch: dict) -> dict:
    reference = branch.get("$ref")
    if not reference or not reference.startswith("#/"):
        return branch
    target = schema
    for part in reference[2:].split("/"):
        if part not in target:
            return branch  # Reference may belong to an external schema resource.
        target = target[part]
    return target


def actionable_errors(error: object, schema: dict) -> list[object]:
    if error.validator == "oneOf" and isinstance(error.instance, dict):
        status = error.instance.get("status")
        for index, branch in enumerate(error.validator_value):
            target = local_ref(schema, branch)
            expected = target.get("properties", {}).get("status", {}).get("const")
            if expected == status:
                selected = [child for child in error.context if child.schema_path[0] == index]
                return [leaf for child in selected for leaf in actionable_errors(child, schema)]
    if error.context:
        return [leaf for child in error.context for leaf in actionable_errors(child, schema)]
    return [error]


def validate(
    schema_path: Path,
    document_path: Path,
    *,
    artifact_root: Path | None = None,
    trusted_manifest_sha256: str | None = None,
    slot_plan_path: Path | None = None,
    records_path: Path | None = None,
) -> list[str]:
    try:
        schema = json.loads(schema_path.read_text())
        document = json.loads(document_path.read_text())
    except OSError as error:
        return [f"could not read file: {error}"]
    except json.JSONDecodeError as error:
        return [f"invalid JSON at line {error.lineno}, column {error.colno}: {error.msg}"]

    resources = [
        resource
        for path in (ROOT / "schemas").glob("*.schema.json")
        if "$id" in (resource := json.loads(path.read_text()))
    ]
    registry = Registry().with_resources((r['$id'], Resource.from_contents(r)) for r in resources)
    validator = Draft202012Validator(schema, registry=registry, format_checker=FormatChecker())
    errors = [
        leaf
        for error in validator.iter_errors(document)
        for leaf in actionable_errors(error, schema)
    ]
    errors.sort(key=lambda error: (list(error.absolute_path), error.message))
    messages = [f"{json_path(list(error.absolute_path))}: {error.message}" for error in errors]
    if messages:
        return messages
    try:
        if schema_path.name == "task-outcome-v2.schema.json":
            from agent_harness_evals.task_outcomes_v2 import (
                validate_task_outcome_semantics,
            )

            validate_task_outcome_semantics(document)
        elif schema_path.name == "trial-result-v2.schema.json":
            from agent_harness_evals.task_outcomes_v2 import (
                validate_normalized_benchmark_result_v2,
            )

            validate_normalized_benchmark_result_v2(
                document,
                artifact_root=artifact_root or document_path.parent,
                trusted_manifest_sha256=trusted_manifest_sha256,
            )
        elif schema_path.name == "task-outcome-slot-plan-v1.schema.json":
            from agent_harness_evals.task_outcomes_v2 import validate_frozen_slot_plan

            validate_frozen_slot_plan(document)
        elif schema_path.name == "task-outcome-seal-v2.schema.json":
            from agent_harness_evals.task_outcomes_v2 import validate_outcome_seal

            if slot_plan_path is None or records_path is None:
                raise ValueError(
                    "semantic seal validation requires --slot-plan and --records"
                )
            slot_plan = json.loads(slot_plan_path.read_text())
            records = json.loads(records_path.read_text())
            if not isinstance(records, list):
                raise ValueError("seal records document must be a JSON array")
            validate_outcome_seal(
                document,
                frozen_slot_plan=slot_plan,
                records=records,
                artifact_root=artifact_root or document_path.parent,
            )
    except OSError as error:
        return [f"$: could not read semantic validation input: {error}"]
    except json.JSONDecodeError as error:
        return [
            (
                f"$: invalid semantic validation JSON at line {error.lineno}, "
                f"column {error.colno}: {error.msg}"
            )
        ]
    except ValueError as error:
        return [f"$: {error}"]
    return []


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--schema", choices=SCHEMAS, required=True)
    parser.add_argument(
        "--artifact-root",
        type=Path,
        help="Retained run root for v2 result artifact and evidence verification",
    )
    parser.add_argument(
        "--trusted-manifest-sha256",
        help="Externally trusted historical run-manifest digest for offline v2 input",
    )
    parser.add_argument(
        "--slot-plan",
        type=Path,
        help="Frozen slot-plan JSON required for semantic seal validation",
    )
    parser.add_argument(
        "--records",
        type=Path,
        help="JSON array of retained v2 records required for semantic seal validation",
    )
    parser.add_argument("documents", nargs="+", type=Path)
    args = parser.parse_args()

    failed = False
    for document in args.documents:
        errors = validate(
            SCHEMAS[args.schema],
            document,
            artifact_root=args.artifact_root,
            trusted_manifest_sha256=args.trusted_manifest_sha256,
            slot_plan_path=args.slot_plan,
            records_path=args.records,
        )
        if errors:
            failed = True
            for error in errors:
                print(f"{document}: {error}", file=sys.stderr)
        else:
            print(f"{document}: valid")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
