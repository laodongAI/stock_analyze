from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import sqlite3

import pytest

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
    for asset, code, offset in (("stock", "000001", 1.0), ("index", "399006", 2.0),
                                ("sector", "BK0001", 3.0)):
        related_rows = []
        for i in range(40):
            label = start + timedelta(minutes=5 * i)
            price = 10 + offset + i * 0.01
            related_rows.append((asset, code, "5", label.strftime("%Y-%m-%d %H:%M:%S"),
                price, price + 0.1, price - 0.1, price + 0.05, 5000 + i * 20,
                "eastmoney_push2his", "手", "per_bar", "5"))
        db.executemany("INSERT INTO minute_bar VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", related_rows)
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
        bond_code="123001", stock_code="000001", index_code="399006",
        sector_code="BK0001", timeframe="5m", as_of=as_of_aware,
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
    assert metadata["asset_codes"] == {
        "bond": "123001", "stock": "000001", "index": "399006", "sector": "BK0001"
    }
    assert set(metadata["asset_source_revisions"]) == {"bond", "stock", "index", "sector"}
    assert all(metadata["asset_source_revisions"].values())
    for key in ("stock_macd_hist", "index_macd_hist", "sector_macd_hist"):
        assert features[key] is not None
        assert metadata["feature_validity"][key] is True
        assert metadata["feature_fresh"][key] is True
        assert metadata["feature_warmup_complete"][key] is True
    for key in ("prev_stock_macd_hist", "prev_index_macd_hist", "prev_sector_macd_hist"):
        assert features[key] is not None
        assert metadata["feature_validity"][key] is True
        assert metadata["feature_fresh"][key] is True
        assert metadata["feature_warmup_complete"][key] is True


def _tick_provider_db(path, tick_values):
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE bond_profile_history(
            id INTEGER PRIMARY KEY, code TEXT, observed_at TEXT, source TEXT,
            profile_json TEXT, change_fields_json TEXT, fingerprint TEXT
        );
        CREATE TABLE bond_profile_event_history(
            id INTEGER PRIMARY KEY, code TEXT, event_type TEXT, event_status TEXT,
            announced_date TEXT, effective_date TEXT, last_trade_date TEXT,
            redemption_date TEXT, observed_at TEXT, source TEXT, raw_json TEXT
        );
        CREATE TABLE market_tick(
            ts TEXT, code TEXT, name TEXT, price REAL, chg_pct REAL, open REAL,
            high REAL, low REAL, volume REAL, amount REAL, premium REAL,
            convert_value REAL, convert_price REAL, stock_code TEXT,
            stock_price REAL, stock_chg REAL, trading_status TEXT,
            market_phase TEXT, best_bid REAL, best_ask REAL
        );
    """)
    db.execute(
        "INSERT INTO bond_profile_history VALUES(1,?,?,?,?,?,?)",
        ("123001", "2026-12-14T09:00:00+08:00", "test",
         json.dumps({"rating": "AA", "expire_date": "2028-04-01"}),
         "[]", "profile-v1"),
    )
    values = {
        "price": 100.0, "amount": 100000.0, "premium": 5.0,
        "stock_code": "000001", "stock_price": 10.0, "stock_chg": 1.0,
        "trading_status": "交易中", "market_phase": "连续竞价",
    }
    values.update(tick_values)
    db.execute(
        """INSERT INTO market_tick(
            ts,code,name,price,chg_pct,open,high,low,volume,amount,premium,
            convert_value,convert_price,stock_code,stock_price,stock_chg,
            trading_status,market_phase,best_bid,best_ask
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        ("2026-12-14T10:00:00+08:00", "123001", "test",
         values["price"], 1.0, 100.0, 101.0, 99.0, 1000.0,
         values["amount"], values["premium"], 100.0, 10.0,
         values["stock_code"], values["stock_price"], values["stock_chg"],
         values["trading_status"], values["market_phase"], 99.9, 100.1),
    )
    db.commit()
    db.close()


@pytest.mark.parametrize(
    ("field", "bad_value", "message"),
    [
        ("price", 0.0, "price 必须为正数"),
        ("amount", -1.0, "amount 不能为负数"),
        ("premium", float("inf"), "premium 不是有限数值"),
        ("stock_price", -1.0, "stock_price 必须为正数"),
        ("stock_chg", float("inf"), "stock_chg 不是有限数值"),
    ],
)
def test_bond_feature_provider_rejects_malformed_tick_numbers(
    tmp_path, field, bad_value, message,
):
    path = tmp_path / f"tick-{field}.sqlite"
    _tick_provider_db(path, {field: bad_value})
    provider = V1StrategyFeatureProvider(str(path)).bond
    as_of = datetime(2026, 12, 14, 10, 0, tzinfo=timezone(timedelta(hours=8)))
    try:
        provider.build(
            code="123001", as_of=as_of, bar_timestamp=as_of,
            timeframe="5m", indicator_features={},
            indicator_metadata={"feature_validity": {}, "feature_units": {}},
        )
    except ValueError as exc:
        assert message in str(exc)
    else:
        raise AssertionError(f"malformed tick field {field} must be rejected")


def test_bond_feature_provider_rejects_invalid_tick_age_configuration():
    import pytest
    for value in (-1, float("nan"), float("inf"), True):
        with pytest.raises(ValueError, match="max_tick_age_seconds"):
            from backend.strategy_v2.infrastructure.v1_bond_feature_provider import V1BondFeatureProvider
            V1BondFeatureProvider("unused.sqlite", max_tick_age_seconds=value)
