# Agent Harness Evaluations: public source edition

This is a curated source snapshot of a private evaluation harness. The
`SOURCE_REVISION` file identifies the private source commit used to build it.
The public Git history begins with one root commit; it does not reproduce the
private repository's commits or branches.

The included toy demonstrates the central evaluation seam: run a native
process against a disposable workspace, then score its output with trusted
behavioral checks outside the candidate's test suite. Its "agent" is a fixed
local fixture. The toy makes no model or provider calls and its scores are **not**
comparative benchmark results.

## Run the toy

Requires Python 3.12 or newer. From a clean checkout:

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
| `paths.output_dir` | `AHE_OUTPUT_DIR` | Required output directory, created private (mode 0700) on first write; an existing one must not be a symlink or be accessible by group or others |
| `run.adapter` | `AHE_ADAPTER` | `fixture` by default; also accepts `codex`, `opencode`, `claude-code`, `pi` for later native runners |
| `install.codex` | `AHE_CODEX_BIN` | Optional executable path |
| `install.opencode` | `AHE_OPENCODE_BIN` | Optional executable path |
| `install.claude-code` | `AHE_CLAUDE_CODE_BIN` | Optional executable path |
| `install.pi` | `AHE_PI_BIN` | Optional executable path |
| `research.enabled` | `AHE_RESEARCH_ENABLED` | `false` by default; a TOML boolean, or `true`/`false` in any case from the environment |
| `research.endpoint` | `AHE_RESEARCH_ENDPOINT` | Required when research is enabled: an HTTPS URL without embedded credentials, query, or fragment |

Paths are resolved relative to the TOML file, including paths supplied by
environment variables. An empty environment variable counts as unset. An
application may also pass explicit overrides to `load_config`, keyed
`task_source`, `output_dir`, `adapter`, `research_enabled`,
`research_endpoint`, or `install_<adapter>` (such as `install_claude_code`),
with paths as strings or path objects; precedence is defaults, TOML,
environment, then explicit overrides. An unknown section or setting is
rejected without naming it; an unknown setting's message names its section.
An invalid value fails with a message
naming its setting, and the environment variable when one supplied the value.
No message echoes a supplied path or URL. Adapter choice and
install paths are machine settings, separate from frozen experimental arm and
corpus identity. The toy runner accepts only `fixture`; native runners, their
credential preflight, and the optional research implementation are planned.

An optional Inspect AI version of the same task is in
`inspect_tasks/toy/task.py`. It requires Inspect AI 0.3.261 and Docker; the
standard library toy above requires neither.

## Stage and verify a public task

The `tasks/` directory is a public task source with one task,
`parse-duration-v1`. Its trusted tests are kept apart from the files an agent
sees. These commands need Python 3.12 and Git, and no private archive:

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

## What this edition contains

See [architecture and coverage](docs/architecture-and-coverage.md) for the
current public components, planned additions, and explicit limits.

- A synthetic task and deterministic provider free execution and verification.
- A public task source with one owner-written task, `parse-duration-v1`, and
  a trusted verifier that scores a candidate patch against hidden tests,
  with the candidate's code contained in a separate process.
- An attempt runner that takes a public task through a native process,
  patch capture, and the trusted verifier to a schema-validated result and
  trace, with a provider-free fixture agent and a published failure taxonomy.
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

With [uv](https://docs.astral.sh/uv/) and Docker installed, the pinned
dependency set can run the selected module tests:

```sh
uv sync --locked
uv run --locked pytest -q tests
```

The Inspect form of the toy uses the same trusted cases in a Docker sandbox.
It is optional; `python -m toy_harness.run` is the no-install route. To run it:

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
