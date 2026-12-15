"""Strict SQLite row mapping helpers shared by persistence adapters."""
from __future__ import annotations


def row_to_dict(columns, row):
    """Map a SQLite row to named values without silently truncating mismatched data."""
    if row is None:
        return None
    if len(columns) != len(row):
        raise ValueError(
            f"列名数({len(columns)})与结果列数({len(row)})不一致，请检查 SELECT 字段"
        )
    return dict(zip(columns, row, strict=False))
