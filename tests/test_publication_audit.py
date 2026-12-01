"""Publication boundary checks use disposable Git histories, never private inputs."""
import hashlib
import json
import subprocess
from pathlib import Path

import pytest

from agent_harness_evals.publication_audit import PRIVATE_REFERENCES_ENV
from agent_harness_evals.publication_audit import audit as audit_candidate


def git(repo, *args):
    return subprocess.check_output(['git', '-C', str(repo), *args]).decode().strip()


def audit(repo, revision, **options):
    root = git(repo, 'rev-list', '--max-parents=0', revision)
    return audit_candidate(repo, revision, expected_root=root, **options)


def rules(result):
    return {f['rule'] for f in result['findings']}


def private_file(tmp_path_factory, text):
    # The owner's file stays outside the audited repository.
    path = tmp_path_factory.mktemp('private') / 'references.txt'
    path.write_text(text)
    return path


def commit(repo, message='Add owned example'):
    git(repo, 'add', '--all')
    git(repo, '-c', 'user.name=Example', '-c', 'user.email=example@example.org',
        'commit', '-qm', message)
    return git(repo, 'rev-parse', 'HEAD')


def inventory(repo, root):
    files = {}
    for path in git(repo, 'ls-files').splitlines():
        if path == 'publication-manifest.json':
            continue
        files[path] = {'sha256': hashlib.sha256((repo / path).read_bytes()).hexdigest(),
                       'license': 'MIT', 'origin': {'kind': 'edition-authored'}}
    (repo / 'publication-manifest.json').write_text(json.dumps(
        {'version': 1, 'edition_root': root, 'files': files}))


def example(tmp_path):
    git(tmp_path, 'init', '-q')
    (tmp_path / 'example.py').write_text('print(1)\n')
    root = commit(tmp_path)
    inventory(tmp_path, root)
    commit(tmp_path)
    return tmp_path, root


def test_inventory_binds_exact_tree_and_rejects_unlisted_content(tmp_path):
    repo, _ = example(tmp_path)
    good = audit(repo, 'HEAD')
    assert good['findings'] == []
    assert good['commit'] == git(repo, 'rev-parse', 'HEAD')
    (repo / 'surprise.py').write_text('print(2)\n')
    commit(repo)
    result = audit(repo, 'HEAD')
    assert 'unlisted-path' in {f['rule'] for f in result['findings']}


def test_history_keeps_deleted_secrets_paths_and_private_metadata_visible(tmp_path):
    repo, _ = example(tmp_path)
    secret = 'ghp_' + 'A1b2C3d4' * 5
    (repo / 'hosts').mkdir()
    (repo / 'hosts' / 'machine.json').write_text(secret)
    pull, issue = '#' + '345', '#' + '9'  # tracker numbers, assembled at runtime
    leaked = commit(repo, f'Port adapter ({pull}) ({issue})')
    git(repo, 'rm', '-r', 'hosts')
    commit(repo)
    result = audit(repo, 'HEAD')
    rules = {f['rule'] for f in result['findings']}
    assert {'secret-shaped', 'excluded-path', 'tracker-reference'} <= rules
    assert leaked in {f.get('commit') for f in result['findings']}
    assert secret not in json.dumps(result)
    assert result['commits_scanned'] == 4


def test_inventory_rejects_stale_hash_rights_provenance_and_foreign_root(tmp_path):
    repo, _ = example(tmp_path)
    manifest = json.loads((repo / 'publication-manifest.json').read_text())
    manifest['edition_root'] = '0' * 40
    manifest['files']['example.py'] = {
        'sha256': '0' * 64, 'license': '', 'origin': {'kind': 'unreviewed'}}
    manifest['files']['deleted.py'] = manifest['files']['example.py']
    (repo / 'publication-manifest.json').write_text(json.dumps(manifest))
    commit(repo)
    assert {'inventory-digest', 'inventory-metadata', 'stale-inventory-path', 'edition-root'} <= {
        f['rule'] for f in audit(repo, 'HEAD')['findings']}


def test_cli_fails_closed_without_manifest_and_ignores_working_tree(tmp_path):
    repo, _ = example(tmp_path)
    # Uncommitted edits are not the exact candidate and must not affect its receipt.
    (repo / 'example.py').write_text('uncommitted')
    assert audit(repo, 'HEAD')['findings'] == []
    script = Path(__file__).resolve().parents[1]
    git(repo, 'rm', 'publication-manifest.json')
    commit(repo)
    run = subprocess.run(
        ['python', '-m', 'agent_harness_evals.publication_audit', '--repo', str(repo)],
        cwd=script, capture_output=True, text=True)
    assert run.returncode == 2
    assert json.loads(run.stdout)['status'] == 'error'
    assert run.stderr == ''


