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
    monkeypatch.setattr(bonds, "retry_call", lambda fn: fn())
    monkeypatch.setattr(bonds.ak, "bond_zh_hs_cov_min", lambda **kwargs: frame, raising=False)
    result = bonds.fetch_bond_minute("123456", "1")
    assert not result.empty
    assert captured == {"source":"akshare_eastmoney_cov_min","unit":"手","mode":"per_bar","period":"1"}
