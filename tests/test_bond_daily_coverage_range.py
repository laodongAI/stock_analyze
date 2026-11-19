"""指定回测区间的逐交易日日线覆盖检查。"""
from stock_analysis import store


def test_bond_daily_coverage_range_reports_missing_trading_days(monkeypatch):
    from datetime import date
    with store.connect() as conn:
        conn.execute("DELETE FROM bond_profile")
        conn.execute("DELETE FROM universe")
        conn.execute("DELETE FROM daily_bar")
    store.upsert_bond_profiles([
        {"code":"110001","name":"覆盖完整","status":"active","listing_date":"2020-01-01","delist_date":None,"expire_date":None,"rating":None,"issue_scale":None,"coupon_ir":None,"convert_price":None,"stock_code":None,"stock_name":None},
        {"code":"110002","name":"存在缺口","status":"active","listing_date":"2020-01-01","delist_date":None,"expire_date":None,"rating":None,"issue_scale":None,"coupon_ir":None,"convert_price":None,"stock_code":None,"stock_name":None},
        {"code":"110003","name":"已退市","status":"delisted","listing_date":"2020-01-01","delist_date":"2025-01-01","expire_date":None,"rating":None,"issue_scale":None,"coupon_ir":None,"convert_price":None,"stock_code":None,"stock_name":None},
    ])
    monkeypatch.setattr(store, "is_trading_day",
                        lambda day: day.weekday() < 5 and day.isoformat() != "2026-11-17")
    monkeypatch.setattr(store, "is_calendar_loaded", lambda: True)
    for code, day in [
        ("110001","2026-11-16"),("110001","2026-11-18"),
        ("110002","2026-11-16"),("110002","2026-11-18"),
    ]:
        with store.connect() as conn:
            conn.execute(
                "INSERT INTO daily_bar(asset,code,date,open,high,low,close,volume) VALUES(?,?,?,?,?,?,?,?)",
                ("bond",code,day,100,101,99,100,1000),
            )
    result=store.bond_daily_coverage_range("2026-11-16","2026-11-18","active")
    assert result["trading_days"] == 2
    assert result["total"] == 2
    assert result["expected_bars"] == 4
    assert result["actual_bars"] == 4
    assert result["coverage_pct"] == 100
    assert result["complete_codes"] == 2


def test_bond_daily_coverage_range_validates_inputs():
    import pytest
    with pytest.raises(ValueError):
        store.bond_daily_coverage_range("2026-11-20","2026-11-18")
    with pytest.raises(ValueError):
        store.bond_daily_coverage_range("bad","2026-11-18")
