"""Optional in-process research boundary; no provider imports or network defaults."""
from dataclasses import dataclass
from typing import Callable, Literal, Protocol


@dataclass(frozen=True)
class ResearchResult:
    """Only ok carries text; unavailable and failed never expose provider errors."""

    status: Literal["ok", "unavailable", "failed"]
    text: str | None = None

    def __post_init__(self) -> None:
        if self.status not in {"ok", "unavailable", "failed"}:
            raise ValueError("invalid research status")
        if (self.status == "ok") != (isinstance(self.text, str) and bool(self.text)):
            raise ValueError("only successful research carries nonempty text")
        if self.status != "ok" and self.text is not None:
            raise ValueError("unsuccessful research cannot carry text")


class Research(Protocol):
    """Search returns a document or a terminal unavailable/failed result."""

    def search(self, query: str) -> ResearchResult: ...


class FixtureResearch:
    """Deterministic public example, not a search engine or benchmark evidence."""

    def search(self, query: str) -> ResearchResult:
        if query == "duration syntax":
            return ResearchResult("ok", "A duration consists of a number followed by s, m, or h.")
        return ResearchResult("unavailable")


class DisabledResearch:
    def search(self, query: str) -> ResearchResult:
        return ResearchResult("unavailable")


def research_for(*, enabled: bool = False,
                 adapter_factory: Callable[[], Research] | None = None) -> Research:
    """Construct an explicitly supplied integration only when enabled."""
    if not enabled:
        return DisabledResearch()
    if adapter_factory is None:
        return DisabledResearch()
    return adapter_factory()
