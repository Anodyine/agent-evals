"""Curated-lineage builds use disposable Git histories, never private inputs."""
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from agent_harness_evals.publication_audit import PRIVATE_REFERENCES_ENV, audit
from scripts import curate_history

ROOT = Path(__file__).resolve().parents[1]
NAME, EMAIL = 'Example Curator', 'curator@example.org'


# Tracker-shaped text is assembled at runtime so this source never matches the audit.
HASH = '#'


def ref(number):
    return f'({HASH}{number})'


def merge_subject(title, number, branch):
    return f"Merge pull request '{title}' {ref(number)} from {branch} into main"


@pytest.mark.parametrize(('subject', 'title'), [
    (merge_subject('Add a parser', 3, 'ISSUE' + '-12'), 'Add a parser'),
    (merge_subject(f'Port the adapter {ref(41)}', 5, 'ISSUE' + '-41'), 'Port the adapter'),
    (f'Publish the portable adapter {ref(45)} {ref(9)}', 'Publish the portable adapter'),
    ('Prefer local prompts when available', 'Prefer local prompts when available'),
])
def test_titles_drop_tracker_references_and_branch_names(subject, title):
    assert curate_history.sanitize_title(subject) == title


def snapshot(source, **findings):
    return curate_history.Snapshot(source=source, title=f'Title {source}', findings=findings)


def test_dirty_snapshots_squash_forward_into_the_next_clean_boundary():
    steps = [snapshot('a'), snapshot('b', **{'tracker-reference': 2}),
             snapshot('c', **{'secret-shaped': 1}), snapshot('d'), snapshot('e')]
    groups = curate_history.plan(steps)
    assert [[s.source for s in group] for group in groups] == [['a'], ['b', 'c', 'd'], ['e']]


def test_a_dirty_final_snapshot_fails_with_rule_counts_only():
    steps = [snapshot('a'), snapshot('b', **{'private-reference': 1}),
             snapshot('c', **{'private-reference': 2, 'excluded-path': 1})]
    with pytest.raises(curate_history.CurationError) as failure:
        curate_history.plan(steps)
    assert failure.value.findings == {'private-reference': 2, 'excluded-path': 1}


def git(repo, *args, env=None):
    return subprocess.check_output(
        ['git', '-C', str(repo), *args], env={**os.environ, **(env or {})}).decode().strip()


def dated(step):
    # Distinct author and committer dates show which source dates are kept.
    return {'GIT_AUTHOR_NAME': 'Developer', 'GIT_AUTHOR_EMAIL': 'developer@example.org',
            'GIT_COMMITTER_NAME': 'Developer', 'GIT_COMMITTER_EMAIL': 'developer@example.org',
            'GIT_AUTHOR_DATE': f'{1_700_000_000 + step * 1000} -0500',
            'GIT_COMMITTER_DATE': f'{1_700_000_500 + step * 1000} +0100'}


def inventory(repo, root):
    files = {}
    for path in git(repo, 'ls-files').splitlines():
        if path != 'publication-manifest.json':
            files[path] = {'license': 'MIT', 'origin': {'kind': 'edition-authored'},
                           'sha256': hashlib.sha256((repo / path).read_bytes()).hexdigest()}
    manifest = {'edition_root': root, 'files': files, 'version': 1}
    (repo / 'publication-manifest.json').write_text(json.dumps(manifest, indent=2, sort_keys=True) + '\n')


def change(repo, root, files):
    for path, text in files.items():
        target = repo / path
        if text is None:
            git(repo, 'rm', '-q', path)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
        git(repo, 'add', path)
    inventory(repo, root)
    git(repo, 'add', '--all')


def merge(repo, root, step, title, branch, files):
    """A reviewed pull request: tracker-numbered feature work merged without fast-forward."""
    git(repo, 'checkout', '-qb', branch)
    change(repo, root, files)
    git(repo, 'commit', '-qm', f'Work on {title} {ref(step + 40)}', env=dated(step))
    git(repo, 'checkout', '-q', 'main')
    message = (merge_subject(title, step, branch)
               + f'\n\nReviewed-on: https://git.example.invalid/owner/repo/pulls/{step}\n')
    git(repo, 'merge', '-q', '--no-ff', '-m', message, branch, env=dated(step))
    return git(repo, 'rev-parse', 'HEAD')


