"""Read-only, commit-bound publication inventory and history audit."""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

from .security import SECRET_PATTERNS

EDITION_ROOT = '0c5672a1207cd633699c2ded656e9531d752ed34'
MANIFEST = 'publication-manifest.json'
APACHE_LICENSE_URL = 'https://www.apache.org/licenses/LICENSE-2.0.txt'
APACHE_LICENSE_SHA256 = 'cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30'
EXCLUDED = ('hosts/', 'docs/evidence/', 'docs/pilots/', 'docs/historical/',
            'docs/runbooks/', 'docs/speculative/', 'vendor/research/',
            'fixtures/relayview/', 'tests/fixtures/host-identity/',
            'inspect_tasks/swe_bench_verified/', 'docs/agents/', '.gitea/')
EXCLUDED_FILES = {'AGENTS.md', 'CLAUDE.md', 'config.toml', '.env', 'auth.json',
                  '.credentials.json'}


# The manifest key listing reviewed false positives, each bound to exact bytes at one path.
ACCEPTED_FINDINGS = 'accepted_findings'
# Only content rules whose matches can be synthetic may be accepted. A private
# reference, host identity, path name, inventory check or commit metadata never is.
ACCEPTABLE_RULES = frozenset({'secret-shaped', 'tracker-reference'})


# Names an untracked file of the owner's private literals, one per line.
PRIVATE_REFERENCES_ENV = 'AHE_PRIVATE_REFERENCES'
# A concrete home directory names a real account wherever it appears.
HOME_DIRECTORY = re.compile(r'/(?:home|Users)/[A-Za-z0-9._-]+')


def load_private_references(path: Path) -> tuple[re.Pattern, dict]:
    """Return a case-insensitive matcher and a receipt that never holds the values."""
    if not path.is_file():
        raise ValueError('Private reference file must be a regular file')
    data = path.read_bytes()
    entries = [line.strip() for line in data.decode('utf-8').splitlines() if line.strip()]
    if not entries:
        raise ValueError('Private reference file has no entries')
    matcher = re.compile('|'.join(map(re.escape, entries)), re.IGNORECASE)
    return matcher, {'supplied': True, 'count': len(entries),
                     'sha256': hashlib.sha256(data).hexdigest()}


def rules(data: bytes, private_matcher: re.Pattern | None = None) -> list[str]:
    """Conservative text rules matched by one blob, path or commit object."""
    text = data.decode('utf-8', errors='replace')
    matched = []
    if any(pattern.search(text) for pattern in SECRET_PATTERNS):
        matched.append('secret-shaped')
    if HOME_DIRECTORY.search(text) or (
            private_matcher is not None and private_matcher.search(text)):
        matched.append('private-reference')
    if re.search(r'(?<!\w)#\d+\b|\bISSUE-\d+\b', text):
        matched.append('tracker-reference')
    if re.search(r'\b(?:10(?:\.\d{1,3}){3}|192\.168(?:\.\d{1,3}){2}|172\.(?:1[6-9]|2\d|3[01])(?:\.\d{1,3}){2})\b|SHA256:[A-Za-z0-9+/]{43}', text):
        matched.append('host-identity')
    return matched


def excluded(path: str) -> bool:
    """Whether a path belongs to an excluded development-only or private class."""
    return path.startswith(EXCLUDED) or Path(path).name in EXCLUDED_FILES


def _git(repo: Path, *args: str) -> bytes:
    return subprocess.check_output(
        ['git', '-C', str(repo), *args],
        env={**os.environ, 'GIT_NO_REPLACE_OBJECTS': '1'}, stderr=subprocess.DEVNULL,
    )


def tree_entries(repo: Path, tree_ish: str) -> dict[str, tuple[str, str]]:
    """Map every recursive path of a commit or tree to its mode and object ID."""
    result = {}
    for record in _git(repo, 'ls-tree', '-rz', tree_ish).split(b'\0'):
        if record:
            meta, path = record.split(b'\t', 1)
            mode, kind, oid = meta.decode().split()
            result[path.decode('utf-8')] = (mode, oid)
    return result


