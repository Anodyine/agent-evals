"""Documented commands and links are checked the way a first-time reader meets them."""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import check_docs

ROOT = Path(__file__).resolve().parents[1]
FENCE = "```"


def doc(*lines):
    return "\n".join(lines) + "\n"


def block(marker, *commands):
    return [marker, f"{FENCE}sh", *commands, FENCE]


def test_a_marked_shell_block_is_extracted_with_its_name_line_and_expectations():
    text = doc("# Title", "", "Intro.", "",
               *block('<!-- doc-check: greet expect="hello" expect="world" -->',
                      "echo hello", "echo world"),
               "", f"{FENCE}sh", "echo unmarked", FENCE)

    blocks = check_docs.extract_blocks("README.md", text)

    assert blocks == [check_docs.Block(
        file="README.md", line=6, name="greet", code="echo hello\necho world\n",
        expect=("hello", "world"), skip=None)]


@pytest.mark.parametrize(("lines", "message", "line"), [
    (block('<!-- doc-check: greet colour="blue" -->', "echo hi"), "unknown doc-check key", 1),
    (['<!-- doc-check: greet -->', "", f"{FENCE}sh", "echo hi", FENCE], "must precede", 1),
    (['<!-- doc-check: greet -->', f"{FENCE}python", "print(1)", FENCE], "must precede", 1),
    (block('<!-- doc-check: -->', "echo hi"), "needs a block name", 1),
    (block('<!-- doc-check: greet -->', "echo hi") + block('<!-- doc-check: greet -->', "echo again"),
     "duplicate doc-check block", 5),
    (['<!-- doc-check: greet -->', f"{FENCE}sh", "echo never closed"], "unclosed", 1),
])
def test_malformed_markers_are_rejected_with_their_location(lines, message, line):
    with pytest.raises(check_docs.DocCheckError, match=message) as failure:
        check_docs.extract_blocks("docs/guide.md", doc(*lines))
    assert f"docs/guide.md:{line}:" in str(failure.value)


def run(blocks, tmp_path):
    return check_docs.run_blocks(blocks, tmp_path, {"PATH": os.defpath, "HOME": str(tmp_path)})


def test_blocks_run_in_order_in_the_checkout_root(tmp_path):
    blocks = check_docs.extract_blocks("README.md", doc(
        *block('<!-- doc-check: write -->', "echo first > order.txt"),
        *block('<!-- doc-check: read expect="first" -->', "cat order.txt")))

    results = run(blocks, tmp_path)

    assert [(r["block"], r["status"]) for r in results] == [("write", "passed"), ("read", "passed")]


def test_a_failing_command_names_the_file_line_and_block(tmp_path):
    blocks = check_docs.extract_blocks("README.md", doc(
        "Intro.", *block('<!-- doc-check: broken -->', "true", "false", "echo unreachable")))

    with pytest.raises(check_docs.DocCheckError) as failure:
        run(blocks, tmp_path)

    assert "README.md:3" in str(failure.value)
    assert "broken" in str(failure.value)
    assert "exited 1" in str(failure.value)


def test_missing_expected_output_fails_with_the_missing_fragment(tmp_path):
    blocks = check_docs.extract_blocks("README.md", doc(
        *block('<!-- doc-check: quiet expect="\\"passed\\": true" -->', "echo nothing")))

    with pytest.raises(check_docs.DocCheckError, match='missing expected output') as failure:
        run(blocks, tmp_path)
    assert '"passed": true' in str(failure.value)


def test_a_skipped_block_reports_its_reason_and_never_runs(tmp_path):
    blocks = check_docs.extract_blocks("README.md", doc(
        *block('<!-- doc-check: live skip="needs a ChatGPT sign-in" -->', "touch ran.txt", "false")))

    assert run(blocks, tmp_path) == [{"block": "live", "location": "README.md:2",
                                       "status": "skipped", "reason": "needs a ChatGPT sign-in"}]
    assert not (tmp_path / "ran.txt").exists()


