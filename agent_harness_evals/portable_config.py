"""User-owned settings for the source edition, separate from frozen study identity."""

from __future__ import annotations

import os
import stat
import tomllib
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from agent_harness_evals.security import UnsafeArtifactError, check_output_directory


class ConfigError(ValueError):
    """A source-edition setting is missing or invalid."""


@dataclass(frozen=True)
class PortableConfig:
    """Validated machine settings: resolved paths, adapter choice, credentials, and research use."""

    task_source: Path
    output_dir: Path
    adapter: str = "fixture"
    install_paths: Mapping[str, Path] = field(default_factory=dict)
    credential_paths: Mapping[str, Path] = field(default_factory=dict)
    research_enabled: bool = False
    research_endpoint: str | None = None
    setting_names: Mapping[str, str] = field(default_factory=dict, repr=False, compare=False)

    def name(self, setting: str) -> str:
        """The setting's TOML name, with the environment variable that supplied it."""
        return self.setting_names.get(setting, _TOML_NAMES[setting])


_INSTALL_ADAPTERS = ("codex", "opencode", "claude-code", "pi")
_ADAPTERS = ("fixture", *_INSTALL_ADAPTERS)
# Adapters that take a user-supplied credential file.
_CREDENTIAL_ADAPTERS = ("codex", "opencode", "claude-code", "pi")
_SECTIONS = {
    "paths": {"task_source", "output_dir"},
    "run": {"adapter"},
    "install": set(_INSTALL_ADAPTERS),
    "credentials": set(_CREDENTIAL_ADAPTERS),
    "research": {"enabled", "endpoint"},
}


def _install_setting(adapter: str) -> str:
    return f"install_{adapter.replace('-', '_')}"


def _credential_setting(adapter: str) -> str:
    return f"credentials_{adapter.replace('-', '_')}"


# Each loader setting's TOML name and environment variable; explicit overrides use
# the loader setting names.
_TOML_NAMES = {
    "task_source": "paths.task_source",
    "output_dir": "paths.output_dir",
    "adapter": "run.adapter",
    "research_enabled": "research.enabled",
    "research_endpoint": "research.endpoint",
    **{_install_setting(adapter): f"install.{adapter}" for adapter in _INSTALL_ADAPTERS},
    **{_credential_setting(adapter): f"credentials.{adapter}"
       for adapter in _CREDENTIAL_ADAPTERS},
}
_ENVIRONMENT = {
    "task_source": "AHE_TASK_SOURCE",
    "output_dir": "AHE_OUTPUT_DIR",
    "adapter": "AHE_ADAPTER",
    "research_enabled": "AHE_RESEARCH_ENABLED",
    "research_endpoint": "AHE_RESEARCH_ENDPOINT",
    **{_install_setting(adapter): f"AHE_{adapter.upper().replace('-', '_')}_BIN"
       for adapter in _INSTALL_ADAPTERS},
    **{_credential_setting(adapter): f"AHE_{adapter.upper().replace('-', '_')}_CREDENTIALS"
       for adapter in _CREDENTIAL_ADAPTERS},
}


