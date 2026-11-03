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
runs the `verifier/` tests against it with Python's `unittest`. The report is:

```json
{"task_id": "parse-duration-v1", "passed": true,
 "tests": {"test_combined_parts": "passed", "...": "passed"}}
```

Each test is `passed`, `failed`, or `error`, and `passed` is true only when
every trusted test passed. A skipped test counts as `failed`, and a trusted
test that reports no outcome counts as `error`. Tests are reported by method
name; tests of the same name in different classes share an entry, which holds
the worst of their statuses. A class or module fixture that fails adds an
`error` entry of its own: unittest's, such as `setUpClass (module.Class)`, or
`class or module fixture` when the candidate was lost in one. A patch that
does not apply, or a scoring run that exceeds the time limit (60 seconds by
default) or ends without the verifier's signed report before its trusted tests
have loaded, gives `"passed": false` with an `error` instead of `tests`.
`schemas/verifier-report-v1.schema.json` publishes this shape.

### Contained scoring

The trusted tests run in a scoring process that never imports the candidate's
code. They load from their own directory, and the agent's files are never on
that process's import path, so nothing the agent adds under a trusted test's
name (a file, package, compiled module, or cached bytecode) stands in for it,
and edits to the visible tests in `workspace/` do not affect the score. When a
trusted test imports one of the agent's modules (which may not take a
standard-library name), it gets a stand-in whose attributes are functions:
each call runs in a separate candidate process, and only the arguments, the
return value as JSON data, and any exception as the builtin types it is that
can be raised from its message (its first 65,536 characters) (a `ValueError`
subclass arrives as `ValueError`, one that is also a `KeyError` as both, and a
`UnicodeEncodeError` as `UnicodeError`) cross between the two. So a trusted
test may use the agent's modules only by calling their functions, and observes
only what they return or raise: arguments cross as copies, so a change the
candidate makes to one never reaches the test, and neither does anything it
prints or logs. An argument or result that JSON does not carry unchanged, such
as a tuple, a dictionary with keys that are not text, NaN, or infinity, makes
the calling test an error, as does an answer over 1 MiB. No candidate code
runs until a test calls one: a call made while the trusted tests load, at
module level, fails that module's load instead, which the report records as an
`error` under the module's name. A trusted test must also import every other
module it needs when it loads: once the tests have loaded, the scoring process
imports nothing new from files, because the candidate's user can write into
its import path. A module planted there never runs in the scoring process, and
an import made later makes the calling test an error. That includes modules
the standard library loads lazily, such as `_strptime` for
`datetime.strptime`, `unittest._log` for `assertLogs`, or a codec for
`bytes.decode`: import them with the test. Scoring a new task's correct patch
shows any such import as an error.

The candidate process starts with no inherited environment, so it sees no
credential, and with its own home and temporary directories, its own process
session, and limits on CPU time, memory, file size, and open files. Its calls
share half the time limit; a call that overruns or crashes ends that process,
the next call starts a fresh one, and once the share is spent every remaining
call fails. A candidate that never answers therefore gets its tests counted as
errors, a failing verdict, rather than leaving the task unscored. A call that
cannot be sent, that the candidate never answers, or that ends with something
other than an ordinary exception (such as `SystemExit`) makes the calling test
an error that no `assertRaises(Exception)` can mistake for the exception it
expects (in a class or module fixture, that fixture and every test not yet
run), and a `StopIteration` arrives as `RuntimeError`, so it cannot end a
trusted loop early.

The scoring process signs two lines with a key the candidate is never given:
the trusted tests it loaded, before any candidate code runs, and their
statuses at the end. The verifier believes only signed lines. If the scoring
process dies from a signal, or stops answering until the time limit, after
its tests loaded, every test it loaded is an `error`, so a candidate
that kills or freezes it fails rather than leaving the task unscored.

On Linux the scoring process marks itself non-dumpable before reading the
key, and the process running the verifier is non-dumpable while a scorer runs.
Other processes of the same user then cannot read their memory or open their
pipes through `/proc`, so the candidate can neither read the key nor write
into or drain the report. The scoring process is also a subreaper: processes
the candidate starts stay below it, detached or not, and are killed before
the statuses are signed, and at the time limit the verifier stops and kills
that whole tree. Candidate code therefore cannot make this scoring run's
verdict a pass: not by printing a report, editing the assertions, stopping the
test run, or attacking the scoring process.

Containment is by process, not by operating system sandbox. The candidate
process runs as the current user, with the network and that user's files
available, the public trusted tests and the Python installation later runs use
included. It can signal any of that user's processes: killing the one running
the verifier ends scoring with no report at all. It can start processes
outside the scoring process's tree through the user's own services, such as a
`systemd --user` unit or a cron job, and those outlive scoring. It could read
the key from the verifier's process only where the kernel lets a process read
an ancestor's memory (for example Linux with Yama `ptrace_scope` 0). A process
of the user that is already running when scoring starts, such as one an agent
left behind, could race the scoring process for the key before it closes
itself. Outside Linux, neither process is closed to others and detached
processes are not reaped. For an untrusted candidate, run scoring in a
container or virtual machine.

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
