from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta

import pandas as pd

from infrastructure.persistence.repositories.v1_market_ticks import (
    SQLiteV1MarketTickRepository,
)


def _repository():
    connection = sqlite3.connect(":memory:")
    connection.execute("""
        CREATE TABLE market_tick(
            ts TEXT NOT NULL, code TEXT NOT NULL, name TEXT, price REAL,
            chg_pct REAL, open REAL, high REAL, low REAL, volume REAL,
            amount REAL, premium REAL, convert_value REAL, convert_price REAL,
            stock_code TEXT, stock_price REAL, stock_chg REAL,
            trading_status TEXT, market_phase TEXT, best_bid REAL, best_ask REAL,
            PRIMARY KEY(ts, code)
        )
    """)
    return connection, SQLiteV1MarketTickRepository(lambda: connection)


def test_market_tick_repository_appends_normalizes_and_reads_snapshot():
    connection, repository = _repository()
    try:
        frame = pd.DataFrame([{
            "code": "12345", "name": "测试转债", "price": 121.5,
            "chg_pct": 1.2, "open": 120.0, "high": 122.0, "low": 119.0,
            "volume": 1000, "amount": 121500, "premium": 3.5,
            "convert_value": 117.4, "convert_price": 10.0,
            "stock_code": "600001", "stock_price": 10.2, "stock_chg": 0.8,
            "trading_status": "trading", "market_phase": "continuous",
            "best_bid": 121.4, "best_ask": 121.5,
        }])
        assert repository.append_market_tick(frame) == 1
        assert repository.append_market_tick(pd.DataFrame()) == 0

        rows = repository.load_market_ticks("012345", limit=10)
        assert len(rows) == 1
        assert rows.iloc[0]["price"] == 121.5
        assert rows.iloc[0]["volume"] == 1000
        health = repository.market_tick_health()
        assert health["available"] is True
        assert health["latest_snapshot_rows"] == 1
        assert health["latest_snapshot_codes"] == 1
    finally:
        connection.close()


def test_market_tick_repository_prunes_only_rows_older_than_retention():
    connection, repository = _repository()
    try:
        old = (datetime.now() - timedelta(days=5)).strftime("%Y-%m-%d %H:%M:%S")
        recent = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        connection.executemany(
            "INSERT INTO market_tick(ts,code,price) VALUES(?,?,?)",
            [(old, "123456", 100.0), (recent, "123456", 101.0)],
        )
        connection.commit()

        assert repository.prune_market_tick(keep_days=2) == 1
        remaining = connection.execute(
            "SELECT ts FROM market_tick ORDER BY ts"
        ).fetchall()
        assert remaining == [(recent,)]
    finally:
        connection.close()
