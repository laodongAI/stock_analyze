"""实际 market_tick 落库新鲜度诊断测试。"""
import sqlite3
from datetime import datetime, timedelta

from stock_analysis import store


def test_market_tick_health_reads_database_not_sync_state(tmp_path, monkeypatch):
    db = tmp_path / "health.db"
    monkeypatch.setattr(store, "DB_PATH", str(db))
    store._local.conn = None
    conn = store.connect()
    conn.executescript("""
        CREATE TABLE market_tick(
            ts TEXT NOT NULL, code TEXT NOT NULL, price REAL,
            PRIMARY KEY(ts, code)
        );
    """)
    latest = (datetime.now() - timedelta(minutes=2)).strftime("%Y-%m-%d %H:%M:%S")
    recent = (datetime.now() - timedelta(minutes=25)).strftime("%Y-%m-%d %H:%M:%S")
    conn.executemany(
        "INSERT INTO market_tick(ts,code,price) VALUES (?,?,?)",
        [(latest, "123456", 100), (latest, "654321", 101),
         (recent, "123456", 99)],
    )

    result = store.market_tick_health()

    assert result["available"] is True
    assert result["latest_ts"] == latest
    assert result["latest_snapshot_rows"] == 2
    assert result["latest_snapshot_codes"] == 2
    assert result["last_hour_rows"] == 3
    assert result["last_hour_codes"] == 2
    assert 0 <= result["latest_age_seconds"] < 180

    conn.close()
    store._local.conn = None


def test_market_tick_health_handles_missing_table(tmp_path, monkeypatch):
    db = tmp_path / "missing.db"
    monkeypatch.setattr(store, "DB_PATH", str(db))
    store._local.conn = None
    store.connect()

    result = store.market_tick_health()

    assert result["available"] is False
    assert "does not exist" in result["reason"]
    store._local.conn.close()
    store._local.conn = None
