# Optional examples

These examples sit beside the main path in the [README](../README.md). None of
them needs an account or a provider.

## The standard-library toy

A smaller, synthetic task (`normalize-tags-toy-v1`) runs with nothing but
Python 3.12 or newer: no uv, no dependencies. From the checkout root:

<!-- doc-check: toy expect='"score": 1' expect='"score": 0' -->
```sh
python3 -m toy_harness.run --submission correct
python3 -m toy_harness.run --submission unchanged
```

The two JSON results have `"score": 1` and `"score": 0`. `native_process_exit:
0` records that the local fixture process exited normally, and `verifier`
records the independent behavioural checks. The command itself exits 0 in both
cases, because the run completed. Edits to the visible tests can't change those
trusted cases.

The toy can also read its paths from `config.toml` instead of its defaults:

<!-- doc-check: configure expect='"submission": "correct"' expect='"score": 1' -->
```sh
test -e config.toml || cp config.example.toml config.toml
python3 -m toy_harness.run --config config.toml --submission correct
```

This reads `toy_task/seed` and writes `.ahe-results/toy-result.json` into a
private output directory (mode 0700). The example configuration uses the
`fixture` adapter and disabled research, so it needs no credentials.
`config.toml` and `.ahe-results/` are ignored by Git. See the
[configuration reference](configuration.md) for every setting.

## The same toy in Inspect AI

`inspect_tasks/toy/task.py` runs the toy's trusted cases as an
[Inspect AI](https://inspect.aisi.org.uk/) task, with an independent scorer
and a Docker sandbox. Inspect AI itself is installed by `uv sync --locked`;
this example also needs [Docker](../README.md#prerequisites), and may
download the public Python image the first time:

<!-- doc-check: inspect skip="needs Docker" -->
```sh
uv run --locked python -c 'from inspect_ai import eval as inspect_eval; from inspect_tasks.toy.task import provider_free_toy; log, = inspect_eval(provider_free_toy("correct"), model="mockllm/model", display="plain"); print(log.status, log.samples[0].scores["independent_verifier"].value)'
```

Inspect prints its progress, and the last line is `success 1`. If Docker
isn't ready, the command exits 1 and the last lines say why:
`unknown flag: --format` means Docker Compose is missing
(`sudo apt-get install -y docker-compose-v2`), and
`Cannot connect to the Docker daemon` or `permission denied` means Docker
isn't running or you aren't in the `docker` group yet. Inspect writes its
logs to `logs/`, which Git ignores.

## Optional research

Research is disabled by default. All four native adapters and the public task
run without research packages, redirects, credentials, or network services beyond
the native provider itself. `research.enabled = true` is rejected by the attempt
CLI: it cannot wire research tools into native products. The endpoint setting is
validated configuration only; it does not initiate HTTP requests.

The edition-authored `agent_harness_evals.research.Research` protocol exposes
`search(query: str) -> ResearchResult`. Results have status `ok` with nonempty
text, `unavailable` when no document exists, or `failed` for provider failure.
Unsuccessful results carry no text. A deterministic provider-free example:

<!-- doc-check: research-fixture expect="status='ok'" -->
```sh
uv run --locked python -c 'from agent_harness_evals.research import FixtureResearch; print(FixtureResearch().search("duration syntax"))'
```

It prints:

```text
ResearchResult(status='ok', text='A duration consists of a number followed by s, m, or h.')
```

An unknown query returns `unavailable`. These fixture documents are synthetic and are not search results
or comparative benchmark evidence.

Python callers enable their own implementation with
`research_for(enabled=True, adapter_factory=...)`. Disabled calls never construct
that factory. With no factory, enabled research returns unavailable. Factory
setup errors propagate to the caller. Research text is untrusted input; callers
must decide how to expose it and must not put secrets in queries or results.

`agent_harness_evals.relayview_adapter.RelayViewAdapter` is an optional explicit
bridge accepting a caller-supplied `Callable[[str], str | None]`. It maps text to
success, `None` to unavailable, and exceptions or malformed responses to failed,
without copying exception details. The caller must supply a legally obtained
client, service access, authentication, request timeouts, redirect restrictions,
and response extraction. This repository includes no RelayView SDK, unreleased
tarball, service, private redirect, or credentials, and claims no compatibility
with an unreleased wire protocol. No automatic loading or endpoint discovery
occurs. The fixture and bridge exercise the public boundary without those assets.
