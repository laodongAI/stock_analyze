# -*- coding: utf-8 -*-
"""market_tick 只读诊断脚本单测：使用临时 SQLite，不触碰真实行情库。"""
import sqlite3

from scripts.diagnose_market_tick import inspect_database


def _db(path):
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE market_tick(
            ts TEXT NOT NULL, code TEXT NOT NULL, name TEXT, price REAL, chg_pct REAL,
            volume REAL, amount REAL, premium REAL, convert_value REAL, stock_chg REAL,
            PRIMARY KEY(ts, code)
        );
        CREATE INDEX idx_tick_code_ts ON market_tick(code, ts);
        INSERT INTO market_tick(ts,code,price) VALUES
            ('2026-11-17 09:30:00', '123456', 100.0),
            ('2026-11-17 09:30:10', '123456', 101.0),
            ('2026-11-17 09:30:00', '654321', 99.0);
    """))
    conn.close()


def test_inspect_database_reports_actual_rows_and_index(tmp_path):
    db = tmp_path / "store.db"
    _db(db)

    result = inspect_database(db)

    assert result["market_tick_exists"] is True
    tables = {item["name"]: item for item in result["tables"]}
    tick = tables["market_tick"]
    assert tick["row_count"] == 3
    assert {"ts", "code", "price"}.issubset({column["name"] for column in tick["columns"]})
    assert any(item["name"] == "idx_tick_code_ts" for item in tick["indexes"])
    assert result["table_count"] == 1


def test_inspect_database_can_skip_full_count(tmp_path):
    db = tmp_path / "store.db"
    _db(db)

    result = inspect_database(db, count_rows=False)

    tables = {item["name"]: item for item in result["tables"]}
    assert "row_count" not in tables["market_tick"]
    assert result["count_skipped"] is True


def test_query_plan_diagnostics_mark_missing_bar_tables(tmp_path):
    db = tmp_path / "empty.db"
    _db(db)

    result = inspect_database(db, count_rows=False)

    assert result["query_plans"]["daily_bar_by_asset_code_order_date"]["available"] is False
    assert result["query_plans"]["minute_bar_by_asset_code_period_order_dt"]["available"] is False
    tick_plan = result["query_plans"]["market_tick_by_code_time_range_order_ts"]
    assert tick_plan["available"] is True
    assert tick_plan["details"]
