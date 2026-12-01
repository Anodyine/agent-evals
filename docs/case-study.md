# Building an evaluation harness that checks the work

A coding agent can exit successfully, say a task is finished, or change its
own tests without producing a correct implementation. This project separates
running the agent from deciding whether its work passes. The engineering
contribution is a Python execution and evidence pipeline around native coding
products, with independent behavioral verification and explicit failure
accounting.

The [source edition](../README.md) contains representative runnable components
from a private harness plus edition-authored public examples. **No
comparative result has been published.** The private harness's first planned
comparison ("Stage A", over a fixed set of SWE-bench-Live tasks) can't be run
from this edition. This case study
makes no claim about model superiority, comparative success rates, or latency.
Operational qualification of an adapter is separate from publishing a
controlled comparison. Comparative result publication remains a separate
workstream from releasing this source.

## From task to evidence

```text
public task -> staged Git workspace -> native product -> captured patch
captured patch -> trusted verifier -> schema-validated outcome and trace
```

Python owns staging, process lifecycle, patch capture, verification, redaction,
and result validation. The native product owns its agent loop. The adapters
invoke Codex, OpenCode, Claude Code, or Pi as installed CLIs rather than
reimplementing them as a common prompt loop. Each has a pinned version probe,
a user-supplied sign-in, and deterministic stand-in contract tests. Those
tests establish adapter behavior without provider calls; they do not establish
live provider compatibility or comparative performance.

The provider-free fixture exercises the same attempt path with a scripted
local process. Separately, an optional Inspect AI task integrates the synthetic
toy with an Inspect solver, independent scorer, and Docker sandbox. Docker
is needed for that Inspect example, not for the standard public task path.
The [architecture and coverage](architecture-and-coverage.md) document records
the components and their limits.

## Why the verifier is separate

The public task, `parse-duration-v1`, has an agent-facing prompt and workspace,
plus trusted tests that are never staged into that workspace. The runner
captures the final files as a patch against the staged Git base. The verifier
applies that patch to a fresh workspace and evaluates behavior with its own
tests; neither the agent's success message nor its edited visible tests decide
the score. The supplied `visible-tests-only.patch` illustrates the distinction:
weakening the visible tests while leaving the implementation broken fails the
trusted checks.

The public trusted tests are distributable and readable in this repository;
“hidden” here means excluded from the staged agent view, not secret from
someone who has the source. Candidate code runs in a separate process from
the trusted scoring process. This is process containment, not an operating
system security boundary. Native sandboxes constrain writes but do not
confine reads; OpenCode, Claude Code, and Pi use Linux bubblewrap and share
host networking. A reachable service acting as the user can also defeat the
write boundary. See the [task verifier contract](../tasks/README.md#contained-scoring)
and [runner limits](attempt-output.md#limits) before using untrusted code.

## Failures are evidence too

A provider outage is not evidence that an agent cannot solve a task. The
runner distinguishes transport, agent, verifier, and infrastructure failures.
Transport failures and missing trusted verdicts produce `unknown` outcomes,
which are left out of the attempts a success rate counts instead of being
scored as failures. An agent that stops can still be scored
on the patch it leaves; deadlines have explicit activity and authentication
rules rather than always becoming zero. The [failure taxonomy](attempt-output.md#failure-taxonomy)
defines the precedence.

Results retain task and arm identity (an *arm* is one agent configuration:
its CLI and pinned version, model, reasoning setting and sign-in kind),
lifecycle facts, timing, classified failures, and artifact digests. JSON schemas and consistency checks constrain
the records. Credential redaction applies before artifacts are written.
These mechanisms make individual attempts inspectable; their presence alone
is no evidence of a completed benchmark or a measured performance advantage.

## What a reader can run

Start with the [clean-checkout quickstart](../README.md#quickstart).
It installs locked dependencies, copies the portable TOML configuration,
preflights the setup, and runs the public task using the provider-free fixture.
Configuration accepts environment and explicit overrides without source edits;
machine paths and credentials remain separate from experimental identity.

For a live attempt, follow the [Codex installation and sign-in instructions](live-agents.md#codex),
then select that adapter and run the same preflight and public-task commands.
[Run a live agent](live-agents.md) also covers OpenCode, Claude Code, and Pi. Supply your own
supported subscription sign-in file outside the checkout; API keys are not
supported by these arms. Native runs use your account's quota and may incur
charges. Preflight makes no provider call and cannot prove reachability,
remaining quota, or live model access.

## Deliberate publication boundary

The edition includes source, schemas, focused tests, one owner-written public
task, fixtures, portable configuration, and an optional research interface.
Research is disabled by default; its fixture and caller-supplied bridge do not
ship an external service, and native attempts do not expose research tools.
The reference-only index of the Stage A tasks
(`data/stage-a-task-index.json`) lists upstream repositories, pinned revisions,
and license identifiers; it is not a runnable benchmark corpus. An attributed,
experimental patch to Codex's source (`vendor/codex-muse/`, which changes its
CLI and tool dispatch for the private harness's research tool) is included
without a built binary.

Private benchmark task inputs and hidden validators, run evidence, host and
account settings, credentials, unreleased research packages and redirects,
and comparative outcomes are excluded. Owner-written material is MIT licensed;
upstream-derived material retains its separate [notices](../THIRD_PARTY_NOTICES.md).

The [publication gate](publication.md#final-release-gate) runs a
clean-checkout fixture run, schema validation, independent replay and the
test suite on the exact candidate, and qualifies the Codex arm with one
signed-in native attempt. This repository is the edition's
[curated public history](publication.md#curate-the-public-lineage), built from
the development history and audited before it is published.
