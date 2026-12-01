"""Public configuration boundary for a source-edition checkout."""

from pathlib import Path

import pytest

from agent_harness_evals.portable_config import ConfigError, load_config
from agent_harness_evals.security import SECRET_PATTERNS


def test_loads_checkout_relative_paths_and_explicit_defaults(tmp_path):
    (tmp_path / "task").mkdir()
    config_path = tmp_path / "run.toml"
    config_path.write_text(
        '[paths]\ntask_source = "task"\noutput_dir = "results"\n',
        encoding="utf-8",
    )

    config = load_config(config_path, environ={})

    assert config.task_source == tmp_path / "task"
    assert config.output_dir == tmp_path / "results"
    assert config.adapter == "fixture"
    assert config.research_enabled is False
    assert config.research_endpoint is None
    assert config.install_paths == {}


def test_invalid_task_source_names_setting_without_echoing_value(tmp_path):
    marker = "sensitive-machine-path"
    config_path = tmp_path / "run.toml"
    config_path.write_text(
        f'[paths]\ntask_source = "{marker}"\noutput_dir = "results"\n',
        encoding="utf-8",
    )

    with pytest.raises(ConfigError, match="paths.task_source") as error:
        load_config(config_path, environ={})

    assert marker not in str(error.value)


def test_explicit_overrides_take_precedence_over_environment_and_file(tmp_path):
    for name in ("from-file", "from-env", "from-override"):
        (tmp_path / name).mkdir()
    config_path = tmp_path / "run.toml"
    config_path.write_text(
        '[paths]\ntask_source = "from-file"\noutput_dir = "file-results"\n'
        '[run]\nadapter = "codex"\n',
        encoding="utf-8",
    )

    config = load_config(
        config_path,
        environ={"AHE_TASK_SOURCE": "from-env", "AHE_OUTPUT_DIR": "env-results",
                 "AHE_ADAPTER": "opencode"},
        overrides={"task_source": "from-override", "adapter": "fixture"},
    )

    assert config.task_source == tmp_path / "from-override"
    assert config.output_dir == tmp_path / "env-results"
    assert config.adapter == "fixture"


def test_unknown_adapter_is_rejected_without_echoing_value(tmp_path):
    (tmp_path / "task").mkdir()
    config_path = tmp_path / "run.toml"
    marker = "secret-adapter-choice"
    config_path.write_text(
        '[paths]\ntask_source = "task"\noutput_dir = "results"\n'
        f'[run]\nadapter = "{marker}"\n', encoding="utf-8",
    )

    with pytest.raises(ConfigError, match="run.adapter") as error:
        load_config(config_path, environ={})
    assert marker not in str(error.value)


def test_install_path_and_optional_research_are_explicit(tmp_path):
    (tmp_path / "task").mkdir()
    binary = tmp_path / "bin" / "codex"
    binary.parent.mkdir()
    binary.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    binary.chmod(0o700)
    config_path = tmp_path / "run.toml"
    config_path.write_text(
        '[paths]\ntask_source = "task"\noutput_dir = "results"\n'
        '[run]\nadapter = "codex"\n'
        '[install]\ncodex = "bin/codex"\n'
        '[research]\nenabled = true\nendpoint = "https://example.org/research"\n',
        encoding="utf-8",
    )

    config = load_config(config_path, environ={})

    assert config.install_paths == {"codex": binary}
    assert config.research_enabled is True
    assert config.research_endpoint == "https://example.org/research"


def test_output_target_cannot_be_an_existing_file(tmp_path):
    (tmp_path / "task").mkdir()
    (tmp_path / "results").write_text("occupied", encoding="utf-8")
    config_path = tmp_path / "run.toml"
    config_path.write_text(
        '[paths]\ntask_source = "task"\noutput_dir = "results"\n',
        encoding="utf-8",
    )

    with pytest.raises(ConfigError, match="paths.output_dir"):
        load_config(config_path, environ={})


