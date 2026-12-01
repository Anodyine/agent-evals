# Maintaining and reviewing the source edition

Kyle Merritt maintains this edition and licenses the owner-written material
under MIT. The Codex-derived patch remains Apache-2.0, and the task index grants
no rights to the upstream material it references. See `THIRD_PARTY_NOTICES.md`.
The edition has its own incremental development history after its initial
fresh root; its public history is curated from it (see
[Curate the public lineage](#curate-the-public-lineage)).
Changes are developed and reviewed here; the private harness supplies review
inputs and is never merged or mirrored into this repository.

## Porting a component

1. Select a bounded capability and read its private inventory rows. The full
   private path matrix stays private. Its classifications propose actions:
   publish still requires review, transform requires a portable public edit,
   substitute requires a public implementation, and exclude permits no copy.
   Newly added private paths default to excluded until reviewed.
2. Review the actual input at a pinned revision. Replace host, account,
   archive and service assumptions with configuration or deterministic public
   fixtures. Keep private tasks, scorers, evidence, credentials, host registries
   and unreleased packages outside the edition. The owner-written public task
   and its trusted verifier are intentionally distributable examples.
3. Write failing contract tests at the issue's agreed seams, implement the
   portable component here, and reconcile its behavior and limits in the docs.
4. Add or update each affected entry in `publication-manifest.json`. Record
   its SHA-256, license and origin. `edition-authored` means constructed here;
   `private-port` means unchanged private bytes; `private-derived` means
   transformed private input; `upstream-derived` needs upstream attribution.
   Derived and port entries name the source path and full source revision.
   `license-text` records the canonical Apache license URL and pinned source
   digest, rather than claiming owner authorship of the license itself.
   Preserve existing provenance when updating a digest. Do not treat a digest
   update as rights approval. Record additional inputs and review concerns in
   the entry's notes and the PR when one source path is insufficient.
5. Review the entire diff, inventory and notices, commit them together, run
   focused checks on that exact head, and retain the audit receipt on the PR.
   Repeat after any later change. Ordinary reviewed PRs preserve the
   development history; never force-push it or import private refs.

`SOURCE_REVISION` identifies the original private extraction input. It is not
an assertion that all current files match that revision. The manifest records
per-file inputs; edition-authored replacements and later transformations can
have different origins. The manifest is a candidate inventory for review, not
an owner approval record. Existing entries describe the curation already in
this repository; their presence does not resolve an audit finding.

For an edited file, calculate its new digest before updating its entry:

```sh
sha256sum README.md
```

Apply the same command to each changed file. New files require an explicit
entry, rather than automatic directory-wide admission. The manifest alone has
no entry for itself, avoiding a recursive digest; its committed Git blob ID
and all of its bytes are bound to and scanned by the audit receipt.

## Audit an exact candidate

Requires Python 3.12+ and Git, a complete local history, and a clean candidate
commit. There are no provider calls, credentials, private mounts or dependencies
beyond the standard library. An owner audit also needs the private reference
file described next.

The real private domains, home paths and other private names the owner wants
kept out of publication are never committed, so the source cannot leak them.
The owner lists them in a private reference file, one literal per line, and
names it with `AHE_PRIVATE_REFERENCES`. Keep the file outside the repository
(or git-ignored) and readable only by the owner. This creates it with reserved
placeholder names:

```sh
private_references="$HOME/.config/agent-harness-evals/private-references.txt"
mkdir -p -m 700 "$(dirname "$private_references")"
(umask 077 && printf '%s\n' git.example.invalid redirect.example.invalid > "$private_references")
export AHE_PRIVATE_REFERENCES="$private_references"
```

Then edit the file so it lists the real values in place of the placeholders.
Blank lines are ignored, and surrounding whitespace is trimmed. Each entry
matches case-insensitively anywhere in a blob, a path or commit metadata.
Concrete home directories are always flagged, so the file needs no home path.
An audit that still lists only the placeholders is not an owner audit.

From the candidate checkout:

```sh
git status --short
git rev-parse HEAD
test -f "$AHE_PRIVATE_REFERENCES"
mkdir -p -m 700 .ahe-results
python -m agent_harness_evals.publication_audit --revision HEAD > .ahe-results/publication-audit.json
```

A clean status prints nothing. The audit reads committed Git objects, ignoring
working-tree and index edits; commit intended changes first. Exit 0 means its
checks passed, 1 means findings require review, and 2 means the candidate could
not be audited (for example an incomplete clone, local grafts, or a
malformed/missing manifest, or a private reference file that is missing,
empty or not UTF-8). Local `info/grafts` files and `GIT_GRAFT_FILE`
overrides are rejected because they can hide parent commits. Git replacement
objects are disabled for all reads.
Never interpret an error or an empty report as passing. Preserve a failed
receipt, fix its cause, and rerun against the new exact commit.

The receipt binds the commit, tree, manifest blob, scanner source digest and
secret-rule source digest. Its `private_references` field records whether a
private reference file was supplied, how many entries it had and the SHA-256
of its bytes, never its values or location. Without `AHE_PRIVATE_REFERENCES`
the audit still runs and records `"supplied": false`, but it can then
recognize only the built-in patterns; an owner audit must supply the file.
The audit checks inventory coverage and byte digests, license/provenance
fields, the edition's original root, and every reachable commit on **both
sides of merges**. Every historical tree is examined, including
deleted paths and old blob versions. Symlinks and submodules are findings,
never followed. Commit metadata includes author, committer, message and any
signature. Findings name rules, commit/blob IDs and hashed paths, without
printing the matching content or a potentially sensitive filename. Locate
objects locally with `git ls-tree -r HEAD`, `git log`, and `git cat-file` after
reviewing the receipt; keep detailed investigation and receipts private.

The conservative text checks cover credential shapes, any concrete `/home/`
or `/Users/` directory, the supplied private references, private tracker
numbers and branch names, private IPv4 ranges and host-key fingerprints.
Excluded path classes cover private evidence, hosts, research packages,
workflow plumbing and private benchmark material.
An inventory entry cannot override those exclusions. There is no blanket
fixture, test or documentation bypass: synthetic keys and harmless references
still produce findings. The tool has no suppression flag. The only exception is
the reviewed list below.

### Accepted findings

Some older blobs match a conservative rule without disclosing anything. For
example, a synthetic canary credential in a redaction test, or a numbered
collision suffix in a docstring. When such a blob can't be rewritten, because
it belongs to the unchanged edition root or to history that will be published,
the owner can accept that one finding in the `accepted_findings` list of
`publication-manifest.json`:

```json
{"path": "tests/test_security.py", "blob": "<40-hex blob ID>",
 "rule": "secret-shaped", "reason": "Synthetic canary credentials ..."}
```

- An entry suppresses one rule on one exact blob at one path. The same bytes
  at another path, any edit to the file (which gives a new blob ID), path-name
  matches and every other rule are still reported.
- Only `secret-shaped` and `tracker-reference` can be accepted.
  `private-reference`, `host-identity`, excluded paths, inventory checks and
  commit metadata never can. An unacceptable rule, a malformed entry, a
  duplicate, or an entry for an excluded path makes the audit exit 2.
- The audit reads the list from the audited commit's own manifest, so a public
  reviewer sees the exact list that was applied. The receipt's
  `accepted_findings` field records how many entries were listed and applied,
  and the SHA-256 of the list's canonical JSON.

Each content finding in an audit receipt names its `blob` and its
`path_sha256`. Review candidates from a receipt whose audit had
`AHE_PRIVATE_REFERENCES` set; without it, a blob holding a private value can
look acceptable. This prints each blob from the receipt written above whose
only findings are `secret-shaped` or `tracker-reference` content matches,
leaving out any blob that also has a finding that can't be accepted, such as a
private reference or an excluded path:

```sh
python -c "
import json, sys
receipt = json.load(open(sys.argv[1]))
if not receipt['private_references']['supplied']:
    sys.exit('Rerun the audit with AHE_PRIVATE_REFERENCES set.')
findings = [f for f in receipt['findings'] if 'blob' in f]
acceptable = {'secret-shaped', 'tracker-reference'}
blocked = {f['blob'] for f in findings if f['rule'] not in acceptable or 'location' in f}
print('\n'.join(sorted({f['blob'] for f in findings} - blocked)))
" .ahe-results/publication-audit.json |
while read -r blob; do
    printf '\n== %s\n' "$blob"
    git log --first-parent -m --format= --name-only --find-object="$blob" HEAD | sort -u
    git cat-file -p "$blob"
done
```

Each block lists the blob's paths in the first-parent snapshots that the
builder publishes, then its content. A block with no path is a blob that
appears only on a merged side branch; it never reaches the curated lineage and
needs no entry. Read
every match and confirm that it is synthetic or harmless, then add one entry
per path and rule that says why in its `reason`. Prefer rewriting the current
file. An accepted entry only covers bytes that can no longer change.

This is a bounded automated aid, not proof that every secret, encoded value,
IPv6 address, machine name, third-party right or hidden task was recognized.
The owner still reviews the exact content, inventory, rights and history.
Check the source of the auditor as part of that review; running an unreviewed
candidate's own program cannot independently certify the candidate. Only the
requested commit's reachable history is covered: local branches, tags and
internal refs are not publication inputs, and `git push --mirror` is forbidden.
If tags or additional refs are proposed, audit their objects and metadata as
part of a separate explicit release review before including them.

## Curate the public lineage

The development repository keeps its complete incremental history as the
source of record, including workflow files, tracker-numbered merge messages,
older fixture versions and personal commit identities. A deletion at the tip
leaves those earlier versions reachable, so the development history is never
published directly. The published history is an owner-approved rewritten
lineage that `scripts/curate_history.py` builds from an exact development
commit:

- The edition root is kept unchanged, so the audit's root check holds.
- Each first-parent step after the root, normally one reviewed merge, becomes
  one snapshot of that step's tree. Paths in the audit's excluded classes are
  removed, and their entries are dropped from that snapshot's
  `publication-manifest.json`; every other manifest byte keeps its order.
- Each snapshot is checked with the audit's own content rules, including the
  private references. The source commit's
  [accepted findings](#accepted-findings) apply to every snapshot, as the audit
  of the curated tip applies them. A snapshot with any other finding merges
  into the next one, so every clean boundary survives and no curated commit
  holds a finding that isn't accepted. If the final snapshot still has
  findings, the builder reports the rule counts and creates no branch.
- A curated commit's subject is the source pull request title without tracker
  numbers or branch names. A commit that absorbed earlier snapshots lists their
  titles as bullets. Source message bodies, including review links, are
  dropped. A title that names a URL, or a curated message or identity that
  still matches an audit rule, fails the build instead of being published.
- Every curated commit uses the given author and committer name and email, and
  the author and committer dates of the last source commit it contains. The
  same source, root and identity always give the same commit IDs.
- Only Git objects and one new local branch are written. The builder never
  fetches, pushes, or changes remotes, other refs, the index or the working
  tree. It refuses an existing branch unless the branch already holds the
  identical result.
- The private receipt (mode 600) records the source commit and tree, each
  curated commit and tree, which source commits each one absorbed and why (rule
  names and counts only), the private reference file's count and digest, the
  accepted-findings count and digest, and the SHA-256 of the builder's own
  source.

The builder uses the same private reference file as the audit and refuses to
run without it. In a clean development checkout at the exact commit to curate,
first enter the approved publication email at this prompt:

```sh
printf 'Approved publication email: ' && read -r publication_email
```

Then, in the same shell, run:

```sh
(
    set -eu
    test -z "$(git status --porcelain)"
    test -f "$AHE_PRIVATE_REFERENCES"
    test -n "$publication_email"
    source_commit=$(git rev-parse HEAD)
    mkdir -p -m 700 .ahe-results
    python -m scripts.curate_history --source "$source_commit" --branch publication/main \
        --name 'Kyle Merritt' --email "$publication_email" \
        --receipt ".ahe-results/curation-$source_commit.json"
)
```

Exit 0 prints the curated commit and tree. Exit 1 reports why curation
stopped or was refused (for example remaining findings, an unknown source or
root, an existing branch at a different commit, or a receipt path that already
exists), with rule counts but never matching content. Exit 2 means the
repository, the source manifest or its accepted findings, or the private
reference file could not be read. The builder checks
content rules only; verify the result independently with the audit, which also
checks the tip's inventory, digests and root:

```sh
git rev-list --parents publication/main | awk 'NF > 2' | wc -l
git log --format='%an <%ae>|%cn <%ce>' publication/main | sort | uniq -c
python -m agent_harness_evals.publication_audit --revision publication/main \
    > ".ahe-results/curated-audit-$(git rev-parse publication/main).json"
```

The first command prints `0` for a linear lineage. The second lists the
approved identity on every commit except the edition root. The audit must exit
0 and record `"supplied": true` for the private references. Review the
receipt's absorbed findings, then take the curated tip through the final
release gate below. Keep the receipts private and never push the curated
branch without the owner's approval.

## Check the documented commands

`scripts/check_docs.py` keeps the reader-facing documentation honest. It checks
that every relative link in `README.md` and `docs/**/*.md` resolves to a
tracked file and that every `#anchor` matches a heading, using GitHub's heading
slugs. It then runs the marked shell blocks of `README.md`, then
`docs/examples.md`, in order, the way a
first-time reader would, in a fresh clone of the current commit with a fresh
home and an allowlisted environment. Each block runs with `sh -eu` in the
checkout root.

A fenced `sh` block opts in with an HTML comment on the line directly above
its fence. Rendered Markdown hides the comment:

```text
<!-- doc-check: quickstart expect='"status": "passed"' expect='"score": 1' -->
```

- The first word names the block: lowercase letters, digits and hyphens,
  unique within the file.
- `expect='...'` (repeatable) is text that must appear in the block's
  combined output.
- `skip='reason'` reports the block as skipped with that reason instead of
  running it. Use it for blocks that need credentials, Docker or a provider.
- Values follow shell quoting. Any other key, a marker that isn't directly
  above a `sh` fence, or a duplicate name fails the check.

A failing command or a missing expected fragment fails the check, naming the
file, the line of the block's opening fence, and the block. Mark every
provider-free block on the getting-started path, and give it at least one
`expect` taken from real output.

From a clean checkout, with network access for `uv sync`:

```sh
uv run --locked python -m scripts.check_docs
```

Exit 0 prints JSON with the commit, `"links": "passed"`, and each block's
`passed` or `skipped` status with its reason. Exit 1 names what failed. The link
check alone also runs offline in the test suite
(`tests/test_check_docs.py`), and the complete release gate runs the whole
check as its `docs` step.

## Final release gate

Run the following steps on a checkout of the curated tip, not the development
history.

### Clean-checkout acceptance

From a clean checkout of the exact candidate, run the short provider-free
check. It fetches only the selected commit and its ancestors into a temporary
repository and starts with a fresh home and an allowlisted environment.
Dependency installation uses the public package index. Use a machine or
disposable environment without private mounts for the clean-clone receipt.

```sh
mkdir -p -m 700 .ahe-results
python -m scripts.release_gate --quickstart-only .ahe-results/quickstart
```

The receipt records the commit and tree, fixture preflight, five validated
attempt artifacts and a score of 1 from independent replay. The trusted
verifier also rejects the supplied patch that changes only the visible tests.
Keep the new receipt directory private. A failed step retains its output
there. Use a new receipt directory when retrying.

### Qualify Codex live

Use the same candidate in a clean disposable checkout without private mounts.
Follow the [pinned Codex installation and dedicated ChatGPT
sign-in](live-agents.md#codex) through the export of
`AHE_CODEX_BIN` and `AHE_CODEX_CREDENTIALS`. This uses provider quota and may
incur charges. Run one arm, with the default ten-minute agent budget.

```sh
(
    set -eu
    test -z "$(git status --porcelain)"
    umask 077
    release_live=$(mktemp -d)
    printf '%s\n' "$release_live"
    git rev-parse HEAD HEAD^{tree} > "$release_live/revision.txt"
    cp config.example.toml config.toml
    export AHE_ADAPTER=codex
    export AHE_OUTPUT_DIR="$release_live/attempts"
    uv sync --locked
    uv run --locked python -m agent_harness_evals.tasks preflight --config config.toml > "$release_live/preflight.json"
    uv run --locked python -m agent_harness_evals.tasks run parse-duration-v1 "$AHE_OUTPUT_DIR" --config config.toml > "$release_live/summary.json"
    set -- "$AHE_OUTPUT_DIR"/*
    test "$#" -eq 1
    test -d "$1"
    uv run --locked python -m scripts.check_release_attempt codex-gpt-5.6-sol "$1" > "$release_live/replay.json"
    cat "$release_live/replay.json"
)
```

Preflight identifies the Codex arm at version 0.144.0. The replay command
requires a completed authenticated attempt, validates the saved schemas and
artifact bindings, and checks the retained patch's digest before scoring it
again. The two verifier reports must agree. A score of 0 or 1 is a scored
result for this one task. An unknown outcome, failed authentication, missing
candidate, or replay mismatch leaves qualification pending. Keep the failure
artifacts for diagnosis and correct the prerequisite before retrying. Retain
the revision and replay receipt privately with the attempt. Review those
artifacts for account details before sharing any excerpts.

### Final integrated release and owner approval

1. Freeze the exact curated commit. Review the README and case study
   against the observed setup, run results, and publication status. Follow
   their links and heading anchors. Check the architecture, stated limits,
   license notices, and manifest against the reviewed tree.
2. Run the complete automated gate once using Python 3.12 or newer, Git and
   uv on Linux as a non-root user with working bubblewrap, writable
   `/var/tmp` and internet access for dependency installation. Export
   `AHE_PRIVATE_REFERENCES` naming the private reference file described in
   [Audit an exact candidate](#audit-an-exact-candidate). From the checkout
   root run:

   ```sh
   test -f "$AHE_PRIVATE_REFERENCES"
   mkdir -p -m 700 .ahe-results
   python -m scripts.release_gate .ahe-results/release
   ```

   The complete gate runs clean-checkout acceptance, the
   [documented-command check](#check-the-documented-commands),
   `uv run --locked pytest -q tests`, and the publication audit on the same
   commit. It refuses to
   start, naming the publication-audit step, when the private reference file
   is missing, empty or not UTF-8; the `--quickstart-only` check does not
   need one. The audit JSON records the file's entry count and digest. Keep the
   receipt directory, including `docs.json`, the suite log and the audit JSON. A nonzero exit
   or a receipt with `status: failed` blocks acceptance. Resolve the cause
   before authorizing a release.
3. Give the owner the exact commit and tree, the per-file rights manifest and
   notices, the reachable-history audit, and the automated and live receipts.
   Confirm the proposed GitHub destination and the single approved source ref.
   Owner approval applies to those exact inputs. A changed commit, history,
   or publication scope requires a fresh review.
4. Prepare the approved ref in a separate local bare repository with only the
   approved commit and its ancestry. From the approved checkout run:

   ```sh
   release_export=$(mktemp -d)
   release_head=$(git rev-parse HEAD)
   git init --bare --initial-branch=main "$release_export/mirror.git"
   git -C "$release_export/mirror.git" fetch --no-tags "$(pwd)" "${release_head}:refs/heads/main"
   git -C "$release_export/mirror.git" symbolic-ref HEAD
   git -C "$release_export/mirror.git" for-each-ref --format='%(objectname) %(refname)'
   ```

   The only listed ref must be `refs/heads/main` at the approved commit.
   Compare it to the receipt and verify the tree before handing off the
   local mirror. Publication requires separate authorization for the
   approved GitHub destination. Transfer only that branch.
