"""Build a linear, audited publication lineage from an exact development commit.

The curated lineage keeps the unchanged edition root. Each first-parent source
step after it becomes one snapshot of that step's tree without excluded paths;
a snapshot with publication findings merges into the next clean one. Findings
the source manifest accepts for exact blobs are not counted. Only Git
objects and one new local branch are written: no fetch, push, remote, index or
working-tree change.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import tempfile
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from agent_harness_evals.publication_audit import (
    EDITION_ROOT,
    MANIFEST,
    PRIVATE_REFERENCES_ENV,
    accepted_findings,
    check_history,
    entry_findings,
    excluded,
    load_private_references,
    read_manifest,
    rules,
    tree_entries,
    unique_object,
)

MERGE_SUBJECT = re.compile(r"Merge pull request '(?P<title>.*)' \(#\d+\) from \S+ into \S+")
TRACKER_SUFFIX = re.compile(r'\s*\(#\d+\)')
URL = re.compile(r'\b[a-z][a-z0-9+.-]*://', re.IGNORECASE)


def sanitize_title(subject: str) -> str:
    """Return a source subject's title without tracker numbers or branch names."""
    merge = MERGE_SUBJECT.fullmatch(subject)
    title = merge['title'] if merge else subject
    return TRACKER_SUFFIX.sub('', title).strip()


class CurationError(ValueError):
    """A lineage that cannot be curated; ``findings`` holds rule counts only."""

    def __init__(self, message: str, findings: dict[str, int] | None = None):
        super().__init__(message)
        self.findings = findings or {}


@dataclass(frozen=True)
class Snapshot:
    """One first-parent source step: its commit, public title and finding counts."""

    source: str
    title: str
    findings: dict[str, int] = field(default_factory=dict)
    tree: str = ''


def plan(snapshots: list[Snapshot]) -> list[list[Snapshot]]:
    """Group steps so each dirty snapshot merges into the next clean boundary."""
    groups, pending = [], []
    for snapshot in snapshots:
        pending.append(snapshot)
        if not snapshot.findings:
            groups.append(pending)
            pending = []
    if pending:
        raise CurationError('the final snapshot still has publication findings',
                            pending[-1].findings)
    return groups


def message(group: list[Snapshot]) -> str:
    """The surviving boundary's title, listing the titles it absorbed."""
    if any(URL.search(snapshot.title) for snapshot in group):
        raise CurationError('a curated title names a URL')
    absorbed = ''.join(f'- {snapshot.title}\n' for snapshot in group[:-1])
    return f'{group[-1].title}\n' + (f'\n{absorbed}' if absorbed else '')


def _git_bytes(repo: Path, *args: str, stdin: bytes = b'', env: dict | None = None) -> bytes:
    # Replacement objects stay disabled, as for every audit read.
    return subprocess.run(
        ['git', '-C', str(repo), *args], input=stdin,
        env={**os.environ, 'GIT_NO_REPLACE_OBJECTS': '1', **(env or {})},
        capture_output=True, check=True,
    ).stdout


def _git(repo: Path, *args: str, stdin: bytes = b'', env: dict | None = None) -> str:
    return _git_bytes(repo, *args, stdin=stdin, env=env).decode().strip()


def prune_manifest(data: bytes) -> bytes:
    """Drop excluded entries, keeping every other byte and the key order."""
    manifest = json.loads(data, object_pairs_hook=unique_object)
    files = manifest.get('files') if isinstance(manifest, dict) else None
    if not isinstance(files, dict) or not any(map(excluded, files)):
        return data
    if (json.dumps(manifest, indent=2) + '\n').encode() != data:
        raise CurationError('a manifest with excluded entries is not in canonical form')
    manifest['files'] = {path: entry for path, entry in files.items() if not excluded(path)}
    return (json.dumps(manifest, indent=2) + '\n').encode()


def snapshot_tree(repo: Path, commit: str) -> str:
    """Write the commit's tree without excluded paths, using a temporary index."""
    entries = {path: value for path, value in tree_entries(repo, commit).items()
               if not excluded(path)}
    if MANIFEST in entries:
        mode, oid = entries[MANIFEST]
        pruned = prune_manifest(_git_bytes(repo, 'cat-file', 'blob', oid))
        entries[MANIFEST] = (mode, _git(repo, 'hash-object', '-w', '--stdin', stdin=pruned))
    records = b''.join(f'{mode} {oid}\t'.encode() + path.encode() + b'\0'
                       for path, (mode, oid) in entries.items())
    with tempfile.TemporaryDirectory(prefix='ahe-curate-') as scratch:
        env = {'GIT_INDEX_FILE': str(Path(scratch) / 'index')}
        _git(repo, 'update-index', '-z', '--index-info', stdin=records, env=env)
        return _git(repo, 'write-tree', env=env)


def tree_findings(repo: Path, tree: str, private_matcher: re.Pattern,
                  blob_rules: dict, accepted: frozenset = frozenset()) -> dict[str, int]:
    """Rule counts for every entry of a snapshot tree, using the audit's own checks."""
    counts = Counter(
        finding['rule']
        for path, (mode, oid) in tree_entries(repo, tree).items()
        for finding in entry_findings(repo, path, mode, oid, private_matcher, blob_rules,
                                      accepted))
    return dict(sorted(counts.items()))


def source_accepted_findings(repo: Path, commit: str) -> tuple[frozenset, dict]:
    """The source manifest's reviewed false positives, applied to every snapshot."""
    entry = tree_entries(repo, commit).get(MANIFEST)
    return accepted_findings(read_manifest(repo, entry[1]) if entry else {})


