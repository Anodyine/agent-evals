"""Inspect AI form of the provider-free native process toy."""

from __future__ import annotations

import json
from pathlib import Path

from inspect_ai import Task, task
from inspect_ai.dataset import Sample
from inspect_ai.scorer import Score, accuracy, scorer
from inspect_ai.solver import solver
from inspect_ai.util import sandbox

from toy_harness.verifier import CASES, PROGRAM

ROOT = Path(__file__).resolve().parents[2]
PROMPT = "Fix normalize_tags in /workspace/tag_tools.py without changing the tests."


@solver
def known_submission(submission: str):
    if submission not in {"correct", "unchanged"}:
        raise ValueError("unknown submission")

    async def solve(state, generate):
        del generate
        fixture = ROOT / "toy_task/fixtures" / submission / "tag_tools.py"
        await sandbox().write_file("/workspace/tag_tools.py", fixture.read_text())
        return state

    return solve


@scorer(metrics=[accuracy()])
def independent_verifier():
    async def score(state, target):
        del state, target
        result = await sandbox().exec(
            ["python", "-I", "-c", PROGRAM, "/workspace/tag_tools.py"],
            input=json.dumps(CASES), timeout=10,
        )
        if not result.success:
            return Score(value=0, explanation="candidate execution failed")
        report = json.loads(result.stdout)
        return Score(value=int(report["passed"]), metadata={"report": report})

    return score


@task(name="provider_free_toy")
def provider_free_toy(submission: str = "correct") -> Task:
    return Task(
        dataset=[Sample(id="normalize-tags-toy-v1", input=PROMPT,
                        files={"/workspace": str(ROOT / "toy_task/seed")})],
        solver=known_submission(submission),
        scorer=independent_verifier(),
        sandbox=("docker", str(Path(__file__).with_name("compose.yaml"))),
        version="1",
        time_limit=60,
    )
