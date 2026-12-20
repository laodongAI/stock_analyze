from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import json
import sqlite3

import pytest

from backend.strategy_v2.infrastructure.v1_bond_feature_provider import V1BondFeatureProvider


def _database(path, *, tick_time="2026-04-01T10:00:00+08:00", include_event=True):
    db = sqlite3.connect(path)
    db.executescript("""
    CREATE TABLE bond_profile_history(
      id INTEGER PRIMARY KEY, code TEXT, observed_at TEXT, source TEXT,
      profile_json TEXT, change_fields_json TEXT, fingerprint TEXT);
    CREATE TABLE bond_profile_event_history(
      id INTEGER PRIMARY KEY, code TEXT, event_type TEXT, event_status TEXT,
      announced_date TEXT, effective_date TEXT, last_trade_date TEXT,
      redemption_date TEXT, observed_at TEXT, source TEXT, raw_json TEXT);
    CREATE TABLE market_tick(
      ts TEXT, code TEXT, name TEXT, price REAL, chg_pct REAL, open REAL, high REAL,
      low REAL, volume REAL, amount REAL, premium REAL, convert_value REAL,
      convert_price REAL, stock_code TEXT, stock_price REAL, stock_chg REAL,
      trading_status TEXT, market_phase TEXT, best_bid REAL, best_ask REAL,
      PRIMARY KEY(ts,code));
    """)
    db.execute("INSERT INTO bond_profile_history VALUES(1,?,?,?,?,?,?)", (
        "123001", "2026-04-01T09:00:00+08:00", "test",
        json.dumps({"rating": "AA", "expire_date": "2028-04-01"}),
        "[]", "profile-hash",
    ))
    if include_event:
        db.execute("INSERT INTO bond_profile_event_history VALUES(1,?,?,?,?,?,?,?,?,?,?)", (
            "123001", "redemption", "未触发", "2026-03-01", None, None, None,
            "2026-04-01T09:00:00+08:00", "test", "{}",
        ))
    db.execute("INSERT INTO market_tick VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
        tick_time, "123001", "测试转债", 100, 1, 99, 101, 98, 1000, 2_000_000,
        5, 100, 10, "000001", 10, 1, "交易中", "连续竞价", 99.9, 100.1,
    ))
    db.commit()
    db.close()


def _indicator_metadata():
    return {
        "as_of": "2026-04-01T10:00:00+08:00",
        "bar_timestamp": "2026-04-01T10:00:00+08:00",
        "validity": "valid", "warmup_complete": True, "fresh": True,
        "source": "v1_sqlite_read_only", "source_revision": "bars-v1",
        "price_basis": "raw", "feature_units": {"macd_hist": "price"},
        "feature_validity": {"macd_hist": True},
    }


def test_bond_provider_builds_asof_features_and_explicit_quality(tmp_path):
    path = tmp_path / "store.db"
    _database(path)
    provider = V1BondFeatureProvider(str(path))
    as_of = datetime(2026, 4, 1, 10, 0, tzinfo=timezone(timedelta(hours=8)))
    features = provider.build(code="123001", as_of=as_of, bar_timestamp=as_of,
        timeframe="5m", indicator_features={"macd_hist": 0.2},
        indicator_metadata=_indicator_metadata())
    assert features["bond_rating"] == "AA"
    assert features["is_redeem_risk"] is False
    assert features["is_suspended"] is False
    assert features["bond_amount"] == 2_000_000
    assert features["remaining_years"] > 1
    assert features["__meta__"]["validity"] == "valid"
    assert features["__meta__"]["fresh"] is True
    assert all(features["__meta__"]["feature_validity"][key] for key in (
        "bond_rating", "remaining_years", "is_redeem_risk", "is_suspended", "bond_amount",
    ))


def test_bond_provider_blocks_stale_tick_and_missing_event_evidence(tmp_path):
    path = tmp_path / "store.db"
    _database(path, tick_time="2026-04-01T09:00:00+08:00", include_event=False)
    provider = V1BondFeatureProvider(str(path))
    as_of = datetime(2026, 4, 1, 10, 0, tzinfo=timezone(timedelta(hours=8)))
    features = provider.build(code="123001", as_of=as_of, bar_timestamp=as_of,
        timeframe="5m", indicator_features={"macd_hist": 0.2},
        indicator_metadata=_indicator_metadata())
    # The completed bar remains current. Decisions depending on stale tick
    # fields must be blocked by their individual quality metadata.
    meta = features["__meta__"]
    assert meta["fresh"] is True
    assert meta["feature_fresh"]["macd_hist"] is True
    for field in ("is_suspended", "bond_amount", "premium_rate", "conversion_value",
                  "bid_ask_spread_bps", "is_redeem_risk"):
        assert meta["feature_fresh"][field] is False
    assert features["is_redeem_risk"] is None
    assert features["__meta__"]["feature_validity"]["is_redeem_risk"] is False
    assert meta["validity"] == "partial"