@pytest.mark.parametrize(("heading", "slug"), [
    ("Run a Codex attempt", "run-a-codex-attempt"),
    ("Quickstart: public evaluation", "quickstart-public-evaluation"),
    ("Use `uv` and Node ≥22.19", "use-uv-and-node-2219"),
    ("What's [new](docs/new.md)?", "whats-new"),
    ("snake_case and  two  spaces", "snake_case-and--two--spaces"),
])
def test_github_heading_slugs(heading, slug):
    assert check_docs.github_slug(heading) == slug


def docs_tree(tmp_path, readme, guide):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "docs").mkdir()
    (tmp_path / "README.md").write_text(readme)
    (tmp_path / "docs" / "guide.md").write_text(guide)
    (tmp_path / "tasks").mkdir()
    (tmp_path / "tasks" / "task.toml").write_text("id = 1\n")
    subprocess.run(["git", "-C", str(tmp_path), "add", "--all"], check=True)
    return tmp_path


def test_links_and_anchors_resolve_against_tracked_files(tmp_path):
    root = docs_tree(tmp_path, doc(
        "# Title", "## Setup", "## Setup",
        "See [setup](#setup), [again](#setup-1), [guide](docs/guide.md#deep-dive),",
        "[tasks](tasks/), [site](https://example.org/x#y) and `[code](missing.md)`.",
        f"{FENCE}sh", "echo '[not a link](nowhere.md)'", FENCE),
        doc("# Guide", "## Deep dive", "Back to [the readme](../README.md#title)."))

    assert check_docs.check_links(root) == []


def test_broken_links_missing_files_and_wrong_anchors_are_reported(tmp_path):
    root = docs_tree(tmp_path, doc(
        "# Title", "[gone](docs/missing.md) [anchor](#no-such-heading)",
        "[deep](docs/guide.md#shallow) [untracked](notes.md)"),
        doc("# Guide", "[up](../README.md#title)"))
    (root / "notes.md").write_text("# Notes\n")

    problems = check_docs.check_links(root)

    assert problems == [
        "README.md:2: docs/missing.md does not resolve to a tracked file",
        "README.md:2: #no-such-heading matches no heading in README.md",
        "README.md:3: docs/guide.md#shallow matches no heading in docs/guide.md",
        "README.md:3: notes.md does not resolve to a tracked file",
    ]


def test_the_repository_documentation_links_resolve():
    assert check_docs.check_links(ROOT) == []


def test_the_repository_marks_its_provider_free_getting_started_blocks():
    names = [b.name for b in check_docs.documented_blocks(ROOT)]
    for expected in ["quickstart", "stage-and-verify", "stage", "score-your-edit",
                     "fixture-attempt", "toy", "configure", "research-fixture"]:
        assert expected in names


def commit_all(repo):
    subprocess.run(["git", "-C", str(repo), "add", "--all"], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=Example", "-c",
                    "user.email=example@example.org", "commit", "-qm", "Docs"], check=True)


def run_cli(repo):
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    return subprocess.run([sys.executable, "-m", "scripts.check_docs"], cwd=repo,
                          capture_output=True, text=True, env=env)


