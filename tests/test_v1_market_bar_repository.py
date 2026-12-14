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



def test_v1_market_bar_repository_prunes_only_configured_period_windows():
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
    try:
        rows = []
        for day in range(1, 8):
            rows.append((
                "bond", "123001", "1", f"2026-12-{day:02d} 09:31:00",
                100, 101, 99, 100, 1000, None, None, None, None,
            ))
        rows.append((
            "bond", "123001", "2", "2026-12-01 09:31:00",
            100, 101, 99, 100, 1000, None, None, None, None,
        ))
        connection.executemany(
            """INSERT INTO minute_bar
               (asset,code,period,dt,open,high,low,close,volume,
                volume_source,volume_unit,volume_mode,volume_period)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            rows,
        )
        connection.commit()

        deleted = repository.prune_minute_bars()
        assert deleted["1"] == 2
        assert connection.execute(
            "SELECT COUNT(*) FROM minute_bar WHERE period='1'"
        ).fetchone()[0] == 5
        assert connection.execute(
            "SELECT COUNT(*) FROM minute_bar WHERE period='2'"
        ).fetchone()[0] == 1
    finally:
        connection.close()



def test_v1_market_bar_repository_keeps_large_history_reads_bounded(monkeypatch):
    captured = []
    def fake_read_sql_query(sql, connection, params):
        captured.append(int(params[-1]))
        return pd.DataFrame()
    monkeypatch.setattr(
        "infrastructure.persistence.repositories.v1_market_bars.pd.read_sql_query",
        fake_read_sql_query,
    )
    repository = SQLiteV1MarketBarRepository(lambda: object())
    repository.load_minute_page("stock", "600001", "5", limit=50000)
    repository.load_daily_page("stock", "600001", limit=50000)
    assert captured == [20000, 10000]



def test_v1_market_bar_repository_batches_forward_daily_history_for_symbols():
    connection = sqlite3.connect(":memory:")
    connection.execute("""
        CREATE TABLE daily_bar(
            asset TEXT, code TEXT, date TEXT, open REAL, high REAL, low REAL,
            close REAL, volume REAL, PRIMARY KEY(asset,code,date)
        )
    """)
    connection.executemany(
        "INSERT INTO daily_bar(asset,code,date,high,low,close) VALUES(?,?,?,?,?,?)",
        [
            ("bond", "123001", "2026-12-14", 101, 99, 100),
            ("bond", "123001", "2026-12-15", 102, 100, 101),
            ("bond", "123002", "2026-12-15", 103, 101, 102),
            ("stock", "600001", "2026-12-15", 104, 102, 103),
        ],
    )
    connection.commit()
    repository = SQLiteV1MarketBarRepository(lambda: connection)
    try:
        frame = repository.load_daily_history_for_codes(
            "bond", ["123001", "123002", "123001"], "2026-12-14",
        )
        assert frame[["code", "date"]].values.tolist() == [
            ["123001", "2026-12-15"],
            ["123002", "2026-12-15"],
        ]
        assert repository.load_daily_history_for_codes(
            "bond", [], "2026-12-14",
        ).empty
    finally:
        connection.close()