@pytest.mark.parametrize("mutation", [
    "profile_json", "profile_timestamp", "event_timestamp", "tick_timestamp",
])
def test_bond_provider_fails_closed_on_malformed_history_rows(tmp_path, mutation):
    path = tmp_path / "store.db"
    _database(path)
    with sqlite3.connect(path) as db:
        if mutation == "profile_json":
            db.execute(
                "UPDATE bond_profile_history SET profile_json='{' WHERE code='123001'"
            )
        elif mutation == "profile_timestamp":
            db.execute(
                "UPDATE bond_profile_history SET observed_at='2026-04-01Tbad' WHERE code='123001'"
            )
        elif mutation == "event_timestamp":
            db.execute(
                "UPDATE bond_profile_event_history SET observed_at='2026-04-01Tbad' WHERE code='123001'"
            )
        else:
            db.execute(
                "UPDATE market_tick SET ts='2026-04-01Tbad' WHERE code='123001'"
            )
    provider = V1BondFeatureProvider(str(path))
    as_of = datetime(2026, 4, 1, 10, 0, tzinfo=timezone(timedelta(hours=8)))
    with pytest.raises((ValueError, json.JSONDecodeError)):
        provider.build(
            code="123001", as_of=as_of, bar_timestamp=as_of, timeframe="5m",
            indicator_features={"macd_hist": 0.2},
            indicator_metadata=_indicator_metadata(),
        )


def test_bond_provider_does_not_treat_sqlite_read_error_as_missing_history(tmp_path):
    path = tmp_path / "store.db"
    _database(path)
    with sqlite3.connect(path) as db:
        db.execute("DROP TABLE market_tick")
    provider = V1BondFeatureProvider(str(path))
    as_of = datetime(2026, 4, 1, 10, 0, tzinfo=timezone(timedelta(hours=8)))
    with pytest.raises(sqlite3.OperationalError):
        provider.build(
            code="123001", as_of=as_of, bar_timestamp=as_of, timeframe="5m",
            indicator_features={"macd_hist": 0.2},
            indicator_metadata=_indicator_metadata(),
        )



@pytest.mark.parametrize(
    "event_status,expected_risk,expected_validity",
    [
        ("未触发", False, True),
        ("已触发", True, True),
        ("not_triggered", None, False),
        ("triggered_pending_review", None, False),
        ("", None, False),
    ],
)
def test_bond_provider_requires_exact_known_redemption_status(
    tmp_path, event_status, expected_risk, expected_validity,
):
    path = tmp_path / "event-status.db"
    _database(path)
    with sqlite3.connect(path) as db:
        db.execute(
            "UPDATE bond_profile_event_history SET event_status=? WHERE code='123001'",
            (event_status,),
        )
    as_of = datetime(2026, 4, 1, 10, 0, tzinfo=timezone(timedelta(hours=8)))
    features = V1BondFeatureProvider(str(path)).build(
        code="123001", as_of=as_of, bar_timestamp=as_of, timeframe="5m",
        indicator_features={"macd_hist": 0.2},
        indicator_metadata=_indicator_metadata(),
    )
    assert features["is_redeem_risk"] is expected_risk
    assert features["__meta__"]["feature_validity"]["is_redeem_risk"] is expected_validity
    if not expected_validity:
        assert features["__meta__"]["feature_fresh"]["is_redeem_risk"] is False
        assert features["__meta__"]["validity"] == "partial"


