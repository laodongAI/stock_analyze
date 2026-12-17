import sqlite3

import pandas as pd
import pytest

from stock_analysis import store, bonds


def test_old_minute_bar_schema_migrates_metadata_as_unknown(tmp_path, monkeypatch, request):
    old_conn = getattr(store._local, "conn", None)
    if old_conn is not None:
        old_conn.close()
    store._local.conn = None
    db = tmp_path / "legacy.db"
    conn = sqlite3.connect(db)
    conn.execute("""CREATE TABLE minute_bar(
        asset TEXT,code TEXT,period TEXT,dt TEXT,open REAL,high REAL,
        low REAL,close REAL,volume REAL,PRIMARY KEY(asset,code,period,dt))""")
    conn.execute("INSERT INTO minute_bar VALUES('bond','123456','1','2026-01-01 09:31:00',100,101,99,100,20)")
    conn.commit()
    conn.close()
    monkeypatch.setattr(store, "DB_PATH", str(db))
    store._local.conn = None
    def cleanup():
        current = getattr(store._local, "conn", None)
        if current is not None:
            current.close()
        store._local.conn = None
    request.addfinalizer(cleanup)
    migrated = store.connect()
    columns = {row[1] for row in migrated.execute("PRAGMA table_info(minute_bar)")}
    assert {"volume_source","volume_unit","volume_mode","volume_period"} <= columns
    row = migrated.execute("SELECT volume_source,volume_unit,volume_mode,volume_period FROM minute_bar").fetchone()
    assert row == (None, None, None, None)
    assert store.validate_minute_volume_metadata(dict(zip(
        ("volume_source","volume_unit","volume_mode","volume_period"), row)), "1")["trusted"] is False


@pytest.mark.parametrize("metadata,expected", [
    ({"source":"eastmoney_push2his","unit":"手","mode":"per_bar","period":"1"}, True),
    ({"source":"tencent_kline","unit":"手","mode":"per_bar","period":"1"}, True),
    ({"source":"unknown","unit":"手","mode":"per_bar","period":"1"}, False),
    ({"source":"eastmoney_push2his","unit":None,"mode":"per_bar","period":"1"}, False),
    ({"source":"eastmoney_push2his","unit":"手","mode":"cumulative","period":"1"}, False),
    ({"source":"eastmoney_push2his","unit":"手","mode":"per_bar","period":"5"}, False),
])
def test_volume_metadata_gate(metadata, expected):
    result = store.validate_minute_volume_metadata(metadata, "1")
    assert result["trusted"] is expected


def test_bond_minute_primary_source_metadata(monkeypatch):
    captured = {}
    frame = pd.DataFrame({"datetime":["2026-01-01 09:31:00"],"open":[100],
                          "close":[101],"high":[102],"low":[99],"volume":[20]})
    def fake_accumulate(asset, code, period, fetch_window, volume_metadata=None):
        captured.update(volume_metadata or {})
        fetched = fetch_window("0", "20260101")
        return fetched
    monkeypatch.setattr(bonds, "accumulate_minute", fake_accumulate)
    monkeypatch.setattr(bonds, "em_kline", lambda *a, **k: frame)
    result = bonds.fetch_bond_minute("123456", "1")
    assert not result.empty
    assert captured == {"source":"eastmoney_push2his","unit":"手","mode":"per_bar","period":"1"}


def test_bond_minute_fallback_source_metadata(monkeypatch):
    captured = {}
    frame = pd.DataFrame({"datetime":["2026-01-01 09:31:00"],"开盘":[100],
                          "收盘":[101],"最高":[102],"最低":[99],"成交量":[20]})
    def fake_accumulate(asset, code, period, fetch_window, volume_metadata=None):
        fetched = fetch_window("0", "20260101")
        captured.update(volume_metadata or {})
        return fetched
    monkeypatch.setattr(bonds, "accumulate_minute", fake_accumulate)
    monkeypatch.setattr(bonds, "em_kline", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("primary down")))
    monkeypatch.setattr(bonds, "retry_call", lambda fn, **kwargs: fn())
    monkeypatch.setattr(
        bonds._ak_bond_provider, "resolve", lambda *names: lambda **kwargs: frame,
    )
    result = bonds.fetch_bond_minute("123456", "1")
    assert not result.empty
    assert captured == {"source":"akshare_eastmoney_cov_min","unit":"手","mode":"per_bar","period":"1"}


