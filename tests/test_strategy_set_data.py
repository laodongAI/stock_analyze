# -*- coding: utf-8 -*-
"""策略集数据接入：从本地 minute_bar 沉淀构建回放数据集与实时候选池（走真实读库路径）。"""
from __future__ import annotations

import pandas as pd

from rs_helpers import META_5, make_bars, make_market, normalize_volume
from stock_analysis import bonds, store
from stock_analysis import strategy_set_data as data
from stock_analysis.strategy_set_rules import INDEX_CODE

_META = {"source": META_5["volume_source"], "unit": META_5["volume_unit"],
         "mode": META_5["volume_mode"], "period": META_5["volume_period"]}
# 测试进程共用一个临时库，别的用例也会往 minute_bar 写行情：断言只针对本文件种下的券，不假设库里只有它们
CODES = ("110001", "110002", "110003")


def _seed(codes=("110001", "110002", "110003"), days: int = 12) -> None:
    market = make_market(days, seed=3)
    store.merge_minute("index", INDEX_CODE, "5", normalize_volume(market["index"]), volume_metadata=_META)
    profiles = []
    for n, code in enumerate(codes):
        bond = normalize_volume(make_bars(days, seed=3 + n, start_price=130.0))
        stock = normalize_volume(make_bars(days, seed=103 + n, start_price=8.0, amp=0.02))
        store.merge_minute("bond", code, "5", bond, volume_metadata=_META)
        store.merge_minute("stock", f"00000{n + 1}", "5", stock, volume_metadata=_META)
        profiles.append({"code": code, "name": f"测试转债{code}", "status": "active",
                         "listing_date": "2020-01-01", "delist_date": None, "expire_date": None,
                         "rating": None, "issue_scale": None, "coupon_ir": None, "convert_price": None,
                         "stock_code": f"00000{n + 1}", "stock_name": f"正股{n + 1}"})
    store.upsert_bond_profiles(profiles)


def test_window_days_and_universe_read_local_store():
    _seed()
    days = data.window_days(30)
    assert len(days) >= 12 and days == sorted(days)
    universe = {u["code"]: u for u in data.local_universe(days, max_codes=10 ** 6, min_days=5)}
    assert set(CODES) <= set(universe)
    assert all(universe[c]["status"] == "active" and universe[c]["untrusted_bars"] == 0
               and universe[c]["days"] == 12 and universe[c]["amount"] > 0 and universe[c]["bars"] == 48 * 12
               for c in CODES)
    with store.connect() as conn:                                     # 退市券不进回放池
        conn.execute("UPDATE bond_profile SET status='delisted' WHERE code='110003'")
    left = {u["code"] for u in data.local_universe(days, max_codes=10 ** 6, min_days=5)}
    assert "110003" not in left and {"110001", "110002"} <= left


def test_build_dataset_from_local_store():
    _seed()
    days = data.window_days(30)
    dataset, info = data.build_dataset(days, max_codes=60, codes=list(CODES))
    assert set(dataset) == set(CODES)
    assert info["loaded"] == 3 and info["with_stock"] == 3 and info["skipped"] == []
    assert info["untrusted_bars"] == 0 and info["bars"] == 3 * 48 * 12
    assert info["start"] == days[0] and info["end"] == days[-1] and info["days"] == days
    frame = dataset["110001"].frame
    assert len(frame) == 48 * 12 and frame["dt"].is_monotonic_increasing
    assert frame["stk_day_ret"].notna().any() and frame["idx_regime15"].notna().any()
    assert dataset["110001"].name == "测试转债110001" and dataset["110001"].stock_code == "000001"
    assert dataset["110001"].volume_meta["volume_period"] == "5"
    assert len(data.build_dataset(days, max_codes=1, codes=list(CODES))[0]) == 1   # 标的数上限
    assert set(data.build_dataset(days, codes=["110002"])[0]) == {"110002"}  # 指定标的


def test_live_candidates_prefer_spot_amount(monkeypatch):
    _seed()
    # 比价表只给两只券现货成交额：110003 最大排第一；110001 现货额很小排在三者最后；110002 用本地沉淀成交额
    monkeypatch.setattr(bonds, "fetch_comparison", lambda: pd.DataFrame(
        [{"code": 110003, "amount": 9.9e9}, {"code": 110001, "amount": 1.0e6}]))
    rows = data.LiveMarket().candidates(limit=500, min_days=5)
    order = [r["code"] for r in rows]
    assert order[0] == "110003" and order.index("110003") < order.index("110002") < order.index("110001")
    by_code = {r["code"]: r for r in rows}
    assert by_code["110003"]["live_amount"] == 9.9e9 and by_code["110001"]["live_amount"] == 1.0e6
    assert by_code["110002"]["live_amount"] == by_code["110002"]["amount"] > 1.0e6
    assert len(data.LiveMarket().candidates(limit=2, min_days=5)) == 2         # 上限截断


def test_live_market_reads_bond_profile():
    _seed()
    assert data.LiveMarket().profile("110002")["stock_code"] == "000002"
    assert data.LiveMarket().profile("999999") is None
