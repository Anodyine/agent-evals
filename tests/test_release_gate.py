"""The release gate requires an exact, clean candidate."""

import os
import subprocess
import sys
from pathlib import Path

from agent_harness_evals.publication_audit import PRIVATE_REFERENCES_ENV

ROOT = Path(__file__).resolve().parents[1]


def run_gate(cwd, receipt, *options, private_references=None):
    env = {k: v for k, v in os.environ.items() if k != PRIVATE_REFERENCES_ENV}
    env["PYTHONPATH"] = str(ROOT)
    if private_references is not None:
        env[PRIVATE_REFERENCES_ENV] = str(private_references)
    return subprocess.run(
        [sys.executable, "-m", "scripts.release_gate", *options, str(receipt)],
        cwd=cwd, capture_output=True, text=True, env=env,
    )


def clean_candidate(path):
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    (path / "example.txt").write_text("committed\n")
    subprocess.run(["git", "-C", str(path), "add", "example.txt"], check=True)
    subprocess.run(["git", "-C", str(path), "-c", "user.name=Example", "-c",
                    "user.email=example@example.org", "commit", "-qm", "Add example"],
                   check=True)
    return path


def test_release_gate_rejects_uncommitted_candidate(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "uncommitted.txt").write_text("new work")
    receipt = tmp_path / "receipt"

    # Quickstart acceptance runs no publication audit and needs no private file.
    result = run_gate(tmp_path, receipt, "--quickstart-only")

    assert result.returncode == 1
    assert "candidate checkout must be clean" in result.stderr
    assert not receipt.exists()


def test_full_gate_fails_publication_audit_without_private_references(tmp_path):
    candidate = clean_candidate(tmp_path / "candidate")
    receipt = tmp_path / "receipt"
    empty = tmp_path / "empty.txt"
    empty.write_text("\n \n")
    undecodable = tmp_path / "undecodable.txt"
    undecodable.write_bytes(b"\xff\n")

    for supplied in [None, tmp_path / "missing.txt", tmp_path, empty, undecodable]:
        result = run_gate(candidate, receipt, private_references=supplied)

        assert result.returncode == 1
        assert "publication-audit" in result.stderr
        assert PRIVATE_REFERENCES_ENV in result.stderr
        assert not receipt.exists()


def test_full_gate_gets_past_the_private_reference_check_with_a_valid_file(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path / "candidate")], check=True)
    (tmp_path / "candidate" / "uncommitted.txt").write_text("new work")
    references = tmp_path / "references.txt"
    references.write_text("git.example.invalid\n")

    result = run_gate(tmp_path / "candidate", tmp_path / "receipt",
                      private_references=references)

    assert result.returncode == 1
    assert "candidate checkout must be clean" in result.stderr