def test_wrong_setting_type_fails_as_config_error(tmp_path):
    config_path = tmp_path / "run.toml"
    config_path.write_text(
        '[paths]\ntask_source = ["private", "path"]\noutput_dir = "results"\n',
        encoding="utf-8",
    )

    with pytest.raises(ConfigError, match="paths.task_source") as error:
        load_config(config_path, environ={})
    assert "private" not in str(error.value)


def test_unknown_setting_is_rejected_without_echoing_its_name(tmp_path):
    (tmp_path / "task").mkdir()
    config_path = tmp_path / "run.toml"
    config_path.write_text(
        '[paths]\ntask_source = "task"\noutput_dir = "results"\n'
        'private_secret_setting = "sensitive-value"\n',
        encoding="utf-8",
    )

    with pytest.raises(ConfigError, match="paths contains unsupported settings") as error:
        load_config(config_path, environ={})
    assert "private_secret_setting" not in str(error.value)


def test_malformed_toml_does_not_echo_source_line(tmp_path):
    config_path = tmp_path / "run.toml"
    config_path.write_text('private_token = "value" extra\n', encoding="utf-8")

    with pytest.raises(ConfigError, match="configuration file is not valid TOML") as error:
        load_config(config_path, environ={})
    assert "private_token" not in str(error.value)


def test_missing_configuration_file_is_reported_apart_from_invalid_toml(tmp_path):
    with pytest.raises(ConfigError, match="configuration file could not be read") as error:
        load_config(tmp_path / "private-name.toml", environ={})
    assert "private-name" not in str(error.value)


def test_research_endpoint_rejects_embedded_credentials(tmp_path):
    (tmp_path / "task").mkdir()
    config_path = tmp_path / "run.toml"
    config_path.write_text(
        '[paths]\ntask_source = "task"\noutput_dir = "results"\n'
        '[research]\nenabled = true\nendpoint = "https://user:private-pass@example.org/api"\n',
        encoding="utf-8",
    )

    with pytest.raises(ConfigError, match="research.endpoint") as error:
        load_config(config_path, environ={})
    assert "private-pass" not in str(error.value)


def test_output_directory_symlink_is_rejected_before_resolution(tmp_path):
    (tmp_path / "task").mkdir()
    (tmp_path / "actual").mkdir()
    (tmp_path / "results").symlink_to(tmp_path / "actual", target_is_directory=True)
    config_path = tmp_path / "run.toml"
    config_path.write_text(
        '[paths]\ntask_source = "task"\noutput_dir = "results"\n',
        encoding="utf-8",
    )

    with pytest.raises(ConfigError, match="paths.output_dir"):
        load_config(config_path, environ={})


def test_existing_output_directory_must_be_private(tmp_path):
    (tmp_path / "task").mkdir()
    output = tmp_path / "results"
    output.mkdir(mode=0o755)
    output.chmod(0o755)
    config_path = tmp_path / "run.toml"
    config_path.write_text(
        '[paths]\ntask_source = "task"\noutput_dir = "results"\n',
        encoding="utf-8",
    )

    with pytest.raises(ConfigError, match="paths.output_dir"):
        load_config(config_path, environ={})


def test_config_reached_through_a_symlinked_ancestor_loads(tmp_path):
    checkout = tmp_path / "real" / "checkout"
    (checkout / "task").mkdir(parents=True)
    (tmp_path / "link").symlink_to(tmp_path / "real", target_is_directory=True)
    (checkout / "run.toml").write_text(
        '[paths]\ntask_source = "task"\noutput_dir = "results"\n',
        encoding="utf-8",
    )

    config = load_config(tmp_path / "link" / "checkout" / "run.toml", environ={})

    assert config.output_dir == checkout / "results"


def test_explicit_path_overrides_accept_path_objects(tmp_path):
    (tmp_path / "task").mkdir()
    config_path = tmp_path / "run.toml"
    config_path.write_text('[paths]\noutput_dir = "results"\n', encoding="utf-8")

    config = load_config(config_path, environ={}, overrides={"task_source": Path("task")})

    assert config.task_source == tmp_path / "task"


