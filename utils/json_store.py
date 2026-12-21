"""
utils/json_store.py - Atomic JSON file persistence helpers for Shisho.
"""

import json
import os
from typing import Any


def read_json(path: str | os.PathLike[str], default: Any = None) -> Any:
    """
    Read and parse a UTF-8 JSON file.
    Returns `default` if the file does not exist; propagates I/O or JSON errors
    so callers can log and handle corruption appropriately.
    """
    if not os.path.exists(path):
        return default
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def write_json_atomic(
    path: str | os.PathLike[str],
    data: Any,
    *,
    indent: int = 2,
) -> None:
    """
    Atomically write JSON data to `path` via a sibling `.tmp` file and `os.replace`.
    Creates parent directories if needed and cleans up the temp file on failure.
    """
    target = os.fspath(path)
    parent = os.path.dirname(target)
    if parent:
        os.makedirs(parent, exist_ok=True)

    tmp_path = f"{target}.tmp"
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=indent)
        os.replace(tmp_path, target)
    except Exception:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        raise