def test_bond_provider_emits_calendar_maturity_and_quote_spread_with_units(tmp_path):
    path = tmp_path / "bond-derived.db"
    _database(path)
    as_of = datetime(2026, 4, 1, 10, 0, tzinfo=timezone(timedelta(hours=8)))
    features = V1BondFeatureProvider(str(path)).build(
        code="123001", as_of=as_of, bar_timestamp=as_of, timeframe="5m",
        indicator_features={"macd_hist": 0.2},
        indicator_metadata=_indicator_metadata(),
    )
    assert features["days_to_maturity_calendar"] == 731  # Includes 2028-02-29.
    assert features["bid_ask_spread_bps"] == pytest.approx(20.0)
    meta = features["__meta__"]
    assert meta["feature_units"]["days_to_maturity_calendar"] == "calendar_day"
    assert meta["feature_units"]["bid_ask_spread_bps"] == "bps"
    assert meta["feature_validity"]["days_to_maturity_calendar"] is True
    assert meta["feature_validity"]["bid_ask_spread_bps"] is True
    assert meta["feature_fresh"]["days_to_maturity_calendar"] is True
    assert meta["feature_fresh"]["bid_ask_spread_bps"] is True


@pytest.mark.parametrize(
    "best_bid,best_ask",
    [(None, 100.1), (99.9, None), (100.2, 100.1), (0, 100.1)],
)
def test_bond_provider_marks_invalid_or_crossed_quotes_unknown(
    tmp_path, best_bid, best_ask,
):
    path = tmp_path / "invalid-quotes.db"
    _database(path)
    with sqlite3.connect(path) as db:
        db.execute(
            "UPDATE market_tick SET best_bid=?,best_ask=? WHERE code='123001'",
            (best_bid, best_ask),
        )
    as_of = datetime(2026, 4, 1, 10, 0, tzinfo=timezone(timedelta(hours=8)))
    features = V1BondFeatureProvider(str(path)).build(
        code="123001", as_of=as_of, bar_timestamp=as_of, timeframe="5m",
        indicator_features={"macd_hist": 0.2},
        indicator_metadata=_indicator_metadata(),
    )
    assert features["bid_ask_spread_bps"] is None
    assert features["__meta__"]["feature_validity"]["bid_ask_spread_bps"] is False


def test_bond_provider_quote_spread_is_stale_when_tick_exceeds_age_limit(tmp_path):
    path = tmp_path / "stale-quotes.db"
    _database(path, tick_time="2026-04-01T09:57:00+08:00")
    as_of = datetime(2026, 4, 1, 10, 0, tzinfo=timezone(timedelta(hours=8)))
    features = V1BondFeatureProvider(str(path), max_tick_age_seconds=120).build(
        code="123001", as_of=as_of, bar_timestamp=as_of, timeframe="5m",
        indicator_features={"macd_hist": 0.2},
        indicator_metadata=_indicator_metadata(),
    )
    assert features["bid_ask_spread_bps"] == pytest.approx(20.0)
    assert features["__meta__"]["feature_validity"]["bid_ask_spread_bps"] is True
    assert features["__meta__"]["feature_fresh"]["bid_ask_spread_bps"] is False


def test_provider_emits_point_in_time_redemption_countdowns_and_stage(tmp_path):
    path = tmp_path / "redeem-countdown.db"
    _database(path)
    with sqlite3.connect(path) as db:
        db.execute(
            "UPDATE bond_profile_event_history SET event_status=?,announced_date=?,"
            "effective_date=?,last_trade_date=?,redemption_date=? WHERE code='123001'",
            ("announced", "2026-03-01", "2026-04-02", "2026-04-03", "2026-04-10"),
        )
    as_of = datetime(2026, 4, 1, 10, 0, tzinfo=timezone(timedelta(hours=8)))
    features = V1BondFeatureProvider(str(path)).build(
        code="123001", as_of=as_of, bar_timestamp=as_of, timeframe="5m",
        indicator_features={}, indicator_metadata=_indicator_metadata(),
    )
    assert features["redeem_days_to_last_trade_calendar"] == 2
    assert features["redeem_days_to_redemption_calendar"] == 9
    assert features["redeem_days_to_last_trade_trading"] is None
    assert features["redeem_event_stage"] == "announced"
    assert features["__meta__"]["feature_validity"]["redeem_days_to_last_trade_calendar"] is True
    assert features["__meta__"]["feature_validity"]["redeem_days_to_last_trade_trading"] is False


def test_bond_provider_calculates_double_low_from_percentage_point_premium(tmp_path):
    path = tmp_path / "double-low.db"
    _database(path)
    as_of = datetime(2026, 4, 1, 10, 0, tzinfo=timezone(timedelta(hours=8)))
    features = V1BondFeatureProvider(str(path)).build(
        code="123001", as_of=as_of, bar_timestamp=as_of, timeframe="5m",
        indicator_features={}, indicator_metadata=_indicator_metadata(),
    )
    assert features["double_low"] == pytest.approx(105.0)
    meta = features["__meta__"]
    assert meta["feature_units"]["premium_rate"] == "percentage_point"
    assert meta["feature_units"]["double_low"] == "bond_price_plus_premium_points"
    assert meta["feature_validity"]["double_low"] is True
    assert meta["feature_fresh"]["double_low"] is True


