"""Mutable output budget policy; see docs/authoritative/experiment-limits.md.

A configured target is not evidence of an outgoing or provider-effective cap.
"""
from collections.abc import Mapping, Sequence
from typing import Any

OUTPUT_TOKEN_TARGET = 32_768
OUTPUT_LIMIT_POLICY = "output-limits-v1"


def output_limit_report(manifest: Mapping[str, Any], records: Sequence[Mapping] = ()) -> dict:
    """Report native support and safe request observations without inferring defaults."""
    arm = manifest["arm_id"]
    opencode = manifest["harness"]["name"] == "opencode"
    support = ("subscription_plugin_omits_cap" if arm == "opencode-gpt-5.6-sol" else
               "native_model_limit" if arm in {"opencode-glm-5.3", "opencode-muse-spark-1.3-contributor"} else
               "native_cli_has_no_control" if not opencode else "fixture_or_unregistered")
    requests = [r for r in records if r.get("kind") == "request"]
    observed = [r["max_output_tokens"] for r in requests if "max_output_tokens" in r]
    return {
        "policy": OUTPUT_LIMIT_POLICY,
        "target_tokens": OUTPUT_TOKEN_TARGET,
        "configured_tokens": OUTPUT_TOKEN_TARGET if opencode and support != "fixture_or_unregistered" else None,
        "native_support": support,
        "observed_request_count": len(observed),
        "observed_request_caps": sorted({v for v in observed if type(v) is int}),
        "observed_unavailable_count": sum(v is None for v in observed),
        "all_requests_match_target": (all(v == OUTPUT_TOKEN_TARGET for v in observed)
                                      if requests and len(observed) == len(requests) else None),
        "provider_effective_tokens": None,
    }


def valid_observed_output_limit(record: Mapping) -> bool:
    value = record["max_output_tokens"]
    return value is None or (type(value) is int and value > 0)