@pytest.mark.parametrize(
    ("setting", "value"),
    [pytest.param("task_source", "internal-host-" * 30, id="task-source-too-long"),
     pytest.param("output_dir", "internal-host-" * 30, id="output-dir-too-long"),
     pytest.param("task_source", "internal-host\u0000x", id="task-source-nul"),
     pytest.param("output_dir", "internal-host\u0000x", id="output-dir-nul")],
)
def test_unusable_path_fails_as_config_error_without_echoing_it(tmp_path, setting, value):
    (tmp_path / "task").mkdir()
    config_path = tmp_path / "run.toml"
    config_path.write_text(
        '[paths]\ntask_source = "task"\noutput_dir = "results"\n', encoding="utf-8"
    )

    with pytest.raises(ConfigError, match=f"paths.{setting}") as error:
        load_config(config_path, environ={}, overrides={setting: value})
    assert "internal-host" not in str(error.value)
    assert str(tmp_path) not in str(error.value)


def test_research_endpoint_rejects_query_credentials(tmp_path):
    (tmp_path / "task").mkdir()
    config_path = tmp_path / "run.toml"
    key = "sk-" + "private-query-value"  # assembled at runtime; still key-shaped
    assert any(pattern.fullmatch(key) for pattern in SECRET_PATTERNS)
    config_path.write_text(
        '[paths]\ntask_source = "task"\noutput_dir = "results"\n'
        '[research]\nenabled = true\n'
        f'endpoint = "https://example.org/api?api_key={key}"\n',
        encoding="utf-8",
    )

    with pytest.raises(ConfigError, match="research.endpoint") as error:
        load_config(config_path, environ={})
    assert "private-query-value" not in str(error.value)


def test_toml_research_flag_must_be_a_boolean(tmp_path):
    (tmp_path / "task").mkdir()
    config_path = tmp_path / "run.toml"
    config_path.write_text(
        '[paths]\ntask_source = "task"\noutput_dir = "results"\n'
        '[research]\nenabled = "true"\nendpoint = "https://example.org/research"\n',
        encoding="utf-8",
    )

    with pytest.raises(ConfigError, match="research.enabled"):
        load_config(config_path, environ={})


def test_environment_paths_flags_and_binaries_override_the_file(tmp_path):
    (tmp_path / "file-task").mkdir()
    (tmp_path / "env-task").mkdir()
    binary = tmp_path / "bin" / "claude"
    binary.parent.mkdir()
    binary.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    binary.chmod(0o700)
    config_path = tmp_path / "run.toml"
    config_path.write_text(
        '[paths]\ntask_source = "file-task"\noutput_dir = "results"\n'
        '[research]\nenabled = false\n',
        encoding="utf-8",
    )

    config = load_config(config_path, environ={
        "AHE_TASK_SOURCE": "env-task",
        "AHE_CLAUDE_CODE_BIN": "bin/claude",
        "AHE_RESEARCH_ENABLED": "TRUE",
        "AHE_RESEARCH_ENDPOINT": "https://example.org/research",
    })

    assert config.task_source == tmp_path / "env-task"
    assert config.install_paths == {"claude-code": binary}
    assert config.research_enabled is True


def test_environment_research_flag_must_be_true_or_false(tmp_path):
    (tmp_path / "task").mkdir()
    config_path = tmp_path / "run.toml"
    config_path.write_text(
        '[paths]\ntask_source = "task"\noutput_dir = "results"\n', encoding="utf-8"
    )

    with pytest.raises(ConfigError, match="AHE_RESEARCH_ENABLED"):
        load_config(config_path, environ={"AHE_RESEARCH_ENABLED": "yes"})


def test_explicit_override_wins_over_an_invalid_environment_flag(tmp_path):
    (tmp_path / "task").mkdir()
    config_path = tmp_path / "run.toml"
    config_path.write_text(
        '[paths]\ntask_source = "task"\noutput_dir = "results"\n', encoding="utf-8"
    )

    config = load_config(config_path, environ={"AHE_RESEARCH_ENABLED": "yes"},
                         overrides={"research_enabled": False})

    assert config.research_enabled is False