def _commit(repo: Path, tree: str, parent: str, text: str, name: str, email: str,
            dates: tuple[str, str]) -> str:
    env = {'GIT_AUTHOR_NAME': name, 'GIT_AUTHOR_EMAIL': email, 'GIT_AUTHOR_DATE': dates[0],
           'GIT_COMMITTER_NAME': name, 'GIT_COMMITTER_EMAIL': email,
           'GIT_COMMITTER_DATE': dates[1]}
    return _git(repo, '-c', 'commit.gpgSign=false', '-c', 'i18n.commitEncoding=UTF-8',
                'commit-tree', '--no-gpg-sign', tree, '-p', parent,
                stdin=text.encode(), env=env)


def _source_steps(repo: Path, source: str, root: str) -> list[str]:
    if _git(repo, 'rev-list', '--parents', '-n', '1', root) != root:
        raise CurationError('the edition root must be a parentless commit')
    walk = _git(repo, 'rev-list', '--first-parent', '--reverse', source).splitlines()
    if walk[0] != root:
        raise CurationError("the source's first-parent history does not reach the edition root")
    if len(walk) == 1:
        raise CurationError('the source commit has no history after the edition root')
    return walk[1:]


def build(repo: Path, source: str, branch: str, *, name: str, email: str,
          receipt_path: Path, private_references: Path, root: str = EDITION_ROOT) -> dict:
    """Create ``branch`` at the curated tip and write its private receipt."""
    if receipt_path.exists() or not receipt_path.parent.is_dir():
        raise CurationError('the receipt path must be new, in an existing directory')
    if not name or not email:
        raise CurationError('a curated identity needs a name and an email')
    private_matcher, private_receipt = load_private_references(private_references)
    check_history(repo)
    ref = f'refs/heads/{branch}'
    try:
        _git(repo, 'check-ref-format', ref)
        source_commit = _git(repo, 'rev-parse', '--verify', '--end-of-options', f'{source}^{{commit}}')
        root = _git(repo, 'rev-parse', '--verify', '--end-of-options', f'{root}^{{commit}}')
    except subprocess.CalledProcessError:
        raise CurationError('the branch name, source or root is not valid') from None

    accepted, accepted_receipt = source_accepted_findings(repo, source_commit)
    blob_rules: dict = {}
    snapshots = []
    for step in _source_steps(repo, source_commit, root):
        tree = snapshot_tree(repo, step)
        snapshots.append(Snapshot(
            source=step, title=sanitize_title(_git(repo, 'show', '-s', '--format=%s', step)),
            findings=tree_findings(repo, tree, private_matcher, blob_rules, accepted),
            tree=tree))

    parent, steps = root, []
    for group in plan(snapshots):
        last = group[-1]
        dates = tuple(_git(repo, 'show', '-s', f'--format={fmt}', '--date=raw', last.source)
                      for fmt in ('%ad', '%cd'))
        curated = _commit(repo, last.tree, parent, message(group), name, email, dates)
        metadata = Counter(rules(_git_bytes(repo, 'cat-file', 'commit', curated),
                                 private_matcher))
        if metadata:
            raise CurationError('a curated commit message or identity has publication findings',
                                dict(sorted(metadata.items())))
        steps.append({
            'commit': curated, 'tree': last.tree,
            'source_commits': [snapshot.source for snapshot in group],
            'absorbed': [{'source_commit': snapshot.source, 'findings': snapshot.findings}
                         for snapshot in group[:-1]],
        })
        parent = curated

    try:
        existing = _git(repo, 'rev-parse', '--verify', '-q', ref)
    except subprocess.CalledProcessError:
        existing = ''
    if existing and existing != parent:
        raise CurationError('the branch already exists at a different commit')
    if not existing:
        # An empty old value makes Git refuse a ref created concurrently.
        _git(repo, 'update-ref', '-m', 'curate publication history', ref, parent, '')

    receipt = {
        'builder_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        'branch': branch, 'root': root,
        'source': {'commit': source_commit,
                   'tree': _git(repo, 'rev-parse', f'{source_commit}^{{tree}}')},
        'curated': {'commit': parent, 'tree': steps[-1]['tree']},
        'private_references': private_receipt,
        'accepted_findings': accepted_receipt,
        'steps': steps,
    }
    descriptor = os.open(receipt_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, 'w') as handle:
        handle.write(json.dumps(receipt, indent=2, sort_keys=True) + '\n')
    return receipt


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--repo', type=Path, default=Path('.'))
    parser.add_argument('--source', required=True, help='exact development commit to curate')
    parser.add_argument('--branch', required=True, help='new local branch, e.g. publication/main')
    parser.add_argument('--name', required=True, help='author and committer name')
    parser.add_argument('--email', required=True, help='author and committer email')
    parser.add_argument('--receipt', type=Path, required=True, help='new private receipt path')
    parser.add_argument('--root', default=EDITION_ROOT, help='edition root (default: %(default)s)')
    args = parser.parse_args()
    references = os.environ.get(PRIVATE_REFERENCES_ENV)
    try:
        if not references:
            raise CurationError(f'curation requires {PRIVATE_REFERENCES_ENV} to name '
                                "the owner's private reference file")
        receipt = build(args.repo, args.source, args.branch, name=args.name,
                        email=args.email, receipt_path=args.receipt,
                        private_references=Path(references), root=args.root)
    except CurationError as error:
        print(json.dumps({'status': 'failed', 'reason': str(error),
                          'findings': error.findings}, indent=2, sort_keys=True))
        return 1
    except (OSError, ValueError, subprocess.CalledProcessError):
        # Git stderr and private reference contents may hold the values being kept private.
        print(json.dumps({'status': 'error', 'reason': 'Invalid repository, revision, '
                          'manifest, receipt path or private references'}))
        return 2
    print(json.dumps({'status': 'curated', 'branch': receipt['branch'],
                      **receipt['curated']}, indent=2, sort_keys=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
