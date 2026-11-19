"""回测标的池全量代码查询。"""
from stock_analysis import store


def test_list_backtest_universe_codes_returns_full_active_and_delisted_pool():
    with store.connect() as conn:
        conn.execute("DELETE FROM bond_profile")
        conn.execute("DELETE FROM universe")
    rows = []
    for code, status in [("110001","active"),("110002","delisted"),("123001","active")]:
        rows.append({
            "code":code,"name":"转债"+code,"status":status,
            "listing_date":"2020-01-01","delist_date":"2025-01-01" if status=="delisted" else None,
            "expire_date":None,"rating":None,"issue_scale":None,"coupon_ir":None,
            "convert_price":None,"stock_code":None,"stock_name":None,
        })
    store.upsert_bond_profiles(rows)
    assert store.list_backtest_universe_codes("active")["codes"] == ["110001","123001"]
    assert store.list_backtest_universe_codes("delisted")["codes"] == ["110002"]
    assert store.list_backtest_universe_codes("all")["total"] == 3