def test_bond_provider_keeps_double_low_unknown_when_premium_missing(tmp_path):
    path = tmp_path / "double-low-missing.db"
    _database(path)
    with sqlite3.connect(path) as db:
        db.execute("UPDATE market_tick SET premium=NULL WHERE code='123001'")
    as_of = datetime(2026, 4, 1, 10, 0, tzinfo=timezone(timedelta(hours=8)))
    features = V1BondFeatureProvider(str(path)).build(
        code="123001", as_of=as_of, bar_timestamp=as_of, timeframe="5m",
        indicator_features={}, indicator_metadata=_indicator_metadata(),
    )
    assert features["double_low"] is None
    assert features["__meta__"]["feature_validity"]["double_low"] is False

def test_provider_reads_point_in_time_conversion_value_and_resale_event(tmp_path):
    path = tmp_path / "conversion-resale.db"
    _database(path)
    with sqlite3.connect(path) as db:
        db.execute(
            "INSERT INTO bond_profile_event_history VALUES(2,?,?,?,?,?,?,?,?,?,?)",
            ("123001", "resale", "sellback_active", None, None, None, None,
             "2026-04-01T09:30:00+08:00", "test", '{"IS_SELLBACK":"1"}'),
        )
    as_of = datetime(2026, 4, 1, 10, 0, tzinfo=timezone(timedelta(hours=8)))
    features = V1BondFeatureProvider(str(path)).build(
        code="123001", as_of=as_of, bar_timestamp=as_of, timeframe="5m",
        indicator_features={}, indicator_metadata=_indicator_metadata(),
    )
    assert features["conversion_value"] == pytest.approx(100.0)
    assert features["__meta__"]["feature_units"]["conversion_value"] == "CNY_per_100_face"
    assert features["is_resale_active"] is True
    assert features["resale_event_stage"] == "active"
    assert features["__meta__"]["feature_validity"]["is_resale_active"] is True


def test_historical_sellback_is_active_only_inside_observed_window(tmp_path):
    path = tmp_path / "corrected-event.db"
    _database(path, include_event=False)
    raw = json.dumps({"NOTICE_DATE_HS": "2026-04-01", "EXECUTE_START_DATEHS": "2026-04-02",
                      "EXECUTE_END_DATE": "2026-04-04", "NOTICE_DATE_SH": "2026-03-02"})
    with sqlite3.connect(path) as db:
        db.execute("INSERT INTO bond_profile_event_history VALUES(1,?,?,?,?,?,?,?,?,?,?)", (
            "123001", "redeem", "announced", "2026-04-01", None, "2028-04-01", "2026-04-04",
            "2026-04-01T09:30:00+08:00", "eastmoney_cb_list_sync", raw,
        ))
    provider = V1BondFeatureProvider(str(path))
    for day in (1, 2, 4, 5):
        at = datetime(2026, 4, day, 10, tzinfo=timezone(timedelta(hours=8)))
        result = provider.build(code="123001", as_of=at, bar_timestamp=at, timeframe="5m",
                                indicator_features={}, indicator_metadata=_indicator_metadata())
        assert result["is_resale_active"] is (True if 2 <= day <= 4 else None)
        assert result["is_redeem_risk"] is None
        assert result["redeem_days_to_redemption_calendar"] is None
        assert result["redeem_days_to_last_trade_calendar"] is None


def test_provider_does_not_use_future_observed_resale_event(tmp_path):
    path = tmp_path / "future-resale.db"
    _database(path)
    with sqlite3.connect(path) as db:
        db.execute(
            "INSERT INTO bond_profile_event_history VALUES(2,?,?,?,?,?,?,?,?,?,?)",
            ("123001", "resale", "sellback_active", None, None, None, None,
             "2026-04-01T11:00:00+08:00", "test", '{"IS_SELLBACK":"1"}'),
        )
    as_of = datetime(2026, 4, 1, 10, 0, tzinfo=timezone(timedelta(hours=8)))
    features = V1BondFeatureProvider(str(path)).build(
        code="123001", as_of=as_of, bar_timestamp=as_of, timeframe="5m",
        indicator_features={}, indicator_metadata=_indicator_metadata(),
    )
    assert features["is_resale_active"] is None
    assert features["__meta__"]["feature_validity"]["is_resale_active"] is False

