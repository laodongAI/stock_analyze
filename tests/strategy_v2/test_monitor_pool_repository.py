from __future__ import annotations

import sqlite3

import pytest

from backend.strategy_v2.infrastructure.monitor_pool_repository import (
    MonitorPoolError, MonitorPoolRepository,
)


def test_monitor_pool_snapshots_capture_add_remove_membership_and_score_changes(tmp_path):
    repository = MonitorPoolRepository(str(tmp_path / "monitor.db"))
    first = repository.record_snapshot(
        pool_id="convertible-active-universe",
        as_of="2026-04-01T09:30:00+08:00",
        source="server_selection_pipeline",
        universe_revision="universe-v7",
        members=[
            {"symbol": "123001", "membership": "selected", "score": 92.5, "rank": 1,
             "reason_code": "STRONG_SETUP", "reasons": ["momentum", "stock_link"],
             "evidence": {"bar_revision": "bar-r1"}},
            {"symbol": "123002", "membership": "excluded", "score": 42.0,
             "reason_code": "WEAK_MOMENTUM", "reasons": ["macd_green"],
             "evidence": {"bar_revision": "bar-r1"}},
        ],
    )
    assert first["member_count"] == 2
    assert first["transitions"] == []

    second = repository.record_snapshot(
        pool_id="convertible-active-universe",
        as_of="2026-04-01T09:35:00+08:00",
        source="server_selection_pipeline",
        universe_revision="universe-v7",
        members=[
            {"symbol": "123001", "membership": "excluded", "score": 70.0,
             "reason_code": "RISK_BLOCKED", "reasons": ["risk"], "evidence": {"bar_revision": "bar-r2"}},
            {"symbol": "123003", "membership": "selected", "score": 88.0, "rank": 1,
             "reason_code": "NEW_ENTRY", "reasons": ["rebound_volume"], "evidence": {"bar_revision": "bar-r2"}},
        ],
    )
    transitions = {(item["symbol"], item["transition_type"]) for item in second["transitions"]}
    assert transitions == {
        ("123001", "membership_changed"),
        ("123002", "removed"),
        ("123003", "added"),
    }
    assert repository.get_snapshot(second["pool_snapshot_id"])["member_count"] == 2
    assert len(repository.list_snapshots("convertible-active-universe")) == 2

    with sqlite3.connect(str(tmp_path / "monitor.db")) as db:
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            db.execute("UPDATE strategy_monitor_pool_members SET membership='selected'")
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            db.execute("DELETE FROM strategy_monitor_pool_snapshots")


def test_monitor_pool_rejects_duplicate_symbols_naive_time_and_unexplained_empty_snapshot(tmp_path):
    repository = MonitorPoolRepository(str(tmp_path / "monitor.db"))
    base = {
        "pool_id": "pool", "source": "server", "universe_revision": "v1",
        "members": [
            {"symbol": "123001", "membership": "selected"},
            {"symbol": "123001", "membership": "excluded"},
        ],
    }
    with pytest.raises(MonitorPoolError, match="重复"):
        repository.record_snapshot(as_of="2026-04-01T09:30:00+00:00", **base)
    with pytest.raises(MonitorPoolError, match="时区"):
        repository.record_snapshot(as_of="2026-04-01T09:30:00", **{**base, "members": []})
    with pytest.raises(MonitorPoolError, match="空成员"):
        repository.record_snapshot(as_of="2026-04-01T09:30:00+00:00", **{**base, "members": []})
