"""Trusted behavioral checks, run outside the candidate's test suite."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

CASES = (
    ([], []),
    ([" Python ", "INSPECT AI", "python"], ["python", "inspect ai"]),
    (["", "  ", "Smoke"], ["smoke"]),
    (["A", "b", " B ", "a", "C"], ["a", "b", "c"]),
)

PROGRAM = r'''
import importlib.util
import json
import sys
from pathlib import Path

path = Path(sys.argv[1])
cases = json.loads(sys.stdin.read())
spec = importlib.util.spec_from_file_location("candidate", path)
if spec is None or spec.loader is None:
    raise RuntimeError("candidate module cannot be loaded")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
checks = []
for values, expected in cases:
    actual = module.normalize_tags(values)
    checks.append({"passed": actual == expected, "expected": expected, "actual": actual})
print(json.dumps({"passed": all(check["passed"] for check in checks), "checks": checks}))
'''


def verify(candidate: Path) -> dict:
    """Score an absolute candidate path with trusted cases in an isolated process."""
    result = subprocess.run(
        [sys.executable, "-I", "-c", PROGRAM, str(candidate.resolve())],
        input=json.dumps(CASES), text=True, capture_output=True, timeout=10,
        check=False,
    )
    if result.returncode:
        return {"passed": False, "error": "candidate execution failed"}
    try:
        report = json.loads(result.stdout)
    except json.JSONDecodeError:
        return {"passed": False, "error": "verifier report was invalid"}
    if not isinstance(report, dict) or not isinstance(report.get("passed"), bool):
        return {"passed": False, "error": "verifier report was incomplete"}
    return report
