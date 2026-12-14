from __future__ import annotations

import threading

from stock_analysis import store
from infrastructure.persistence.sqlite import v1_database


def test_store_status_cache_and_repository_follow_database_path(monkeypatch, tmp_path):
    local = threading.local()\n    monkeypatch.setattr(v1_database, "_local", local)\n    monkeypatch.setattr(store, "_local", local)
    monkeypatch.setattr(store, "_store_status_repository", None)
    monkeypatch.setattr(store, "_store_status_repository_path", None)
    monkeypatch.setattr(store, "_status_cache", None)
    monkeypatch.setattr(store, "_status_cache_path", None)

    first_path = str(tmp_path / "first.db")
    second_path = str(tmp_path / "second.db")
    monkeypatch.setattr(store, "DB_PATH", first_path)
    first = store._conn()
    first.execute(
        "INSERT INTO universe(code,name,updated_at) VALUES(?,?,?)",
        ("123001", "甲转债", "t0"),
    )
    first.commit()
    assert store.status()["bonds"] == 1

    first.close()
    del store._local.conn
    monkeypatch.setattr(store, "DB_PATH", second_path)
    second = store._conn()
    assert store.status()["bonds"] == 0
    second.close()
    del store._local.conn