def unique_object(pairs: list[tuple]) -> dict:
    """JSON object hook that rejects duplicate keys."""
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate manifest key')
        result[key] = value
    return result


def read_manifest(repo: Path, oid: str) -> dict:
    """Parse a committed manifest blob, refusing duplicate keys and unknown versions."""
    manifest = json.loads(_git(repo, 'cat-file', 'blob', oid), object_pairs_hook=unique_object)
    if (not isinstance(manifest, dict) or manifest.get('version') != 1
            or not isinstance(manifest.get('files'), dict)):
        raise ValueError('Unsupported manifest')
    return manifest


def accepted_findings(manifest: dict) -> tuple[frozenset[tuple[str, str, str]], dict]:
    """Validate the manifest's accepted ``(path, blob, rule)`` triples and their receipt."""
    listed = manifest.get(ACCEPTED_FINDINGS, [])
    if not isinstance(listed, list):
        raise ValueError('Unsupported accepted findings')
    accepted = set()
    for entry in listed:
        if not (isinstance(entry, dict)
                and set(entry) == {'path', 'blob', 'rule', 'reason'}
                and isinstance(entry['path'], str) and entry['path']
                and not excluded(entry['path'])
                and isinstance(entry['blob'], str)
                and re.fullmatch('[0-9a-f]{40}', entry['blob'])
                and entry['rule'] in ACCEPTABLE_RULES
                and isinstance(entry['reason'], str) and entry['reason'].strip()):
            raise ValueError('Unsupported accepted findings')
        triple = (entry['path'], entry['blob'], entry['rule'])
        if triple in accepted:
            raise ValueError('Duplicate accepted finding')
        accepted.add(triple)
    canonical = json.dumps(listed, sort_keys=True, separators=(',', ':')).encode()
    return frozenset(accepted), {'listed': len(accepted),
                                 'sha256': hashlib.sha256(canonical).hexdigest()}


def check_history(repo: Path) -> None:
    """Refuse histories that grafts or a shallow clone could misrepresent."""
    graft_path = _git(
        repo, 'rev-parse', '--path-format=absolute', '--git-path', 'info/grafts'
    ).decode().strip()
    if os.environ.get('GIT_GRAFT_FILE') or os.path.lexists(graft_path):
        raise ValueError('Local grafts must not alter publication history')
    if _git(repo, 'rev-parse', '--is-shallow-repository').strip() == b'true':
        raise ValueError('Complete history required')


def entry_findings(repo: Path, path: str, mode: str, oid: str,
                   private_matcher: re.Pattern | None, blob_rules: dict,
                   accepted: frozenset = frozenset()) -> list[dict]:
    """Findings for one tree entry; ``blob_rules`` caches content rules by blob ID.

    A content rule listed in ``accepted`` for this exact path and blob is not reported.
    """
    location = {'blob': oid, 'path_sha256': hashlib.sha256(path.encode()).hexdigest()}
    findings = []
    if excluded(path):
        findings.append({'rule': 'excluded-path', **location})
    for rule in rules(path.encode(), private_matcher):
        findings.append({'rule': rule, **location, 'location': 'path'})
    if mode not in {'100644', '100755'}:
        findings.append({'rule': 'unsupported-mode', **location})
        return findings
    if oid not in blob_rules:
        blob_rules[oid] = rules(_git(repo, 'cat-file', 'blob', oid), private_matcher)
    for rule in blob_rules[oid]:
        if (path, oid, rule) not in accepted:
            findings.append({'rule': rule, **location})
    return findings


