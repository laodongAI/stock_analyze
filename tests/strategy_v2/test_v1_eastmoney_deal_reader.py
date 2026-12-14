from __future__ import annotations

import sqlite3

import pytest

from backend.strategy_v2.infrastructure.v1_eastmoney_deal_reader import (
    V1EastMoneyDealReadError,
    V1EastMoneyDealReader,
)


def _create_database(path):
    with sqlite3.connect(path) as db:
        db.execute("""
            CREATE TABLE em_deal(
                id INTEGER PRIMARY KEY, trade_date TEXT, ts TEXT, code TEXT, name TEXT,
                side TEXT, price REAL, num INTEGER, amount REAL, deal_no TEXT,
                order_no TEXT, market TEXT, shareholder TEXT, raw TEXT
            )
        """)
        db.executemany(
            """INSERT INTO em_deal
               (trade_date,ts,code,name,side,price,num,amount,deal_no,order_no,market,shareholder,raw)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            [
                ("2026-12-14", "09:31:00", "123255", "CB", "买入", 118.25, 10,
                 1182.5, "D-1", "O-1", "SH", "A", '{"fee":0.12}'),
                ("2026-12-14", "09:32:00", "123255", "CB", "卖出", 119.0, 10,
                 1190.0, None, "O-2", "SH", "A", "{}"),
            ],
        )


def test_reader_loads_real_ocr_deals_without_writing_or_migrating_source(tmp_path):
    path = tmp_path / "store.db"
    _create_database(path)
    with sqlite3.connect(path) as db:
        before_schema = db.execute(
            "SELECT type,name,sql FROM sqlite_master ORDER BY type,name"
        ).fetchall()
        before_count = db.execute("SELECT COUNT(*) FROM em_deal").fetchone()[0]
    loaded = V1EastMoneyDealReader(str(path)).load_deals(limit=100)
    assert loaded["source"] == "v1_em_deal_read_only"
    assert loaded["row_count"] == 1
    assert loaded["missing_deal_id_count"] == 1
    assert loaded["rows"][0]["deal_no"] == "D-1"
    assert loaded["rows"][0]["order_no"] == "O-1"
    assert loaded["rows"][0]["fee"] == pytest.approx(0.12)
    with sqlite3.connect(path) as db:
        after_schema = db.execute(
            "SELECT type,name,sql FROM sqlite_master ORDER BY type,name"
        ).fetchall()
        after_count = db.execute("SELECT COUNT(*) FROM em_deal").fetchone()[0]
    assert after_schema == before_schema
    assert after_count == before_count


def test_reader_fails_closed_when_ocr_deal_table_or_required_columns_are_missing(tmp_path):
    path = tmp_path / "missing-deals.db"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE unrelated(id INTEGER PRIMARY KEY)")
    with pytest.raises(V1EastMoneyDealReadError, match="no em_deal table"):
        V1EastMoneyDealReader(str(path)).load_deals()
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE em_deal(id INTEGER PRIMARY KEY, deal_no TEXT)")
    with pytest.raises(V1EastMoneyDealReadError, match="missing required columns"):
        V1EastMoneyDealReader(str(path)).load_deals()
