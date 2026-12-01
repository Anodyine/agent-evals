# Attempt output and failure taxonomy

An attempt runs one public task through the same path a native arm takes:
stage the task's agent view, run a native process in it, capture the agent's
final files as a candidate patch, score that patch with the task's trusted
verifier, and record the result. The runner is
`agent_harness_evals/attempt.py`. Its lifecycle evidence and result follow the
private harness's prospective v2 outcome contract (`task_outcomes_v2.py`).

The edition has five native agents. The provider-free fixture in
`agent_harness_evals/fixture_agent.py` reads its prompt from stdin, writes
JSON events to stdout, and applies a fixed patch or fails in a scripted way,
with no model or provider calls. The [Codex adapter](#codex-adapter) runs
OpenAI's Codex CLI, the [OpenCode adapter](#opencode-adapter) runs the
OpenCode CLI, the [Claude Code adapter](#claude-code-adapter) runs
Anthropic's Claude Code CLI, and the [Pi adapter](#pi-adapter) runs the Pi
coding agent CLI, against a provider with a user-supplied credential. Each
arm's adapter tells the runner how to start its tool, given the attempt's
workspace and private home, and how to read its events.

## Run an attempt

The runner checks its output against the published schemas, so it needs the
locked environment. From a clean checkout with Python 3.12, Git, and
[uv](https://docs.astral.sh/uv/):

```sh
uv sync --locked
uv run --locked python -m agent_harness_evals.tasks run parse-duration-v1 .ahe-results/attempts --fixture correct
uv run --locked python -m agent_harness_evals.tasks run parse-duration-v1 .ahe-results/attempts --fixture transport-error
```

Each command prints a JSON summary with the attempt's `result` and `trace`
paths, its primary outcome, and its failures. The first prints
`"primary": {"reason": "verifier_passed", "score": 1, "status": "passed"}` and
no failures. The second prints an `unknown` outcome with no score and one
`transport` failure. The other fixture behaviors are `visible-tests-only`,
`unchanged`, `crash`, `hang` (use `--agent-seconds 2`), `leak`, and
`report-environment`.

## Output contract

The output directory, and any missing parent of it, is created private (mode
0700); a parent that already exists is left as it is. Each attempt writes a new
directory named by its trial ID, holding mode-0600 JSON files:

| File | Schema | Content |
| --- | --- | --- |
| `result.json` | `schemas/trial-result-v2.schema.json` | The normalized result: identity, outcome dimensions, usage, timing, provenance, and the SHA-256 of every other file |
| `trace.json` | `schemas/attempt-trace-v1.schema.json` | The attempt's manifest, phase times, native process record, capture record, and classified failures |
| `lifecycle.json` | `schemas/task-outcome-evidence-v1.schema.json` | The raw lifecycle facts the outcome dimensions are derived from |
| `verifier.json` | `schemas/verifier-report-v1.schema.json` | The trusted verifier's own report; absent when the verifier did not run or returned no valid report |
| `candidate.json` | `schemas/attempt-candidate-v1.schema.json` | The candidate patch scored, with its SHA-256 and size; absent when no candidate was exported |

The runner checks each document, as redacted, against its schema before
writing it, and the result's artifact digests and derived dimensions are
checked against the retained files. A document that fails its check raises
instead of being written, which leaves the attempt directory without a
`result.json`. To check every attempt again, from the repository root:

```sh
uv run --locked python -m scripts.validate_json --schema trial-result-v2 .ahe-results/attempts/*/result.json
uv run --locked python -m scripts.validate_json --schema attempt-trace-v1 .ahe-results/attempts/*/trace.json
```

Every file passes through `security.py` before it is written: exact credential
values the adapter leased, any the native tool holds when it exits (such as a
token it refreshed during the attempt), and credential-shaped text are replaced
with `[REDACTED]`, and a write that would still contain one fails. The native
process starts with only `PATH`, `LANG`, and a private home and temporary
directory in its environment, so no credential reaches it unless an adapter
supplies one. That home, with anything the adapter placed in it, is deleted
once the process exits and its adapter has read it, before the candidate is
captured or verified. A candidate patch is agent-written text, so
`candidate.json` holds its redacted copy; its `sha256` and `bytes` name the
exact patch scored.

The trace keeps the first MiB of the native process's stdout and of its
stderr, and the arrival of its first 10,000 JSON events, each marked when cut
short. How the process ended is decided by the arm's adapter, which reads
every event as it arrives, however long the stream; the fixture keeps the last
2000 characters of the agent's own failure message.

### Manifest and provenance

The trace's `manifest` holds the attempt's frozen inputs: its `purpose`, the
arm's identity and provenance, the task's ID and revision (a SHA-256 of every
task file), and the limits. The result's `manifest_digest` is the SHA-256 of
the manifest's canonical JSON, so two attempts with the same arm, task, and
limits share it. The fixture's provenance names no model or provider:
`provider` is `none` and `protocol` is `provider-free-fixture`.

The manifest's arm records what the arm requests. What the native tool
resolved is observed during the attempt, so it is recorded in the result's
provenance: `resolved_model` and `resolved_reasoning` are what the adapter saw
the tool use, or `null` when it saw nothing. An arm that fixes its resolved
model in the manifest, as the fixture does with `none`, records that model and
its requested reasoning. A resolved model that differs from the requested one
is recorded as it is; it is not a failure.

`purpose` is always `operational_qualification`. An attempt shows that the
execution and scoring path works for an arm and a task. It is not a
comparative benchmark result: comparison needs a frozen arm set, corpus, and
outcome slot plan bound before dispatch, and this edition has none.

### Capture

When the native process stops, the agent's files are copied, without its
`.git` directory and without `__pycache__` directories, into a fresh
harness-owned copy of the staged base commit, and diffed there with `git diff
--cached --binary`. No hook, filter, configuration, history, attribute, or
ignore rule the agent wrote takes part, whatever the agent made of its `.git`:
files are staged as their bytes and diffed as Git would without attributes.
What cannot be captured is excluded instead: nested `.git` entries (which
would become submodule links), special files, paths Git refuses (such as
`.GIT` or a symlinked `.gitmodules`), and anything that cannot be read or
recreated, such as an unreadable file or a path past the system's length
limit. An excluded path the base commit has keeps its base content, so the
patch leaves it unchanged. The agent's workspace state is therefore its
candidate, never a harness failure; only a failure of the harness's own
storage or Git is. The trace's `capture` record lists the first 1000 excluded
paths and counts them all. Files over 64 MiB together are not copied, and a
patch over 16 MiB is not exported; either makes the candidate oversized.

### Scoring

The candidate is scored by the task's trusted verifier, contained as described
in [tasks/README.md](../tasks/README.md#contained-scoring). Its report alone
decides the verifier result; the agent's own events never do. A candidate that
kills or freezes the scoring process once its tests have loaded fails those
tests; it is a capability result, not a verifier failure.

## Failure taxonomy

Each failure in `trace.json` has a `class`, a `code`, the `phase` it happened
in, and a short `message`. The class says whose failure it was. An `unknown`
outcome is outside the capability denominator: it is left out of the attempts
a success rate counts, instead of being scored as a failure.

| Class | Codes | Meaning | Primary outcome |
| --- | --- | --- | --- |
| `transport` | `provider_failure`, `authentication_failure` | The agent's exchange with its model provider failed | `unknown`, outside the capability denominator |
| `agent` | `agent_failure` | The native process ended without completing | Scored on what it left in the workspace |
| `agent` | `deadline_timeout`, `candidate_oversized` | The agent overran its deadline, or left files or a patch over the capture limits | `failed`, score 0; a deadline timeout without observed agent activity, or before the adapter saw a successful sign-in, is `unknown` |
| `verifier` | `candidate_patch_rejected`, `verifier_timed_out`, `verifier_report_unavailable`, `verifier_unavailable` | The trusted verifier gave no verdict | `unknown`, outside the capability denominator |
| `infrastructure` | `workspace_unavailable`, `native_process_unavailable`, `candidate_capture_failed` | The harness could not stage, start, or capture; `native_process_unavailable` also covers a native tool its adapter reports never started work, such as Codex that rejects its configuration, or OpenCode, Claude Code, or Pi that fails before its model answers | `unknown`, outside the capability denominator |

The result's outcome dimensions carry the same facts in the v2 vocabulary:
`termination.reason` names transport, agent, and infrastructure failures,
`delivery.unavailable_reason` names capture failures, and
`verifier_result.unavailable_reason` names verifier failures. The
`primary_task_outcome` applies the v2 precedence: a failure before the agent's
capability could be observed is `unknown`, never a zero; an eligible deadline
timeout or an oversized candidate is a zero; otherwise the verifier's verdict
is the score. An attempt with no failures is scored by the verifier alone.

What cannot be recorded is raised to the caller instead: a failure to create
the output directory or write a file in it (`OSError`), a document that still
holds a credential after redaction (`UnsafeArtifactError`), or one its schema
or the v2 contract rejects (`EvidenceRejected`). These messages name no path
and quote no rejected value.

An agent or verifier limit of 0 seconds or less, over a week (604800
seconds), or NaN is refused with `ValueError` before anything runs
or is written; the command line reports a bad `--agent-seconds` as a usage
error.

## Codex adapter

`agent_harness_evals/codex_adapter.py` ports the private harness's Codex
adapter. Its arm, `codex-gpt-5.6-sol`, is Codex 0.144.0 with model
`gpt-5.6-sol` at `high` reasoning, provider `openai`, endpoint host
`chatgpt.com`, and protocol `openai-responses`. [Run a live agent](live-agents.md#codex) gives the installation
and sign-in.

**Preflight.** Before an attempt, `codex --version` must print
`codex-cli 0.144.0`. The probe runs in an empty private home with only `PATH`
inherited, so no Codex settings of the host take part. The credential must be
a Codex `auth.json` holding a ChatGPT sign-in and no API key. Every token in
it is leased for redaction. A failed preflight stops the command with a usage
error before anything runs or is written; its message names the setting, not
the path or the value.

**Request.** The adapter writes the arm into a private `CODEX_HOME` inside the
attempt's home: `config.toml` sets the model and reasoning, pins the provider
to `https://chatgpt.com/backend-api/codex` over the Responses API, never asks
for approval, and keeps the sign-in in `auth.json` rather than a keyring, and
`auth.json` is a mode-0600 copy of the credential. The command is
`codex exec --json --strict-config --sandbox workspace-write
--skip-git-repo-check --cd <workspace> -`, with the task statement on stdin;
`--strict-config` makes Codex refuse a setting it does not know. The copy is
deleted with the attempt's home when Codex exits. The native process gets only
the runner's environment and `CODEX_HOME`, and the verifier none of it.

**Events.** Codex writes one JSON event per line: `thread.started` opens the
session, and the turn ends `turn.completed`, with its token usage, or
`turn.failed`, with an error. `error` events report retries. The adapter
reads them into the failure taxonomy:

| Codex ends with | Termination | Class |
| --- | --- | --- |
| No `thread.started`: it never opened a session | `infrastructure_failure` | `infrastructure` (`native_process_unavailable`) |
| A completed turn and exit status 0 | `completed` | none |
| A failed turn naming a rejected sign-in (401, 403, unauthorized, an expired or unrefreshable token) | `authentication_failure` | `transport` |
| A failed turn naming a failed provider exchange (429 or 5xx, a retry limit, a usage or rate limit, a disconnected stream, a connection failure or timeout) | `provider_failure` | `transport` |
| Anything else: another failed turn, or an exit without a completed turn | `agent_failure` | `agent` |

The wording matched is Codex's own; a failure Codex words another way is
recorded as the agent's. The lifecycle records the sign-in as `succeeded` only
once the provider has answered (an item or a completed turn), as `failed` when
the sign-in is refused, and otherwise as `unavailable`. A deadline timeout
before any answer is therefore `unknown`, not a zero. The result's `usage`
holds the input and output tokens Codex reported for its completed turn.
Codex's events do not name the model a session used; the adapter reads `model`
and `reasoning_effort` from Codex's own thread record in
`CODEX_HOME/state_*.sqlite` into the result's `resolved_model` and
`resolved_reasoning`.

**Sandbox.** The Codex process itself runs on the host as the current user
and calls the provider. Every command it runs for the model goes through
Codex's `workspace-write` sandbox, configured to let those commands write
only the workspace and the attempt's temporary directory (`/tmp` is
excluded) and to give them no network access. The adapter chooses that
sandbox and does not verify it: it is Codex's own, its support depends on the
host's operating system, and where Codex cannot set it up the commands fail
and the attempt records whatever Codex then reports. On Linux it is
bubblewrap, so on Ubuntu 23.10 and later it needs the bubblewrap package and
its AppArmor profile from the [prerequisites](../README.md#prerequisites).
Without them Codex typically exits normally having changed nothing, and the
attempt is scored 0 with no failure recorded. What the sandbox leaves to the
user is reading: the commands can read anything the user can,
including this checkout's trusted tests and the leased `auth.json`, whose
values redaction then removes from every file. Run the edition in a
container, virtual machine, or separate account when an agent must not see
those.

The private harness's research integration, its other Codex arms, its
tool-inventory admission, and its container sandbox are not part of the
edition.

## OpenCode adapter

`agent_harness_evals/opencode_adapter.py` ports the private harness's
OpenCode adapter and its ChatGPT profile. Its arm, `opencode-gpt-5.6-sol`, is
OpenCode 1.18.28 with model `gpt-5.6-sol` at `high` reasoning, provider
`openai`, endpoint host `chatgpt.com`, and protocol `openai-responses`.
[Run a live agent](live-agents.md#opencode)
gives the installation and sign-in.

**Preflight.** Bubblewrap's `bwrap` must be on the search path. Before an
attempt, `opencode --version`, run in the sandbox described below, must print
`1.18.28`; the probe runs in an empty private home with only `PATH`
inherited, so it checks the sandbox too, and no OpenCode settings of the host
take part. The credential must be an OpenCode `auth.json` holding an `oauth`
(ChatGPT) sign-in for `openai` whose access token has not expired. Every
token, key, and account ID in the file, for any provider, is leased for
redaction. A failed preflight stops the command with a usage error before
anything runs or is written; its message names the setting, not the path or
the value.

**Request.** The adapter writes the arm into the attempt's home:
`opencode.json` enables only the `openai` provider, declares the arm's model
with a 32768-token output limit and its `high` variant, gives the `build`
agent 30 model rounds, allows every tool without asking except reaching
outside the workspace and repeating a call in a loop, and turns off plugins
the user would add, MCP servers, language servers, formatters, instruction
files, sharing, updates, and compaction. Environment settings point OpenCode
at that file and at a session database in the home, and stop it reading the
workspace's own configuration, fetching model lists, updating itself, or
loading external skills. `auth.json` is a mode-0600 copy of the `openai`
sign-in alone, with its refresh token left out, as the private profile leases
it: a refresh would replace the user's own refresh token. OpenCode's own
ChatGPT sign-in, a plugin it ships, sends the requests to ChatGPT's Codex
endpoint; the adapter does not observe that route. The command is `opencode
run --format json --model openai/gpt-5.6-sol --variant high --agent build
--title opencode-gpt-5.6-sol --dir <workspace>`, in the sandbox, with the task
statement on stdin. The copy is deleted with the attempt's home when OpenCode
exits. The native process gets only the runner's environment and these
settings, and the verifier none of it.

**Events.** OpenCode writes one JSON event per line, each naming its session.
A model round is a `step_start` and a `step_finish`, which carries the round's
token counts and why it ended; `text`, `reasoning`, and `tool_use` events
report its parts. An `error` event ends the session's work. The adapter reads
them into the failure taxonomy:

| OpenCode ends with | Termination | Class |
| --- | --- | --- |
| An `error` naming a rejected sign-in (`ProviderAuthError`, HTTP 401 or 403, or a failed token refresh) | `authentication_failure` | `transport` |
| An `error` naming a failed provider exchange (HTTP 429 or 5xx, a retryable error, a usage or rate limit, a connection failure or timeout) | `provider_failure` | `transport` |
| Any other `error`, or no events, before the model answered | `infrastructure_failure` | `infrastructure` (`native_process_unavailable`) |
| A final `step_finish` that stopped (`stop` or `end-turn`), no `error`, and exit status 0 | `completed` | none |
| Anything else: another `error`, or an exit without a final stop | `agent_failure` | `agent` |

The wording matched is OpenCode's own; an error OpenCode words another way is
recorded as the agent's once the model has answered. The lifecycle records the
sign-in as `succeeded` only once the provider has answered (any model round or
part), as `failed` when the sign-in is refused, and otherwise as
`unavailable`; a deadline timeout before any answer is therefore `unknown`,
not a zero. The result's `usage` sums every round's tokens: input with the
cached tokens OpenCode read and wrote, and output with the reasoning, since
OpenCode reports each apart. A round without one of those counts leaves that
total unavailable. OpenCode's events do not name the model; the adapter reads
`modelID` and `variant` from the session's assistant messages in OpenCode's
own database in the home, and records them as `resolved_model` and
`resolved_reasoning` only when every message names the same one.

**Sandbox.** OpenCode has no sandbox of its own, so the adapter runs it, and
so every command it runs, in bubblewrap, as built by
`agent_harness_evals/bubblewrap.py`: the host's file system is mounted
read-only, except the workspace and the attempt's home, with a fresh `/tmp`,
`/dev`, and `/proc`. `/run`, where the host's services listen, is replaced by
an empty directory, so a command cannot ask a service there, such as the
user's service manager through a session bus kept there, to start a process
outside the sandbox. Two things are kept there. When `/etc/resolv.conf` links
into `/run`, directly or through a linked directory such as `/var/run`, the
resolver configuration is kept with each link it takes there. A directory on
the search path that lies under `/run`, by the same links, is kept read-only
unless it holds a socket, pipe, or directory. OpenCode and its commands run in
a new PID namespace that ends with bubblewrap, so the deadline stops every
process they start inside it, and in a new session, without the terminal. The
network is shared with the host, since OpenCode itself must reach the
provider, so the commands it runs have network access too, including to
services on abstract Unix sockets, such as an X server's, and on sockets
outside `/run`. Nor are reads confined: OpenCode and its commands can read
anything the user can, including this checkout's trusted tests and the user's
own credential file, whose values redaction then removes from every file.
Together these leave a way out: a reachable service that acts as the user,
such as an SSH server on the host that accepts a key the user can read, can
run a command outside the sandbox, where neither the write confinement nor the
deadline applies. Run the edition in a container, virtual machine, or separate
account when an agent must not see those files or reach those services.
Bubblewrap needs Linux and unprivileged user namespaces. Ubuntu 23.10 and later
restrict those through AppArmor unless `bwrap` has a profile that allows them;
the README's [prerequisites](../README.md#prerequisites) show one. Where
bubblewrap cannot set up the sandbox, preflight fails.

The private harness's research integration, its other OpenCode profiles, its
transport observer, its session export, and its container sandbox are not
part of the edition.

## Claude Code adapter

`agent_harness_evals/claude_code_adapter.py` ports the private harness's
Claude Code adapter and its current Claude Code arm. Its arm,
`claude-code-claude-opus-5-5`, is Claude Code 2.1.292 with model
`claude-opus-5-5` at `high` effort, provider `anthropic`, endpoint host
`api.anthropic.com`, and protocol `anthropic-messages`. [Run a live agent](live-agents.md#claude-code) gives the
installation and sign-in.

**Preflight.** Bubblewrap's `bwrap` must be on the search path. Before an
attempt, `claude --version`, run in the sandbox described below, must print
`2.1.292 (Claude Code)`; the probe runs in an empty private home and
configuration directory with only `PATH` inherited, so it checks the sandbox
too, and no Claude Code settings of the host take part. The credential must be
a Claude Code `.credentials.json` holding a Claude subscription sign-in
(`claudeAiOauth`) with the `user:inference` scope, a refresh-token field, and
an access token that has not expired. Every access token, refresh token, and
client secret in the file, at any depth, is leased for redaction. A failed
preflight stops the command with a usage error before anything runs or is
written; its message names the setting, not the path or the value.

**Request.** The adapter writes the arm into a private `CLAUDE_CONFIG_DIR`
inside the attempt's home. `arm-settings.json` holds the private arm's
settings: no automatic memory, a fixed list of tools denied (subagents, web
search and fetch, skills, scheduling, worktrees, messaging, and others), and
the plugins Claude Code ships turned off; `--tools` below limits the inventory
itself.
`.credentials.json` is a mode-0600 copy of the subscription sign-in alone,
with its refresh token left empty, as the private arm leases it: the attempt
can neither mint new tokens nor rotate the user's own. The environment adds
the private arm's controls, which turn off updates, telemetry, error
reporting, nonessential traffic, experimental betas, automatic memory,
background tasks, agent teams, the packaged subagents, and deferred tool
search, and bound shell commands' time and output. The command is the private
arm's invocation without its research server: `claude --print --verbose
--output-format stream-json --model claude-opus-5-5 --effort high --max-turns
200 --permission-mode bypassPermissions --permission-prompts none
--no-session-persistence --no-chrome --disable-slash-commands
--setting-sources project --strict-mcp-config --settings
<home>/.claude/arm-settings.json --tools
Bash,Edit,Glob,Grep,NotebookEdit,Read,TaskCreate,TaskGet,TaskList,TaskStop,TaskUpdate,Write`,
in the sandbox, in the workspace, with the task statement on stdin.
`--strict-mcp-config` without a server list means no MCP server takes part.
`--setting-sources project` keeps the private arm's discovery of the
workspace's own `CLAUDE.md` and `.claude/` settings; the private harness hides
a task's Claude settings, hooks, and MCP files for the attempt, and the edition
does not, so a task that carries them changes what Claude Code runs, inside
the sandbox. The bundled task carries none. The copy is deleted with the
attempt's home when Claude Code exits. The native process gets only the
runner's environment and these settings, and the verifier none of it.

**Events.** Claude Code writes one JSON event per line, each naming its
session. A `system` `init` event opens the session; `assistant` events are
the model's answers and `user` events carry tool results. When a provider
exchange fails, Claude Code ends the session with a synthetic assistant
message, whose model is `<synthetic>` and whose `error` names the failure. A
final `result` event closes the session, with its token usage, an `is_error`
flag, and, after a failed exchange, an `api_error_status`. The adapter reads
how the session ended from those events and the exit status:

| Claude Code ends with | Termination | Class |
| --- | --- | --- |
| A last `result` of subtype `success` that is not an error, and exit status 0 | `completed` | none |
| A rejected sign-in: an `authentication_failed` error, or HTTP 401 or 403 | `authentication_failure` | `transport` |
| A failed provider exchange: a `rate_limit`, `server_error`, or `billing_error` error, or HTTP 429 or 5xx | `provider_failure` | `transport` |
| Neither named, but worded as a rejected sign-in, such as "Not logged in" or an expired OAuth token | `authentication_failure` | `transport` |
| Neither named, but worded as a failed provider exchange, such as a usage limit, an overloaded provider, or a connection failure or timeout | `provider_failure` | `transport` |
| Any other failure, or no events, before the model answered | `infrastructure_failure` | `infrastructure` (`native_process_unavailable`) |
| Anything else: an error result such as `error_max_turns`, or an exit without a final successful result | `agent_failure` | `agent` |

The error names are Claude Code's own and the wording matched is its own; a
failure Claude Code words another way is recorded as the agent's once the
model has answered. The lifecycle records the sign-in as `succeeded` only once
the provider has answered (an assistant message that is not synthetic), as
`failed` when the sign-in is refused, and otherwise as `unavailable`; a
deadline timeout before any answer is therefore `unknown`, not a zero. The
result's `usage` comes from the final `result` event: input is the input
tokens with the cached tokens Claude Code wrote and read, since it reports
each apart, and output is the output tokens. A missing count leaves its total
unavailable, and a session stopped before its result, or one the model never
answered, records no usage. The model is read from the answers: the result's
`resolved_model` is the model every non-synthetic assistant message names,
and is left unresolved when they differ. `resolved_reasoning` is the effort
the `init` event names; the releases checked around the pinned one name none
there, so it is then unavailable.

**Sandbox.** Claude Code has a sandbox of its own, but it confines only the
shell commands Claude Code runs: its file tools write wherever the user can
once permissions are bypassed, as the arm's invocation does, and its
configuration is not part of the frozen arm. So the adapter runs Claude Code
itself, and every command it runs, in the same bubblewrap sandbox as
[OpenCode](#opencode-adapter), built by the same function: the workspace, the
attempt's home, and a fresh `/tmp` are the only writable places, `/run` is
hidden as described there, and a new PID namespace lets the deadline stop
every process started inside it. The sandbox leaves the same things open: the
network, which Claude Code must use to reach the provider; every file the
user can read, including this checkout's trusted tests and the user's own
credential file, whose values redaction removes from every attempt file; and
the way out through a reachable service that acts as the user. Run the
edition in a container, virtual machine, or separate account when an agent
must not see those files or reach those services.

The private harness's research integration and research tools, its earlier
Claude Code arm, its native-evidence admission (checks of the tool inventory,
identity, the version Claude Code reports in its events, and quiescence), its
hiding of a task's Claude customization, its long-lived token
delivery, and its container sandbox are not part of the edition.

## Pi adapter

`agent_harness_evals/pi_adapter.py` ports the private harness's standard Pi
adapter and its arm. Its arm, `pi-standard`, is Pi 0.85.0 (the
`@earendil-works/pi-coding-agent` package) with model `gpt-5.6-sol` through
Pi's `openai-codex` provider at `high` thinking, provider `openai`, endpoint
host `chatgpt.com`, and protocol `openai-responses`. [Run a live agent](live-agents.md#pi) gives the installation and
sign-in.

**Preflight.** Bubblewrap's `bwrap` must be on the search path. Before an
attempt, `pi --version`, run in the sandbox described below, must print
`0.85.0`; the probe runs in an empty private home and Pi directory with only
`PATH` inherited, so it checks the sandbox too, and no Pi settings of the host
take part. Pi is a Node.js program, so `node` must be on the search path as
well. The credential must be a Pi `auth.json` holding only an `oauth`
(ChatGPT) sign-in for `openai-codex`, with a refresh-token field and an access
token that has not expired: Pi uses any sign-in it holds, so the file holds
the arm's alone, as the private arm's does. Every string value in the file but
the sign-in's kind is leased for redaction. A failed preflight stops the
command with a usage error before anything runs or is written; its message
names the setting, not the path or the value.

**Request.** The adapter points `PI_CODING_AGENT_DIR` at a private directory
in the attempt's home and writes only `auth.json` there: a mode-0600 copy of
the sign-in with its refresh token left empty. Pi refreshes an expired access
token, and a refresh would replace the user's own refresh token. With nothing
else in that directory, none of the user's Pi settings, extensions, skills,
prompt templates, context files, or trust decisions take part. The command is
`pi --provider openai-codex --model gpt-5.6-sol --thinking high --mode json
--print --session-dir <home>/.pi/sessions --no-extensions --no-skills
--no-prompt-templates --no-themes --tools read,bash,edit,write,grep,find,ls
--offline`, in the sandbox, in the workspace, with the task statement on
stdin. `--offline` stops only the network requests Pi makes at startup, such
as its update check, not the session's requests to the provider. This is the
private arm's launch recipe with three differences. It has no research
extension or research tools. It runs in Pi's JSON event mode, with `--print`,
where the private arm uses RPC mode. It has no `--session-id`, which the
private arm sets to its trial ID, since the session directory holds this
attempt's session alone. The private harness sends the prompt as an RPC
command through a supervisor that keeps Pi's input open until the run settles;
in RPC mode Pi stops as soon as its input closes. The public runner writes the
prompt on stdin and closes it, and in JSON event mode Pi reads the prompt from
stdin, streams the same session events, and exits once the run settles. As in
the private arm, Pi still reads an `AGENTS.md` or `CLAUDE.md` from the
workspace and the directories above it, and loads no project-local `.pi`
settings or resources without a saved trust decision, which the fresh Pi
directory holds none of. The bundled task carries no such file. The copy of
the sign-in is deleted with the attempt's home when Pi exits. The native
process gets only the runner's environment and `PI_CODING_AGENT_DIR`, and the
verifier none of it.

**Events.** Pi writes one JSON event per line. A `session` header opens the
stream; `agent_start`, turn, message, and tool events follow. Each model round
ends with an assistant `message_end` that carries the round's token counts and
its stop reason: `stop`, `toolUse`, or `length` when the provider answered, and
`error` or `aborted` when the round failed, with an `errorMessage`. Pi retries
a failure it takes for transient, such as a rate limit, an overloaded
provider, HTTP 5xx, or a network failure, up to three times, each in a new run
that `agent_start` opens. `agent_settled` says no retry or continuation is
left. Pi exits with status 0 whether or not its last round failed, so the
adapter reads how the session ended from the events:

| Pi ends with | Termination | Class |
| --- | --- | --- |
| A settled run whose last round stopped (`stop`), and exit status 0 | `completed` | none |
| A last round that failed, worded as a rejected sign-in, such as an expired or invalid token, a failed OAuth refresh, or HTTP 401 or 403 | `authentication_failure` | `transport` |
| A last round that failed, worded as a failed provider exchange, such as a usage or rate limit, an overloaded provider, HTTP 429 or 5xx, or a connection failure or timeout | `provider_failure` | `transport` |
| Any other failure, or no events, before the model answered | `infrastructure_failure` | `infrastructure` (`native_process_unavailable`) |
| Anything else: a last round that stopped at the output limit (`length`) or failed otherwise, or an exit before the run settled | `agent_failure` | `agent` |

Pi names no HTTP status, so only the wording decides: the provider's own
message, or Pi's. A failure worded another way is recorded as the agent's once
the model has answered. An access token that expires during an attempt
fails as a refresh with the empty refresh token, an authentication failure.
The lifecycle records the sign-in as `succeeded` only once the provider has
answered (a round that stopped on its own), as `failed` when the sign-in is
refused, and otherwise as `unavailable`; a deadline timeout before any answer
is therefore `unknown`, not a zero. The result's `usage` sums every round's
tokens: input with the cached tokens the provider read and wrote, since Pi
reports each apart, and output as Pi reports it, reasoning included. A round
without one of those counts leaves that total unavailable, and a session the
model never answered records no usage. Pi's events name only the model Pi
requested, never one the provider reports. The adapter reads the model
(`model_change`, for `openai-codex`) and the thinking level
(`thinking_level_change`) that Pi set from its session file in the home. It
records them as `resolved_model` and `resolved_reasoning` only when the
attempt's one session file names exactly one of each. So `resolved_model` is
the model Pi resolved the arm's to, not one the provider confirmed. The agent
can write the home, so the adapter reads its files with limits after Pi
exits. It reads the session file and `auth.json` only as regular files, not
through a link or from a pipe or device. It reads at most 64 MiB of the
session file, ignoring any line over 64 KiB, and at most 1 MiB of
`auth.json`. Past a limit, nothing is resolved and only the lease is
redacted.

**Sandbox.** Pi has no sandbox of its own: its tools and every command it runs
act with the user's permissions. So the adapter runs Pi itself in the same
bubblewrap sandbox as [OpenCode](#opencode-adapter), built by the same
function in `agent_harness_evals/bubblewrap.py`. The workspace, the attempt's
home, and a fresh `/tmp` are the only writable places, `/run` is hidden as
described there, and a new PID namespace lets the deadline stop every process
started inside it. The sandbox leaves the same things open: the network,
which Pi must use to reach the provider; every file the user can read,
including this checkout's trusted tests and the user's own credential file,
whose values redaction removes from every attempt file; and the way out
through a reachable service that acts as the user. Run the edition in a
container, virtual machine, or separate account when an agent must not see
those files or reach those services.

The private harness's research extension and research tools, its RPC
supervisor and capture bound, its candidate exporter, its admission evidence
(the tool inventory, the effective prompt and context files, the resolved
route, and quiescence), and its container sandbox are not part of the
edition.

## Limits

The runner starts the native process directly on the host as the current user,
in its own process session, whose process group is killed at the deadline; a
process that leaves that group survives it. That is safe for the fixture,
whose behavior is fixed. A real agent with shell access could read or change
anything that user can, including the public task's trusted tests in this
checkout, so a native adapter must supply its own sandbox. The Codex
adapter's sandbox confines writes and network but not reads, as
[described above](#codex-adapter); the OpenCode adapter's confines writes,
unless a service it can reach acts for it, but not reads or network, as
[described above](#opencode-adapter), and the Claude Code and Pi adapters'
are the same sandbox, as described for [Claude Code](#claude-code-adapter)
and [Pi](#pi-adapter). Native usage
is recorded as unavailable for the fixture.
