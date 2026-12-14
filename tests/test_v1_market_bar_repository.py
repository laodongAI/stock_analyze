from __future__ import annotations

import sqlite3

import pandas as pd

from infrastructure.persistence.repositories.v1_market_bars import SQLiteV1MarketBarRepository


def test_v1_market_bar_repository_round_trips_daily_and_minute_rows():
    connection = sqlite3.connect(":memory:")
    connection.executescript("""
        CREATE TABLE daily_bar(
          asset TEXT, code TEXT, date TEXT, open REAL, high REAL, low REAL,
          close REAL, volume REAL, PRIMARY KEY(asset,code,date));
        CREATE TABLE minute_bar(
          asset TEXT, code TEXT, period TEXT, dt TEXT, open REAL, high REAL,
          low REAL, close REAL, volume REAL, volume_source TEXT, volume_unit TEXT,
          volume_mode TEXT, volume_period TEXT, PRIMARY KEY(asset,code,period,dt));
    """)
    repository = SQLiteV1MarketBarRepository(lambda: connection)

    daily = pd.DataFrame({
        "date": pd.to_datetime(["2026-12-11", "2026-12-14"]),
        "open": [10, 11], "high": [12, 13], "low": [9, 10],
        "close": [11, 12], "volume": [100, 200],
    })
    repository.merge_daily("bond", "123001", daily)
    daily_page = repository.load_daily_page("bond", "123001", limit=1)
    assert len(daily_page) == 1
    assert daily_page.iloc[0]["date"] == pd.Timestamp("2026-12-14")

    minute = pd.DataFrame({
        "datetime": pd.to_datetime(["2026-12-14 09:35", "2026-12-14 09:40"]),
        "open": [10, 11], "high": [12, 13], "low": [9, 10],
        "close": [11, 12], "volume": [100, 200],
    })
    metadata = {"source": "eastmoney_push2his", "unit": "手",
                "mode": "per_bar", "period": "5"}
    repository.merge_minute("bond", "123001", "5", minute, metadata)
    minute_page = repository.load_minute_page("bond", "123001", "5", limit=1)
    assert len(minute_page) == 1
    assert minute_page.iloc[0]["datetime"] == pd.Timestamp("2026-12-14 09:40")
    assert minute_page.iloc[0]["volume_source"] == "eastmoney_push2his"
    assert minute_page.iloc[0]["volume_unit"] == "手"

    loaded = repository.load_minute("bond", "123001", "5")
    assert len(loaded) == 2
    assert loaded.iloc[0]["date"] == pd.Timestamp("2026-12-14")
    connection.close()
