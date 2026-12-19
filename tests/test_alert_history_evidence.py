from __future__ import annotations

import sqlite3

from infrastructure.persistence.repositories.v1_alert_history import (
    SQLiteV1AlertHistoryRepository,
)
from stock_analysis import alerts


def _repository(db_path):
    def connect():
        return sqlite3.connect(str(db_path))

    def row_to_dict(columns, row):
        return dict(zip(columns, row))

    return SQLiteV1AlertHistoryRepository(connect, row_to_dict, db_path.parent / "alert_snapshots")


def test_alert_push_persists_immutable_point_in_time_evidence(monkeypatch, tmp_path):
    db_path = tmp_path / "alert-evidence.db"
    monkeypatch.setattr(alerts.store, "connect", lambda: sqlite3.connect(str(db_path)))
    monkeypatch.setattr(alerts.store, "DB_PATH", str(db_path))
    monkeypatch.setattr(alerts.docstore, "insert_alert", lambda record: None)

    engine = alerts.AlertEngine()
    snapshot = {
        "schema_version": 1,
        "snapshot_type": "alert_input_context",
        "replay_capability": "context_only",
        "captured_at": "2026-12-19T10:15:00",
        "source_as_of": "2026-12-19T10:15:00",
        "code": "123456",
        "source_frames": {
            "bond_15m": [{"datetime": "2026-12-19T10:15:00", "close": 101.2}],
        },
        "limitations": ["fixture"],
    }
    engine.push("123456", "测试转债", "底部拐点", "历史触发详情", "2026-12-19", snapshot)

    repository = _repository(db_path)
    items = repository.list_recent(code="123456", limit=10)
    assert len(items) == 1
    assert items[0]["snapshot_status"] == "available"
    assert items[0]["snapshot_id"]

    restored = repository.get_snapshot(alert_id=items[0]["id"])
    assert restored is not None
    assert restored["snapshot_id"] == items[0]["snapshot_id"]
    assert restored["evidence"]["source_frames"]["bond_15m"][0]["close"] == 101.2
    assert restored["alert"]["detail"] == "历史触发详情"


def test_legacy_alert_without_snapshot_is_explicitly_unavailable(monkeypatch, tmp_path):
    db_path = tmp_path / "legacy-alert.db"
    monkeypatch.setattr(alerts.store, "connect", lambda: sqlite3.connect(str(db_path)))
    monkeypatch.setattr(alerts.store, "DB_PATH", str(db_path))
    monkeypatch.setattr(alerts.docstore, "insert_alert", lambda record: None)

    engine = alerts.AlertEngine()
    engine.push("123456", "测试转债", "放量突破", "旧版无快照", "2026-12-19")

    items = _repository(db_path).list_recent(code="123456", limit=10)
    assert len(items) == 1
    assert items[0]["snapshot_status"] == "missing"
    assert items[0]["snapshot_id"] is None