def test_audit_rejects_shallow_history_and_scans_both_merge_parents(tmp_path):
    repo, root = example(tmp_path)
    git(repo, 'checkout', '-qb', 'side', root)
    (repo / 'old.txt').write_text('/ho' + 'me/example-user/private')
    side = commit(repo)
    git(repo, 'rm', 'old.txt')
    commit(repo)
    git(repo, 'checkout', '-')
    git(repo, '-c', 'user.name=Example', '-c', 'user.email=example@example.org',
        'merge', '--no-ff', '-qm', 'Merge owned work', 'side')
    assert side in {f.get('commit') for f in audit(repo, 'HEAD')['findings']}
    (repo / '.git' / 'shallow').write_text(git(repo, 'rev-parse', 'HEAD') + '\n')
    import pytest
    with pytest.raises(ValueError):
        audit(repo, 'HEAD')


def test_unapproved_links_and_excluded_names_cannot_hide_in_inventory(tmp_path):
    repo, root = example(tmp_path)
    (repo / 'link').symlink_to('/tmp/elsewhere')
    (repo / '.env').write_text('fixture only')
    commit(repo)
    result = audit(repo, 'HEAD')
    assert {'unsupported-mode', 'excluded-path', 'unlisted-path'} <= {
        f['rule'] for f in result['findings']}


def test_manifest_version_and_duplicate_entries_fail_closed(tmp_path):
    import pytest
    repo, _ = example(tmp_path)
    for text in ['{"version":99,"files":{}}', '{"version":1,"files":{},"files":{}}']:
        (repo / 'publication-manifest.json').write_text(text)
        commit(repo)
        with pytest.raises(ValueError):
            audit(repo, 'HEAD')


def test_cli_reports_secret_findings_without_echoing_the_value(tmp_path):
    repo, _ = example(tmp_path)
    secret = 'sk-' + 'SyntheticNotARealKey' * 3
    (repo / 'example.py').write_text(secret)
    commit(repo)
    run = subprocess.run(
        ['python', '-m', 'agent_harness_evals.publication_audit', '--repo', str(repo)],
        cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True)
    assert run.returncode == 1
    assert 'secret-shaped' in run.stdout
    assert secret not in run.stdout + run.stderr
    assert json.loads(run.stdout)['status'] == 'findings'


def test_local_grafts_cannot_hide_secret_history(tmp_path):
    import pytest
    repo, root = example(tmp_path)
    (repo / 'example.py').write_text('sk-' + 'SyntheticGraftFixture' * 3)
    commit(repo)
    (repo / 'example.py').write_text('print(1)\n')
    head = commit(repo)
    assert 'secret-shaped' in {f['rule'] for f in audit(repo, 'HEAD')['findings']}
    (repo / '.git' / 'info' / 'grafts').write_text(head + ' ' + root + '\n')
    with pytest.raises(ValueError, match='graft'):
        audit(repo, 'HEAD')


def test_environment_graft_override_is_rejected_without_echoing_its_path(tmp_path):
    import os
    repo, root = example(tmp_path)
    graft = repo / 'private-local-graft'
    graft.write_text(git(repo, 'rev-parse', 'HEAD') + ' ' + root + '\n')
    run = subprocess.run(
        ['python', '-m', 'agent_harness_evals.publication_audit', '--repo', str(repo)],
        cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True,
        env={**os.environ, 'GIT_GRAFT_FILE': str(graft)})
    assert run.returncode == 2
    assert json.loads(run.stdout)['status'] == 'error'
    assert str(graft) not in run.stdout + run.stderr


def test_canonical_license_text_has_an_upstream_origin(tmp_path):
    repo, root = example(tmp_path)
    path = 'LICENSES/Apache-2.0.txt'
    (repo / 'LICENSES').mkdir()
    (repo / path).write_bytes((Path(__file__).resolve().parents[1] / path).read_bytes())
    commit(repo)
    inventory(repo, root)
    manifest = json.loads((repo / 'publication-manifest.json').read_text())
    entry = manifest['files'][path]
    entry['license'] = 'Apache-2.0'
    entry['origin'] = {
        'kind': 'license-text',
        'url': 'https://www.apache.org/licenses/LICENSE-2.0.txt',
        'sha256': 'cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30'}
    (repo / 'publication-manifest.json').write_text(json.dumps(manifest))
    commit(repo)
    assert audit(repo, 'HEAD')['findings'] == []
    entry['origin'] = {'kind': 'edition-authored'}
    (repo / 'publication-manifest.json').write_text(json.dumps(manifest))
    commit(repo)
    assert 'inventory-metadata' in {f['rule'] for f in audit(repo, 'HEAD')['findings']}


