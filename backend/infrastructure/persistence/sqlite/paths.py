"""Stable database-path defaults for SQLite-backed repositories.

Path resolution is intentionally conservative: relative paths stay relative to
the process working directory until runtime evidence permits a safe migration.
"""
from __future__ import annotations

import os
from os import PathLike
from typing import TypeAlias

SQLitePath: TypeAlias = str | PathLike[str]


def strategy_v2_database_path(database_path: SQLitePath | None = None) -> str:
    """Return the existing V2 database selection without changing path semantics."""
    selected = database_path or os.getenv(
        "STRATEGY_V2_DB_PATH", "data_cache/strategy_v2.db"
    )
    return os.fspath(selected)


__all__ = ["strategy_v2_database_path"]
