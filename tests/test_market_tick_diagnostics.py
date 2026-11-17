# -*- coding: utf-8 -*-
"""market_tick 只读诊断脚本单测：使用临时 SQLite，不触碰真实行情库。"""
import sqlite3

from scripts.diagnose_market_tick import inspect_database


def _db(path):
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE market_tick(
            ts TEXT NOT NULL, code TEXT NOT NULL, price REAL,
            PRIMARY KEY(ts, code)
        );
        CREATE INDEX idx_tick_code_ts ON market_tick(code, ts);
        INSERT INTO market_tick VALUES
            ('2026-11-17 09:30:00', '123456', 100.0),
            ('2026-11-17 09:30:10', '123456', 101.0),
            ('2026-11-17 09:30:00', '654321', 99.0);
    """)
    conn.close()


def test_inspect_database_reports_actual_rows_and_index(tmp_path):
    db = tmp_path / "store.db"
    _db(db)

    result = inspect_database(db)

    assert result["market_tick_exists"] is True
    assert result["tick_rows"] == 3
    assert result["first_ts"] == "2026-11-17 09:30:00"
    assert result["last_ts"] == "2026-11-17 09:30:10"
    assert any(item["name"] == "idx_tick_code_ts" for item in result["indexes"])
    assert any("idx_tick_code_ts" in line for line in result["code_time_query_plan"])


def test_inspect_database_can_skip_full_count(tmp_path):
    db = tmp_path / "store.db"
    _db(db)

    result = inspect_database(db, count_rows=False)

    assert result["tick_rows"] is None
    assert result["count_skipped"] is True