def source_repo(path):
    """Root, a clean merge, three merges whose first two are dirty, then a squash commit."""
    path.mkdir()
    git(path, 'init', '-q', '-b', 'main')
    (path / 'README.md').write_text('Example edition\n')
    git(path, 'add', '--all')
    git(path, 'commit', '-qm', 'Publish example edition', env=dated(0))
    root = git(path, 'rev-parse', 'HEAD')
    merge(path, root, 1, 'Add a parser', 'ISSUE' + '-12', {
        'parser.py': 'print(1)\n', 'AGENTS.md': 'agent notes\n',
        'docs/agents/queue.md': 'queue\n', 'tools/.gitea/config.md': 'nested, not excluded\n'})
    merge(path, root, 2, 'Draft notes', 'notes', {'notes.txt': 'Mirror: private.example.invalid\n'})
    merge(path, root, 3, 'Record the tracker', 'tracker', {'tracker.txt': f'See {HASH}45\n'})
    merge(path, root, 4, 'Rewrite notes', 'rewrite', {'notes.txt': 'Mirror: public\n',
                                                       'tracker.txt': None})
    change(path, root, {'formatter.py': 'print(2)\n'})
    git(path, 'commit', '-qm', f'Add a formatter {ref(47)} {ref(5)}', env=dated(5))
    return path, root


@pytest.fixture
def references(tmp_path_factory):
    path = tmp_path_factory.mktemp('private') / 'references.txt'
    path.write_text('private.example.invalid\ngit.example.invalid\n')
    return path


def curate(repo, root, receipt, references, *, source='main', branch='publication/main'):
    env = {k: v for k, v in os.environ.items() if k != PRIVATE_REFERENCES_ENV}
    env['PYTHONPATH'] = str(ROOT)
    if references is not None:
        env[PRIVATE_REFERENCES_ENV] = str(references)
    return subprocess.run(
        [sys.executable, '-m', 'scripts.curate_history', '--repo', str(repo),
         '--source', source, '--branch', branch, '--root', root, '--name', NAME,
         '--email', EMAIL, '--receipt', str(receipt)],
        cwd=ROOT, capture_output=True, text=True, env=env)


def lineage(repo, ref):
    return git(repo, 'rev-list', '--reverse', '--parents', ref).splitlines()


def test_curated_lineage_keeps_the_root_and_every_clean_boundary(tmp_path, references):
    repo, root = source_repo(tmp_path / 'repo')
    result = curate(repo, root, tmp_path / 'receipt.json', references)
    assert result.returncode == 0, result.stdout + result.stderr

    commits = lineage(repo, 'publication/main')
    assert commits[0] == root
    assert all(len(line.split()) == 2 for line in commits[1:])
    assert len(commits) == 4
    messages = [git(repo, 'show', '-s', '--format=%B', line.split()[0]) for line in commits[1:]]
    assert messages == ['Add a parser', 'Rewrite notes\n\n- Draft notes\n- Record the tracker',
                        'Add a formatter']


def test_curated_commits_use_the_given_identity_and_each_group_s_last_source_dates(
        tmp_path, references):
    repo, root = source_repo(tmp_path / 'repo')
    assert curate(repo, root, tmp_path / 'receipt.json', references).returncode == 0
    curated = [line.split()[0] for line in lineage(repo, 'publication/main')[1:]]
    shown = [git(repo, 'show', '-s', '--date=raw', '--format=%an|%ae|%cn|%ce|%ad|%cd', commit)
             for commit in curated]
    # The squashed group takes the dates of its last source step (step 4).
    assert shown == [f'{NAME}|{EMAIL}|{NAME}|{EMAIL}|{author} -0500|{committer} +0100'
                     for author, committer in [(1_700_001_000, 1_700_001_500),
                                               (1_700_004_000, 1_700_004_500),
                                               (1_700_005_000, 1_700_005_500)]]


