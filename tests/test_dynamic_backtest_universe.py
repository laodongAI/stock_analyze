"""动态回测标的池：条件校验、按日行情评估和收盘快照。"""
import json
import pytest
from stock_analysis import store


def _seed_dynamic_pool_rows():
    with store.connect() as conn:
        conn.executemany(
            """INSERT OR REPLACE INTO bond_profile
               (code,name,status,listing_date,delist_date,expire_date,rating,issue_scale)
               VALUES(?,?,?,?,?,?,?,?)""",
            [
                ("110001","样本甲","active","2020-01-01",None,"2028-01-01","AAA",10.0),
                ("110002","样本乙","active","2020-01-01",None,"2027-01-01","AA+",20.0),
                ("110003","样本丙","delisted","2019-01-01","2025-01-01","2029-01-01","AAA",30.0),
                ("110004","历史在市样本","delisted","2020-01-01","2026-11-20","2029-01-01","AAA",15.0),
            ],
        )
        conn.execute(
            "INSERT OR REPLACE INTO daily_bar(asset,code,date,open,high,low,close,volume) "
            "VALUES('bond','110001','2026-11-18',100,102,99,101,1000)")
        conn.execute(
            "INSERT OR REPLACE INTO daily_bar(asset,code,date,open,high,low,close,volume) "
            "VALUES('bond','110002','2026-11-18',120,122,119,121,1000)")
        conn.execute(
            "INSERT OR REPLACE INTO daily_bar(asset,code,date,open,high,low,close,volume) "
            "VALUES('bond','110004','2026-11-18',100,102,99,100,1000)")
        conn.executemany(
            """INSERT OR REPLACE INTO market_tick
               (ts,code,name,price,amount,premium)
               VALUES(?,?,?,?,?,?)""",
            [
                ("2026-11-18 14:59:50","110001","样本甲",101,5000000,15.0),
                ("2026-11-18 14:59:50","110002","样本乙",121,9000000,35.0),
                ("2026-11-18 14:59:50","110004","历史在市样本",100,2000000,10.0),
                # 未来日期行情不得污染 11-18 的动态池判断
                ("2026-11-19 10:00:00","110001","样本甲",130,90000000,1.0),
            ],
        )


def test_dynamic_pool_evaluates_same_day_market_and_profile_conditions():
    _seed_dynamic_pool_rows()
    pool = store.save_dynamic_backtest_universe_pool("低溢价高流动池", {
        "price": {"min": 90, "max": 110},
        "premium": {"max": 20},
        "amount": {"min": 1000000},
        "ratings": ["AAA"],
        "remaining_days": {"min": 300},
    })
    result = store.evaluate_dynamic_backtest_universe(pool["id"], "2026-11-18")
    assert result["codes"] == ["110001", "110004"]
    assert result["metrics"]["110001"]["market_as_of"] == "2026-11-18 14:59:50"
    assert result["metrics"]["110001"]["price"] == 101
    # 该债后来退市，但在 2026-11-18 仍处于上市期，必须保留在历史成员池。
    assert result["metrics"]["110004"]["rating"] == "AAA"


def test_dynamic_pool_persists_snapshot_and_historical_read_does_not_recompute():
    _seed_dynamic_pool_rows()
    pool = store.save_dynamic_backtest_universe_pool("评级池", {"ratings": ["AAA"]})
    captured = store.evaluate_dynamic_backtest_universe(pool["id"], "2026-11-18", persist=True)
    assert captured["snapshot_source"] == "dynamic_eod"
    loaded = store.get_backtest_universe_pool(pool["id"], "2026-11-18")
    assert loaded["codes"] == ["110001", "110004"]
    assert loaded["filters"] == {"ratings": ["AAA"]}
    assert loaded["metrics"]["110001"]["rating"] == "AAA"
    assert loaded["metrics"]["110004"]["rating"] == "AAA"
    assert any(row["id"] == pool["id"] and row["pool_type"] == "dynamic"
               and row["count"] == 1 for row in store.list_backtest_universe_pools())


def test_dynamic_pool_rejects_unknown_and_invalid_ranges():
    with pytest.raises(ValueError):
        store.save_dynamic_backtest_universe_pool("非法池", {"unknown": {"min": 1}})
    with pytest.raises(ValueError):
        store.save_dynamic_backtest_universe_pool("非法池", {"price": {"min": 120, "max": 100}})


def test_dynamic_pool_historical_lookup_requires_exact_daily_snapshot():
    _seed_dynamic_pool_rows()
    pool = store.save_dynamic_backtest_universe_pool("每日精确快照池", {"ratings": ["AAA"]})
    store.evaluate_dynamic_backtest_universe(pool["id"], "2026-11-18", persist=True)
    exact = store.get_backtest_universe_pool(pool["id"], "2026-11-18")
    missing = store.get_backtest_universe_pool(pool["id"], "2026-11-19")
    assert exact["snapshot_available"] is True
    assert missing["snapshot_available"] is False
    assert missing["codes"] == []