def test_empty_environment_variable_is_treated_as_unset(tmp_path):
    (tmp_path / "task").mkdir()
    config_path = tmp_path / "run.toml"
    config_path.write_text(
        '[paths]\ntask_source = "task"\noutput_dir = "results"\n', encoding="utf-8"
    )

    config = load_config(config_path, environ={
        "AHE_TASK_SOURCE": "", "AHE_CODEX_BIN": "", "AHE_RESEARCH_ENDPOINT": "",
        "AHE_RESEARCH_ENABLED": "",
    })

    assert config.task_source == tmp_path / "task"
    assert config.install_paths == {}
    assert config.research_endpoint is None


def test_research_endpoint_rejects_control_characters(tmp_path):
    (tmp_path / "task").mkdir()
    config_path = tmp_path / "run.toml"
    config_path.write_text(
        '[paths]\ntask_source = "task"\noutput_dir = "results"\n', encoding="utf-8"
    )

    with pytest.raises(ConfigError, match="research.endpoint"):
        load_config(config_path, environ={},
                    overrides={"research_endpoint": "https://ho\u0000st/research"})


@pytest.mark.parametrize("setting", ["task_source", "install_codex"])
def test_symlink_loop_fails_as_config_error_without_echoing_it(tmp_path, setting):
    (tmp_path / "task").mkdir()
    (tmp_path / "loop").symlink_to("loop")
    config_path = tmp_path / "run.toml"
    config_path.write_text(
        '[paths]\ntask_source = "task"\noutput_dir = "results"\n', encoding="utf-8"
    )

    with pytest.raises(ConfigError, match=setting.replace("install_", "install.")) as error:
        load_config(config_path, environ={}, overrides={setting: "loop"})
    assert str(tmp_path) not in str(error.value)


@pytest.mark.parametrize(
    ("variable", "value", "setting"),
    [("AHE_TASK_SOURCE", "missing", "paths.task_source"),
     ("AHE_ADAPTER", "Codex", "run.adapter"),
     ("AHE_RESEARCH_ENDPOINT", "http://example.org/research", "research.endpoint")],
)
def test_environment_supplied_error_names_its_variable(tmp_path, variable, value, setting):
    (tmp_path / "task").mkdir()
    config_path = tmp_path / "run.toml"
    config_path.write_text(
        '[paths]\ntask_source = "task"\noutput_dir = "results"\n', encoding="utf-8"
    )

    with pytest.raises(ConfigError, match=f"{setting} \\(from {variable}\\)") as error:
        load_config(config_path, environ={variable: value})
    assert value not in str(error.value)


def test_missing_endpoint_names_where_research_was_enabled(tmp_path):
    (tmp_path / "task").mkdir()
    config_path = tmp_path / "run.toml"
    config_path.write_text(
        '[paths]\ntask_source = "task"\noutput_dir = "results"\n', encoding="utf-8"
    )

    with pytest.raises(ConfigError, match=r"research.enabled \(from AHE_RESEARCH_ENABLED\)"):
        load_config(config_path, environ={"AHE_RESEARCH_ENABLED": "true"})


def _credential_config(tmp_path, mode=0o600):
    (tmp_path / "task").mkdir()
    credential = tmp_path / "codex-auth.json"
    credential.write_text("{}", encoding="utf-8")
    credential.chmod(mode)
    config_path = tmp_path / "run.toml"
    config_path.write_text(
        '[paths]\ntask_source = "task"\noutput_dir = "results"\n'
        '[run]\nadapter = "codex"\n[credentials]\ncodex = "codex-auth.json"\n',
        encoding="utf-8",
    )
    return config_path, credential


def test_a_credential_path_is_a_user_setting_resolved_like_the_others(tmp_path):
    config_path, credential = _credential_config(tmp_path)

    config = load_config(config_path, environ={})

    assert config.credential_paths == {"codex": credential}


