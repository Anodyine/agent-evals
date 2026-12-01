# Agent Evals: a harness that checks the agent's work

Coding agents can report success, exit cleanly, or weaken their own
tests without fixing anything. This harness runs real coding agents (Codex,
Claude Code, OpenCode and Pi) as their own command-line tools on a task,
captures the code they leave behind, and scores it with trusted tests that are hidden from the agents. 
Neither the agent's exit status nor its own tests decide the score. 

The harness was built for a larger private study. Its first comparison
(Stage A) drew its tasks from real issues in 25 public GitHub repositories, and
ran 22 of them after dropping three whose tests couldn't grade them reliably.
They span seven languages, from small libraries to large projects such as
Polars and MUI X. The [task index](data/stage-a-task-index.json) lists each
repository, revision and license. Because every fix is public, much of the work
went into stopping the agents from looking up the answer. Each agent starts
from the repository rebuilt as a single commit, with no history, remotes or
tags. It runs in a container whose only route out is a proxy to its own model
provider. Its built-in web search is turned off. Its only research tool drops
GitHub from search results and refuses to fetch GitHub pages, and the harness
checks the tool list each agent actually sends to its provider. This closes
the direct route to the answer, but it can't rule out a fix the model saw in
training or found copied elsewhere. This repository doesn't include those
tasks or that containment, and no comparative result has been published.

```text
task -> staged Git workspace -> native agent -> captured patch -> trusted verifier -> scored result
```

You can run the whole pipeline in about five minutes with a provider-free
stand-in agent: no account, API key or Docker needed.

**Worth a look**

