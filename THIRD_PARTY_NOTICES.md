# Third party notices

The MIT license at the root covers only material Kyle Merritt may license.

`vendor/codex-muse/research-dispatch.patch` is a patch against OpenAI Codex
at the upstream source revision recorded in `vendor/codex-muse/release.json`.
The patch modifies upstream Apache License 2.0 code. Upstream attribution and
the Apache 2.0 terms are preserved in `LICENSES/Apache-2.0.txt`. The patch is
identified separately from the owner's MIT licensed work.

`data/stage-a-task-index.json` lists public upstream repositories and their
license identifiers. The index contains references only. Each upstream
repository retains its own license; this edition grants no rights to its
source code, dataset content, tasks, or patches.

The public task in `tasks/parse-duration-v1/` and its candidate patches in
`fixtures/public-tasks/` were written for this edition by its owner, have no
upstream source, and are covered by the root MIT license.

Inspect AI is an optional dependency for the Inspect demonstration task and
is installed from its own distribution; its source is not vendored here.