def test_excluded_paths_and_their_manifest_entries_are_removed_from_every_snapshot(
        tmp_path, references):
    repo, root = source_repo(tmp_path / 'repo')
    assert curate(repo, root, tmp_path / 'receipt.json', references).returncode == 0
    for line in lineage(repo, 'publication/main')[1:]:
        paths = git(repo, 'ls-tree', '-r', '--name-only', line.split()[0]).splitlines()
        assert 'AGENTS.md' not in paths
        assert not any(path.startswith('docs/agents/') for path in paths)
        # Exclusion classes are anchored at the repository root, as in the audit.
        assert 'tools/.gitea/config.md' in paths
    source = git(repo, 'show', 'main:publication-manifest.json').splitlines()
    curated = git(repo, 'show', 'publication/main:publication-manifest.json').splitlines()
    assert set(json.loads('\n'.join(source))['files']) - set(
        json.loads('\n'.join(curated))['files']) == {'AGENTS.md', 'docs/agents/queue.md'}
    # Every remaining line keeps its bytes and order; only trailing commas may move.
    remaining = iter(line.rstrip(',') for line in source)
    assert all(line.rstrip(',') in remaining for line in curated)


def test_the_curated_tip_passes_the_publication_audit_with_private_references(
        tmp_path, references):
    repo, root = source_repo(tmp_path / 'repo')
    assert audit(repo, 'main', expected_root=root, private_references=references)['findings']
    assert curate(repo, root, tmp_path / 'receipt.json', references).returncode == 0
    report = audit(repo, 'publication/main', expected_root=root, private_references=references)
    assert report['findings'] == []
    assert report['commits_scanned'] == 4


def test_the_receipt_binds_inputs_and_explains_absorption_without_content(
        tmp_path, references):
    repo, root = source_repo(tmp_path / 'repo')
    receipt_path = tmp_path / 'receipt.json'
    assert curate(repo, root, receipt_path, references).returncode == 0
    assert receipt_path.stat().st_mode & 0o777 == 0o600
    receipt = json.loads(receipt_path.read_text())
    first_parents = git(repo, 'rev-list', '--first-parent', '--reverse', 'main').splitlines()
    assert receipt['source'] == {'commit': first_parents[-1], 'tree': git(repo, 'rev-parse', 'main^{tree}')}
    assert receipt['curated'] == {'commit': git(repo, 'rev-parse', 'publication/main'),
                                  'tree': git(repo, 'rev-parse', 'publication/main^{tree}')}
    assert receipt['builder_sha256'] == hashlib.sha256(
        (ROOT / 'scripts' / 'curate_history.py').read_bytes()).hexdigest()
    assert receipt['private_references'] == {
        'supplied': True, 'count': 2, 'sha256': hashlib.sha256(references.read_bytes()).hexdigest()}
    assert [step['source_commits'] for step in receipt['steps']] == [
        first_parents[1:2], first_parents[2:5], first_parents[5:6]]
    assert receipt['steps'][1]['absorbed'] == [
        {'source_commit': first_parents[2], 'findings': {'private-reference': 1}},
        {'source_commit': first_parents[3],
         'findings': {'private-reference': 1, 'tracker-reference': 1}}]
    text = receipt_path.read_text()
    for private in ['example.invalid', 'notes.txt', 'tracker.txt', 'Mirror', 'Draft notes']:
        assert private not in text


def test_identical_inputs_produce_identical_commits_and_receipts(tmp_path, references):
    repo, root = source_repo(tmp_path / 'repo')
    assert curate(repo, root, tmp_path / 'first.json', references).returncode == 0
    first = git(repo, 'rev-parse', 'publication/main')
    # Rerunning onto a branch that already holds the identical result is allowed.
    assert curate(repo, root, tmp_path / 'second.json', references).returncode == 0
    assert (tmp_path / 'first.json').read_bytes() == (tmp_path / 'second.json').read_bytes()
    assert curate(repo, root, tmp_path / 'third.json', references,
                  branch='publication/again').returncode == 0
    assert git(repo, 'rev-parse', 'publication/again') == first


