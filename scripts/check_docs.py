"""Run the documented commands in a fresh clean checkout and check every doc link.

A fenced ``sh`` block opts in with an HTML comment directly above its fence,
which rendered Markdown hides::

    <!-- doc-check: quickstart expect="\\"passed\\": true" -->

The first word names the block. ``expect="..."`` (repeatable) names text that
must appear in the block's combined output, and ``skip="reason"`` reports the
block as skipped with that reason instead of running it, for blocks that need
credentials, Docker or a provider. Blocks run in document order, each with
``sh -eu`` in the checkout root, in a fresh clone of the current commit with a
fresh home and an allowlisted environment.
"""

from __future__ import annotations

import argparse
import json
import re
import shlex
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from scripts.release_gate import (
    clone_candidate,
    inspect_candidate,
    prepare_sandbox_env,
    resolve_uv,
)

MARKER = re.compile(r"<!--\s*doc-check:(?P<body>.*?)-->\s*$")
NAME = re.compile(r"[a-z0-9][a-z0-9-]*")
KEYS = {"expect", "skip"}
# A CommonMark fence: at most three spaces of indentation, then ``` or ~~~.
FENCE = re.compile(r"^ {0,3}(?P<fence>`{3,}|~{3,})(?P<info>.*)$")
# An inline link or image; its text may wrap, and its target may hold one level
# of balanced parentheses.
TARGET = r"\((?P<target><[^>\n]*>|(?:[^()\s]|\([^()\s]*\))+)(?:\s+\"[^\"]*\")?\)"
# Link text may hold one nested image, as a badge does: [![alt](image)](target).
LINK = re.compile(r"\[(?:[^\[\]]|!\[[^\[\]]*\]\([^()]*\))*\]" + TARGET)
IMAGE = re.compile(r"!\[[^\[\]]*\]" + TARGET)
DEFINITION = re.compile(r"^ {0,3}\[[^\]]+\]:\s*(?P<target><[^>]*>|\S+)", re.MULTILINE)
SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
# The reader-facing documents whose marked blocks run, in reading order.
RUNNABLE_DOCUMENTS = ("README.md", "docs/examples.md")


class DocCheckError(ValueError):
    """A documented command or link that a reader would find broken."""


@dataclass(frozen=True)
class Block:
    """One marked shell block: where it is, what it runs and what it must print."""

    file: str
    line: int
    name: str
    code: str
    expect: tuple[str, ...]
    skip: str | None

    @property
    def location(self) -> str:
        return f"{self.file}:{self.line}"


def _parse_marker(file: str, number: int, body: str) -> tuple[str, tuple[str, ...], str | None]:
    try:
        words = shlex.split(body)
    except ValueError as error:
        raise DocCheckError(f"{file}:{number}: unreadable doc-check marker ({error})") from None
    if not words or "=" in words[0] or not NAME.fullmatch(words[0]):
        raise DocCheckError(f"{file}:{number}: a doc-check marker needs a block name first")
    expect, skip = [], None
    for word in words[1:]:
        key, separator, value = word.partition("=")
        if not separator or key not in KEYS:
            raise DocCheckError(f"{file}:{number}: unknown doc-check key {key!r}")
        if key == "expect":
            expect.append(value)
        else:
            skip = value
    return words[0], tuple(expect), skip


def fenced_spans(lines: list[str]) -> dict[int, int | None]:
    """Each fenced code block's opening line index mapped to its closing line index.

    An unclosed block maps to ``None`` and runs to the end of the document.
    """
    spans: dict[int, int | None] = {}
    opening = None
    for index, line in enumerate(lines):
        fence = FENCE.match(line)
        if opening is None:
            if fence and not (fence["fence"][0] == "`" and "`" in fence["info"]):
                opening = index
                spans[index] = None
            continue
        marker = FENCE.match(lines[opening])["fence"]
        if (fence and fence["fence"][0] == marker[0] and len(fence["fence"]) >= len(marker)
                and not fence["info"].strip()):
            spans[opening] = index
            opening = None
    return spans


def code_lines(lines: list[str]) -> set[int]:
    """Indexes of lines inside fenced code blocks, fences included."""
    return {index for start, end in fenced_spans(lines).items()
            for index in range(start, len(lines) if end is None else end + 1)}


def extract_blocks(file: str, text: str) -> list[Block]:
    """Every marked ``sh`` block in one Markdown document, in order.

    A marker inside a fenced code block is an example, not a marker.
    """
    lines = text.splitlines()
    spans = fenced_spans(lines)
    in_code = code_lines(lines)
    blocks, names = [], set()
    for index, raw in enumerate(lines):
        line = raw.strip()
        if index in in_code or not (line.startswith("<!--") and "doc-check" in line):
            continue
        number = index + 1
        marker = MARKER.match(line)
        if not marker:
            raise DocCheckError(f"{file}:{number}: malformed doc-check marker")
        name, expect, skip = _parse_marker(file, number, marker["body"])
        fence = FENCE.match(lines[index + 1]) if index + 1 < len(lines) else None
        if index + 1 not in spans or fence["info"].strip() != "sh":
            raise DocCheckError(f"{file}:{number}: a doc-check marker must precede a ```sh fence")
        if name in names:
            raise DocCheckError(f"{file}:{number}: duplicate doc-check block {name!r}")
        names.add(name)
        end = spans[index + 1]
        if end is None:
            raise DocCheckError(f"{file}:{number}: unclosed ```sh fence for block {name!r}")
        body = "".join(line + "\n" for line in lines[index + 2:end])
        # A block is located at its opening fence, the line a reader sees first.
        blocks.append(Block(file, number + 1, name, body, expect, skip))
    return blocks


