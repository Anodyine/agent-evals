"""The toy runner consumes the same public path boundary as later runs."""

import json
import os
from pathlib import Path

import pytest

from agent_harness_evals.portable_config import ConfigError, load_config
from toy_harness.run import run


def _configured_task(tmp_path, output_dir):
    source = tmp_path / "task"
    source.mkdir()
    source_seed = Path(__file__).resolve().parents[1] / "toy_task" / "seed"
    (source / "tag_tools.py").write_bytes((source_seed / "tag_tools.py").read_bytes())
    config_path = tmp_path / "run.toml"
    config_path.write_text(
        f'[paths]\ntask_source = "task"\noutput_dir = "{output_dir}"\n',
        encoding="utf-8",
    )
    return source, load_config(config_path, environ={})


def test_toy_uses_configured_task_source_and_writes_configured_output(tmp_path):
    _, config = _configured_task(tmp_path, "results")

    result = run("correct", config=config)

    assert result["score"] == 1
    assert json.loads((tmp_path / "results" / "toy-result.json").read_text())["score"] == 1


def test_unwritable_output_fails_by_setting_without_echoing_the_path(tmp_path):
    (tmp_path / "occupied").write_text("file", encoding="utf-8")
    _, config = _configured_task(tmp_path, "occupied/results")

    with pytest.raises(ConfigError, match="paths.output_dir") as error:
        run("correct", config=config)
    assert str(tmp_path) not in str(error.value)


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads unreadable files")
def test_unreadable_task_source_fails_by_setting_without_echoing_the_path(tmp_path):
    source, config = _configured_task(tmp_path, "results")
    unreadable = source / "private.txt"
    unreadable.write_text("private", encoding="utf-8")
    unreadable.chmod(0)

    try:
        with pytest.raises(ConfigError, match="paths.task_source") as error:
            run("correct", config=config)
    finally:
        unreadable.chmod(0o600)
    assert str(tmp_path) not in str(error.value)


@pytest.mark.parametrize(
    ("variable", "value", "setting"),
    [("AHE_ADAPTER", "codex", "run.adapter"),
     ("AHE_OUTPUT_DIR", "occupied/results", "paths.output_dir")],
)
def test_consumer_error_names_the_environment_variable_that_supplied_it(
    tmp_path, variable, value, setting,
):
    (tmp_path / "occupied").write_text("file", encoding="utf-8")
    source = tmp_path / "task"
    source.mkdir()
    config_path = tmp_path / "run.toml"
    config_path.write_text(
        '[paths]\ntask_source = "task"\noutput_dir = "results"\n', encoding="utf-8"
    )
    config = load_config(config_path, environ={variable: value})

    with pytest.raises(ConfigError, match=f"{setting} \\(from {variable}\\)"):
        run("correct", config=config)