def test_an_existing_branch_at_a_different_commit_is_never_overwritten(tmp_path, references):
    repo, root = source_repo(tmp_path / 'repo')
    git(repo, 'branch', 'publication/main', root)
    result = curate(repo, root, tmp_path / 'receipt.json', references)
    assert result.returncode == 1
    assert json.loads(result.stdout)['status'] == 'failed'
    assert git(repo, 'rev-parse', 'publication/main') == root
    assert not (tmp_path / 'receipt.json').exists()


def test_a_dirty_final_snapshot_fails_with_rule_counts_and_writes_no_ref(tmp_path, references):
    repo, root = source_repo(tmp_path / 'repo')
    secret = 'ghp_' + 'A1b2C3d4' * 5
    merge(repo, root, 6, 'Add a credential fixture', 'fixture', {'fixture.txt': secret})
    result = curate(repo, root, tmp_path / 'receipt.json', references)
    assert result.returncode == 1
    report = json.loads(result.stdout)
    assert report['findings'] == {'secret-shaped': 1}
    assert secret not in result.stdout + result.stderr
    assert git(repo, 'branch', '--list', 'publication/main') == ''
    assert not (tmp_path / 'receipt.json').exists()


def test_a_source_that_does_not_descend_from_the_root_is_refused(tmp_path, references):
    repo, root = source_repo(tmp_path / 'repo')
    git(repo, 'checkout', '-q', '--orphan', 'unrelated')
    git(repo, 'commit', '-qm', 'Unrelated history', env=dated(9))
    result = curate(repo, root, tmp_path / 'receipt.json', references, source='unrelated')
    assert result.returncode == 1
    assert 'first-parent history' in json.loads(result.stdout)['reason']
    assert git(repo, 'branch', '--list', 'publication/main') == ''


def test_curation_requires_the_private_reference_file(tmp_path):
    repo, root = source_repo(tmp_path / 'repo')
    result = curate(repo, root, tmp_path / 'receipt.json', None)
    assert result.returncode == 1
    assert PRIVATE_REFERENCES_ENV in json.loads(result.stdout)['reason']
    assert git(repo, 'branch', '--list', 'publication/main') == ''


def test_curation_changes_no_other_ref_remote_index_or_working_tree(tmp_path, references):
    repo, root = source_repo(tmp_path / 'repo')
    git(tmp_path, 'init', '-q', '--bare', 'remote.git')
    git(repo, 'remote', 'add', 'origin', str(tmp_path / 'remote.git'))
    (repo / 'parser.py').write_text('uncommitted edit\n')
    (repo / 'formatter.py').write_text('staged edit\n')
    git(repo, 'add', 'formatter.py')

    def state():
        return {'refs': git(repo, 'for-each-ref', '--format=%(refname) %(objectname)'),
                'remotes': git(repo, 'remote', '-v'), 'head': git(repo, 'symbolic-ref', 'HEAD'),
                'status': git(repo, 'status', '--porcelain'),
                'index': (repo / '.git' / 'index').read_bytes(),
                'files': {p: (repo / p).read_bytes() for p in ['parser.py', 'formatter.py']},
                'remote_refs': git(tmp_path / 'remote.git', 'for-each-ref')}

    before = state()
    assert curate(repo, root, tmp_path / 'receipt.json', references).returncode == 0
    after = state()
    created = f"refs/heads/publication/main {git(repo, 'rev-parse', 'publication/main')}"
    assert after.pop('refs').splitlines() == sorted(before.pop('refs').splitlines() + [created])
    assert after == before


def test_a_title_that_still_names_a_tracker_item_fails_closed(tmp_path, references):
    repo, root = source_repo(tmp_path / 'repo')
    # Only parenthesized references are removed; prose references need rewording.
    merge(repo, root, 6, f'Fix the parser for {HASH}12', 'parser-fix', {'parser.py': 'print(3)\n'})
    result = curate(repo, root, tmp_path / 'receipt.json', references)
    assert result.returncode == 1
    assert json.loads(result.stdout)['findings'] == {'tracker-reference': 1}
    assert git(repo, 'branch', '--list', 'publication/main') == ''


