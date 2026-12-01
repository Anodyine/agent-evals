# Run a live agent

Each live arm runs a real coding agent's own command-line tool on the public
task, `parse-duration-v1`, through the same staging, patch capture and trusted
verifier as the provider-free fixture in the
[quickstart](../README.md#quickstart). Start with the
[shared flow](../README.md#run-a-live-agent) in the README, then the section for
your agent below.

A live run signs in with your own subscription and uses its quota; it may incur
charges under your plan, and the harness has no cost estimate or spending cap.
API keys are not supported. A scored attempt is operational qualification of
that arm on one task, not a comparative benchmark result.

Things that apply to every arm:

- **Check the install before signing in.** Each section below runs
  `preflight` right after the install, with the agent selected and its CLI
  path set but no sign-in file yet. It exits 2 with
  `… needs credentials.<agent>`, which means the install is good and only the
  sign-in is missing.
- **Run each arm's commands in one shell.** The `export` lines only last for
  that shell. To keep the settings, put them in `config.toml` instead:
  `run.adapter`, `install.<arm>` and `credentials.<arm>` (see the
  [configuration reference](configuration.md)).
- **Results go to a private directory.** The `run` command's last argument,
  `.ahe-results/attempts`, is where the attempt is written. The runner creates
  it readable only by you, and refuses an existing directory others can read.
- Preflight makes no provider call. It can't tell whether the provider is
  reachable, whether quota remains, or whether your account has the model, so a
  live run can still fail authentication or transport. See
  [attempt output](attempt-output.md) for what an attempt records and how
  failures are classified.

## Codex

The Codex adapter runs OpenAI's Codex CLI as the native agent, through the
same stage, capture, and trusted verifier as the fixture. Its arm is the
private harness's Codex profile, `codex-gpt-5.6-sol`: Codex 0.144.0 with model
`gpt-5.6-sol` at `high` reasoning, signed in with a ChatGPT account. A run
calls OpenAI with your account and uses its quota. The edition's tests drive
the adapter with a stand-in for `codex` and never call a provider.

Codex runs on your host as you. The adapter has Codex's own sandbox confine
the commands Codex runs to writing the workspace, without network access, but
those commands can still read whatever you can, including this checkout's
trusted tests. Run the edition in a container, virtual machine, or separate
account when that matters; see
[the runner's limits](attempt-output.md#limits).

Install the pinned Codex from the official `@openai/codex` npm package, into
its own prefix so it leaves any other Codex alone. This needs
[Node.js 22.19 or newer and npm](../README.md#prerequisites). On Ubuntu 23.10
and later it also needs [bubblewrap with the AppArmor profile](../README.md#prerequisites),
because Ubuntu blocks the copy of bubblewrap Codex brings for its sandbox:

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

Check the install before signing in. From your checkout, in the same shell:

```sh
test -e config.toml || cp config.example.toml config.toml
uv sync --locked
AHE_ADAPTER=codex uv run --locked python -m agent_harness_evals.tasks preflight --config config.toml
```

It exits 2 with `a Codex arm needs credentials.codex`:
the install is good, and only the sign-in is missing.

Preflight doesn't start Codex's sandbox, so check it too. This runs one
command inside it, using the Codex home that the sign-in below also uses:

```sh
mkdir -p -m 700 "$HOME/.ahe-codex"
CODEX_HOME="$HOME/.ahe-codex" "$AHE_CODEX_BIN" sandbox -- /bin/true && echo "Codex sandbox works"
```

It prints `Codex sandbox works`. If it prints
`bwrap: loopback: Failed RTM_NEWADDR: Operation not permitted` instead, add
bubblewrap and its AppArmor profile as in
[Prerequisites](../README.md#prerequisites): without them every command Codex
runs fails, and an attempt scores 0 with an empty patch.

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
test -e config.toml || cp config.example.toml config.toml
export AHE_ADAPTER=codex
uv sync --locked
uv run --locked python -m agent_harness_evals.tasks preflight --config config.toml
uv run --locked python -m agent_harness_evals.tasks run parse-duration-v1 .ahe-results/attempts --config config.toml
```

`preflight` prints the arm's ID, harness, and version once
`codex --version` reports 0.144.0 and the credential is a ChatGPT sign-in; it
calls no provider. `run` preflights the same way, then prints the attempt
summary. Instead of the environment variables, `config.toml` can set
`run.adapter`, `install.codex`, and `credentials.codex`. See
[the Codex adapter](attempt-output.md#codex-adapter) for what an attempt
records.

## OpenCode

The OpenCode adapter runs the OpenCode CLI as the native agent, through the
same stage, capture, and trusted verifier as the fixture. Its arm is the
private harness's OpenCode profile, `opencode-gpt-5.6-sol`: OpenCode 1.18.28
with model `gpt-5.6-sol` at `high` reasoning, signed in with a ChatGPT account
through OpenCode's own sign-in. A run calls OpenAI with your account and uses
its quota. The edition's tests drive the adapter with a stand-in for
`opencode` and never call a provider.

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
[the runner's limits](attempt-output.md#limits).

This needs [bubblewrap that can create a sandbox, and Node.js 22.19 or newer
and npm](../README.md#prerequisites). On Ubuntu 23.10 and later, bubblewrap
also needs the AppArmor profile shown there. Then install the pinned OpenCode
from the official `opencode-ai` npm package, into its own prefix so it leaves
any other OpenCode alone:

```sh
bwrap --ro-bind / / --unshare-pid -- true && echo "bubblewrap works"
npm install --prefix "$HOME/.ahe-opencode-cli" opencode-ai@1.18.28
export AHE_OPENCODE_BIN="$HOME/.ahe-opencode-cli/node_modules/.bin/opencode"
"$AHE_OPENCODE_BIN" --version
```

The last command prints `1.18.28`, the version preflight requires. The
package's install script puts the native binary for your platform in place,
so install without `--ignore-scripts`. Without `install.opencode` or
`AHE_OPENCODE_BIN`, the adapter uses the `opencode` on your search path; it
always uses the `bwrap` on your search path.

Check the install before signing in. From your checkout, in the same shell:

```sh
test -e config.toml || cp config.example.toml config.toml
uv sync --locked
AHE_ADAPTER=opencode uv run --locked python -m agent_harness_evals.tasks preflight --config config.toml
```

It exits 2 with `an OpenCode arm needs credentials.opencode`:
the install is good, and only the sign-in is missing.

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
test -e config.toml || cp config.example.toml config.toml
export AHE_ADAPTER=opencode
uv sync --locked
uv run --locked python -m agent_harness_evals.tasks preflight --config config.toml
uv run --locked python -m agent_harness_evals.tasks run parse-duration-v1 .ahe-results/attempts --config config.toml
```

`preflight` prints the arm's ID, harness, and version once `opencode
--version`, run in its sandbox, reports 1.18.28 and the credential is an
unexpired ChatGPT sign-in; it calls no provider. `run` preflights the same
way, then prints the attempt summary. Instead of the environment variables,
`config.toml` can set `run.adapter`, `install.opencode`, and
`credentials.opencode`. See [the OpenCode adapter](attempt-output.md#opencode-adapter) for
what an attempt records.

## Claude Code

The Claude Code adapter runs Anthropic's Claude Code CLI as the native agent,
through the same stage, capture, and trusted verifier as the fixture. Its arm
is the private harness's Claude Code arm, `claude-code-claude-opus-5-5`:
Claude Code 2.1.292 with model `claude-opus-5-5` at `high` effort, signed in
with a Claude subscription through Claude Code's own sign-in, and without the
private arm's research tools. A run calls Anthropic with your account and uses
your subscription's limits; whether the model is available depends on your
plan. The edition's tests drive the adapter with a stand-in for `claude` and
never call a provider.

Claude Code runs on your host as you. Its own sandbox would confine only the
shell commands it runs, not its file edits, so the adapter runs all of Claude
Code in the same [bubblewrap](https://github.com/containers/bubblewrap)
sandbox as OpenCode, which works on Linux only. It confines Claude Code as it
confines OpenCode: Claude Code and every command it runs can write only the
workspace, the attempt's private home, and a fresh `/tmp`, and the services
under `/run` are hidden from them. They can still read whatever you can and
share your network, so a service that acts as you and that they can still
reach can run a command for them outside the sandbox; see
[OpenCode](#opencode) and
[the runner's limits](attempt-output.md#limits).

This needs the same [bubblewrap and Node.js](../README.md#prerequisites) as
OpenCode. Install the pinned Claude Code from the official
`@anthropic-ai/claude-code` npm package into its own prefix, so it leaves any
other Claude Code alone:

```sh
bwrap --ro-bind / / --unshare-pid -- true && echo "bubblewrap works"
npm install --prefix "$HOME/.ahe-claude-cli" @anthropic-ai/claude-code@2.1.292
export AHE_CLAUDE_CODE_BIN="$HOME/.ahe-claude-cli/node_modules/.bin/claude"
"$AHE_CLAUDE_CODE_BIN" --version
```

The last command prints `2.1.292 (Claude Code)`, the version preflight
requires. The package's install script puts the native binary for your
platform in place, so install without `--ignore-scripts`. Without
`install.claude-code` or `AHE_CLAUDE_CODE_BIN`, the adapter uses the `claude`
on your search path; it always uses the `bwrap` on your search path.

Check the install before signing in. From your checkout, in the same shell:

```sh
test -e config.toml || cp config.example.toml config.toml
uv sync --locked
AHE_ADAPTER=claude-code uv run --locked python -m agent_harness_evals.tasks preflight --config config.toml
```

It exits 2 with `a Claude Code arm needs credentials.claude-code`:
the install is good, and only the sign-in is missing.

Sign in once into a configuration directory kept for this edition, apart from
your own Claude Code settings. `auth login` opens a browser for the Claude
subscription sign-in. A sign-in without a browser on the same host hasn't been
tested with this edition:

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
test -e config.toml || cp config.example.toml config.toml
export AHE_ADAPTER=claude-code
uv sync --locked
uv run --locked python -m agent_harness_evals.tasks preflight --config config.toml
uv run --locked python -m agent_harness_evals.tasks run parse-duration-v1 .ahe-results/attempts --config config.toml
```

`preflight` prints the arm's ID, harness, and version once `claude --version`,
run in its sandbox, reports 2.1.292 and the credential is an unexpired
subscription sign-in; it calls no provider. `run` preflights the same way,
then prints the attempt summary. Instead of the environment variables,
`config.toml` can set `run.adapter`, `install.claude-code`, and
`credentials.claude-code`. See [the Claude Code adapter](attempt-output.md#claude-code-adapter)
for what an attempt records.

## Pi

The Pi adapter runs the Pi coding agent CLI as the native agent, through the
same stage, capture, and trusted verifier as the fixture. Its arm is the
private harness's standard Pi arm, `pi-standard`: Pi 0.85.0 with model
`gpt-5.6-sol` at `high` thinking, signed in with a ChatGPT account through
Pi's own sign-in, and without the private arm's research tools. A run calls
OpenAI with your account and uses its quota; Pi's ChatGPT sign-in needs a
ChatGPT Plus or Pro subscription. The edition's tests drive the adapter with
a stand-in for `pi` and never call a provider.

Pi runs on your host as you and has no sandbox of its own, so the adapter
runs it in the same [bubblewrap](https://github.com/containers/bubblewrap)
sandbox as OpenCode and Claude Code, which works on Linux only. It confines
Pi as it confines them: Pi and every command it runs can write only the
workspace, the attempt's private home, and a fresh `/tmp`, and the services
under `/run` are hidden from them. They can still read whatever you can and
share your network, so a service that acts as you and that they can still
reach can run a command for them outside the sandbox; see
[OpenCode](#opencode) and
[the runner's limits](attempt-output.md#limits).

This needs the same [bubblewrap and Node.js](../README.md#prerequisites) as
OpenCode. Pi 0.85.0 needs Node.js 22.19 or newer, and its `pi` command runs
the `node` on your search path. Install the pinned Pi from the official
`@earendil-works/pi-coding-agent` npm package into its own prefix, so it
leaves any other Pi alone:

```sh
bwrap --ro-bind / / --unshare-pid -- true && echo "bubblewrap works"
node --version
npm install --prefix "$HOME/.ahe-pi-cli" @earendil-works/pi-coding-agent@0.85.0
export AHE_PI_BIN="$HOME/.ahe-pi-cli/node_modules/.bin/pi"
"$AHE_PI_BIN" --version
```

The last command prints `0.85.0`, the version preflight requires. Without
`install.pi` or `AHE_PI_BIN`, the adapter uses the `pi` on your search path;
it always uses the `bwrap` on your search path.

Check the install before signing in. From your checkout, in the same shell:

```sh
test -e config.toml || cp config.example.toml config.toml
uv sync --locked
AHE_ADAPTER=pi uv run --locked python -m agent_harness_evals.tasks preflight --config config.toml
```

It exits 2 with `a Pi arm needs credentials.pi`:
the install is good, and only the sign-in is missing.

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
test -e config.toml || cp config.example.toml config.toml
export AHE_ADAPTER=pi
uv sync --locked
uv run --locked python -m agent_harness_evals.tasks preflight --config config.toml
uv run --locked python -m agent_harness_evals.tasks run parse-duration-v1 .ahe-results/attempts --config config.toml
```

`preflight` prints the arm's ID, harness, and version once `pi --version`,
run in its sandbox, reports 0.85.0 and the credential is an unexpired ChatGPT
sign-in; it calls no provider. `run` preflights the same way, then prints the
attempt summary. Instead of the environment variables, `config.toml` can set
`run.adapter`, `install.pi`, and `credentials.pi`. See [the Pi adapter](attempt-output.md#pi-adapter)
for what an attempt records, including why the adapter runs Pi in its JSON
event mode where the private arm uses RPC mode.
