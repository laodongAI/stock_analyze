from __future__ import annotations

from datetime import datetime, timedelta, timezone
import sqlite3

from backend.strategy_v2.infrastructure.v1_market_data_adapter import V1SQLiteMarketDataAdapter


def _db(path):
    db = sqlite3.connect(path)
    db.executescript("""
    CREATE TABLE minute_bar(
      asset TEXT, code TEXT, period TEXT, dt TEXT,
      open REAL, high REAL, low REAL, close REAL, volume REAL,
      volume_source TEXT, volume_unit TEXT, volume_mode TEXT, volume_period TEXT,
      PRIMARY KEY(asset,code,period,dt));
    CREATE TABLE daily_bar(
      asset TEXT, code TEXT, date TEXT, open REAL, high REAL, low REAL,
      close REAL, volume REAL, PRIMARY KEY(asset,code,date));
    """)
    rows = [
        ("bond", "123001", "5", "2026-04-01 09:30:00", 100, 101, 99, 100.5, 1000,
         "eastmoney_push2his", "手", "per_bar", "5"),
        ("bond", "123001", "5", "2026-04-01 09:35:00", 100.5, 102, 100, 101.5, 1200,
         "eastmoney_push2his", "手", "per_bar", "5"),
        ("bond", "123001", "5", "2026-04-01 09:40:00", 101.5, 103, 101, 102.5, 1500,
         "eastmoney_push2his", "手", "per_bar", "5"),
    ]
    db.executemany("INSERT INTO minute_bar VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    db.execute("INSERT INTO daily_bar VALUES(?,?,?,?,?,?,?,?)",
               ("bond", "123001", "2026-04-01", 100, 103, 99, 102, 100000))
    db.commit()
    db.close()


def test_adapter_reads_only_completed_bars_as_of_and_keeps_db_read_only(tmp_path):
    path = tmp_path / "store.db"
    _db(path)
    adapter = V1SQLiteMarketDataAdapter(str(path))
    as_of = datetime(2026, 4, 1, 9, 40, tzinfo=timezone(timedelta(hours=8)))
    loaded = adapter.load(asset="bond", code="123001", timeframe="5m", as_of=as_of)
    assert len(loaded.bars) == 2
    assert loaded.bars[-1].timestamp.hour == 9 and loaded.bars[-1].timestamp.minute == 40
    assert loaded.volume_metadata == {
        "source": "eastmoney_push2his", "unit": "手", "mode": "per_bar", "period": "5",
    }
    request = adapter.indicator_request(asset="bond", code="123001", timeframe="5m", as_of=as_of)
    assert request.source_revision == loaded.source_revision
    assert request.volume_metadata["mode"] == "per_bar"
    execution = adapter.execution_bars(asset="bond", code="123001", timeframe="5m", as_of=as_of)
    assert all(bar.volume_trusted for bar in execution)
    assert all(bar.volume_unit == "手" and bar.volume_multiplier == 10 for bar in execution)
    assert all(not bar.status_trusted and not bar.limits_trusted for bar in execution)
    assert execution[-1].bar_open_timestamp < execution[-1].timestamp
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT COUNT(*) FROM minute_bar").fetchone()[0] == 3


def test_adapter_does_not_claim_trusted_volume_for_unknown_source(tmp_path):
    path = tmp_path / "store.db"
    _db(path)
    with sqlite3.connect(path) as db:
        db.execute("UPDATE minute_bar SET volume_source='unknown'")
    adapter = V1SQLiteMarketDataAdapter(str(path))
    as_of = datetime(2026, 4, 1, 9, 45, tzinfo=timezone.utc)
    loaded = adapter.load(asset="bond", code="123001", timeframe="5m", as_of=as_of)
    assert loaded.volume_metadata == {}
    assert not any(bar.volume_trusted for bar in adapter.execution_bars(
        asset="bond", code="123001", timeframe="5m", as_of=as_of))


def test_adapter_rejects_malformed_daily_ohlcv_before_revision_hashing(tmp_path):
    path = tmp_path / "malformed-store.db"
    _db(path)
    with sqlite3.connect(path) as db:
        db.execute("DELETE FROM daily_bar")
        db.execute(
            "INSERT INTO daily_bar VALUES(?,?,?,?,?,?,?,?)",
            ("bond", "123001", "2026-04-01", 100, 99, 98, 100, 1000),
        )
    adapter = V1SQLiteMarketDataAdapter(str(path))
    as_of = datetime(2026, 4, 1, 16, 0, tzinfo=timezone(timedelta(hours=8)))
    try:
        adapter.load(asset="bond", code="123001", timeframe="1d", as_of=as_of)
    except ValueError as exc:
        assert "inconsistent OHLC range" in str(exc)
    else:
        raise AssertionError("malformed OHLC row must be rejected")