def test_supplied_private_references_match_blobs_and_metadata_without_disclosure(
        tmp_path, tmp_path_factory):
    repo, _ = example(tmp_path)
    refs = private_file(tmp_path_factory, '\ngit.example.invalid\n  redirect.example.invalid  \n')
    (repo / 'notes.txt').write_text('clone https://GIT.Example.Invalid/owner/repo\n')
    blob_commit = commit(repo)
    git(repo, 'rm', '-q', 'notes.txt')
    metadata_commit = commit(repo, 'Mirror via Redirect.Example.Invalid')
    assert 'private-reference' not in rules(audit(repo, 'HEAD'))

    result = audit(repo, 'HEAD', private_references=refs)
    found = {(f.get('commit'), f.get('location')) for f in result['findings']
             if f['rule'] == 'private-reference'}
    assert {(blob_commit, None), (metadata_commit, 'metadata')} <= found
    assert result['private_references'] == {
        'supplied': True, 'count': 2,
        'sha256': hashlib.sha256(refs.read_bytes()).hexdigest()}
    receipt = json.dumps(result).lower()
    assert 'example.invalid' not in receipt
    assert str(refs).lower() not in receipt


def test_receipt_records_that_no_private_references_were_supplied(tmp_path):
    repo, _ = example(tmp_path)
    result = audit(repo, 'HEAD')
    assert result['findings'] == []
    assert result['private_references'] == {'supplied': False, 'count': 0, 'sha256': None}


def test_concrete_home_directories_are_private_without_a_reference_file(tmp_path):
    repo, _ = example(tmp_path)
    for home in ['/ho' + 'me/example-user/src', '/Us' + 'ers/example-user/src']:
        (repo / 'example.py').write_text(f'ROOT = {home!r}\n')
        commit(repo)
        result = audit(repo, 'HEAD')
        assert 'private-reference' in rules(result)
        assert 'example-user' not in json.dumps(result)


def test_cli_reads_private_references_from_the_environment_and_fails_closed(
        tmp_path, tmp_path_factory):
    import os
    repo, _ = example(tmp_path)
    (repo / 'example.py').write_text('HOST = "git.example.invalid"\n')
    commit(repo)
    refs = private_file(tmp_path_factory, 'git.example.invalid\n')
    missing = refs.with_name('missing.txt')
    empty = refs.with_name('empty.txt')
    empty.write_text('\n  \n')

    def run(value):
        env = {k: v for k, v in os.environ.items() if k != PRIVATE_REFERENCES_ENV}
        if value is not None:
            env[PRIVATE_REFERENCES_ENV] = str(value)
        return subprocess.run(
            ['python', '-m', 'agent_harness_evals.publication_audit', '--repo', str(repo)],
            cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, env=env)

    supplied = run(refs)
    assert supplied.returncode == 1
    report = json.loads(supplied.stdout)
    assert 'private-reference' in rules(report)
    assert report['private_references']['supplied'] is True
    assert json.loads(run(None).stdout)['private_references']['supplied'] is False
    for broken in [missing, empty]:
        failed = run(broken)
        assert failed.returncode == 2
        assert json.loads(failed.stdout)['status'] == 'error'
        assert str(broken) not in failed.stdout + failed.stderr


# Tracker-shaped text is assembled at runtime so this source never matches the audit.
TRACKER_TEXT = 'See ' + '#' + '45\n'


def blob(repo, revision, path):
    return git(repo, 'rev-parse', f'{revision}:{path}')


def accept(repo, *entries):
    """Record reviewed (path, blob, rule) false positives in the committed manifest."""
    manifest = json.loads((repo / 'publication-manifest.json').read_text())
    manifest['accepted_findings'] = [
        {'path': path, 'blob': oid, 'rule': rule, 'reason': 'Synthetic test fixture.'}
        for path, oid, rule in entries]
    (repo / 'publication-manifest.json').write_text(json.dumps(manifest))