def test_the_environment_can_supply_the_credential_path(tmp_path):
    config_path, _ = _credential_config(tmp_path)
    other = tmp_path / "other-auth.json"
    other.write_text("{}", encoding="utf-8")
    other.chmod(0o600)

    config = load_config(config_path, environ={"AHE_CODEX_CREDENTIALS": "other-auth.json"})

    assert config.credential_paths == {"codex": other}


@pytest.mark.parametrize("mode", [0o640, 0o604])
def test_a_credential_others_can_read_is_rejected_without_echoing_it(tmp_path, mode):
    config_path, credential = _credential_config(tmp_path, mode)

    with pytest.raises(ConfigError, match="credentials.codex") as error:
        load_config(config_path, environ={})

    assert str(credential) not in str(error.value)


def test_a_missing_credential_file_is_rejected_by_setting(tmp_path):
    config_path, credential = _credential_config(tmp_path)
    credential.unlink()

    with pytest.raises(ConfigError, match="credentials.codex"):
        load_config(config_path, environ={})


def test_credentials_are_kept_only_for_adapters_that_take_them(tmp_path):
    config_path, _ = _credential_config(tmp_path)
    config_path.write_text(config_path.read_text() + 'fixture = "codex-auth.json"\n')

    with pytest.raises(ConfigError, match="credentials contains unsupported settings"):
        load_config(config_path, environ={})


def test_an_opencode_credential_is_a_user_setting_with_its_own_variable(tmp_path):
    config_path, _ = _credential_config(tmp_path)
    config_path.write_text(config_path.read_text().replace(
        '[credentials]\ncodex = "codex-auth.json"\n', ""), encoding="utf-8")
    credential = tmp_path / "opencode-auth.json"
    credential.write_text("{}", encoding="utf-8")
    credential.chmod(0o600)

    config = load_config(config_path, environ={"AHE_OPENCODE_CREDENTIALS": credential.name})

    assert config.credential_paths == {"opencode": credential}
    assert config.name("credentials_opencode") == (
        "credentials.opencode (from AHE_OPENCODE_CREDENTIALS)")


def test_a_claude_code_credential_is_a_user_setting_with_its_own_variable(tmp_path):
    config_path, _ = _credential_config(tmp_path)
    config_path.write_text(config_path.read_text().replace(
        '[credentials]\ncodex = "codex-auth.json"\n', '[credentials]\nclaude-code = "claude.json"\n'),
        encoding="utf-8")
    for name in ("claude.json", "other-claude.json"):
        (tmp_path / name).write_text("{}", encoding="utf-8")
        (tmp_path / name).chmod(0o600)

    assert load_config(config_path, environ={}).credential_paths == {
        "claude-code": tmp_path / "claude.json"}
    config = load_config(config_path,
                         environ={"AHE_CLAUDE_CODE_CREDENTIALS": "other-claude.json"})
    assert config.credential_paths == {"claude-code": tmp_path / "other-claude.json"}
    assert config.name("credentials_claude_code") == (
        "credentials.claude-code (from AHE_CLAUDE_CODE_CREDENTIALS)")


def test_a_pi_credential_is_a_user_setting_with_its_own_variable(tmp_path):
    config_path, _ = _credential_config(tmp_path)
    config_path.write_text(config_path.read_text().replace(
        '[credentials]\ncodex = "codex-auth.json"\n', '[credentials]\npi = "pi-auth.json"\n'),
        encoding="utf-8")
    for name in ("pi-auth.json", "other-pi-auth.json"):
        (tmp_path / name).write_text("{}", encoding="utf-8")
        (tmp_path / name).chmod(0o600)

    assert load_config(config_path, environ={}).credential_paths == {
        "pi": tmp_path / "pi-auth.json"}
    config = load_config(config_path, environ={"AHE_PI_CREDENTIALS": "other-pi-auth.json"})
    assert config.credential_paths == {"pi": tmp_path / "other-pi-auth.json"}
    assert config.name("credentials_pi") == "credentials.pi (from AHE_PI_CREDENTIALS)"
