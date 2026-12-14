"""Application query for observed bond lifecycle evidence."""
from __future__ import annotations

from domains.bonds.lifecycle import (
    ACTIVE_STATUSES,
    EVENT_LABELS,
    INACTIVE_STATUSES,
    _as_date,
    _status,
    evaluate_bond_lifecycle,
)
from stock_analysis import store

__all__ = [
    "ACTIVE_STATUSES", "EVENT_LABELS", "INACTIVE_STATUSES",
    "_as_date", "_status", "evaluate_bond_lifecycle", "load_bond_lifecycle",
]


def load_bond_lifecycle(code, as_of=None):
    """从项目 SQLite 读取已观测档案、条款和事件，再执行纯规则分析。"""
    conn = store.connect()
    profile = {}
    terms = {}
    events = []
    try:
        profile_cols = {row[1] for row in conn.execute("PRAGMA table_info(bond_profile)")}
        if profile_cols:
            cursor = conn.execute("SELECT * FROM bond_profile WHERE code=?", (code,))
            row = cursor.fetchone()
            if row:
                profile = dict(zip([column[0] for column in cursor.description], row))
        term_cols = {row[1] for row in conn.execute("PRAGMA table_info(bond_terms)")}
        if term_cols:
            cursor = conn.execute("SELECT * FROM bond_terms WHERE code=?", (code,))
            row = cursor.fetchone()
            if row:
                terms = dict(zip([column[0] for column in cursor.description], row))
        event_cols = {row[1] for row in conn.execute(
            "PRAGMA table_info(bond_profile_event_history)")}
        if event_cols:
            rows = conn.execute(
                """SELECT event_type,event_status,announced_date,effective_date,
                          last_trade_date,redemption_date,observed_at,source,raw_json
                   FROM bond_profile_event_history
                   WHERE code=? ORDER BY observed_at DESC,id DESC LIMIT 100""",
                (code,),
            ).fetchall()
            names = ("event_type", "event_status", "announced_date", "effective_date",
                     "last_trade_date", "redemption_date", "observed_at", "source", "raw_json")
            # Keep the newest observation per event type/status to avoid duplicate alerts.
            seen = set()
            for row in rows:
                item = dict(zip(names, row))
                key = (item["event_type"], item["event_status"])
                if key not in seen:
                    seen.add(key)
                    events.append(item)
    except Exception:
        # Missing tables are represented as missing evidence, never as a clean bill of health.
        pass
    return evaluate_bond_lifecycle(profile, terms, events, as_of=as_of)