def documented_blocks(root: Path) -> list[Block]:
    """The marked blocks of the reader-facing documents, in reading order."""
    return [block for name in RUNNABLE_DOCUMENTS if (root / name).is_file()
            for block in extract_blocks(name, (root / name).read_text(encoding="utf-8"))]


def run_blocks(blocks: list[Block], cwd: Path, env: dict) -> list[dict]:
    """Run each block with ``sh -eu`` in ``cwd``; stop at the first broken one."""
    results = []
    for block in blocks:
        if block.skip is not None:
            results.append({"block": block.name, "location": block.location,
                            "status": "skipped", "reason": block.skip})
            continue
        completed = subprocess.run(["sh", "-eu", "-c", block.code], cwd=cwd, env=env,
                                   stdin=subprocess.DEVNULL, capture_output=True, text=True)
        output = completed.stdout + completed.stderr
        if completed.returncode:
            raise DocCheckError(f"{block.location}: block {block.name!r} exited "
                                f"{completed.returncode}\n{output[-2000:]}")
        missing = [fragment for fragment in block.expect if fragment not in output]
        if missing:
            raise DocCheckError(f"{block.location}: block {block.name!r} is missing expected "
                                f"output {missing[0]!r}\n{output[-2000:]}")
        results.append({"block": block.name, "location": block.location, "status": "passed"})
    return results


def github_slug(heading: str) -> str:
    """The anchor GitHub generates for a heading's text (before duplicate suffixes)."""
    parts = re.split(r"(`[^`]*`)", heading)
    text = "".join(
        part.strip("`") if part.startswith("`")
        else re.sub(r"<[^>]+>", "", re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", part))
        for part in parts)
    text = "".join(c for c in text.strip().lower() if c.isalnum() or c in " -_")
    return text.replace(" ", "-")


def prose(text: str) -> str:
    """The document with fenced code blanked and inline code removed, keeping line numbers."""
    lines = text.splitlines()
    code = code_lines(lines)
    return "\n".join("" if index in code else re.sub(r"`[^`]*`", "", line)
                     for index, line in enumerate(lines))


def anchors(text: str) -> set[str]:
    """Every heading anchor in a document, including GitHub's ``-1`` duplicate suffixes."""
    seen: dict[str, int] = {}
    found = set()
    for line in prose(text).splitlines():
        heading = re.match(r" {0,3}#{1,6}\s+(.*?)\s*#*\s*$", line)
        if heading:
            slug = github_slug(heading[1])
            count = seen.get(slug, 0)
            seen[slug] = count + 1
            found.add(slug if count == 0 else f"{slug}-{count}")
    return found


def check_links(root: Path) -> list[str]:
    """Problems with relative links and anchors in README.md and docs/**/*.md."""
    tracked = set(subprocess.check_output(
        ["git", "-C", str(root), "ls-files", "-z"], text=True).split("\0")) - {""}
    directories = {str(parent) for path in tracked for parent in Path(path).parents}
    documents = sorted(path for path in tracked
                       if path == "README.md" or (path.startswith("docs/") and path.endswith(".md")))
    problems = []
    for document in documents:
        text = prose((root / document).read_text(encoding="utf-8"))
        targets = sorted({(match.start("target"), match.start()): match for match in
                          [*LINK.finditer(text), *IMAGE.finditer(text),
                           *DEFINITION.finditer(text)]}.items())
        targets = [match for _, match in targets]
        for link in targets:
            number = text.count("\n", 0, link.start()) + 1
            target = link["target"].strip("<>")
            if SCHEME.match(target):
                continue
            path, _, fragment = target.partition("#")
            normalized = _normalize(f"{Path(document).parent.as_posix()}/{path}"
                                    if path else document)
            if path and normalized not in tracked and normalized not in directories:
                problems.append(f"{document}:{number}: {path} does not resolve to a "
                                "tracked file")
                continue
            if fragment and normalized.endswith(".md") and fragment not in anchors(
                    (root / normalized).read_text(encoding="utf-8")):
                shown = target if path else f"#{fragment}"
                problems.append(f"{document}:{number}: {shown} matches no heading in "
                                f"{normalized}")
    return problems


def _normalize(path: str) -> str:
    """A repository-relative path with ``.`` and ``..`` segments resolved."""
    parts: list[str] = []
    for part in path.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            if parts:
                parts.pop()
            continue
        parts.append(part)
    return "/".join(parts)


def check(source: Path) -> dict:
    """Check the links, then run the marked blocks, in a fresh clone of ``source``."""
    uv = resolve_uv()
    with tempfile.TemporaryDirectory(prefix="ahe-docs-") as scratch:
        sandbox = Path(scratch)
        env = prepare_sandbox_env(sandbox, uv)
        commit, tree = inspect_candidate(source, env)
        clone = clone_candidate(source, commit, sandbox / "checkout", env)
        problems = check_links(clone)
        if problems:
            raise DocCheckError("\n".join(problems))
        blocks = run_blocks(documented_blocks(clone), clone, env)
    return {"commit": commit, "tree": tree, "links": "passed", "blocks": blocks,
            "status": "passed"}


def main() -> int:
    argparse.ArgumentParser(description=__doc__.splitlines()[0]).parse_args()
    try:
        report = check(Path.cwd())
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"doc check failed: {error}", file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