def test_an_accepted_finding_suppresses_only_its_rule_on_its_blob_at_its_path(tmp_path):
    repo, root = example(tmp_path)
    (repo / 'fixture.py').write_text(TRACKER_TEXT)
    commit(repo)
    fixture = blob(repo, 'HEAD', 'fixture.py')
    inventory(repo, root)
    accept(repo, ('fixture.py', fixture, 'tracker-reference'))
    commit(repo)

    result = audit(repo, 'HEAD')
    assert result['findings'] == []
    listed = json.loads((repo / 'publication-manifest.json').read_text())['accepted_findings']
    assert result['accepted_findings'] == {
        'listed': 1, 'applied': 1,
        'sha256': hashlib.sha256(json.dumps(
            listed, sort_keys=True, separators=(',', ':')).encode()).hexdigest()}


def test_other_paths_other_bytes_other_rules_and_path_names_are_still_reported(tmp_path):
    repo, root = example(tmp_path)
    secret = 'sk-' + 'SyntheticNotARealKey' * 3
    (repo / 'fixture.py').write_text(TRACKER_TEXT + secret + '\n')
    (repo / 'copy.py').write_text(TRACKER_TEXT + secret + '\n')
    named = 'ISSUE' + '-12.txt'
    (repo / named).write_text('print(1)\n')
    commit(repo)
    fixture, plain = blob(repo, 'HEAD', 'fixture.py'), blob(repo, 'HEAD', named)
    (repo / 'fixture.py').write_text(TRACKER_TEXT + secret + '\n# edited\n')
    inventory(repo, root)
    accept(repo, ('fixture.py', fixture, 'tracker-reference'),
           (named, plain, 'tracker-reference'))
    commit(repo)

    found = {(f.get('path_sha256'), f['rule'], f.get('blob'), f.get('location'))
             for f in audit(repo, 'HEAD')['findings']}

    def digest(path):
        return hashlib.sha256(path.encode()).hexdigest()

    edited = blob(repo, 'HEAD', 'fixture.py')
    assert (digest('fixture.py'), 'tracker-reference', fixture, None) not in found
    assert (digest('fixture.py'), 'secret-shaped', fixture, None) in found
    assert (digest('copy.py'), 'tracker-reference', fixture, None) in found
    assert (digest('fixture.py'), 'tracker-reference', edited, None) in found
    assert (digest(named), 'tracker-reference', plain, 'path') in found


def test_commit_metadata_findings_cannot_be_accepted(tmp_path):
    repo, root = example(tmp_path)
    (repo / 'notes.txt').write_text('notes\n')
    leaked = commit(repo, TRACKER_TEXT)
    inventory(repo, root)
    accept(repo, ('notes.txt', leaked, 'tracker-reference'))
    commit(repo)
    result = audit(repo, 'HEAD')
    assert (leaked, 'metadata') in {
        (f.get('commit'), f.get('location')) for f in result['findings']
        if f['rule'] == 'tracker-reference'}
    assert result['accepted_findings']['applied'] == 0


VALID = {'path': 'example.py', 'blob': 'a' * 40, 'rule': 'tracker-reference',
         'reason': 'Synthetic test fixture.'}


@pytest.mark.parametrize('listed', [
    {'example.py': VALID},
    [{**VALID, 'rule': 'private-reference'}],
    [{**VALID, 'rule': 'host-identity'}],
    [{**VALID, 'rule': 'excluded-path'}],
    [{**VALID, 'rule': 'inventory-digest'}],
    [{**VALID, 'blob': 'A' * 40}],
    [{**VALID, 'blob': 'a' * 39}],
    [{**VALID, 'path': ''}],
    [{**VALID, 'path': 'AGENTS.md'}],
    [{**VALID, 'reason': '  '}],
    [{key: value for key, value in VALID.items() if key != 'reason'}],
    [{**VALID, 'note': 'unexpected'}],
    [VALID, VALID],
], ids=['not-a-list', 'private-reference', 'host-identity', 'excluded-path',
        'inventory-rule', 'uppercase-blob', 'short-blob', 'empty-path', 'excluded-file',
        'blank-reason', 'missing-reason', 'extra-key', 'duplicate'])
def test_a_malformed_or_unacceptable_list_fails_closed(tmp_path, listed):
    repo, _ = example(tmp_path)
    manifest = json.loads((repo / 'publication-manifest.json').read_text())
    manifest['accepted_findings'] = listed
    (repo / 'publication-manifest.json').write_text(json.dumps(manifest))
    commit(repo)
    with pytest.raises(ValueError):
        audit(repo, 'HEAD')
