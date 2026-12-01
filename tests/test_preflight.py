"""Public preflight checks requirements without exposing supplied values."""

import json
import os

import pytest

from agent_harness_evals.tasks import main


def config(tmp_path):
    path = tmp_path / 'config.toml'
    path.write_text('[paths]\ntask_source = "."\noutput_dir = "results"\n')
    return path


def test_preflight_rejects_an_empty_public_source_without_echoing_paths(tmp_path, capsys):
    source = tmp_path / 'private-canary-value'
    source.mkdir()
    with pytest.raises(SystemExit) as error:
        main(['--source', str(source), 'preflight', '--config', str(config(tmp_path))])
    assert error.value.code == 2
    output = capsys.readouterr()
    assert 'task source must contain at least one public task' in output.err
    assert 'private-canary-value' not in output.err + output.out
    assert not (tmp_path / 'results').exists()


def test_preflight_requires_git_without_echoing_environment(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv('PATH', str(tmp_path / 'private-canary-value'))
    with pytest.raises(SystemExit) as error:
        main(['preflight', '--config', str(config(tmp_path))])
    assert error.value.code == 2
    output = capsys.readouterr()
    assert 'Git is required' in output.err
    assert 'private-canary-value' not in output.err + output.out


def test_fixture_preflight_succeeds_without_credentials(tmp_path, monkeypatch, capsys):
    for key in ('AHE_CODEX_CREDENTIALS', 'AHE_OPENCODE_CREDENTIALS',
                'AHE_CLAUDE_CODE_CREDENTIALS', 'AHE_PI_CREDENTIALS'):
        monkeypatch.delenv(key, raising=False)
    main(['preflight', '--config', str(config(tmp_path))])
    output = capsys.readouterr()
    assert json.loads(output.out) == {'arm_id': 'fixture', 'harness': 'fixture', 'version': '1'}
    assert output.err == ''
    assert not (tmp_path / 'results').exists()


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads unreadable directories")
def test_unreadable_source_fails_without_a_path_or_traceback(tmp_path, capsys):
    source = tmp_path / 'private-canary-value'
    source.mkdir()
    configuration = config(tmp_path)
    source.chmod(0)
    try:
        with pytest.raises(SystemExit) as error:
            main(['--source', str(source), 'preflight', '--config', str(configuration)])
    finally:
        source.chmod(0o700)
    assert error.value.code == 2
    output = capsys.readouterr()
    assert 'task source could not be read' in output.err
    assert 'private-canary-value' not in output.err + output.out
    assert 'Traceback' not in output.err
