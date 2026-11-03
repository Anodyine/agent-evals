# Attempt output and failure taxonomy

An attempt runs one public task through the same path a native arm takes:
stage the task's agent view, run a native process in it, capture the agent's
final files as a candidate patch, score that patch with the task's trusted
verifier, and record the result. The runner is
`agent_harness_evals/attempt.py`. Its lifecycle evidence and result follow the
private harness's prospective v2 outcome contract (`task_outcomes_v2.py`).

This edition's only native agent is the provider-free fixture in
`agent_harness_evals/fixture_agent.py`. It reads its prompt from stdin, writes
JSON events to stdout, and applies a fixed patch or fails in a scripted way,
with no model or provider calls. Native adapters for real agents are planned.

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

The output directory is created private (mode 0700). Each attempt writes a new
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
values the adapter leased and credential-shaped text are replaced with
`[REDACTED]`, and a write that would still contain one fails. The native
process starts with only `PATH`, `LANG`, and a private home and temporary
directory in its environment, so no credential reaches it unless an adapter
supplies one. A candidate patch is agent-written text, so `candidate.json`
holds its redacted copy; its `sha256` and `bytes` name the exact patch scored.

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
in, and a short `message`. The class says whose failure it was:

| Class | Codes | Meaning | Primary outcome |
| --- | --- | --- | --- |
| `transport` | `provider_failure`, `authentication_failure` | The agent's exchange with its model provider failed | `unknown`, outside the capability denominator |
| `agent` | `agent_failure` | The native process ended without completing | Scored on what it left in the workspace |
| `agent` | `deadline_timeout`, `candidate_oversized` | The agent overran its deadline, or left files or a patch over the capture limits | `failed`, score 0; a deadline timeout without observed agent activity is `unknown` |
| `verifier` | `candidate_patch_rejected`, `verifier_timed_out`, `verifier_report_unavailable`, `verifier_unavailable` | The trusted verifier gave no verdict | `unknown`, outside the capability denominator |
| `infrastructure` | `workspace_unavailable`, `native_process_unavailable`, `candidate_capture_failed` | The harness could not stage, start, or capture | `unknown`, outside the capability denominator |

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

## Limits

The runner starts the native process directly on the host as the current user,
in its own process session, whose process group is killed at the deadline; a
process that leaves that group survives it. That is safe for the fixture,
whose behavior is fixed. A real agent with shell access could read or change
anything that user can, including the public task's trusted tests in this
checkout; native adapters must supply their own sandbox. Native usage is
recorded as unavailable for the fixture.
