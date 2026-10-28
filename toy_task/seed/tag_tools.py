"""Utilities for producing stable tag identifiers."""


def normalize_tags(values: list[str]) -> list[str]:
    """Normalize tags while retaining their first-seen order."""
    return [value.lower() for value in values]
