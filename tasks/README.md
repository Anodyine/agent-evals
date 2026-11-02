# Public tasks

Each directory here is one distributable task. The task source in
`agent_harness_evals/task_source.py` lists and loads these directories, and
stages a task for an agent; the trusted verifier in
`agent_harness_evals/task_verifier.py` scores what the agent produced. Neither
needs a private archive, host, or service.

## Task format

```text
tasks/<task-id>/
├── task.toml     # manifest: schema, id, title, license, provenance
├── prompt.md     # the statement given to the agent
├── workspace/    # agent view: the starting files the agent edits
└── verifier/     # grader view: trusted test_*.py files, never staged
```

`task.toml` holds exactly these keys, all required:

| Key | Value |
| --- | --- |
| `schema` | `"public-task/1"` |
| `id` | the directory name: lowercase letters, digits, and hyphens |
| `title` | a short human title |
| `license` | the SPDX identifier covering the task's files |
| `provenance` | where the task came from and who wrote it |

A task may not contain symlinks. Loading fails with a message that names the
task and the problem, and never echoes a path.

## Staging and scoring

Staging copies only `workspace/` into a new directory and commits it as a Git
base commit with a fixed author and date, so the same task always stages to
the same base commit. The trusted tests are not copied.

A candidate is the patch from that base commit to the agent's final files,
for example `git diff --cached --binary <base-commit>` after `git add --all`.
The verifier stages a fresh copy of the agent view, applies the patch, and
runs the `verifier/` tests against it with Python's `unittest` in a separate
isolated process. The trusted tests load from their own directory, ahead of
the agent's files, so nothing the agent adds under their names (a file,
package, compiled module, or cached bytecode) stands in for them, and edits to
the visible tests in `workspace/` do not affect the score. The report is:

```json
{"task_id": "parse-duration-v1", "passed": true,
 "tests": {"test_combined_parts": "passed", "...": "passed"}}
```

Each test is `passed`, `failed`, or `error`, and `passed` is true only when
every trusted test passed. A skipped test counts as `failed`, and a trusted
test that reports no outcome counts as `error`. A patch that does not apply, a
run that exceeds the time limit (60 seconds by default), or a run that does
not produce the verifier's own report gives `"passed": false` with an `error`
instead of `tests`.

The verifier is independent of the agent's own account of its work, but it
does not sandbox the candidate: scoring imports the candidate's code into the
scoring process as an ordinary user. The report line carries a random value
the candidate is not given, so a candidate that only prints a report is not
believed, but one written to subvert the scoring process, for example by
reading that value from it and forging the report, could do so. Contained
scoring belongs to the native runner, which is not part of this edition yet.

## Included task

`parse-duration-v1` asks for a fix to `durations.parse_duration`, which turns
compact durations such as `1h30m` into seconds. Its visible tests cover two
cases; its trusted tests, which are its expected outcome, cover every unit,
values past a clock's range, very large values, leading zeros, combined parts,
all-zero parts, whitespace, the result type, and twenty-two invalid inputs.
The task, its trusted tests, and the candidate patches in
`fixtures/public-tasks/parse-duration-v1/` were written for this edition by
its owner, have no upstream source, and are MIT licensed under the root
[LICENSE](../LICENSE). They are not drawn from any benchmark.