- **Independent verification.** The agent's final files become a patch. The
  [trusted verifier](agent_harness_evals/task_verifier.py) applies it to a
  fresh copy of the task and runs tests that were never in the agent's
  workspace, in a separate process. A patch that only weakens the visible tests
  [fails](#see-the-verifier-reject-a-shortcut).
- **Real agents, not a re-implemented loop.** Each adapter, such as the
  [Codex adapter](agent_harness_evals/codex_adapter.py), drives the real CLI at
  a pinned version, with your own sign-in, inside the agent's own sandbox or
  [bubblewrap](agent_harness_evals/bubblewrap.py).
- **Failures are classified, not just counted.** A provider outage isn't
  scored as the agent failing. The [attempt runner](agent_harness_evals/attempt.py)
  separates transport, agent, verifier and infrastructure failures and records
  them in [schema-validated results](schemas/trial-result-v2.schema.json); the
  [failure taxonomy](docs/attempt-output.md#failure-taxonomy) defines each class.

**Where to start**

| If you have… | Do this |
| --- | --- |
| 5 minutes | Run the [quickstart](#quickstart). |
| 10 minutes | Read the [case study](docs/case-study.md): the design and its limits. |
| 30 minutes | Read the [attempt runner](agent_harness_evals/attempt.py), the [trusted verifier](agent_harness_evals/task_verifier.py), an [adapter](agent_harness_evals/codex_adapter.py), the [result schema](schemas/trial-result-v2.schema.json) and the [failure taxonomy](docs/attempt-output.md#failure-taxonomy). |
| A ChatGPT or Claude subscription | [Run a live agent](#run-a-live-agent) on the same task. |

This is a source edition of a private research harness, published to show how
it works. It includes one public task and operational qualification of each
agent: it shows each path works. It contains **no benchmark results** and
compares no agents or models.

## Prerequisites

| Requirement | Quickstart and task | Test suite | Live agents | Inspect example |
| --- | --- | --- | --- | --- |
| Linux | yes | yes | yes | yes |
| Python 3.12+ and Git | yes | yes | yes | yes |
| uv | yes | yes | yes | yes |
| bubblewrap | | for the sandbox tests | all four; for Codex, on Ubuntu 23.10+ | |
| Node.js 22.19+ and npm | | | yes | |
| Docker | | | | yes |
| Internet access | first install only | first install only | yes | first install only |
| A ChatGPT or Claude subscription | | | yes | |

**Platforms.** Tested on Ubuntu 24.04 LTS (the official cloud image, as a new
non-root user) and on CachyOS, an Arch-based distribution, both on x86_64. Other Linux
distributions should work but are untested. macOS and Windows, including WSL,
are untested. OpenCode, Claude Code and Pi need Linux, because the harness
runs them inside bubblewrap.

**Disk and network.** The locked Python environment takes about 230 MB per
checkout, and the four live agents' CLIs about 1.1 GB together. The first
`uv sync` downloads dependencies from the public package index; later runs
work offline. The test suite keeps about 100 MB in `/tmp`. Docker and the
Inspect example's Python image take a few hundred MB on the root filesystem.

The commands below are for Ubuntu and Debian. Each tool's own instructions
cover other systems.

**Python 3.12+, Git and curl** ([Python](https://www.python.org/downloads/),
[Git](https://git-scm.com/downloads)). Ubuntu 24.04 ships Python 3.12 as
`python3`; there is no `python` command, and these docs don't need one.

<!-- doc-check: install-base skip="installs system packages with sudo" -->
```sh
sudo apt-get update
sudo apt-get install -y python3 git curl
```

<!-- doc-check: check-base expect="Python 3." expect="git version" -->
```sh
python3 --version
git --version
```

These print `Python 3.12.3` (or any 3.12 or later) and `git version 2.43.0` (or
later).

**uv** ([installation](https://docs.astral.sh/uv/getting-started/installation/)).
The installer puts `uv` in `~/.local/bin`. The second line makes the current
shell find it; a new terminal finds it on its own.

<!-- doc-check: install-uv skip="installs uv into the user's home" -->
```sh
curl -LsSf https://astral.sh/uv/install.sh | sh
. "$HOME/.local/bin/env"
```

<!-- doc-check: check-uv expect="uv " -->
```sh
uv --version
```

This prints `uv 0.13.10` or later.

**bubblewrap** ([project](https://github.com/containers/bubblewrap)), for the
live agents and the sandbox tests. OpenCode, Claude Code and Pi run inside
it. Codex's own sandbox is bubblewrap too: Codex brings a copy, and with the
package and profile below it uses the system `bwrap` instead. Ubuntu 23.10
and later block the user namespaces bubblewrap needs, through AppArmor,
including for Codex's copy, so installing the package isn't enough there.
This profile lets the system `bwrap` create them:

<!-- doc-check: install-bubblewrap skip="installs a system package and an AppArmor profile with sudo" -->
```sh
sudo apt-get install -y bubblewrap
sudo tee /etc/apparmor.d/bwrap > /dev/null <<'EOF'
abi <abi/4.0>,
include <tunables/global>

profile bwrap /usr/bin/bwrap flags=(unconfined) {
  userns,

  include if exists <local/bwrap>
}
EOF
sudo apparmor_parser -r /etc/apparmor.d/bwrap
```

Skip the AppArmor part on Debian and on Ubuntu 22.04 or older. Then check that
bubblewrap can really create a sandbox (`bwrap --version` alone doesn't
show that):

<!-- doc-check: check-bubblewrap skip="needs Linux bubblewrap; the test suite covers the sandbox" -->
```sh
bwrap --ro-bind / / --unshare-pid -- true && echo "bubblewrap works"
```

It prints `bubblewrap works`. On Ubuntu without the profile it fails with
`bwrap: setting up uid map: Permission denied`.

**Node.js 22.19+ and npm**, only for the live agents. Ubuntu's own `nodejs`
package is version 18, which is too old for Pi. Install Node 22 with
[nvm](https://github.com/nvm-sh/nvm), as [nodejs.org](https://nodejs.org/en/download)
suggests:

<!-- doc-check: install-node skip="installs nvm and Node into the user's home" -->
```sh
curl -o- https://raw.githubusercontent.com/nvm-sh/nvm/v0.40.3/install.sh | bash
. "$HOME/.nvm/nvm.sh"
nvm install 22
```

<!-- doc-check: check-node skip="Node is needed only for the live agents" -->
```sh
node --version
npm --version
```

These print `v22.19.0` or later and `10` or later.

**Docker**, only for the [Inspect example](docs/examples.md#the-same-toy-in-inspect-ai)
([Docker Engine on Ubuntu](https://docs.docker.com/engine/install/ubuntu/)).
Ubuntu's `docker.io` package works, together with `docker-compose-v2`, which
provides the `docker compose` command Inspect uses. Add yourself to the
`docker` group, then log out and back in:

<!-- doc-check: install-docker skip="installs a system package and changes groups with sudo" -->
```sh
sudo apt-get install -y docker.io docker-compose-v2
sudo usermod -aG docker "$USER"
```

<!-- doc-check: check-docker skip="Docker is needed only for the Inspect example" -->
```sh
docker run --rm hello-world
docker compose version
```

They print `Hello from Docker!` and a `Docker Compose version` line.

## Quickstart

Clone the repository and run the public task with the provider-free fixture
agent. You need Python 3.12+, Git and uv from [Prerequisites](#prerequisites).

<!-- doc-check: clone skip="the check already runs in a fresh clone" -->
```sh
git clone https://github.com/Anodyine/agent-evals.git
cd agent-evals
```

<!-- doc-check: quickstart expect='"arm_id": "fixture"' expect='"status": "passed"' expect='"score": 1' -->
```sh
uv sync --locked
test -e config.toml || cp config.example.toml config.toml
uv run --locked python -m agent_harness_evals.tasks preflight --config config.toml
uv run --locked python -m agent_harness_evals.tasks run parse-duration-v1 .ahe-results/attempts --config config.toml
```

`uv sync` installs the locked dependencies into `.venv`. The `cp` line copies
the example configuration unless you already have a `config.toml`. `preflight`
checks your setup without calling any provider and prints which agent is
selected:

```json
{"arm_id": "fixture", "harness": "fixture", "version": "1"}
```

`run` stages the task, runs the fixture agent, captures its patch, scores it
with the trusted tests and prints a summary:

```json
{"failures": [],
 "primary": {"reason": "verifier_passed", "score": 1, "status": "passed"},
 "result": ".../.ahe-results/attempts/<trial-id>/result.json",
 "trace": ".../.ahe-results/attempts/<trial-id>/trace.json"}
```

`score` is the trusted verifier's verdict: 1 for passing, 0 for failing.
The attempt directory holds the full record: `result.json` (the outcome, with
the digests of the other files), `trace.json` (phase times and classified failures), `lifecycle.json` (what
happened to the agent's process), `verifier.json` (each trusted test) and
`candidate.json` (the scored patch). See [attempt output](docs/attempt-output.md)
for every file and field.

## Try the task yourself

The public task, `parse-duration-v1`, asks for a function that parses compact
durations such as `1h30m`. The agent sees only
`tasks/parse-duration-v1/workspace/` and the statement in
[`prompt.md`](tasks/parse-duration-v1/prompt.md); the trusted tests in
`verifier/` are never staged. These commands need only
the uv environment from the quickstart.

### See the verifier reject a shortcut

The repository includes two candidate patches: a correct fix, and one that
weakens the visible tests but leaves the bug.

<!-- doc-check: stage-and-verify expect='"passed": true' expect='"passed": false' -->
```sh
uv run --locked python -m agent_harness_evals.tasks verify parse-duration-v1 fixtures/public-tasks/parse-duration-v1/correct.patch
uv run --locked python -m agent_harness_evals.tasks verify parse-duration-v1 fixtures/public-tasks/parse-duration-v1/visible-tests-only.patch
```

The first prints `"passed": true`, with each of the five trusted tests
`passed`. The second prints `"passed": false`, and each trusted test is
`error`, meaning the unchanged code raised an exception instead of returning
a result. Its edited visible tests don't count. `verify` exits 0 either way;
read `passed` for the verdict.

### Score your own fix

Stage a workspace holding only what an agent sees:

<!-- doc-check: stage expect='"base_commit"' expect='"workspace": ".ahe-workspaces/parse-duration-v1"' -->
```sh
uv run --locked python -m agent_harness_evals.tasks stage parse-duration-v1 .ahe-workspaces/parse-duration-v1
```

It prints the workspace's base commit and path. Edit
`.ahe-workspaces/parse-duration-v1/durations.py` to meet the
[task statement](tasks/parse-duration-v1/prompt.md), and check it against the
visible tests with `python3 -m unittest` inside that directory. Then score it
with the trusted tests:

<!-- doc-check: score-your-edit expect='"task_id": "parse-duration-v1"' -->
```sh
git -C .ahe-workspaces/parse-duration-v1 add --all
git -C .ahe-workspaces/parse-duration-v1 diff --cached --binary HEAD > candidate.patch
uv run --locked python -m agent_harness_evals.tasks verify parse-duration-v1 candidate.patch
```

Until you edit it, the code fails the trusted tests. `.ahe-workspaces/` and
`candidate.patch` are ignored by Git. To start over, delete the workspace with
`rm -rf .ahe-workspaces/parse-duration-v1` and stage it again: `stage` refuses
a destination that already exists. [tasks/README.md](tasks/README.md)
describes the task format, the verifier's contract and its limits.

### Other fixture behaviours

The fixture agent can also misbehave in scripted ways, to show how each
outcome is recorded:

<!-- doc-check: fixture-attempt expect='"failures": []' expect='"status": "passed"' -->
```sh
uv run --locked python -m agent_harness_evals.tasks run parse-duration-v1 .ahe-results/attempts --fixture correct
```

`--fixture` takes one of these, each run on the same task:

| `--fixture` | What the stand-in agent does | Summary shows |
| --- | --- | --- |
| `correct` (the default) | Applies a correct fix | `passed`, score 1, no failures |
| `visible-tests-only` | Weakens the visible tests only | `failed`, score 0 |
| `unchanged` | Changes nothing | `failed`, score 0 |
| `transport-error` | Reports a provider connection error and exits | `unknown`, no score, one `transport` failure: an outage isn't counted against the agent |
| `crash` | Reports an agent error and exits 3 | `failed`, score 0, one `agent` failure |
| `hang` (add `--agent-seconds 2`) | Never finishes, so the deadline stops it | `failed`, score 0, an `agent` failure with code `deadline_timeout` |
| `leak` | Applies the correct fix while printing a fake API key | `passed`, score 1; the key appears only as `[REDACTED]` in `trace.json` |
| `report-environment` | Lists the names of the environment variables it was given, and changes nothing | `failed`, score 0, no failures; the names in `trace.json` show what reaches an agent |

Every fixture run exits 0: the exit code says the attempt was recorded, and
the summary says how it was scored.
[Attempt output](docs/attempt-output.md#failure-taxonomy) explains how each
outcome and failure class is recorded.

## Run a live agent

Each live agent uses the same commands as the quickstart, with three more
settings: which agent, where its pinned CLI is, and its sign-in file.
[Run a live agent](docs/live-agents.md) has each agent's install and sign-in
steps.

| Agent | Pinned CLI | Sandbox | Sign-in | Needs |
| --- | --- | --- | --- | --- |
| [Codex](docs/live-agents.md#codex) | 0.144.0 | Codex's own (bubblewrap) | ChatGPT (`codex login`) | Node.js 22.19+; bubblewrap on Ubuntu 23.10+ |
| [OpenCode](docs/live-agents.md#opencode) | 1.18.28 | bubblewrap | ChatGPT (`opencode auth login`) | Node.js 22.19+, bubblewrap |
| [Claude Code](docs/live-agents.md#claude-code) | 2.1.292 | bubblewrap | Claude subscription (`claude auth login`) | Node.js 22.19+, bubblewrap |
| [Pi](docs/live-agents.md#pi) | 0.85.0 | bubblewrap | ChatGPT Plus or Pro (`/login`) | Node.js 22.19+, bubblewrap |

For Codex, after its install and sign-in, in the same shell:

<!-- doc-check: live-codex skip="needs a ChatGPT sign-in and uses provider quota" -->
```sh
export AHE_ADAPTER=codex
export AHE_CODEX_BIN="$HOME/.ahe-codex-cli/node_modules/.bin/codex"
export AHE_CODEX_CREDENTIALS="$HOME/.ahe-codex/auth.json"
uv run --locked python -m agent_harness_evals.tasks preflight --config config.toml
uv run --locked python -m agent_harness_evals.tasks run parse-duration-v1 .ahe-results/attempts --config config.toml
```

A live run calls the provider with your account and uses your quota; it may
incur charges under your plan, and there is no cost estimate or spending cap.
API keys aren't supported. Keep sign-in files outside the checkout, readable
only by you; settings hold their paths, never their contents. Each agent
runs on your machine as you: its sandbox limits what it can write, not what
it can read. Use a virtual machine or a separate account when that matters
(see the [runner's limits](docs/attempt-output.md#limits)).

## Run the tests

<!-- doc-check: tests skip="runs the whole suite; the release gate runs it as its own step" -->
```sh
uv run --locked pytest -q tests
```

All tests pass. On a desktop the suite takes about two minutes; in a virtual
machine without hardware virtualization it can take about 15. Without
working bubblewrap, 8 sandbox tests are skipped, each with the reason
`needs a usable bubblewrap (bwrap)`; check bubblewrap as shown in
[Prerequisites](#prerequisites). The tests never call a provider: the
adapters are tested with stand-ins for each agent's CLI.

## Troubleshooting

| Symptom | Cause | Fix |
| --- | --- | --- |
| `python: command not found` or `Command 'python' not found` | Ubuntu has only `python3`. | Use the commands as written here (`uv run --locked python …` or `python3`). |
| `uv: command not found` right after installing uv | The current shell hasn't picked up `~/.local/bin`. | Run `. "$HOME/.local/bin/env"`, or open a new terminal. |
| `bwrap: setting up uid map: Permission denied`, or preflight says `version probe in its sandbox exited with status 1` | Ubuntu 23.10+ blocks user namespaces for bubblewrap. | Add the AppArmor profile in [Prerequisites](#prerequisites). |
| Codex's sandbox check, or a Codex attempt's `trace.json`, shows `bwrap: loopback: Failed RTM_NEWADDR: Operation not permitted`; the attempt scores 0 with an empty patch | Ubuntu 23.10+ blocks Codex's sandbox, so every command Codex runs fails. | Install bubblewrap with the AppArmor profile in [Prerequisites](#prerequisites); Codex then uses the system `bwrap`. |
| `pi --version` crashes with `does not provide an export named 'globSync'` (npm only warned `EBADENGINE`) | Ubuntu's `nodejs` is version 18; Pi needs 22.19 or newer. | Install Node 22 with nvm, as in [Prerequisites](#prerequisites). |
| The Inspect example exits 1 with `unknown flag: --format` | Docker Compose isn't installed; Ubuntu's `docker.io` doesn't include it. | `sudo apt-get install -y docker-compose-v2` |
| The Inspect example exits 1 with `Cannot connect to the Docker daemon` or `permission denied while trying to connect to the docker API` | Docker isn't running, or you aren't in the `docker` group yet. | Install Docker as in [Prerequisites](#prerequisites), add yourself to the group, then log out and back in. |
| Preflight says `version probe exited with status 127` | The agent's CLI runs `node`, which isn't on your search path in this shell. | Run `. "$HOME/.nvm/nvm.sh"`, or open a new terminal. |
| Preflight says `a Codex arm needs credentials.codex` (or another agent's) | The install is fine; there is no sign-in yet. | Expected before signing in. Sign in and export the credential path. |
| Preflight says `credentials.codex (from AHE_CODEX_CREDENTIALS) is not a usable path` | The variable points at a file that doesn't exist yet. | Sign in first, or unset the variable until you have. |
| Preflight says a credential `must name a file private to the current user` | Others can read the sign-in file. | `chmod 600` the file. |
| The visible-tests-only patch shows every test as `error` | Expected: the unchanged code raises an exception. | Nothing to fix; see [the shortcut example](#see-the-verifier-reject-a-shortcut). |
| `uv sync --locked` fails on a new machine without internet | The first install downloads dependencies. | Connect once; later runs work offline. |

## What's included

- One public task, `parse-duration-v1`, with a trusted verifier that scores a
  candidate patch against tests kept out of the agent's view.
- The attempt runner, from staging to a schema-validated result and trace,
  with a provider-free fixture agent and a published failure taxonomy.
- Adapters for Codex, OpenCode, Claude Code and Pi, each with a pinned version
  probe, a sandbox, and contract tests driven by a stand-in for the CLI.
- Selected production modules from the private harness, for native process
  recovery, evidence redaction, conformance normalization and task outcome
  records, with their tests and JSON schemas.
- Two [optional examples](docs/examples.md): a standard-library toy, also as an
  Inspect AI task, and a provider-free research interface.
- An attributed source patch for an experimental Codex runtime (no built
  binary), and a reference-only index of public benchmark repositories.

The private benchmark's tasks, hidden validators, run evidence, host setup,
credentials and comparative results aren't included. The
[architecture and coverage](docs/architecture-and-coverage.md) document lists
the components and their limits.

## Further reading

- [Case study](docs/case-study.md): why the verifier is separate, and what the
  edition does and doesn't claim.
- [Architecture and coverage](docs/architecture-and-coverage.md): components
  and limits.
- [Attempt output and failure taxonomy](docs/attempt-output.md): every
  artifact an attempt writes, and how failures are classified.
- [Run a live agent](docs/live-agents.md): install and sign-in for each agent.
- [Configuration and preflight](docs/configuration.md): every setting and
  environment variable.
- [Optional examples](docs/examples.md): the toy, Inspect AI and research.
- [Maintaining the edition](docs/publication.md): provenance, the publication
  audit, the curated public history and the release gate.

This repository's public history is curated from the edition's development
history; [maintaining the edition](docs/publication.md) explains how.

## License

The owner-written material is MIT licensed, Copyright (c) 2026 Kyle Merritt.
See [LICENSE](LICENSE). [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)
covers the upstream patch and the referenced repositories, which MIT doesn't
license.
