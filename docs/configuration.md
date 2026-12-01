# Configuration and preflight reference

Copy `config.example.toml` to `config.toml` for local settings; both the
quickstart and the live agents use it. Every setting can also come from an
environment variable, so no source edits are needed.

## Settings

The configuration loader accepts the following settings:

| TOML setting | Environment override | Meaning and default |
| --- | --- | --- |
| `paths.task_source` | `AHE_TASK_SOURCE` | Required existing task directory. Only the toy reads it, but `preflight`, `run --config` and the toy all check it |
| `paths.output_dir` | `AHE_OUTPUT_DIR` | The toy's output directory; an attempt writes to the directory given as the `run` command's last argument instead, but `preflight`, `run --config` and the toy all check this one. Required; created private (mode 0700) with any missing parents on first write. If it already exists it must not be a symlink or be accessible by group or others |
| `run.adapter` | `AHE_ADAPTER` | `fixture` by default; `codex` selects the Codex arm, `opencode` the OpenCode arm, `claude-code` the Claude Code arm, and `pi` the Pi arm for the attempt runner |
| `install.codex` | `AHE_CODEX_BIN` | Optional executable path |
| `install.opencode` | `AHE_OPENCODE_BIN` | Optional executable path |
| `install.claude-code` | `AHE_CLAUDE_CODE_BIN` | Optional executable path |
| `install.pi` | `AHE_PI_BIN` | Optional executable path |
| `credentials.codex` | `AHE_CODEX_CREDENTIALS` | Optional path to a Codex `auth.json`; it must be a regular file that group and others cannot access |
| `credentials.opencode` | `AHE_OPENCODE_CREDENTIALS` | Optional path to an OpenCode `auth.json`; it must be a regular file that group and others cannot access |
| `credentials.claude-code` | `AHE_CLAUDE_CODE_CREDENTIALS` | Optional path to a Claude Code `.credentials.json`; it must be a regular file that group and others cannot access |
| `credentials.pi` | `AHE_PI_CREDENTIALS` | Optional path to a Pi `auth.json`; it must be a regular file that group and others cannot access |
| `research.enabled` | `AHE_RESEARCH_ENABLED` | `false` by default; a TOML boolean, or `true`/`false` in any case from the environment |
| `research.endpoint` | `AHE_RESEARCH_ENDPOINT` | Required when research is enabled: an HTTPS URL without embedded credentials, query, or fragment |

Paths are resolved relative to the TOML file, including paths supplied by
environment variables. An empty environment variable counts as unset. An
application may also pass explicit overrides to `load_config`, keyed
`task_source`, `output_dir`, `adapter`, `research_enabled`,
`research_endpoint`, `install_<adapter>` (such as `install_claude_code`), or
`credentials_<adapter>` (`credentials_codex`, `credentials_opencode`,
`credentials_claude_code`, or `credentials_pi`), with
paths as strings or path objects; precedence is
defaults, TOML, environment, then explicit overrides. An unknown section or
setting is rejected without naming it; an unknown setting's message names its
section.
An invalid value fails with a message
naming its setting, and the environment variable when one supplied the value.
No message echoes a supplied path or URL. Adapter choice, install paths, and
credentials are machine settings, separate from frozen experimental arm and
corpus identity. The toy runner accepts only `fixture`. The attempt runner
reads `run.adapter`, the install paths, and the credentials when given
`--config` (see [Run a live agent](live-agents.md)). Optional research is
available through the explicit Python interface described in
[optional examples](examples.md#optional-research). Native attempts do not
expose research tools.

## What preflight checks

`preflight` checks the setup a run needs, without calling any provider and
without writing attempt files:

- Git is available.
- The task source exists. It is the bundled `tasks/` directory unless you
  pass `--source` before `preflight` or `run`. `paths.task_source` is a
  separate setting, read only by the toy.
- The configuration is valid.
- For a live agent, its CLI reports the pinned version (run inside the
  agent's sandbox where it has one), and its sign-in file is the right kind of
  sign-in. For OpenCode, Claude Code and Pi, its access token must also not
  have expired.

On success it prints only which agent is selected. On failure it exits 2 and
names the requirement that failed. Its messages never include credential
values or the paths you supplied.

Preflight can't tell whether the provider is reachable, whether quota
remains, or whether your account has the model. A live run can still fail
authentication or transport, and the attempt records that as a classified
failure. The adapters' tests use stand-ins for each CLI. The maintainers'
[live acceptance check](publication.md#qualify-codex-live) runs one real,
signed-in attempt and replays its candidate independently. See
[attempt output](attempt-output.md) for what an attempt records, including how
credentials are redacted, and for the limits of the agents' sandboxes, which
don't stop an agent from reading your files.
