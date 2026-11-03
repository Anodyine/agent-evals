# Architecture and coverage

The intended source edition follows a public task through a configurable task
source, a native agent adapter, execution and capture, then an independent
verifier and a machine-readable result. The verifier checks the produced
artifact; it does not accept the agent's own success report as a score.

```text
public task source -> attempt runner -> native adapter -> captured artifact
                                              |
captured artifact -> independent verifier -> result and failure record
```

## Current coverage

The edition contains a provider-free synthetic toy, deterministic execution
and independent checks, selected process and security utilities, outcome
schemas, focused tests, and an optional Inspect AI form of the toy. A public
task source lists, loads, and stages the owner-written `parse-duration-v1`
task, and a trusted verifier scores a candidate patch against tests the agent
never sees, with the candidate's code contained in a separate process; see
[tasks/README.md](../tasks/README.md). An attempt runner takes that task
through the full path with a provider-free fixture agent: stage, native
process, capture, trusted verifier, and a schema-validated result and trace
whose failures are classed as transport, agent, verifier, or infrastructure;
see [attempt output and failure taxonomy](attempt-output.md).
It also contains a reference-only task index and an attributed source patch
for an experimental Codex runtime. The task index does not supply runnable
task inputs. The patch does not supply a built binary.

## Planned coverage and limits

| Capability | Intended public form | Current limit |
| --- | --- | --- |
| Task source | Distributable public task with a separate trusted verifier | One public task; scoring contains the candidate by process, not by operating system sandbox |
| Configuration | Validated TOML, environment, and explicit overrides for task source, output, adapter, install paths, and optional research | The toy consumes the path and output settings; the attempt runner takes its paths as arguments, and native adapters and research integration are still planned |
| Runner | Attempt lifecycle, capture, independent scoring and explicit failure records | The provider-free fixture is the only native agent; it runs on the host without a sandbox, and every attempt is operational qualification, not a comparative result |
| Native adapters | Codex, OpenCode, Claude Code and Pi with deterministic fixtures | Live adapters and credential preflight are not included yet |
| Optional research | Public interface with a disabled or fixture implementation | No external research service ships with the edition |
| Verification | Schemas and representative contract tests | Full clean-clone and live acceptance remain pending |

Each native tool and provider keeps its own terms and requires user-supplied
installation and credentials. Upstream task repositories and datasets keep
their own rights. The edition excludes private task inputs and validators,
run evidence, machine and account configuration, unreleased service packages,
and comparative benchmark outcomes. See [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md)
for the material already included. No complete comparative benchmark result
is claimed by this source edition.
