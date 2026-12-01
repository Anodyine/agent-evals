"""Public research protocol, independent of provider packages and credentials."""
from agent_harness_evals.research import FixtureResearch, Research, ResearchResult, research_for


def test_fixture_returns_public_research_document():
    client: Research = FixtureResearch()
    assert client.search("duration syntax") == ResearchResult(
        "ok", "A duration consists of a number followed by s, m, or h.")


def test_disabled_research_never_constructs_optional_adapter():
    def forbidden():
        raise AssertionError("disabled research loaded a provider")
    assert research_for(enabled=False, adapter_factory=forbidden).search("anything") == (
        ResearchResult("unavailable"))


def test_optional_adapter_contains_unavailable_and_failure_without_error_details():
    from agent_harness_evals.relayview_adapter import RelayViewAdapter

    def broken(query):
        raise RuntimeError("private provider detail")

    assert RelayViewAdapter(broken).search("query") == ResearchResult("failed")
    assert RelayViewAdapter(lambda query: None).search("query") == ResearchResult("unavailable")
    assert RelayViewAdapter(lambda query: "public document").search("query") == (
        ResearchResult("ok", "public document"))


def test_enabled_native_runner_does_not_silently_ignore_research(tmp_path, capsys):
    import pytest
    from agent_harness_evals.tasks import main

    config = tmp_path / "config.toml"
    (tmp_path / "task").mkdir()
    config.write_text('[paths]\ntask_source = "task"\noutput_dir = "results"\n[research]\nenabled = true\nendpoint = "https://example.com"\n')
    with pytest.raises(SystemExit) as error:
        main(["preflight", "--config", str(config)])
    assert error.value.code == 2
    assert "research tool wiring is not included" in capsys.readouterr().err