def test_bond_daily_uses_current_akshare_fallback_name(monkeypatch):
    captured = {}
    raw = pd.DataFrame({
        "date": ["2026-01-01"], "open": [100.0], "close": [101.0],
        "high": [102.0], "low": [99.0], "volume": [100.0],
    })
    normalized = raw.copy()
    normalized["date"] = pd.to_datetime(normalized["date"])
    calls = {"load": 0}
    def fake_load(asset, code):
        calls["load"] += 1
        return pd.DataFrame() if calls["load"] == 1 else normalized
    def fake_daily(symbol):
        captured["symbol"] = symbol
        return raw
    monkeypatch.setattr(bonds.store, "load_daily", fake_load)
    monkeypatch.setattr(bonds.store, "fetched_today", lambda key: False)
    monkeypatch.setattr(bonds, "em_kline",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("primary down")))
    monkeypatch.setattr(bonds, "retry_call", lambda fn, **kwargs: fn())
    monkeypatch.setattr(
        bonds._ak_bond_provider, "resolve", lambda *names: fake_daily,
    )
    monkeypatch.setattr(bonds.store, "merge_daily", lambda *a, **k: None)
    monkeypatch.setattr(bonds.store, "mark_fetched", lambda *a, **k: None)
    result = bonds.fetch_bond_daily("123456")
    assert not result.empty
    assert captured["symbol"] == "sz123456"


def test_bond_spot_uses_current_akshare_sina_fallback_name(monkeypatch):
    rows = 60
    frame = pd.DataFrame({
        "symbol": [f"sz12{i:04d}" for i in range(rows)],
        "code": [f"12{i:04d}" for i in range(rows)],
        "name": [f"bond{i}" for i in range(rows)],
        "trade": [100.0] * rows, "changepercent": [0.1] * rows,
        "open": [100.0] * rows, "high": [101.0] * rows,
        "low": [99.0] * rows, "volume": [1000.0] * rows,
        "amount": [100000.0] * rows,
    })
    monkeypatch.setattr(bonds, "is_trading_time", lambda: True)
    monkeypatch.setattr(bonds, "_ttl", lambda key, ttl, fn: fn())
    monkeypatch.setattr(bonds, "retry_call", lambda fn, **kwargs: fn())
    monkeypatch.setattr(
        bonds._ak_bond_provider, "resolve", lambda *names: lambda **kwargs: frame,
    )
    result = bonds.fetch_bond_spot()
    assert len(result) == rows
    assert result.iloc[0]["trade"] == 100.0


@pytest.mark.parametrize(
    ("eastmoney_fails", "sina_fails", "expected_source"),
    [
        (False, False, "eastmoney_push2his"),
        (True, False, "sina_kline"),
        (True, True, "tencent_kline"),
    ],
)
def test_index_minute_records_actual_fallback_source_metadata(
    monkeypatch, eastmoney_fails, sina_fails, expected_source,
):
    captured = {}
    frame = pd.DataFrame({"datetime": pd.to_datetime(["2026-01-01 09:31:00"])})
    def fail(*args, **kwargs):
        raise RuntimeError("source unavailable")
    monkeypatch.setattr(
        bonds, "em_trends", fail if eastmoney_fails else lambda *args, **kwargs: frame
    )
    monkeypatch.setattr(
        bonds._sina, "minute_window",
        fail if sina_fails else lambda *args, **kwargs: frame,
    )
    monkeypatch.setattr(bonds._tencent, "minute_window", lambda *args, **kwargs: frame)

    def fake_accumulate(asset, code, period, fetch_window, volume_metadata=None, page_limit=None):
        result = fetch_window("0", "20260101")
        captured.update(volume_metadata or {})
        return result
    monkeypatch.setattr(bonds, "accumulate_minute", fake_accumulate)

    result = bonds.fetch_index_minute("000001", "1")

    assert not result.empty
    assert captured == {
        "source": expected_source,
        "unit": "手",
        "mode": "per_bar",
        "period": "1",
    }


def test_minute_volume_metadata_sqlite_round_trip_and_unknown_overwrite(
    tmp_path, monkeypatch, request,
):
    old_conn = getattr(store._local, "conn", None)
    if old_conn is not None:
        old_conn.close()
    store._local.conn = None
    db = tmp_path / "volume-metadata.db"
    monkeypatch.setattr(store, "DB_PATH", str(db))
    monkeypatch.setattr(store, "_market_bar_repository", None)

    def cleanup():
        current = getattr(store._local, "conn", None)
        if current is not None:
            current.close()
        store._local.conn = None

    request.addfinalizer(cleanup)
    store.connect()

    frame = pd.DataFrame({
        "datetime": pd.to_datetime(["2026-12-14 09:31:00"]),
        "open": [100.0], "high": [101.0], "low": [99.0],
        "close": [100.5], "volume": [25.0],
    })
    trusted = {
        "source": "tencent_kline",
        "unit": "手",
        "mode": "per_bar",
        "period": "1",
    }

    store.merge_minute("index", "000001", "1", frame, trusted)
    loaded = store.load_minute("index", "000001", "1")
    assert loaded.loc[0, "volume_source"] == "tencent_kline"
    assert loaded.loc[0, "volume_unit"] == "手"
    assert store.validate_minute_volume_metadata(
        loaded.iloc[0].to_dict(), "1"
    )["trusted"] is True

    # A later write without provenance must not inherit stale trusted metadata.
    store.merge_minute("index", "000001", "1", frame, None)
    overwritten = store.load_minute("index", "000001", "1")
    assert pd.isna(overwritten.loc[0, "volume_source"])
    assert store.validate_minute_volume_metadata(
        overwritten.iloc[0].to_dict(), "1"
    )["trusted"] is False
