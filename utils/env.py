"""Environment variable parsing helpers."""

import os


def parse_int_env(name: str, default: int = 0) -> int:
    """Safely parse a non-negative integer environment variable.

    Returns ``default`` if the variable is unset, empty, whitespace, or not
    composed purely of ASCII digits.
    """
    raw = os.getenv(name)
    if raw is None:
        return default
    cleaned = raw.strip()
    if cleaned.isascii() and cleaned.isdigit():
        return int(cleaned)
    return default


def get_owner_id() -> int:
    """Return the configured bot OWNER_ID as an int, or 0 if unset/invalid."""
    return parse_int_env("OWNER_ID", 0)
