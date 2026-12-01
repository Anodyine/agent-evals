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
A Codex adapter runs OpenAI's Codex CLI through the same path, selected and
preflighted through the public configuration with a user-supplied ChatGPT
sign-in; its contract tests use a deterministic stand-in for `codex`.
An OpenCode adapter runs the OpenCode CLI the same way, in a bubblewrap
sandbox, with its own stand-in for `opencode`. A Claude Code adapter runs
Anthropic's Claude Code CLI in the same sandbox, with a user-supplied Claude
subscription sign-in and a stand-in for `claude`. A Pi adapter runs the Pi
coding agent CLI in the same sandbox, with a user-supplied ChatGPT sign-in
and a stand-in for `pi`.
It also contains a reference-only task index and an attributed source patch
for an experimental Codex runtime. The task index does not supply runnable
task inputs. The patch does not supply a built binary.

## Planned coverage and limits

| Capability | Intended public form | Current limit |
| --- | --- | --- |
| Task source | Distributable public task with a separate trusted verifier | One public task; scoring contains the candidate by process, not by operating system sandbox |
| Configuration | Validated TOML, environment, and explicit overrides for task source, output, adapter, install paths, credentials, and optional research | The toy consumes the path and output settings; the attempt runner takes its paths as arguments and reads the adapter, install paths, and credentials from `--config`; research integration is still planned |
| Runner | Attempt lifecycle, capture, independent scoring and explicit failure records | Native agents run on the host as the current user: the fixture without a sandbox, Codex with its own sandbox confining the writes and network of the commands it runs but not their reads, and OpenCode, Claude Code, and Pi each in the same bubblewrap sandbox, confining their writes, short of a reachable service acting as the user, but not their reads or network; every attempt is operational qualification, not a comparative result |
| Native adapters | Codex, OpenCode, Claude Code and Pi with deterministic fixtures | All four are published: each with a pinned version probe, a stand-in fixture, and a user-supplied sign-in, ChatGPT for Codex, OpenCode, and Pi and a Claude subscription for Claude Code; their live runs are the user's, OpenCode, Claude Code, and Pi need Linux with bubblewrap, and Codex needs bubblewrap too on Ubuntu 23.10 and later. Pi runs in its JSON event mode rather than the private arm's RPC mode |
| Optional research | Public interface with a disabled or fixture implementation | No external research service ships with the edition |
| Verification | Schemas, representative contract tests, and independent replay of a retained public candidate | The [publication gate](publication.md#final-release-gate) binds verification and owner review to the exact release commit |

Each native tool and provider keeps its own terms and requires user-supplied
installation and credentials. Upstream task repositories and datasets keep
their own rights. The edition excludes private task inputs and validators,
run evidence, machine and account configuration, unreleased service packages,
and comparative benchmark outcomes. See [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md)
for the material already included. No complete comparative benchmark result
is claimed by this source edition.
