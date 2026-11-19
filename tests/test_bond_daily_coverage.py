"""回测标的池日线覆盖检查：只读本地数据，不访问外部行情。"""
from datetime import date
import pandas as pd
from stock_analysis import store


def test_bond_daily_coverage_reports_missing_stale_and_fresh_rows(monkeypatch):
    with store.connect() as conn:
        conn.execute("DELETE FROM bond_profile")
        conn.execute("DELETE FROM universe")
        conn.execute("DELETE FROM daily_bar")
    store.upsert_bond_profiles([
        {
            "code": "110001", "name": "新鲜转债", "status": "active",
            "listing_date": "2020-01-01", "delist_date": None, "expire_date": None,
            "rating": None, "issue_scale": None, "coupon_ir": None,
            "convert_price": None, "stock_code": None, "stock_name": None,
        },
        {
            "code": "110002", "name": "陈旧转债", "status": "active",
            "listing_date": "2020-01-01", "delist_date": None, "expire_date": None,
            "rating": None, "issue_scale": None, "coupon_ir": None,
            "convert_price": None, "stock_code": None, "stock_name": None,
        },
        {
            "code": "110003", "name": "缺失转债", "status": "delisted",
            "listing_date": "2020-01-01", "delist_date": "2025-01-01", "expire_date": None,
            "rating": None, "issue_scale": None, "coupon_ir": None,
            "convert_price": None, "stock_code": None, "stock_name": None,
        },
    ])
    monkeypatch.setattr(store, "last_trading_day", lambda: date(2026, 11, 18))
    store.merge_daily("bond", "110001", pd.DataFrame([{
        "date": pd.Timestamp("2026-11-18"), "open": 100, "high": 101,
        "low": 99, "close": 100, "volume": 1000,
    }]))
    store.merge_daily("bond", "110002", pd.DataFrame([{
        "date": pd.Timestamp("2026-11-17"), "open": 100, "high": 101,
        "low": 99, "close": 100, "volume": 1000,
    }]))

    active = store.bond_daily_coverage("active")
    all_rows = store.bond_daily_coverage("all")

    assert active["total"] == 2
    assert active["covered"] == 2
    assert active["fresh"] == 1
    assert active["stale"] == 1
    assert active["missing"] == 0
    assert all_rows["total"] == 3
    assert all_rows["missing"] == 1
    assert all_rows["coverage_pct"] == 66.67
