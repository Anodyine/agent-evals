# Third party notices

The MIT license at the root covers only material Kyle Merritt may license.

`vendor/codex-muse/research-dispatch.patch` is a patch against OpenAI Codex
at the upstream source revision recorded in `vendor/codex-muse/release.json`.
OpenAI Codex is Copyright 2025 OpenAI, as recorded in the
[upstream NOTICE](https://github.com/openai/codex/blob/767822446c7a594caa19609ca435281a9ec67e0d/NOTICE).
This edition distributes a modified version of the upstream source in patch
form under Apache-2.0. The patch changes the CLI and tool dispatch, adjusts
related tests, and updates the Cargo lockfile. The license text is in
`LICENSES/Apache-2.0.txt`.

`data/stage-a-task-index.json` lists public upstream repositories and their
license identifiers. The index contains references only. Each upstream
repository retains its own license; this edition grants no rights to its
source code, dataset content, tasks, or patches.

The public task in `tasks/parse-duration-v1/` and its candidate patches in
`fixtures/public-tasks/` were written for this edition by its owner, have no
upstream source, and are covered by the root MIT license.

The lockfile includes Inspect AI for the optional Inspect demonstration.
Python dependencies and native CLIs are installed from their own distributions
under their respective terms. This edition redistributes the Codex/Muse source
patch and its build metadata. Native tool binaries and container images are
obtained separately.

The per-file candidate inventory in `publication-manifest.json` records licenses
and source origins for review. It does not expand these license grants or
replace upstream attribution and the owner's release approval.

## Optional research boundary

The Python research protocol, deterministic example and callable RelayView bridge
are edition-authored MIT code. No RelayView package or service is redistributed.
Users must separately obtain any third-party client and service rights; the MIT
license grants no rights to excluded software or retrieved content.
