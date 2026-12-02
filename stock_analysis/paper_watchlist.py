# -*- coding: utf-8 -*-
"""实盘模拟专用10只可转债监控池。"""
from __future__ import annotations

from datetime import datetime, timezone

from . import store


def ensure_schema() -> None:
    conn = store.connect()
    conn.execute("""
        CREATE TABLE IF NOT EXISTS paper_monitor_watchlist (
            code TEXT PRIMARY KEY,
            sort_order INTEGER NOT NULL,
            updated_at TEXT NOT NULL
        )
    """)
    conn.commit()


def list_watchlist() -> dict:
    ensure_schema()
    rows = store.connect().execute(
        "SELECT code,sort_order,updated_at FROM paper_monitor_watchlist ORDER BY sort_order,code"
    ).fetchall()
    return {
        "codes": [str(row[0]) for row in rows],
        "items": [{"code": str(row[0]), "sort_order": int(row[1]), "updated_at": row[2]}
                  for row in rows],
        "required_count": 10,
        "configured": len(rows) == 10,
    }


def replace_watchlist(codes: list[str]) -> dict:
    ensure_schema()
    normalized = [str(code).strip() for code in codes]
    if len(normalized) != 10:
        raise ValueError("模拟监控池必须恰好选择10只可转债")
    if any(not code.isdigit() or len(code) != 6 for code in normalized):
        raise ValueError("监控池包含无效可转债代码")
    if len(set(normalized)) != 10:
        raise ValueError("监控池不能包含重复代码")
    now = datetime.now(timezone.utc).isoformat()
    conn = store.connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("DELETE FROM paper_monitor_watchlist")
        conn.executemany(
            "INSERT INTO paper_monitor_watchlist(code,sort_order,updated_at) VALUES(?,?,?)",
            [(code, index + 1, now) for index, code in enumerate(normalized)],
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return list_watchlist()


def list_codes() -> list[str]:
    return list_watchlist()["codes"]
