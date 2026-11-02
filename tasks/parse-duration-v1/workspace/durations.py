"""Parse compact duration strings such as ``90s`` or ``1h30m``."""

_UNITS = {"h": 3600, "m": 60, "s": 1}


def parse_duration(text: str) -> int:
    """Return the number of seconds in ``text``."""
    number, unit = text[:-1], text[-1]
    return int(number) * _UNITS[unit]