def test_adapter_rejects_non_finite_daily_values(tmp_path):
    path = tmp_path / "non-finite-store.db"
    _db(path)
    with sqlite3.connect(path) as db:
        db.execute("DELETE FROM daily_bar")
        db.execute(
            "INSERT INTO daily_bar VALUES(?,?,?,?,?,?,?,?)",
            ("bond", "123001", "2026-04-01", 100, float("inf"), 98, 100, 1000),
        )
    adapter = V1SQLiteMarketDataAdapter(str(path))
    as_of = datetime(2026, 4, 1, 16, 0, tzinfo=timezone(timedelta(hours=8)))
    try:
        adapter.load(asset="bond", code="123001", timeframe="1d", as_of=as_of)
    except ValueError as exc:
        assert "non-finite OHLCV values" in str(exc)
    else:
        raise AssertionError("non-finite OHLC row must be rejected")


def test_execution_limits_must_stay_verified_through_close(tmp_path, monkeypatch):
    from backend.strategy_v2.infrastructure.v1_execution_constraints import (
        ExecutionConstraints, V1ExecutionConstraintProvider,
    )
    path = tmp_path / "store.db"
    _db(path)

    def constraints(self, *, code, timestamp):
        return ExecutionConstraints(False, True, 120 if timestamp.minute < 35 else 121,
                                    80, timestamp.minute != 40, "fixture")

    monkeypatch.setattr(V1ExecutionConstraintProvider, "for_timestamp", constraints)
    bars = V1SQLiteMarketDataAdapter(str(path)).execution_bars(
        asset="bond", code="123001", timeframe="5m",
        as_of=datetime.fromisoformat("2026-04-01T09:40:00+08:00"))
    assert len(bars) == 2
    assert all(b.status_trusted and not b.limits_trusted for b in bars)


def test_batch_market_read_matches_single_symbol_revisions_and_bars(tmp_path):
    path = tmp_path / "batch-store.db"
    _db(path)
    with sqlite3.connect(path) as db:
        db.executemany(
            "INSERT INTO minute_bar VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [
                ("bond", "123002", "5", "2026-04-01 09:30:00", 100, 101, 99, 100.5, 900,
                 "eastmoney_push2his", "手", "per_bar", "5"),
                ("bond", "123002", "5", "2026-04-01 09:35:00", 100.5, 102, 100, 101.5, 1100,
                 "eastmoney_push2his", "手", "per_bar", "5"),
            ],
        )
    adapter = V1SQLiteMarketDataAdapter(str(path))
    as_of = datetime(2026, 4, 1, 9, 40, tzinfo=timezone(timedelta(hours=8)))
    batch = adapter.load_many(
        asset="bond", codes=("123001", "123002", "123001"),
        timeframe="5m", as_of=as_of,
    )
    assert set(batch) == {"123001", "123002"}
    for code, loaded in batch.items():
        single = adapter.load(asset="bond", code=code, timeframe="5m", as_of=as_of)
        assert loaded.source_revision == single.source_revision
        assert loaded.bars == single.bars
        assert loaded.volume_metadata == single.volume_metadata


def test_prefetched_indicator_requests_are_revision_scoped_and_reused(tmp_path, monkeypatch):
    path = tmp_path / "prefetch-store.db"
    _db(path)
    adapter = V1SQLiteMarketDataAdapter(str(path))
    as_of = datetime(2026, 4, 1, 9, 40, tzinfo=timezone(timedelta(hours=8)))
    adapter.prefetch_indicator_requests(
        asset="bond", codes=("123001",), timeframes=("5m",), as_of=as_of,
    )
    def fail_if_reloaded(**kwargs):
        raise AssertionError("prefetched request should not issue another SQL read")
    monkeypatch.setattr(adapter, "load", fail_if_reloaded)
    request = adapter.indicator_request(
        asset="bond", code="123001", timeframe="5m", as_of=as_of,
    )
    assert request.symbol == "123001"
    assert request.source_revision