@pytest.mark.skipif(shutil.which("uv") is None, reason="the clean-checkout runner needs uv")
def test_the_cli_runs_blocks_in_a_fresh_clone_and_reports_json(tmp_path):
    repo = docs_tree(tmp_path / "repo", doc(
        "# Title",
        *block('<!-- doc-check: home expect="fresh-home" -->',
               'case "$HOME" in "$PWD"*|*/home) echo fresh-home;; esac'),
        *block('<!-- doc-check: clean expect="no-extras" -->',
               'test ! -e uncommitted.txt && echo no-extras'),
        *block('<!-- doc-check: live skip="needs a provider sign-in" -->', "false")),
        doc("# Guide"))
    commit_all(repo)
    (repo / "uncommitted.txt").write_text("ignored by the clone\n")
    (repo / ".git" / "info" / "exclude").write_text("uncommitted.txt\n")

    result = run_cli(repo)

    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["status"] == "passed"
    assert report["commit"] == subprocess.check_output(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
    assert [(b["block"], b["status"]) for b in report["blocks"]] == [
        ("home", "passed"), ("clean", "passed"), ("live", "skipped")]
    assert report["links"] == "passed"


@pytest.mark.skipif(shutil.which("uv") is None, reason="the clean-checkout runner needs uv")
def test_the_cli_fails_with_the_block_location(tmp_path):
    repo = docs_tree(tmp_path / "repo", doc(
        "# Title", *block('<!-- doc-check: broken -->', "exit 3")), doc("# Guide"))
    commit_all(repo)

    result = run_cli(repo)

    assert result.returncode == 1
    assert "README.md:3" in result.stderr and "broken" in result.stderr


def test_wrapped_reference_style_and_parenthesized_links_are_checked(tmp_path):
    root = docs_tree(tmp_path, doc(
        "# Title", "See [a wrapped", "link](docs/missing.md) and [ok](docs/a_(b).md).",
        "Also [by reference][ref] and [fine][good].", "",
        "[ref]: docs/gone.md", "[good]: docs/guide.md#guide"),
        doc("# Guide"))
    (root / "docs" / "a_(b).md").write_text("# A\n")
    subprocess.run(["git", "-C", str(root), "add", "--all"], check=True)

    assert check_docs.check_links(root) == [
        "README.md:2: docs/missing.md does not resolve to a tracked file",
        "README.md:6: docs/gone.md does not resolve to a tracked file",
    ]


def test_indented_and_info_string_fences_follow_commonmark(tmp_path):
    root = docs_tree(tmp_path, doc(
        "# A", "    ```", "## B", f"{FENCE}python", "[hidden](nowhere.md)", f"{FENCE}python",
        "[still hidden](nowhere.md)", FENCE, "[to b](#b)"), doc("# Guide"))

    assert check_docs.check_links(root) == []


def test_code_spans_keep_their_text_in_slugs():
    assert check_docs.github_slug("Use `a<b>` here") == "use-ab-here"


def test_markers_inside_code_blocks_are_examples_and_malformed_markers_fail():
    example = doc(f"{FENCE}text", '<!-- doc-check: example expect="x" -->', FENCE)
    assert check_docs.extract_blocks("README.md", example) == []
    with pytest.raises(check_docs.DocCheckError, match="malformed doc-check marker"):
        check_docs.extract_blocks("README.md", doc("<!-- doc-check: greet --> trailing",
                                                   f"{FENCE}sh", "echo hi", FENCE))


def test_an_example_marker_after_a_real_block_stays_an_example():
    text = doc(*block('<!-- doc-check: real -->', "echo real"), "",
               f"{FENCE}text", '<!-- doc-check: example -->', FENCE, "",
               *block('<!-- doc-check: later -->', "echo later"))
    assert [b.name for b in check_docs.extract_blocks("README.md", text)] == ["real", "later"]


def test_tilde_and_long_fences_can_be_marked():
    text = doc('<!-- doc-check: tilde -->', "~~~sh", "echo tilde", "~~~",
               '<!-- doc-check: long -->', "````sh", "echo long", "```", "echo still", "````")
    blocks = check_docs.extract_blocks("README.md", text)
    assert [(b.name, b.code) for b in blocks] == [
        ("tilde", "echo tilde\n"), ("long", "echo long\n```\necho still\n")]


def test_a_badge_checks_both_its_image_and_its_target(tmp_path):
    root = docs_tree(tmp_path, doc("# Title", "[![badge](docs/badge.svg)](docs/missing.md)"),
                     doc("# Guide"))
    assert check_docs.check_links(root) == [
        "README.md:2: docs/badge.svg does not resolve to a tracked file",
        "README.md:2: docs/missing.md does not resolve to a tracked file",
    ]
