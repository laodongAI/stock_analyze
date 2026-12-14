from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import sqlite3

from backend.strategy_v2.infrastructure.v1_strategy_feature_provider import V1StrategyFeatureProvider


def test_composed_v1_feature_provider_builds_fresh_point_in_time_context(tmp_path):
    path = tmp_path / "store.db"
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
        json.dumps({"rating": "AA", "expire_date": "2028-04-01",
                    "listing_date": "2025-01-01", "issue_price": 100}),
        "[]", "profile-v1",
    ))
    db.execute("INSERT INTO bond_profile_event_history VALUES(1,?,?,?,?,?,?,?,?,?,?)", (
        "123001", "redemption", "未触发", "2026-03-01", None, None, None,
        "2026-04-01T09:00:00+08:00", "test", "{}",
    ))
    start = datetime(2026, 4, 1, 10, 0)
    rows = []
    for i in range(40):
        label = start + timedelta(minutes=5 * i)
        price = 100 + i * 0.02
        rows.append(("bond", "123001", "5", label.strftime("%Y-%m-%d %H:%M:%S"),
            price, price + 0.2, price - 0.2, price + 0.1, 1000 + i * 10,
            "eastmoney_push2his", "手", "per_bar", "5"))
    db.executemany("INSERT INTO minute_bar VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    as_of = start + timedelta(minutes=5 * 39 + 5)
    db.execute("INSERT INTO market_tick VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
        as_of.replace(tzinfo=timezone(timedelta(hours=8))).isoformat(), "123001", "测试转债",
        101, 1, 100, 102, 99, 2000, 2_000_000, 5, 100, 10,
        "000001", 10, 1, "交易中", "连续竞价", 100.9, 101.1,
    ))
    db.commit()
    db.close()

    as_of_aware = as_of.replace(tzinfo=timezone(timedelta(hours=8)))
    features = V1StrategyFeatureProvider(str(path)).build(
        bond_code="123001", stock_code=None, timeframe="5m", as_of=as_of_aware,
    )
    metadata = features["__meta__"]
    assert metadata["validity"] == "valid"
    assert metadata["fresh"] is True
    assert metadata["warmup_complete"] is True
    assert metadata["closed_bar"] is True
    assert features["bond_rating"] == "AA"
    assert features["is_suspended"] is False
    assert features["is_redeem_risk"] is False
    assert features["volume_ratio"] is not None
    assert metadata["feature_validity"]["volume_ratio"] is True
    market_bar = features["__market_bar__"]
    assert market_bar["schema_version"] == 1
    assert market_bar["is_closed"] is True
    assert market_bar["timestamp"] == metadata["bar_timestamp"]
    assert market_bar["source_revision"]
    assert market_bar["source_revision"] != metadata["source_revision"]
    assert market_bar["timeframe"] == "5m"
    assert market_bar["open"] == rows[-1][4]
    assert market_bar["close"] == rows[-1][7]
    assert market_bar["volume"] == rows[-1][8]
    assert market_bar["volume_trusted"] is True
    assert market_bar["indicator_implementation"] == "v2-indicators-1"
    assert metadata["source_revision"]