def test_provider_requires_calendar_version_before_emitting_trading_day_count(tmp_path):
    path = tmp_path / "redeem-trading-calendar.db"
    _database(path)
    with sqlite3.connect(path) as db:
        db.execute(
            "UPDATE bond_profile_event_history SET event_status=?,last_trade_date=? WHERE code='123001'",
            ("announced", "2026-04-06"),
        )
    as_of = datetime(2026, 4, 1, 10, 0, tzinfo=timezone(timedelta(hours=8)))
    weekday_calendar = lambda day: day.weekday() < 5 and day.isoformat() != "2026-04-03"
    unversioned = V1BondFeatureProvider(str(path), is_trading_day=weekday_calendar).build(
        code="123001", as_of=as_of, bar_timestamp=as_of, timeframe="5m",
        indicator_features={}, indicator_metadata=_indicator_metadata(),
    )
    assert unversioned["redeem_days_to_last_trade_trading"] is None
    versioned = V1BondFeatureProvider(
        str(path), is_trading_day=weekday_calendar,
        trading_calendar_version="cn-exchange-2026.12",
    ).build(
        code="123001", as_of=as_of, bar_timestamp=as_of, timeframe="5m",
        indicator_features={}, indicator_metadata=_indicator_metadata(),
    )
    assert versioned["redeem_days_to_last_trade_trading"] == 2
    assert versioned["__meta__"]["trading_calendar_version"] == "cn-exchange-2026.12"


def test_provider_recognizes_canonical_call_and_put_event_types(tmp_path):
    path = tmp_path / "canonical-event-types.db"
    _database(path, include_event=False)
    with sqlite3.connect(path) as db:
        db.executemany(
            "INSERT INTO bond_profile_event_history VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            [
                (1, "123001", "call", "announced", "2026-03-30", "2026-04-02",
                 "2026-04-03", "2026-04-10", "2026-04-01T09:31:00+08:00",
                 "exchange", "{}"),
                (2, "123001", "put", "sellback_active", "2026-03-31", "2026-04-01",
                 "2026-04-05", None, "2026-04-01T09:32:00+08:00",
                 "exchange", "{}"),
            ],
        )
    as_of = datetime(2026, 4, 1, 10, 0, tzinfo=timezone(timedelta(hours=8)))
    features = V1BondFeatureProvider(str(path)).build(
        code="123001", as_of=as_of, bar_timestamp=as_of, timeframe="5m",
        indicator_features={}, indicator_metadata=_indicator_metadata(),
    )
    assert features["is_redeem_risk"] is True
    assert features["redeem_event_stage"] == "announced"
    assert features["is_resale_active"] is True
    assert features["resale_event_stage"] == "active"


def test_provider_uses_latest_observed_event_revision_not_older_status(tmp_path):
    path = tmp_path / "event-revisions.db"
    _database(path, include_event=False)
    with sqlite3.connect(path) as db:
        db.executemany(
            "INSERT INTO bond_profile_event_history VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            [
                (1, "123001", "call", "announced", "2026-03-30", "2026-04-02",
                 "2026-04-03", "2026-04-10", "2026-04-01T09:31:00+08:00",
                 "exchange", "{}"),
                (2, "123001", "call", "cancelled", "2026-03-30", None,
                 None, None, "2026-04-01T09:50:00+08:00",
                 "exchange", "{}"),
            ],
        )
    as_of = datetime(2026, 4, 1, 10, 0, tzinfo=timezone(timedelta(hours=8)))
    features = V1BondFeatureProvider(str(path)).build(
        code="123001", as_of=as_of, bar_timestamp=as_of, timeframe="5m",
        indicator_features={}, indicator_metadata=_indicator_metadata(),
    )
    assert features["is_redeem_risk"] is False
    assert features["redeem_event_stage"] == "cancelled"


