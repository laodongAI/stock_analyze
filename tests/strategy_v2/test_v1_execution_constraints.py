from __future__ import annotations

from datetime import datetime, timezone, timedelta
import json
import sqlite3

import pytest

from backend.strategy_v2.infrastructure.v1_execution_constraints import V1ExecutionConstraintProvider


def _make_db(path, *, listing_date="2026-03-01", status="交易中", phase="连续竞价",
             include_event_table=True, include_previous=True):
    db = sqlite3.connect(path)
    db.executescript("""
    CREATE TABLE bond_profile_history(
      id INTEGER PRIMARY KEY, code TEXT, observed_at TEXT, source TEXT,
      profile_json TEXT, change_fields_json TEXT, fingerprint TEXT);
    CREATE TABLE market_tick(
      ts TEXT, code TEXT, name TEXT, price REAL, chg_pct REAL, open REAL, high REAL,
      low REAL, volume REAL, amount REAL, premium REAL, convert_value REAL,
      convert_price REAL, stock_code TEXT, stock_price REAL, stock_chg REAL,
      trading_status TEXT, market_phase TEXT, best_bid REAL, best_ask REAL,
      PRIMARY KEY(ts,code));
    CREATE TABLE daily_bar(
      asset TEXT, code TEXT, date TEXT, open REAL, high REAL, low REAL,
      close REAL, volume REAL, PRIMARY KEY(asset,code,date));
    """)
    if include_event_table:
        db.execute("""CREATE TABLE bond_profile_event_history(
          id INTEGER PRIMARY KEY, code TEXT, event_type TEXT, event_status TEXT,
          announced_date TEXT, effective_date TEXT, last_trade_date TEXT,
          redemption_date TEXT, observed_at TEXT, source TEXT, raw_json TEXT)""")
    db.execute("INSERT INTO bond_profile_history VALUES(1,?,?,?,?,?,?)", (
        "123001", "2026-04-01T09:00:00+08:00", "test",
        json.dumps({"listing_date": listing_date, "issue_price": 100}),
        "[]", "profile-hash",
    ))
    if include_event_table:
        db.execute("INSERT INTO bond_profile_event_history VALUES(1,?,?,?,?,?,?,?,?,?,?)", (
            "123001", "redemption", "未触发", "2026-03-01", None, None, None,
            "2026-04-01T09:00:00+08:00", "test", "{}",
        ))
    if include_previous:
        db.execute("INSERT INTO daily_bar VALUES(?,?,?,?,?,?,?,?)", (
            "bond", "123001", "2026-04-01", 100, 101, 99, 100, 1000,
        ))
    db.execute("INSERT INTO market_tick VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
        "2026-04-02T10:00:00+08:00", "123001", "测试转债", 100, 0, 100, 101, 99,
        1000, 100000, 0, 100, 10, "000001", 10, 0, status, phase, 99.9, 100.1,
    ))
    db.commit()
    db.close()


def test_normal_day_uses_previous_close_twenty_percent_limits(tmp_path):
    path = tmp_path / "store.db"
    _make_db(path)
    provider = V1ExecutionConstraintProvider(str(path))
    timestamp = datetime(2026, 4, 2, 10, 0, tzinfo=timezone(timedelta(hours=8)))
    constraints = provider.for_timestamp(code="123001", timestamp=timestamp)
    assert constraints.status_trusted is True
    assert constraints.limits_trusted is True
    assert constraints.limit_up == 120
    assert constraints.limit_down == 80


def test_listing_day_uses_first_day_limits_from_issue_price(tmp_path):
    path = tmp_path / "store.db"
    _make_db(path, listing_date="2026-04-02", include_previous=False)
    provider = V1ExecutionConstraintProvider(str(path))
    timestamp = datetime(2026, 4, 2, 10, 0, tzinfo=timezone(timedelta(hours=8)))
    constraints = provider.for_timestamp(code="123001", timestamp=timestamp)
    assert constraints.limits_trusted is False
    assert constraints.limit_up == 157.3
    assert constraints.limit_down == 56.7
    assert "临停机制" in constraints.reason


def test_unrecognized_market_phase_or_missing_event_history_fails_closed(tmp_path):
    path = tmp_path / "store.db"
    _make_db(path, phase="临时停牌")
    provider = V1ExecutionConstraintProvider(str(path))
    timestamp = datetime(2026, 4, 2, 10, 0, tzinfo=timezone(timedelta(hours=8)))
    phase = provider.for_timestamp(code="123001", timestamp=timestamp)
    assert not phase.status_trusted
    assert not phase.limits_trusted

    path2 = tmp_path / "store2.db"
    _make_db(path2, include_event_table=False)
    missing = V1ExecutionConstraintProvider(str(path2)).for_timestamp(code="123001", timestamp=timestamp)
    assert missing.status_trusted
    assert not missing.limits_trusted


