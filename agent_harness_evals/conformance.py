from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from enum import StrEnum
from typing import Any


CONFORMANCE_METADATA_KEY = "harness_conformance"
CONFORMANCE_SCHEMA_VERSION = "2.0"


class ConformanceCapability(StrEnum):
    FILE_INSPECTION = "file_inspection"
    FILE_CREATION = "file_creation"
    FILE_EDITING = "file_editing"
    SHELL_SUCCESS = "shell_success"
    SHELL_FAILURE = "shell_failure"
    MULTI_TURN_TOOL_USE = "multi_turn_tool_use"
    STREAMING = "streaming"
    TOOL_CALL_CONTINUATION = "tool_call_continuation"
    TIMEOUT_HANDLING = "timeout_handling"
    TIMING = "timing"
    USAGE_AVAILABILITY = "usage_availability"
    TERMINAL_STATUS = "terminal_status"


class ConformanceEvidenceError(ValueError):
    """Raised when an adapter emits an invalid conformance observation."""


def _mapping(value: Any, field: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ConformanceEvidenceError(f"{field} must be an object")
    return value


def validate_conformance_observation(value: Mapping[str, Any]) -> None:
    """Validate the shared adapter/scorer boundary before it is scored."""
    required = {
        "schema_version", "workspace", "shell", "tool_calls", "stream",
        "usage", "timing", "terminal", "failure",
    }
    if set(value) != required:
        raise ConformanceEvidenceError("conformance observation fields do not match the schema")
    if value["schema_version"] not in {CONFORMANCE_SCHEMA_VERSION, "3.0"}:
        raise ConformanceEvidenceError("unsupported conformance observation version")
    workspace = _mapping(value["workspace"], "workspace")
    if set(workspace) != {"inspected_paths", "created_paths", "edited_paths"}:
        raise ConformanceEvidenceError("workspace fields do not match v2")
    if any(
        not isinstance(paths, list)
        or any(not isinstance(path, str) or not path.startswith("/workspace/") for path in paths)
        for paths in workspace.values()
    ):
        raise ConformanceEvidenceError("workspace paths must be absolute workspace paths")
    shell = value["shell"]
    if not isinstance(shell, list):
        raise ConformanceEvidenceError("shell must be an array")
    for item in shell:
        if (
            not isinstance(item, Mapping)
            or set(item) != {"command", "exit_status", "output"}
            or not isinstance(item["command"], list)
            or any(not isinstance(token, str) for token in item["command"])
            or (
                item["exit_status"] is not None
                and (
                    not isinstance(item["exit_status"], int)
                    or isinstance(item["exit_status"], bool)
                )
            )
            or (item["output"] is not None and not isinstance(item["output"], str))
        ):
            raise ConformanceEvidenceError("shell record is invalid")
    tool_calls = value["tool_calls"]
    if not isinstance(tool_calls, list):
        raise ConformanceEvidenceError("tool_calls must be an array")
    required_call_fields = {
        "call_id", "tool", "started_event_index", "model_round",
        "after_result", "result_observed",
    }
    native_fields = {"started_at_ms", "completed_at_ms", "inspection"} if value["schema_version"] == "3.0" else set()
    for call in tool_calls:
        if (
            not isinstance(call, Mapping)
            or not required_call_fields.issubset(call)
            or not set(call).issubset(required_call_fields | {"completed_event_index"} | native_fields)
            or not isinstance(call["call_id"], str)
            or not isinstance(call["tool"], str)
            or not isinstance(call["after_result"], bool)
            or not isinstance(call["result_observed"], bool)
            or any(
                call.get(field) is not None
                and (
                    not isinstance(call[field], int)
                    or isinstance(call[field], bool)
                    or call[field] < 0
                )
                for field in (
                    "started_event_index", "completed_event_index", "model_round"
                )
            )
        ):
            raise ConformanceEvidenceError("tool call record is invalid")
        if {"started_at_ms", "completed_at_ms"} & call.keys():
            start, end = call.get("started_at_ms"), call.get("completed_at_ms")
            if type(start) is not int or type(end) is not int or not 0 <= start <= end or not call["result_observed"]:
                raise ConformanceEvidenceError("native tool timing is invalid")
        if "inspection" in call:
            read = call["inspection"]
            if (not isinstance(read, Mapping)
                or set(read) != {"path", "text", "start_line", "end_line", "total_lines", "truncated"}
                or not isinstance(read["path"], str) or not read["path"].startswith("/workspace/")
                or not isinstance(read["text"], str) or type(read["truncated"]) is not bool
                or any(type(read[k]) is not int for k in ("start_line", "end_line", "total_lines"))
                or not 1 <= read["start_line"] <= read["end_line"] <= read["total_lines"]
                or not call["result_observed"]):
                raise ConformanceEvidenceError("native file inspection is invalid")
    stream = _mapping(value["stream"], "stream")
    if set(stream) != {"records", "completed"} or not isinstance(
        stream["records"], list
    ) or not isinstance(stream["completed"], bool):
        raise ConformanceEvidenceError("stream fields do not match v2")
    for record in stream["records"]:
        if (
            not isinstance(record, Mapping)
            or set(record) != {"batch", "arrived_ms", "event_type"}
            or not isinstance(record["batch"], int)
            or isinstance(record["batch"], bool)
            or record["batch"] < 1
            or not isinstance(record["arrived_ms"], int)
            or isinstance(record["arrived_ms"], bool)
            or record["arrived_ms"] < 0
            or not isinstance(record["event_type"], str)
        ):
            raise ConformanceEvidenceError("stream record is invalid")
    usage = _mapping(value["usage"], "usage")
    if set(usage) != {
        "input_tokens", "output_tokens", "provider_reported", "unavailable_fields"
    } or not isinstance(usage["provider_reported"], bool) or not isinstance(
        usage["unavailable_fields"], list
    ) or any(
        field not in {"input_tokens", "output_tokens"}
        for field in usage["unavailable_fields"]
    ):
        raise ConformanceEvidenceError("usage fields do not match v2")
    for field in ("input_tokens", "output_tokens"):
        amount = usage[field]
        if amount is not None and (
            not isinstance(amount, int) or isinstance(amount, bool)
        ):
            raise ConformanceEvidenceError("usage token counts are invalid")
    timing = _mapping(value["timing"], "timing")
    if set(timing) != {"started_at", "finished_at", "duration_ms"}:
        raise ConformanceEvidenceError("timing fields do not match v2")
    try:
        started = datetime.fromisoformat(str(timing["started_at"]).replace("Z", "+00:00"))
        finished = datetime.fromisoformat(str(timing["finished_at"]).replace("Z", "+00:00"))
        duration = timing["duration_ms"]
    except (KeyError, TypeError, ValueError) as exc:
        raise ConformanceEvidenceError("timing is invalid") from exc
    if (
        started.tzinfo is None
        or finished.tzinfo is None
        or not isinstance(duration, int)
        or isinstance(duration, bool)
        or duration < 0
        or finished < started
    ):
        raise ConformanceEvidenceError("timing is invalid")
    terminal = _mapping(value["terminal"], "terminal")
    if (
        set(terminal) != {"state", "exit_status"}
        or terminal["state"] not in {"completed", "failed", "timed_out", "rejected"}
        or (
            terminal["exit_status"] is not None
            and (
                not isinstance(terminal["exit_status"], int)
                or isinstance(terminal["exit_status"], bool)
            )
        )
    ):
        raise ConformanceEvidenceError("terminal fields do not match v2")
    if value["failure"] is not None:
        failure = _mapping(value["failure"], "failure")
        if (
            set(failure) != {"kind", "code", "message"}
            or any(not isinstance(failure[field], str) for field in failure)
        ):
            raise ConformanceEvidenceError("failure fields do not match v2")


def normalize_conformance_observation(
    *,
    workspace: Mapping[str, Sequence[str]] | None = None,
    shell: Sequence[Mapping[str, Any]] = (),
    tool_calls: Sequence[Mapping[str, Any]] = (),
    stream_records: Sequence[Mapping[str, Any]] = (),
    stream_completed: bool,
    usage: Mapping[str, Any],
    timing: Mapping[str, Any],
    terminal: Mapping[str, Any],
    failure: Mapping[str, Any] | None,
    schema_version: str = CONFORMANCE_SCHEMA_VERSION,
) -> dict[str, Any]:
    """Return validated arm-neutral evidence consumed by conformance scorers."""
    paths = workspace or {}
    value = {
        "schema_version": schema_version,
        "workspace": {
            name: sorted({str(path) for path in paths.get(name, ())})
            for name in ("inspected_paths", "created_paths", "edited_paths")
        },
        "shell": [dict(command) for command in shell],
        "tool_calls": [dict(call) for call in tool_calls],
        "stream": {
            "records": [dict(record) for record in stream_records],
            "completed": stream_completed,
        },
        "usage": dict(usage),
        "timing": dict(timing),
        "terminal": dict(terminal),
        "failure": dict(failure) if failure is not None else None,
    }
    validate_conformance_observation(value)
    return value


def conformance_admission(
    results: Mapping[ConformanceCapability | str, bool],
) -> dict[str, Any]:
    """Aggregate every required probe without creating a benchmark score."""
    try:
        normalized = {
            ConformanceCapability(name): passed for name, passed in results.items()
        }
    except ValueError as exc:
        raise ConformanceEvidenceError("unknown conformance capability") from exc
    missing = [capability for capability in ConformanceCapability if capability not in normalized]
    failed = [capability for capability, passed in normalized.items() if passed is not True]
    if missing:
        return {
            "status": "indeterminate", "stage": "admission",
            "error": {
                "code": "conformance_evidence_missing",
                "message": "required conformance probes are missing",
                "evidence": [capability.value for capability in missing],
            },
        }
    if failed:
        return {
            "status": "unsupported", "stage": "admission",
            "error": {
                "code": "conformance_failed",
                "message": "one or more required conformance probes failed",
                "evidence": [f"{capability.value}_conformance_failed" for capability in failed],
            },
        }
    return {"status": "accepted", "capabilities": sorted(c.value for c in normalized)}