def audit(repo: Path, revision: str, *, expected_root: str = EDITION_ROOT,
          private_references: Path | None = None) -> dict:
    """Audit committed bytes only; findings never include matching content."""
    private_matcher, private_receipt = (
        load_private_references(private_references) if private_references is not None
        else (None, {'supplied': False, 'count': 0, 'sha256': None}))
    check_history(repo)
    commit = _git(repo, 'rev-parse', '--verify', '--end-of-options', revision + '^{commit}').decode().strip()
    tree = tree_entries(repo, commit)
    manifest_oid = tree[MANIFEST][1]
    manifest = read_manifest(repo, manifest_oid)
    accepted, accepted_receipt = accepted_findings(manifest)
    findings = []
    roots = _git(repo, 'rev-list', '--max-parents=0', commit).decode().splitlines()
    if roots != [expected_root] or manifest.get('edition_root') != expected_root:
        findings.append({'rule': 'edition-root'})
    for path, entry in manifest['files'].items():
        location = {'path_sha256': hashlib.sha256(path.encode()).hexdigest()}
        if path not in tree or path == MANIFEST:
            findings.append({'rule': 'stale-inventory-path', **location})
        origin = entry.get('origin', {})
        kind = origin.get('kind')
        valid_origin = kind == 'edition-authored' or (
            kind in {'private-port', 'private-derived', 'upstream-derived'}
            and bool(re.fullmatch('[0-9a-f]{40}', origin.get('revision', '')))
            and isinstance(origin.get('path'), str) and bool(origin['path']))
        if kind == 'license-text':
            valid_origin = (
                entry.get('license') == 'Apache-2.0'
                and origin.get('url') == APACHE_LICENSE_URL
                and origin.get('sha256') == entry.get('sha256') == APACHE_LICENSE_SHA256
            )
        if path == 'LICENSES/Apache-2.0.txt' and kind != 'license-text':
            valid_origin = False
        if not valid_origin or entry.get('license') not in {'MIT', 'Apache-2.0', 'reference-only'}:
            findings.append({'rule': 'inventory-metadata', **location})
    for path, (mode, oid) in tree.items():
        if path == MANIFEST:
            continue
        entry = manifest['files'].get(path)
        if entry is None:
            findings.append({'rule': 'unlisted-path', 'path_sha256': hashlib.sha256(path.encode()).hexdigest()})
        elif hashlib.sha256(_git(repo, 'cat-file', 'blob', oid)).hexdigest() != entry['sha256']:
            findings.append({'rule': 'inventory-digest', 'path_sha256': hashlib.sha256(path.encode()).hexdigest()})
    commits = _git(repo, 'rev-list', commit).decode().splitlines()
    scanned = set()
    blob_rules = {}
    for historical in commits:
        metadata = _git(repo, 'cat-file', 'commit', historical)
        for rule in rules(metadata, private_matcher):
            findings.append({'rule': rule, 'commit': historical, 'location': 'metadata'})
        for path, (mode, oid) in tree_entries(repo, historical).items():
            identity = (path, mode, oid)
            if identity in scanned:
                continue
            scanned.add(identity)
            findings.extend({**finding, 'commit': historical} for finding in entry_findings(
                repo, path, mode, oid, private_matcher, blob_rules, accepted))
    scanned_blobs = {(path, oid) for path, _, oid in scanned}
    applied = {(path, oid, rule) for path, oid, rule in accepted
               if (path, oid) in scanned_blobs and rule in blob_rules.get(oid, ())}
    return {'audit_tool_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            'secret_rules_sha256': hashlib.sha256(Path(__file__).with_name('security.py').read_bytes()).hexdigest(),
            'commits_scanned': len(commits), 'commit': commit, 'tree': _git(repo, 'rev-parse', commit + '^{tree}').decode().strip(),
            'manifest_blob': manifest_oid, 'private_references': private_receipt,
            'accepted_findings': {**accepted_receipt, 'applied': len(applied)},
            'findings': findings}


def main() -> int:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repo', type=Path, default=Path('.'))
    parser.add_argument('--revision', default='HEAD')
    args = parser.parse_args()
    references = os.environ.get(PRIVATE_REFERENCES_ENV)
    try:
        report = audit(args.repo, args.revision,
                       private_references=Path(references) if references else None)
    except (OSError, subprocess.CalledProcessError, ValueError, KeyError, TypeError, AttributeError):
        # Neither Git stderr, malformed manifest contents nor private references may
        # expose input values.
        print(json.dumps({'status': 'error', 'reason': 'Incomplete repository or invalid manifest/revision/private references'}))
        return 2
    report['status'] = 'findings' if report['findings'] else 'checks-passed'
    print(json.dumps(report, indent=2, sort_keys=True))
    return 1 if report['findings'] else 0


if __name__ == '__main__':
    raise SystemExit(main())