def test_ex_interest_day_blocks_unadjusted_previous_close_limits(tmp_path):
    path = tmp_path / "store.db"
    _make_db(path)
    with sqlite3.connect(path) as db:
        db.execute("INSERT INTO bond_profile_event_history VALUES(2,?,?,?,?,?,?,?,?,?,?)", (
            "123001", "付息", "实施", "2026-03-20", "2026-04-02", None, None,
            "2026-04-01T09:00:00+08:00", "test", "{}",
        ))
    timestamp = datetime(2026, 4, 2, 10, 0, tzinfo=timezone(timedelta(hours=8)))
    constraints = V1ExecutionConstraintProvider(str(path)).for_timestamp(
        code="123001", timestamp=timestamp)
    assert constraints.status_trusted is True
    assert constraints.limits_trusted is False
    assert "除息/付息" in constraints.reason



def test_malformed_historical_profile_json_is_not_downgraded_to_missing_listing_data(tmp_path):
    path = tmp_path / "store.db"
    _make_db(path)
    with sqlite3.connect(path) as db:
        db.execute("UPDATE bond_profile_history SET profile_json='{' WHERE code='123001'")
    timestamp = datetime(2026, 4, 2, 10, 0, tzinfo=timezone(timedelta(hours=8)))
    import pytest
    with pytest.raises(ValueError, match="profile_json"):
        V1ExecutionConstraintProvider(str(path)).for_timestamp(
            code="123001", timestamp=timestamp)


def test_execution_constraint_database_schema_error_is_not_reported_as_missing_event_history(tmp_path):
    path = tmp_path / "store.db"
    _make_db(path)
    with sqlite3.connect(path) as db:
        db.execute("DROP TABLE daily_bar")
    timestamp = datetime(2026, 4, 2, 10, 0, tzinfo=timezone(timedelta(hours=8)))
    import pytest
    with pytest.raises(sqlite3.OperationalError, match="daily_bar"):
        V1ExecutionConstraintProvider(str(path)).for_timestamp(
            code="123001", timestamp=timestamp)


@pytest.mark.parametrize("max_age", [float("nan"), float("inf"), -1, True, "120"])
def test_execution_constraint_provider_rejects_invalid_tick_age_configuration(max_age):
    with pytest.raises(ValueError, match="finite non-negative"):
        V1ExecutionConstraintProvider("unused.db", max_tick_age_seconds=max_age)


@pytest.mark.parametrize("listing", ["2026-04-03", "invalid"])
def test_unverifiable_listing_blocks_limits(tmp_path, listing):
    path = tmp_path / "store.db"
    _make_db(path, listing_date=listing)
    result = V1ExecutionConstraintProvider(str(path)).for_timestamp(
        code="123001", timestamp=datetime.fromisoformat("2026-04-02T10:00:00+08:00"))
    assert result.status_trusted and not result.limits_trusted


def test_do_not_bridge_known_missing_daily_reference(tmp_path):
    path = tmp_path / "store.db"
    _make_db(path)
    with sqlite3.connect(path) as db:
        db.execute("UPDATE daily_bar SET date='2026-03-31'")
        db.execute("INSERT INTO daily_bar VALUES('bond','123002','2026-04-01',100,101,99,100,10)")
    result = V1ExecutionConstraintProvider(str(path)).for_timestamp(
        code="123001", timestamp=datetime.fromisoformat("2026-04-02T10:00:00+08:00"))
    assert result.status_trusted and not result.limits_trusted
    assert result.limit_up is None and result.limit_down is None


@pytest.mark.parametrize("options, age, expected", [
    ({}, 120, 1), ({}, 121, 0), ({}, -1, 0),
    ({"include_previous": False}, 0, 0), ({"include_event_table": False}, 0, 0),
    ({"status": ""}, 0, 0), ({"phase": "集合竞价"}, 0, 0),
])
def test_latest_tick_diagnostic_requires_status_limits_and_freshness(tmp_path, options, age, expected):
    from scripts.check_market_execution import latest_evidence

    path = tmp_path / "market.db"
    _make_db(path, **options)
    stamp = "2026-04-02T10:00:00+08:00"
    at = datetime.fromisoformat(stamp) + timedelta(seconds=age)
    evidence = latest_evidence(path, stamp, at)
    assert evidence["rows"] == 1 and evidence["verified"] == expected
    assert bool(evidence["blockers"]) is (not expected)
    assert sum(evidence["unverified_reasons"].values()) == 1 - expected
    assert latest_evidence(path, "old", at)["blockers"] == ["TICK_WATERMARK_MISMATCH"]
