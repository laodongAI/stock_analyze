# -*- coding: utf-8 -*-
"""历史选券快照持久化：首次观测不可被刷新覆盖，查询必须按筛选条件返回。"""
import json
import sqlite3

from stock_analysis import store


def test_selection_snapshot_is_immutable_per_day_profile_and_phase(tmp_path, monkeypatch):
    original_conn = getattr(store._local, "conn", None)
    monkeypatch.setattr(store, "DB_PATH", str(tmp_path / "selection-test.db"))
    store._local.conn = None
    try:
        store.connect()
        first = store.save_selection_snapshot(
            snapshot_date="2026-11-17", profile="adaptive",
            capture_phase="intraday", captured_at="2026-11-17T10:00:00",
            source_as_of="2026-11-17T09:59:50",
            macro={"trend": "neutral"}, weights={"value": 0.28},
            rows=[{"code": "110001", "score": 81.2}],
        )
        duplicate = store.save_selection_snapshot(
            snapshot_date="2026-11-17", profile="adaptive",
            capture_phase="intraday", captured_at="2026-11-17T11:00:00",
            source_as_of="2026-11-17T10:59:50",
            macro={"trend": "risk_on"}, weights={"value": 0.2},
            rows=[{"code": "110002", "score": 99.0}],
        )
        close = store.save_selection_snapshot(
            snapshot_date="2026-11-17", profile="adaptive",
            capture_phase="post_close", captured_at="2026-11-17T15:05:00",
            source_as_of="2026-11-17", macro={"trend": "risk_off"},
            weights={"value": 0.35}, rows=[{"code": "110003", "score": 75.0}],
        )

        assert first is True
        assert duplicate is False
        assert close is True
        items = store.list_selection_snapshots(profile="adaptive")
        assert len(items) == 2
        intraday = next(x for x in items if x["capture_phase"] == "intraday")
        assert intraday["rows"] == [{"code": "110001", "score": 81.2}]
        assert intraday["macro"]["trend"] == "neutral"
        assert items[0]["capture_phase"] == "post_close"
    finally:
        current = getattr(store._local, "conn", None)
        if current is not None:
            current.close()
        store._local.conn = original_conn


def test_selection_snapshot_rejects_unknown_phase(tmp_path, monkeypatch):
    original_conn = getattr(store._local, "conn", None)
    monkeypatch.setattr(store, "DB_PATH", str(tmp_path / "selection-test.db"))
    store._local.conn = None
    try:
        store.connect()
        try:
            store.save_selection_snapshot(
                snapshot_date="2026-11-17", profile="adaptive",
                capture_phase="random", captured_at="2026-11-17T12:00:00",
                source_as_of=None, macro={}, weights={}, rows=[{"code": "110001"}],
            )
        except ValueError as exc:
            assert "阶段" in str(exc)
        else:
            raise AssertionError("unknown snapshot phase must be rejected")
    finally:
        current = getattr(store._local, "conn", None)
        if current is not None:
            current.close()
        store._local.conn = original_conn
