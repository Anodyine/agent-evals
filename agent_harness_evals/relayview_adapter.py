"""Explicit user-supplied RelayView bridge; no SDK or service is distributed."""
from typing import Callable

from agent_harness_evals.research import ResearchResult


class RelayViewAdapter:
    """Caller owns authentication, timeout, redirect policy and response extraction.

    The supplied search function returns extracted text, or None if unavailable.
    Exceptions and malformed responses become failed without retaining details.
    """

    def __init__(self, search_text: Callable[[str], str | None]) -> None:
        self._search_text = search_text

    def search(self, query: str) -> ResearchResult:
        try:
            text = self._search_text(query)
            if text is None:
                return ResearchResult("unavailable")
            return ResearchResult("ok", text)
        except Exception:
            return ResearchResult("failed")
