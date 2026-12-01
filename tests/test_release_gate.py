"""The release gate requires an exact, clean candidate."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from agent_harness_evals.publication_audit import PRIVATE_REFERENCES_ENV
from scripts import release_gate
from tests.bwrap_helpers import BWRAP, needs_bwrap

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


def test_the_sandbox_path_adds_only_the_resolved_uv_to_the_default_path(tmp_path):
    # uv installed outside the default PATH, as the standard installer does.
    tools = tmp_path / "local-bin"
    tools.mkdir()
    for name in ("uv", "ahe-unrelated-tool"):
        (tools / name).write_text("#!/bin/sh\n")
        (tools / name).chmod(0o755)
    sandbox = tmp_path / "sandbox"
    sandbox.mkdir()

    env = release_gate.prepare_sandbox_env(sandbox, str(tools / "uv"))

    found = shutil.which("uv", path=env["PATH"])
    assert found is not None and Path(found).resolve() == (tools / "uv").resolve()
    assert shutil.which("ahe-unrelated-tool", path=env["PATH"]) is None
    assert env["PATH"].split(os.pathsep)[1:] == os.defpath.split(os.pathsep)
    assert env["HOME"] == str(sandbox / "home")


@needs_bwrap
@pytest.mark.skipif(shutil.which("uv") is None, reason="needs uv")
def test_a_gate_started_inside_the_sandbox_finds_a_uv_outside_the_default_path(tmp_path):
    uv = shutil.which("uv")
    # Hide every uv on the default PATH, so the only uv is the sandbox's link.
    masks = [arg for directory in os.defpath.split(os.pathsep)
             if os.path.exists(os.path.join(directory, "uv"))
             for arg in ("--ro-bind", "/dev/null", os.path.join(directory, "uv"))]
    # A copy outside the default PATH stands in for a uv in ~/.local/bin.
    local_bin = tmp_path / "local-bin"
    local_bin.mkdir()
    shutil.copy2(os.path.realpath(uv), local_bin / "uv")
    sandbox = tmp_path / "sandbox"
    sandbox.mkdir()
    env = {**release_gate.prepare_sandbox_env(sandbox, str(local_bin / "uv")),
           "PYTHONPATH": str(ROOT)}
    subprocess.run(["git", "init", "-q", str(tmp_path / "candidate")], check=True)
    (tmp_path / "candidate" / "uncommitted.txt").write_text("new work")

    # As in the gate's suite step: an inner gate inherits the sandbox environment.
    result = subprocess.run(
        [BWRAP, "--dev-bind", "/", "/", *masks, "--", sys.executable, "-m",
         "scripts.release_gate", "--quickstart-only", str(tmp_path / "receipt")],
        cwd=tmp_path / "candidate", capture_output=True, text=True, env=env)

    assert "uv is required" not in result.stderr
    assert "candidate checkout must be clean" in result.stderr


def test_the_complete_gate_checks_the_documented_commands_before_the_suite(tmp_path, monkeypatch):
    candidate = clean_candidate(tmp_path / "candidate")
    references = tmp_path / "references.txt"
    references.write_text("git.example.invalid\n")
    monkeypatch.setenv(PRIVATE_REFERENCES_ENV, str(references))
    steps = []
    monkeypatch.setattr(release_gate, "qualify", lambda *args: {"score": 1})
    monkeypatch.setattr(release_gate, "run_step",
                        lambda name, command, *args, **kwargs: steps.append((name, command)))

    release_gate.gate(candidate, tmp_path / "receipt", quickstart_only=False)

    assert [name for name, _ in steps] == ["bubblewrap", "docs", "suite", "publication-audit"]
    assert dict(steps)["docs"][-2:] == ("-m", "scripts.check_docs")
