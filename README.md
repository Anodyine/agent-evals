# Agent Harness Evaluations: public source edition

This is a curated source edition of a private evaluation harness. The
`SOURCE_REVISION` file identifies the original private extraction input.
The edition develops through reviewed incremental changes after its own fresh
root; it does not reproduce the private repository's commits or branches.
See [maintaining and reviewing the edition](docs/publication.md) for provenance,
porting, content and history audits, and the publication gate.

The included toy demonstrates the central evaluation seam: run a native
process against a disposable workspace, then score its output with trusted
behavioral checks outside the candidate's test suite. Its "agent" is a fixed
local fixture. The toy makes no model or provider calls and its scores are **not**
comparative benchmark results.

## Quickstart: public evaluation

Clone this repository using its clone URL, then run these commands from the
checkout root. Requires Python 3.12+, Git and [uv](https://docs.astral.sh/uv/).
The fixture needs no account, paid credentials, Docker, or provider network:

<!-- doc-check: quickstart expect='"arm_id": "fixture"' expect='"status": "passed"' expect='"score": 1' -->
```sh
uv sync --locked
cp config.example.toml config.toml
uv run --locked python -m agent_harness_evals.tasks preflight --config config.toml
uv run --locked python -m agent_harness_evals.tasks run parse-duration-v1 .ahe-results/attempts --config config.toml
```

Expected: preflight prints fixture identity JSON; the run prints primary status
`passed`, score `1`, and paths to independently scored result and trace files.
Dependency installation needs internet access on an uncached machine. For a
repeatable clean-checkout check that validates the saved schemas and replays
the candidate with the trusted verifier, see the
[publication gate](docs/publication.md#final-release-gate).

For one live evaluation, follow [Codex installation and sign-in](#run-a-codex-attempt)
below, then use the same commands with `AHE_ADAPTER=codex` and
`AHE_CODEX_CREDENTIALS` exported as shown there. No source edits are needed.
The other arms use the same preflight/run commands after their linked setup:

| Arm and setup | Pinned CLI | Credential environment variable (file path only) | Live prerequisites |
| --- | --- | --- | --- |
| [Codex](#run-a-codex-attempt) | 0.144.0 | `AHE_CODEX_CREDENTIALS`: private `auth.json` from ChatGPT login | ChatGPT account with model access and available quota; provider internet |
| [OpenCode](#run-an-opencode-attempt) | 1.18.28 | `AHE_OPENCODE_CREDENTIALS`: private `auth.json` from OpenCode ChatGPT login | Linux, bubblewrap, ChatGPT model access/quota; provider internet |
| [Claude Code](#run-a-claude-code-attempt) | 2.1.292 | `AHE_CLAUDE_CODE_CREDENTIALS`: private `.credentials.json` from subscription login | Linux, bubblewrap, Claude subscription with inference access/quota; provider internet |
| [Pi](#run-a-pi-attempt) | 0.85.0 | `AHE_PI_CREDENTIALS`: private `auth.json` with only `openai-codex` OAuth | Linux, bubblewrap, Node ≥22.19, ChatGPT Plus/Pro model access/quota; provider internet |

Native runs consume your account's quota and may incur charges under its plan;
there is no harness cost estimate or spending cap. Install/login also need internet.
API keys are not supported by these arms. Keep credentials outside the checkout,
mode 0600; environment settings contain paths, never token values.

Preflight checks Git, the effective public task source, configuration, and the
selected native tool's pinned version and credential. It makes no provider call
and writes no attempt artifacts. The public source defaults to bundled `tasks/`;
use global `--source` before `preflight` or `run` to select another public source.
`paths.task_source` is separately checked as an existing directory for the toy;
it does not select the attempt CLI's source. Failures exit 2 with requirement
names and omit credential values and supplied paths. Success reports only arm
identity. Preflight cannot establish provider reachability, remaining quota or
live model access; a live run can still fail authentication or transport.
Adapter contract tests use stand-ins. The
[live acceptance check](docs/publication.md#qualify-codex-live) records a
provider-backed attempt and independently replays its candidate. See
[output contracts and containment
limits](docs/attempt-output.md), including credential redaction and the fact
that native sandboxes do not confine reads.

## Run the toy

Requires Python 3.12 or newer. From a clean checkout:

<!-- doc-check: toy expect='"score": 1' expect='"score": 0' -->
```sh
python -m toy_harness.run --submission correct
python -m toy_harness.run --submission unchanged
```

The JSON results have scores 1 and 0, respectively. `native_process_exit: 0`
records the local fixture process exit, while `verifier` records independent
behavioral checks. Candidate edits to the visible tests cannot change those
trusted cases.

## Configure a checkout

The provider-free toy can also use user-owned paths without editing source:

<!-- doc-check: configure expect='"submission": "correct"' expect='"score": 1' -->
```sh
cp config.example.toml config.toml
python -m toy_harness.run --config config.toml --submission correct
```

This reads `toy_task/seed` and writes `.ahe-results/toy-result.json` in a
private output directory. The example uses the `fixture` adapter and disabled
research, so it needs no credentials or private services. `config.toml` and
`.ahe-results/` are ignored by Git.

The configuration loader accepts the following settings:

| TOML setting | Environment override | Meaning and default |
| --- | --- | --- |
| `paths.task_source` | `AHE_TASK_SOURCE` | Required existing task directory |
| `paths.output_dir` | `AHE_OUTPUT_DIR` | Required output directory, created private (mode 0700) with any missing parents on first write; an existing output directory must not be a symlink or be accessible by group or others |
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
`--config` (see [Run a Codex attempt](#run-a-codex-attempt),
[Run an OpenCode attempt](#run-an-opencode-attempt),
[Run a Claude Code attempt](#run-a-claude-code-attempt), and
[Run a Pi attempt](#run-a-pi-attempt)). Optional research is available through the explicit Python interface described
below. Native attempts do not expose research tools.

An optional Inspect AI version of the same task is in
`inspect_tasks/toy/task.py`. It requires Inspect AI 0.3.261 and Docker; the
standard library toy above requires neither.

## Stage and verify a public task

The `tasks/` directory is a public task source with one task,
`parse-duration-v1`. Its trusted tests are kept apart from the files an agent
sees. These commands need Python 3.12 and Git, and no private archive:

<!-- doc-check: stage-and-verify expect='Parse compact duration strings' expect='"base_commit"' expect='"passed": true' expect='"passed": false' -->
```sh
python -m agent_harness_evals.tasks list
python -m agent_harness_evals.tasks stage parse-duration-v1 .ahe-workspaces/parse-duration-v1
python -m agent_harness_evals.tasks verify parse-duration-v1 fixtures/public-tasks/parse-duration-v1/correct.patch
python -m agent_harness_evals.tasks verify parse-duration-v1 fixtures/public-tasks/parse-duration-v1/visible-tests-only.patch
```

`list` prints the task's ID, license, and title. `stage` creates a Git
workspace holding only the agent's files at a fixed base commit, and prints
JSON with that `base_commit` and the `workspace` path. The agent's statement
is `tasks/parse-duration-v1/prompt.md`. The two `verify` commands score a
correct candidate patch (`"passed": true`) and one that weakens the visible
tests but leaves the bug (`"passed": false`). To score your own edits to the
staged workspace:

<!-- doc-check: score-your-edit expect='"task_id": "parse-duration-v1"' -->
```sh
git -C .ahe-workspaces/parse-duration-v1 add --all
git -C .ahe-workspaces/parse-duration-v1 diff --cached --binary HEAD > candidate.patch
python -m agent_harness_evals.tasks verify parse-duration-v1 candidate.patch
```

`.ahe-workspaces/` and `candidate.patch` are ignored by Git. See
[tasks/README.md](tasks/README.md) for the task format, the verifier's
contract and limits, and the task's license and provenance.

## Run a fixture attempt

An attempt takes a task through the whole path a native agent will: stage,
native process, capture of the agent's patch, the trusted verifier, and a
result record. The edition's native agent is a provider-free fixture process
that applies a fixed patch or fails in a scripted way. The runner validates
its output against the published schemas, so it needs the locked environment:

<!-- doc-check: fixture-attempt expect='"failures": []' expect='"status": "passed"' -->
```sh
uv sync --locked
uv run --locked python -m agent_harness_evals.tasks run parse-duration-v1 .ahe-results/attempts --fixture correct
```

It prints a summary with a passed primary outcome and no failures, and writes
the result, trace, lifecycle evidence, verifier report, and candidate under
`.ahe-results/attempts/<trial-id>/`. Other fixture behaviors weaken only the
visible tests, leave the task unchanged, or end in a transport or agent
failure. An attempt is operational qualification, not a
comparative benchmark result. See
[attempt output and failure taxonomy](docs/attempt-output.md) for the output
contract, the failure classes, and the runner's limits.

## Run a Codex attempt

The Codex adapter runs OpenAI's Codex CLI as the native agent, through the
same stage, capture, and trusted verifier as the fixture. Its arm is the
private harness's Codex profile, `codex-gpt-5.6-sol`: Codex 0.144.0 with model
`gpt-5.6-sol` at `high` reasoning, signed in with a ChatGPT account. A run
calls OpenAI with your account and uses its quota. The edition's tests drive
the adapter with a stand-in for `codex` and never call a provider. An attempt
is operational qualification, not a comparative benchmark result.

Codex runs on your host as you. The adapter has Codex's own sandbox confine
the commands Codex runs to writing the workspace, without network access, but
those commands can still read whatever you can, including this checkout's
trusted tests. Run the edition in a container, virtual machine, or separate
account when that matters; see
[the runner's limits](docs/attempt-output.md#limits).

Install the pinned Codex from the official `@openai/codex` npm package (this
needs Node.js and npm), into its own prefix so it leaves any other Codex alone:

```sh
npm install --prefix "$HOME/.ahe-codex-cli" @openai/codex@0.144.0
export AHE_CODEX_BIN="$HOME/.ahe-codex-cli/node_modules/.bin/codex"
"$AHE_CODEX_BIN" --version
```

The last command prints `codex-cli 0.144.0`, the version preflight requires.
The same release is on
[Codex's GitHub releases](https://github.com/openai/codex/releases).
Without `install.codex` or `AHE_CODEX_BIN`, the adapter uses the `codex` on
your search path.

Sign in once into a Codex home kept for this edition, apart from your own
Codex settings. `codex login` opens a browser for the ChatGPT sign-in; add
`--device-auth` on a host without one:

```sh
mkdir -p -m 700 "$HOME/.ahe-codex"
CODEX_HOME="$HOME/.ahe-codex" "$AHE_CODEX_BIN" login -c cli_auth_credentials_store=file
export AHE_CODEX_CREDENTIALS="$HOME/.ahe-codex/auth.json"
```

This writes your sign-in tokens to `$HOME/.ahe-codex/auth.json`; nothing in
the checkout holds a credential. Only a ChatGPT sign-in is accepted: an API
key would reach a different endpoint than the arm records. Then select the
arm, check it, and run it:

```sh
cp config.example.toml config.toml
export AHE_ADAPTER=codex AHE_OUTPUT_DIR=.ahe-results/attempts
uv sync --locked
uv run --locked python -m agent_harness_evals.tasks preflight --config config.toml
uv run --locked python -m agent_harness_evals.tasks run parse-duration-v1 .ahe-results/attempts --config config.toml
```

`preflight` prints the arm's ID, harness, and version once
`codex --version` reports 0.144.0 and the credential is a ChatGPT sign-in; it
calls no provider. `run` preflights the same way, then prints the attempt
summary. Instead of the environment variables, `config.toml` can set
`run.adapter`, `install.codex`, and `credentials.codex`. With `--config`, the
task source and the output directory remain the command's own arguments.
The configuration's `paths.output_dir` is still checked, and must be private:
`AHE_OUTPUT_DIR` points it at the attempt directory, which the runner creates
private, so a `.ahe-results` made readable to others outside the runner does
not stop the run. See
[the Codex adapter](docs/attempt-output.md#codex-adapter) for what an attempt
records.

## Run an OpenCode attempt

The OpenCode adapter runs the OpenCode CLI as the native agent, through the
same stage, capture, and trusted verifier as the fixture. Its arm is the
private harness's OpenCode profile, `opencode-gpt-5.6-sol`: OpenCode 1.18.28
with model `gpt-5.6-sol` at `high` reasoning, signed in with a ChatGPT account
through OpenCode's own sign-in. A run calls OpenAI with your account and uses
its quota. The edition's tests drive the adapter with a stand-in for
`opencode` and never call a provider. An attempt is operational
qualification, not a comparative benchmark result.

OpenCode runs on your host as you and has no sandbox of its own, so the
adapter runs it in [bubblewrap](https://github.com/containers/bubblewrap),
which works on Linux only. There OpenCode and every command it runs can write
only the workspace, the attempt's private home, and a fresh `/tmp`, and the
services listening under `/run`, such as your session's bus on most hosts,
are hidden from them. They can still read whatever you can, including this
checkout's trusted tests and your SSH keys, and they share your network, which
OpenCode needs to reach the provider. So a service that acts as you and that
they can still reach, such as an SSH server on this host, an X server, or a
socket outside `/run`, can run a command for them outside the sandbox, where
neither its write limit nor the deadline applies. Run the edition in a
container, virtual machine, or separate account when that matters; see
[the runner's limits](docs/attempt-output.md#limits).

Install bubblewrap from your distribution (the package is usually named
`bubblewrap`); it needs unprivileged user namespaces, which most distributions
allow. Then install the pinned OpenCode from the official `opencode-ai` npm
package (this needs Node.js and npm), into its own prefix so it leaves any
other OpenCode alone:

```sh
bwrap --version
npm install --prefix "$HOME/.ahe-opencode-cli" opencode-ai@1.18.28
export AHE_OPENCODE_BIN="$HOME/.ahe-opencode-cli/node_modules/.bin/opencode"
"$AHE_OPENCODE_BIN" --version
```

The last command prints `1.18.28`, the version preflight requires. The
package's install script puts the native binary for your platform in place,
so install without `--ignore-scripts`. Without `install.opencode` or
`AHE_OPENCODE_BIN`, the adapter uses the `opencode` on your search path; it
always uses the `bwrap` on your search path.

Sign in once into a data directory kept for this edition, apart from your own
OpenCode settings. The browser method opens a browser for the ChatGPT
sign-in; use `--method "ChatGPT Pro/Plus (headless)"` on a host without one:

```sh
mkdir -p -m 700 "$HOME/.ahe-opencode"
XDG_DATA_HOME="$HOME/.ahe-opencode" "$AHE_OPENCODE_BIN" auth login --provider openai --method "ChatGPT Pro/Plus (browser)"
export AHE_OPENCODE_CREDENTIALS="$HOME/.ahe-opencode/opencode/auth.json"
```

This writes your sign-in tokens to `$HOME/.ahe-opencode/opencode/auth.json`;
nothing in the checkout holds a credential. Only a ChatGPT sign-in for
`openai` is accepted, and its access token must not have expired. An attempt
gets a copy of the sign-in without its refresh token: OpenCode replaces the
refresh token when it uses it, which would stop your own copy from signing
in. When preflight reports an expired sign-in, run the sign-in again; an
access token that expires during an attempt is recorded as an authentication
failure. Then select the arm, check it, and run it:

```sh
cp config.example.toml config.toml
export AHE_ADAPTER=opencode AHE_OUTPUT_DIR=.ahe-results/attempts
uv sync --locked
uv run --locked python -m agent_harness_evals.tasks preflight --config config.toml
uv run --locked python -m agent_harness_evals.tasks run parse-duration-v1 .ahe-results/attempts --config config.toml
```

`preflight` prints the arm's ID, harness, and version once `opencode
--version`, run in its sandbox, reports 1.18.28 and the credential is an
unexpired ChatGPT sign-in; it calls no provider. `run` preflights the same
way, then prints the attempt summary. Instead of the environment variables,
`config.toml` can set `run.adapter`, `install.opencode`, and
`credentials.opencode`; the output directory works as described for Codex
above. See [the OpenCode adapter](docs/attempt-output.md#opencode-adapter) for
what an attempt records.

## Run a Claude Code attempt

The Claude Code adapter runs Anthropic's Claude Code CLI as the native agent,
through the same stage, capture, and trusted verifier as the fixture. Its arm
is the private harness's Claude Code arm, `claude-code-claude-opus-5-5`:
Claude Code 2.1.292 with model `claude-opus-5-5` at `high` effort, signed in
with a Claude subscription through Claude Code's own sign-in, and without the
private arm's research tools. A run calls Anthropic with your account and uses
your subscription's limits; whether the model is available depends on your
plan. The edition's tests drive the adapter with a stand-in for `claude` and
never call a provider. An attempt is operational qualification, not a
comparative benchmark result.

Claude Code runs on your host as you. Its own sandbox would confine only the
shell commands it runs, not its file edits, so the adapter runs all of Claude
Code in the same [bubblewrap](https://github.com/containers/bubblewrap)
sandbox as OpenCode, which works on Linux only. It confines Claude Code as it
confines OpenCode: Claude Code and every command it runs can write only the
workspace, the attempt's private home, and a fresh `/tmp`, and the services
under `/run` are hidden from them. They can still read whatever you can and
share your network, so a service that acts as you and that they can still
reach can run a command for them outside the sandbox; see
[Run an OpenCode attempt](#run-an-opencode-attempt) and
[the runner's limits](docs/attempt-output.md#limits).

Install bubblewrap as described for OpenCode. Then install the pinned Claude
Code from the official `@anthropic-ai/claude-code` npm package (this needs
Node.js and npm), into its own prefix so it leaves any other Claude Code
alone:

```sh
bwrap --version
npm install --prefix "$HOME/.ahe-claude-cli" @anthropic-ai/claude-code@2.1.292
export AHE_CLAUDE_CODE_BIN="$HOME/.ahe-claude-cli/node_modules/.bin/claude"
"$AHE_CLAUDE_CODE_BIN" --version
```

The last command prints `2.1.292 (Claude Code)`, the version preflight
requires. The package's install script puts the native binary for your
platform in place, so install without `--ignore-scripts`. Without
`install.claude-code` or `AHE_CLAUDE_CODE_BIN`, the adapter uses the `claude`
on your search path; it always uses the `bwrap` on your search path.

Sign in once into a configuration directory kept for this edition, apart from
your own Claude Code settings. `auth login` opens a browser for the Claude
subscription sign-in:

```sh
mkdir -p -m 700 "$HOME/.ahe-claude"
CLAUDE_CONFIG_DIR="$HOME/.ahe-claude" "$AHE_CLAUDE_CODE_BIN" auth login
export AHE_CLAUDE_CODE_CREDENTIALS="$HOME/.ahe-claude/.credentials.json"
```

On Linux this writes your sign-in tokens to
`$HOME/.ahe-claude/.credentials.json`; nothing in the checkout holds a
credential. Only a Claude subscription sign-in with the inference scope is
accepted, not an Anthropic Console sign-in or an API key, and its access token
must not have expired. An attempt gets a copy of the sign-in without its
refresh token, as the private arm leases it, so an attempt can neither mint
new tokens nor rotate the one your own copy relies on. When preflight reports
an expired sign-in, run the sign-in again; an access token that expires during
an attempt is recorded as an authentication failure. Then select the arm,
check it, and run it:

```sh
cp config.example.toml config.toml
export AHE_ADAPTER=claude-code AHE_OUTPUT_DIR=.ahe-results/attempts
uv sync --locked
uv run --locked python -m agent_harness_evals.tasks preflight --config config.toml
uv run --locked python -m agent_harness_evals.tasks run parse-duration-v1 .ahe-results/attempts --config config.toml
```

`preflight` prints the arm's ID, harness, and version once `claude --version`,
run in its sandbox, reports 2.1.292 and the credential is an unexpired
subscription sign-in; it calls no provider. `run` preflights the same way,
then prints the attempt summary. Instead of the environment variables,
`config.toml` can set `run.adapter`, `install.claude-code`, and
`credentials.claude-code`; the output directory works as described for Codex
above. See [the Claude Code adapter](docs/attempt-output.md#claude-code-adapter)
for what an attempt records.

## Run a Pi attempt

The Pi adapter runs the Pi coding agent CLI as the native agent, through the
same stage, capture, and trusted verifier as the fixture. Its arm is the
private harness's standard Pi arm, `pi-standard`: Pi 0.85.0 with model
`gpt-5.6-sol` at `high` thinking, signed in with a ChatGPT account through
Pi's own sign-in, and without the private arm's research tools. A run calls
OpenAI with your account and uses its quota; Pi's ChatGPT sign-in needs a
ChatGPT Plus or Pro subscription. The edition's tests drive the adapter with
a stand-in for `pi` and never call a provider. An attempt is operational
qualification, not a comparative benchmark result.

Pi runs on your host as you and has no sandbox of its own, so the adapter
runs it in the same [bubblewrap](https://github.com/containers/bubblewrap)
sandbox as OpenCode and Claude Code, which works on Linux only. It confines
Pi as it confines them: Pi and every command it runs can write only the
workspace, the attempt's private home, and a fresh `/tmp`, and the services
under `/run` are hidden from them. They can still read whatever you can and
share your network, so a service that acts as you and that they can still
reach can run a command for them outside the sandbox; see
[Run an OpenCode attempt](#run-an-opencode-attempt) and
[the runner's limits](docs/attempt-output.md#limits).

Install bubblewrap as described for OpenCode. Pi 0.85.0 needs Node.js 22.19
or newer, and its `pi` command runs the `node` on your search path. Install
the pinned Pi from the official `@earendil-works/pi-coding-agent` npm package
into its own prefix, so it leaves any other Pi alone:

```sh
bwrap --version
node --version
npm install --prefix "$HOME/.ahe-pi-cli" @earendil-works/pi-coding-agent@0.85.0
export AHE_PI_BIN="$HOME/.ahe-pi-cli/node_modules/.bin/pi"
"$AHE_PI_BIN" --version
```

The last command prints `0.85.0`, the version preflight requires. Without
`install.pi` or `AHE_PI_BIN`, the adapter uses the `pi` on your search path;
it always uses the `bwrap` on your search path.

Sign in once into a Pi directory kept for this edition, apart from your own
Pi settings. Pi signs in from its interactive mode: start it, enter `/login`,
choose ChatGPT Plus/Pro (Codex), and finish the sign-in in your browser. On a
host without a browser, paste the final redirect URL into Pi's prompt instead.
Then enter `/quit`:

```sh
mkdir -p -m 700 "$HOME/.ahe-pi"
PI_CODING_AGENT_DIR="$HOME/.ahe-pi" "$AHE_PI_BIN"
export AHE_PI_CREDENTIALS="$HOME/.ahe-pi/auth.json"
```

This writes your sign-in tokens to `$HOME/.ahe-pi/auth.json`; nothing in the
checkout holds a credential. The file must hold the ChatGPT sign-in for
`openai-codex` alone, since Pi would use any other sign-in it found there, so
sign in to nothing else in that directory. Its access token must not have
expired. An attempt gets a copy of the sign-in without its refresh token: Pi
replaces the refresh token when it uses it, which would stop your own copy
from signing in. When preflight reports an expired sign-in, sign in again; an
access token that expires during an attempt is recorded as an authentication
failure. Then select the arm, check it, and run it:

```sh
cp config.example.toml config.toml
export AHE_ADAPTER=pi AHE_OUTPUT_DIR=.ahe-results/attempts
uv sync --locked
uv run --locked python -m agent_harness_evals.tasks preflight --config config.toml
uv run --locked python -m agent_harness_evals.tasks run parse-duration-v1 .ahe-results/attempts --config config.toml
```

`preflight` prints the arm's ID, harness, and version once `pi --version`,
run in its sandbox, reports 0.85.0 and the credential is an unexpired ChatGPT
sign-in; it calls no provider. `run` preflights the same way, then prints the
attempt summary. Instead of the environment variables, `config.toml` can set
`run.adapter`, `install.pi`, and `credentials.pi`; the output directory works
as described for Codex above. See [the Pi adapter](docs/attempt-output.md#pi-adapter)
for what an attempt records, including why the adapter runs Pi in its JSON
event mode where the private arm uses RPC mode.

## What this edition contains

Read the [technical case study](docs/case-study.md) for the engineering rationale,
verification boundary, and current publication status.

See [architecture and coverage](docs/architecture-and-coverage.md) for the
current public components, planned additions, and explicit limits.

- A synthetic task and deterministic provider free execution and verification.
- A public task source with one owner-written task, `parse-duration-v1`, and
  a trusted verifier that scores a candidate patch against hidden tests,
  with the candidate's code contained in a separate process.
- An attempt runner that takes a public task through a native process,
  patch capture, and the trusted verifier to a schema-validated result and
  trace, with a provider-free fixture agent and a published failure taxonomy.
- A Codex native adapter with a pinned version probe, a user-supplied
  ChatGPT sign-in, Codex's own command sandbox, and contract tests driven by
  a deterministic stand-in for the `codex` executable.
- An OpenCode native adapter with a pinned version probe, a user-supplied
  ChatGPT sign-in, a bubblewrap sandbox, and contract tests driven by a
  deterministic stand-in for the `opencode` executable.
- A Claude Code native adapter with a pinned version probe, a user-supplied
  Claude subscription sign-in, the same bubblewrap sandbox, and contract tests
  driven by a deterministic stand-in for the `claude` executable.
- A Pi native adapter with a pinned version probe, a user-supplied ChatGPT
  sign-in, the same bubblewrap sandbox, and contract tests driven by a
  deterministic stand-in for the `pi` executable.
- Selected production source for native process recovery, evidence redaction,
  conformance normalization and task outcome records, with focused tests and
  JSON schemas. These modules are source examples from the private harness;
  the private benchmark's provider routes and host setup are not present.
- The source patch for an experimental Codex/Muse runtime, with separate
  Apache 2.0 attribution. It does not include a built Codex binary.
- A Stage A task index containing public repository IDs, pinned revisions and
  upstream license identifiers only. It contains no task text, patches,
  hidden tests, validation commands or per-arm results.

The full benchmark's private task archive, run evidence, host configuration,
credentials and comparative results are outside this edition. The task index
is provenance for the selected public upstream work, not a runnable benchmark
corpus. No complete comparative Stage A result is claimed here.

## Inspect and focused checks

Use the locked environment to run the module tests. Linux with working
bubblewrap enables the native sandbox checks.

```sh
uv sync --locked
uv run --locked pytest -q tests
```

The optional Inspect form runs the same trusted cases in Docker. Use
`python -m toy_harness.run` for the standard-library version. To run the
Inspect form:

```sh
uv run --locked python -c 'from inspect_ai import eval as inspect_eval; from inspect_tasks.toy.task import provider_free_toy; logs = inspect_eval(provider_free_toy("correct"), model="mockllm/model", display="none"); print(logs[0].status, logs[0].samples[0].scores["independent_verifier"].value)'
```

The expected final line is `success 1`. Docker may download the public Python
image on a new host.

## License

The owner-written material in this edition is MIT licensed, Copyright (c) 2026
Kyle Merritt. See [LICENSE](LICENSE) and
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for the upstream patch and
referenced repositories. These notices do not license third party material
under MIT.

## Optional research

Research is disabled by default. All four native adapters and the public task
run without research packages, redirects, credentials, or network services beyond
the native provider itself. `research.enabled = true` is rejected by the attempt
CLI: it cannot wire research tools into native products. The endpoint setting is
validated configuration only; it does not initiate HTTP requests.

The edition-authored `agent_harness_evals.research.Research` protocol exposes
`search(query: str) -> ResearchResult`. Results have status `ok` with nonempty
text, `unavailable` when no document exists, or `failed` for provider failure.
Unsuccessful results carry no text. A deterministic provider-free example:

<!-- doc-check: research-fixture expect="status='ok'" -->
```sh
uv run --locked python -c 'from agent_harness_evals.research import FixtureResearch; print(FixtureResearch().search("duration syntax"))'
```

Expected: an `ok` result describing duration units. An unknown query returns
`unavailable`. These fixture documents are synthetic and are not search results
or comparative benchmark evidence.

Python callers enable their own implementation with
`research_for(enabled=True, adapter_factory=...)`. Disabled calls never construct
that factory. With no factory, enabled research returns unavailable. Factory
setup errors propagate to the caller. Research text is untrusted input; callers
must decide how to expose it and must not put secrets in queries or results.

`agent_harness_evals.relayview_adapter.RelayViewAdapter` is an optional explicit
bridge accepting a caller-supplied `Callable[[str], str | None]`. It maps text to
success, `None` to unavailable, and exceptions or malformed responses to failed,
without copying exception details. The caller must supply a legally obtained
client, service access, authentication, request timeouts, redirect restrictions,
and response extraction. This repository includes no RelayView SDK, unreleased
tarball, service, private redirect, or credentials, and claims no compatibility
with an unreleased wire protocol. No automatic loading or endpoint discovery
occurs. The fixture and bridge exercise the public boundary without those assets.