def load_config(
    path: Path,
    *,
    environ: Mapping[str, str] | None = None,
    overrides: Mapping[str, object] | None = None,
) -> PortableConfig:
    """Load checkout settings from TOML; paths are relative to that file."""
    config_path = Path(path)
    base = config_path.parent
    values = _file_values(config_path)
    environment = os.environ if environ is None else environ
    explicit = overrides or {}
    if set(explicit) - set(values):
        raise ConfigError("overrides contain unsupported settings")
    # Errors name the setting and, when the environment supplied it, its variable.
    names = dict(_TOML_NAMES)
    for setting, variable in _ENVIRONMENT.items():
        text = environment.get(variable, "")
        if not text or setting in explicit:
            continue  # an empty variable is unset; an explicit override wins
        names[setting] = f"{_TOML_NAMES[setting]} (from {variable})"
        if setting == "research_enabled":
            if text.lower() not in {"true", "false"}:
                raise ConfigError(f"{names[setting]} must be true or false")
            values[setting] = text.lower() == "true"
        else:
            values[setting] = text
    values.update(explicit)

    name = names["task_source"]
    with _unusable_path(name):
        task_source = _path(base, name, values["task_source"]).resolve()
        if not task_source.is_dir():
            raise ConfigError(f"{name} must name an existing directory")
    name = names["output_dir"]
    with _unusable_path(name):
        raw_output = _path(base, name, values["output_dir"])
        try:
            check_output_directory(raw_output)
        except UnsafeArtifactError:
            raise ConfigError(
                f"{name} must be a directory private to the current user, not a symlink"
            ) from None
        output_dir = raw_output.resolve()
    if values["adapter"] not in _ADAPTERS:
        raise ConfigError(f"{names['adapter']} must be one of: {', '.join(_ADAPTERS)}")
    install_paths = {}
    for adapter in _INSTALL_ADAPTERS:
        value = values[_install_setting(adapter)]
        if value is None:
            continue
        name = names[_install_setting(adapter)]
        with _unusable_path(name):
            binary = _path(base, name, value).resolve()
            if not binary.is_file() or not os.access(binary, os.X_OK):
                raise ConfigError(f"{name} must name an executable file")
        install_paths[adapter] = binary
    credential_paths = {}
    for adapter in _CREDENTIAL_ADAPTERS:
        value = values[_credential_setting(adapter)]
        if value is None:
            continue
        name = names[_credential_setting(adapter)]
        with _unusable_path(name):
            credential = _path(base, name, value).resolve()
            status = credential.stat()
            if (not stat.S_ISREG(status.st_mode)
                    or status.st_mode & (stat.S_IRWXG | stat.S_IRWXO)):
                raise ConfigError(
                    f"{name} must name a file private to the current user")
        credential_paths[adapter] = credential
    enabled = values["research_enabled"]
    if not isinstance(enabled, bool):
        raise ConfigError(f"{names['research_enabled']} must be true or false")
    endpoint = values["research_endpoint"]
    if enabled and endpoint is None:
        raise ConfigError(
            f"research.endpoint is required when {names['research_enabled']} is true"
        )
    if endpoint is not None and not _is_plain_https_url(endpoint):
        raise ConfigError(
            f"{names['research_endpoint']} must be an HTTPS URL without credentials, "
            "query, or fragment"
        )
    return PortableConfig(task_source=task_source, output_dir=output_dir,
                          adapter=values["adapter"], install_paths=install_paths,
                          credential_paths=credential_paths,
                          research_enabled=enabled, research_endpoint=endpoint,
                          setting_names=names)


def _file_values(config_path: Path) -> dict[str, object]:
    """Read the TOML file into loader settings, rejecting unknown sections and keys."""
    try:
        text = config_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError, ValueError):
        raise ConfigError("configuration file could not be read") from None
    try:
        document = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        raise ConfigError("configuration file is not valid TOML") from None
    if set(document) - set(_SECTIONS):
        raise ConfigError("configuration contains unsupported sections")
    for section, allowed in _SECTIONS.items():
        content = document.get(section, {})
        if not isinstance(content, dict) or set(content) - allowed:
            raise ConfigError(f"{section} contains unsupported settings")
    paths = document.get("paths", {})
    research = document.get("research", {})
    install = document.get("install", {})
    credentials = document.get("credentials", {})
    values: dict[str, object] = {
        "task_source": paths.get("task_source"),
        "output_dir": paths.get("output_dir"),
        "adapter": document.get("run", {}).get("adapter", "fixture"),
        "research_enabled": research.get("enabled", False),
        "research_endpoint": research.get("endpoint"),
    }
    for adapter in _INSTALL_ADAPTERS:
        values[_install_setting(adapter)] = install.get(adapter)
    for adapter in _CREDENTIAL_ADAPTERS:
        values[_credential_setting(adapter)] = credentials.get(adapter)
    return values


def _path(base: Path, setting: str, value: object) -> Path:
    if value is None:
        raise ConfigError(f"{setting} is required")
    if isinstance(value, os.PathLike):
        value = os.fspath(value)
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{setting} must be a nonempty path")
    return base / value


@contextmanager
def _unusable_path(setting: str) -> Iterator[None]:
    """Report an operating-system path failure by setting, never by path."""
    try:
        yield
    except ConfigError:
        raise
    except (OSError, ValueError, RuntimeError):  # 3.12 resolve() raises RuntimeError on a loop
        raise ConfigError(f"{setting} is not a usable path") from None


def _is_plain_https_url(endpoint: object) -> bool:
    if not isinstance(endpoint, str) or any(
        c.isspace() or not c.isprintable() for c in endpoint
    ):
        return False
    try:
        url = urlsplit(endpoint)
        url.port  # reject malformed numeric ports
    except ValueError:
        return False
    return (url.scheme == "https" and bool(url.hostname)
            and url.username is None and url.password is None
            and url.query == "" and url.fragment == "")