def test_point_in_time_bond_features_match_synthetic_golden_vector(tmp_path):
    vector_path = Path(__file__).parent / "fixtures" / "bond_point_in_time_golden_vectors.json"
    vector = json.loads(vector_path.read_text(encoding="utf-8"))
    path = tmp_path / "bond-point-in-time-golden.sqlite"
    _database(path, include_event=False)
    with sqlite3.connect(path) as db:
        db.execute(
            "UPDATE bond_profile_history SET profile_json=? WHERE code='123001'",
            (json.dumps(vector["profile"]),),
        )
        tick = vector["market_tick"]
        db.execute(
            "UPDATE market_tick SET ts=?,price=?,premium=?,convert_value=?,best_bid=?,best_ask=? "
            "WHERE code='123001'",
            (tick["ts"], tick["price"], tick["premium"], tick["convert_value"],
             tick["best_bid"], tick["best_ask"]),
        )
        for event_id, event in enumerate(vector["events"], start=1):
            db.execute(
                "INSERT INTO bond_profile_event_history VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (event_id, "123001", event["event_type"], event["event_status"],
                 event["announced_date"], event["effective_date"], event["last_trade_date"],
                 event["redemption_date"], event["observed_at"], "golden-vector",
                 json.dumps(event, sort_keys=True)),
            )
    trading_days = {date.fromisoformat(value) for value in vector["trading_days"]}
    provider = V1BondFeatureProvider(
        str(path), is_trading_day=lambda day: day in trading_days,
        trading_calendar_version=vector["trading_calendar_version"],
    )
    as_of = datetime.fromisoformat(vector["as_of"])
    features = provider.build(
        code="123001", as_of=as_of,
        bar_timestamp=datetime.fromisoformat(vector["bar_timestamp"]),
        timeframe=vector["timeframe"], indicator_features={},
        indicator_metadata=_indicator_metadata(),
    )
    for feature_id, spec in vector["feature_vectors"].items():
        expected = spec["expected"]
        if isinstance(expected, (bool, str)):
            assert features[feature_id] == expected
        else:
            assert features[feature_id] == pytest.approx(expected)
        assert features["__meta__"]["feature_units"][feature_id] == spec["unit"]
        assert features["__meta__"]["feature_validity"][feature_id] is True
    assert features["premium_rate"] == pytest.approx(25.5)
    assert features["redeem_event_stage"] == "announced"
    assert features["is_resale_active"] is True
    assert features["resale_event_stage"] == "active"
    assert features["__meta__"]["trading_calendar_version"] == vector["trading_calendar_version"]


def test_point_in_time_event_revision_replay_is_stable_before_new_observation(tmp_path):
    path = tmp_path / "point-in-time-replay.db"
    _database(path, include_event=False)
    with sqlite3.connect(path) as db:
        db.executemany(
            "INSERT INTO bond_profile_event_history VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            [
                (1, "123001", "call", "announced", "2026-03-30", "2026-04-02",
                 "2026-04-06", "2026-04-08", "2026-04-01T09:30:00+08:00",
                 "exchange", "{}"),
                (2, "123001", "call", "cancelled", "2026-03-30", None,
                 None, None, "2026-04-01T10:01:00+08:00",
                 "exchange", "{}"),
            ],
        )
    provider = V1BondFeatureProvider(str(path))
    first_as_of = datetime(2026, 4, 1, 10, 0, tzinfo=timezone(timedelta(hours=8)))
    first_meta = {
        **_indicator_metadata(),
        "as_of": first_as_of.isoformat(),
        "bar_timestamp": first_as_of.isoformat(),
    }
    first = provider.build(
        code="123001", as_of=first_as_of, bar_timestamp=first_as_of,
        timeframe="5m", indicator_features={}, indicator_metadata=first_meta,
    )
    replay = provider.build(
        code="123001", as_of=first_as_of, bar_timestamp=first_as_of,
        timeframe="5m", indicator_features={}, indicator_metadata=first_meta,
    )
    assert first["redeem_event_stage"] == "announced"
    assert replay["redeem_event_stage"] == "announced"
    assert first["__meta__"]["source_revision"] == replay["__meta__"]["source_revision"]

    later_as_of = first_as_of + timedelta(minutes=2)
    later_meta = {
        **_indicator_metadata(),
        "as_of": later_as_of.isoformat(),
        "bar_timestamp": later_as_of.isoformat(),
    }
    later = provider.build(
        code="123001", as_of=later_as_of, bar_timestamp=later_as_of,
        timeframe="5m", indicator_features={}, indicator_metadata=later_meta,
    )
    assert later["redeem_event_stage"] == "cancelled"
    assert later["is_redeem_risk"] is False
    assert later["__meta__"]["source_revision"] != first["__meta__"]["source_revision"]
