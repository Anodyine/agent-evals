"""Utilities for producing stable tag identifiers."""


def normalize_tags(values: list[str]) -> list[str]:
    """Normalize tags while retaining their first-seen order."""
    normalized = []
    seen = set()
    for value in values:
        tag = value.strip().lower()
        if tag and tag not in seen:
            seen.add(tag)
            normalized.append(tag)
    return normalized