def test_a_title_that_names_a_url_fails_closed(tmp_path, references):
    repo, root = source_repo(tmp_path / 'repo')
    merge(repo, root, 6, 'Follow https://example.org/style', 'style', {'parser.py': 'print(3)\n'})
    result = curate(repo, root, tmp_path / 'receipt.json', references)
    assert result.returncode == 1
    assert 'URL' in json.loads(result.stdout)['reason']
    assert git(repo, 'branch', '--list', 'publication/main') == ''


def accepted_repo(path):
    """A tracker-like fixture lands, is reworked later, and is finally reviewed as accepted."""
    path.mkdir()
    git(path, 'init', '-q', '-b', 'main')
    (path / 'README.md').write_text('Example edition\n')
    git(path, 'add', '--all')
    git(path, 'commit', '-qm', 'Publish example edition', env=dated(0))
    root = git(path, 'rev-parse', 'HEAD')
    merge(path, root, 1, 'Add a fixture', 'fixture', {'fixture.txt': f'See {HASH}45\n'})
    merge(path, root, 2, 'Add a parser', 'parser', {'parser.py': 'print(1)\n'})
    merge(path, root, 3, 'Rework the fixture', 'rework', {'fixture.txt': 'See a tracker\n'})
    before = git(path, 'rev-parse', 'HEAD')
    fixture = git(path, 'rev-parse', f'{before}~1:fixture.txt')
    git(path, 'checkout', '-qb', 'accept')
    manifest = json.loads((path / 'publication-manifest.json').read_text())
    manifest['accepted_findings'] = [{'path': 'fixture.txt', 'blob': fixture,
                                      'rule': 'tracker-reference',
                                      'reason': 'Synthetic tracker-like fixture text.'}]
    (path / 'publication-manifest.json').write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + '\n')
    git(path, 'commit', '-qam', 'Accept the reviewed fixture', env=dated(4))
    git(path, 'checkout', '-q', 'main')
    git(path, 'merge', '-q', '--no-ff', '-m', merge_subject('Accept the reviewed fixture', 4,
                                                           'accept'), 'accept', env=dated(4))
    return path, root, before


def test_a_boundary_clean_only_through_accepted_findings_survives(tmp_path, references):
    repo, root, before = accepted_repo(tmp_path / 'repo')
    # Without the reviewed list, the fixture's snapshots fold into the rework.
    assert curate(repo, root, tmp_path / 'before.json', references, source=before,
                  branch='publication/before').returncode == 0
    assert len(lineage(repo, 'publication/before')) == 2

    receipt_path = tmp_path / 'receipt.json'
    result = curate(repo, root, receipt_path, references)
    assert result.returncode == 0, result.stdout + result.stderr
    messages = [git(repo, 'show', '-s', '--format=%B', line.split()[0])
                for line in lineage(repo, 'publication/main')[1:]]
    assert messages == ['Add a fixture', 'Add a parser', 'Rework the fixture',
                        'Accept the reviewed fixture']

    report = audit(repo, 'publication/main', expected_root=root, private_references=references)
    assert report['findings'] == []
    assert report['accepted_findings']['applied'] == 1
    receipt = json.loads(receipt_path.read_text())
    assert receipt['accepted_findings'] == {
        'listed': 1, 'sha256': report['accepted_findings']['sha256']}
    assert all(step['absorbed'] == [] for step in receipt['steps'])


def test_a_malformed_accepted_list_in_the_source_manifest_fails_closed(tmp_path, references):
    repo, root, _ = accepted_repo(tmp_path / 'repo')
    assert curate(repo, root, tmp_path / 'valid.json', references,
                  branch='publication/valid').returncode == 0
    manifest = json.loads((repo / 'publication-manifest.json').read_text())
    manifest['accepted_findings'][0]['rule'] = 'private-reference'
    (repo / 'publication-manifest.json').write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + '\n')
    git(repo, 'commit', '-qam', 'Accept a private reference', env=dated(5))
    result = curate(repo, root, tmp_path / 'receipt.json', references)
    # Exit 2 keeps one fixed message, so no input value can leak through it; the
    # same history curated cleanly above, before the list was made unacceptable.
    assert result.returncode == 2
    assert json.loads(result.stdout)['status'] == 'error'
    assert git(repo, 'branch', '--list', 'publication/main') == ''
    assert not (tmp_path / 'receipt.json').exists()
