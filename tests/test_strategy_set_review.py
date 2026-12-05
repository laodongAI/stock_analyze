# -*- coding: utf-8 -*-
"""策略集复盘归因：离场类型回推、亏损原因、应买未买三类判定、应卖未卖顶部区域口径、K线标点。"""
from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest

from rs_helpers import make_code_data
from stock_analysis import strategy_set_engine as eng
from stock_analysis import strategy_set_presets as presets
from stock_analysis import strategy_set_review as rv


@pytest.fixture(scope="module")
def world():
    """3 只券 × 10 日合成行情，用核心策略集真实回放一次，得到回合与事件。"""
    data = make_code_data(("110001", "110002", "110003"), days=10)
    events: list[dict] = []

    def sink(kind, record):
        if kind == "event":
            events.append(record)

    result = eng.replay(data, [presets.preset("rs_node_kdj")], sink=sink)
    return data, result["sets"][0], [e for e in events if e["strategy_id"] == "rs_node_kdj"]


def _trade(code, entry_at, exit_at, pnl, ret=0.0, **extra):
    return {"trade_id": f"t-{code}-{entry_at}", "code": code, "entry_at": entry_at, "exit_at": exit_at,
            "entry_price": 100.0, "exit_price": 100.0 + pnl / 100, "quantity": 100, "pnl": pnl, "ret": ret,
            "entry_fee": 0.5, "exit_fee": 0.5, "bars_held": 2, "exit_reason": "", "stages": [], **extra}


def test_exit_kind_prefers_record_and_falls_back_to_reason_text():
    assert rv.exit_kind({"exit_kind": "rule_sell", "exit_reason": "止损：..."}) == "rule_sell"
    assert rv.exit_kind({"exit_reason": "止损：收盘100.0 ≤ 止损价101.5；清仓"}) == "stop_loss"
    assert rv.exit_kind({"exit_reason": "尾盘强平（14:55后不持债过夜）；清仓"}) == "force_exit"
    assert rv.exit_kind({"exit_reason": "创业板指15分钟MACD转入绿区，可转债大概率回落；清仓"}) == "index_green"
    assert rv.exit_kind({"exit_reason": "已达最长持有24根5分钟；清仓"}) == "max_hold"
    assert rv.exit_kind({"exit_reason": "前一日尾盘杀跌且近日常复现"}) == "habit_late"
    assert rv.exit_kind({"exit_reason": "KDJ拐头；三条件同时成立，清仓"}) == "rule_sell"
    assert rv.exit_kind({"exit_reason": ""}) == "other"


def test_classify_losses_attributes_causes(world):
    data, _item, _events = world
    frame = data["110001"].frame
    strategy_set = presets.preset("rs_node_kdj")
    green = int(np.flatnonzero((frame["idx_regime15"] == "green").to_numpy())[0])
    dt = lambda i: pd.Timestamp(frame.at[i, "dt"]).strftime("%Y-%m-%d %H:%M:%S")  # noqa: E731
    trades = [
        _trade("110001", dt(green - 2), dt(green + 3), -120.0, -0.012),              # 持有期指数转绿
        _trade("110001", "2026-10-05 10:00:00", "2026-10-05 10:30:00", -40.0, -0.004, max_gain=0.02),
        _trade("999999", "2026-10-05 10:00:00", "2026-10-05 10:30:00", -10.0, -0.001),  # 本地无决策帧
        _trade("110002", "2026-10-05 10:00:00", "2026-10-05 10:30:00", 25.0, 0.002),   # 盈利不计入
    ]
    out = rv.classify_losses(data, strategy_set, trades)
    assert out["trades"] == 3 and out["pnl"] == -170.0
    by_code = {row["code"]: row for row in out["items"]}
    assert "index_green" in by_code["110001"]["causes"]
    assert "missed_sell" in [c for row in out["items"] if row["pnl"] == -40.0 for c in row["causes"]]
    assert by_code["999999"]["causes"] == ["other"] and "决策帧" in by_code["999999"]["notes"][0]
    assert all(c["cause"] in rv.LOSS_CAUSES and c["trades"] >= c["primary"] >= 0 for c in out["causes"])
    assert [c["cause"] for c in out["causes"]] == sorted(
        (c["cause"] for c in out["causes"]), key=lambda k: next(x["pnl"] for x in out["causes"] if x["cause"] == k))
    json.dumps(out, ensure_ascii=False, allow_nan=False)             # NaN 已洗净，可严格序列化


def test_missed_buys_split_pool_blocked_and_uncovered(world):
    data, item, events = world
    strategy_set = presets.preset("rs_node_kdj")
    out = rv.detect_missed_buys(data, strategy_set, item["trades"], events)
    buys = out
    assert buys["episodes"] == buys["captured"] + buys["in_pool"] + buys["pool"]["count"]
    assert buys["blocked"]["count"] == sum(b["count"] for b in buys["blocked"]["by_category"])
    assert all(b["category"] in rv.BLOCK_LABELS for b in buys["blocked"]["by_category"])
    assert all(e["status"] == "pool" for e in buys["pool"]["items"])
    assert all(e["status"] in ("blocked", "uncovered") and 0 < e["gain"] for e in buys["items"])
    assert all(e["missed"] for e in buys["items"] if e["status"] == "uncovered")
    assert all(m["kind"] in ("missed_buy_blocked", "missed_buy_uncovered", "missed_sell_peak") for m in buys["marks"])
    assert all(m["text"].startswith("应买未买·") for m in buys["marks"])
    assert buys["in_pool"] == buys["blocked"]["count"] + buys["uncovered"]["count"]
    # 监控池外的机会与策略无关：同一份数据换一套策略，数量不变
    other = rv.detect_missed_buys(data, presets.preset("rs_ma_breakout"), item["trades"], events)
    assert other["pool"]["count"] == buys["pool"]["count"] and other["episodes"] == buys["episodes"]


def test_missed_sells_uses_near_peak_zone_and_take_profit_estimate(world):
    data, _item, _events = world
    strategy_set = presets.preset("rs_node_kdj")
    frame = data["110001"].frame
    days = sorted(frame["day"].unique())
    rows = np.flatnonzero((frame["day"] == days[3]).to_numpy())
    window, next_row = rows[5:25], int(rows[25])
    closes = frame["close"].to_numpy(dtype=float)
    peak = int(window[np.argmax(closes[window])])
    entry_price = closes[peak] / 1.012
    at = lambda i: pd.Timestamp(frame.at[i, "dt"]).strftime("%Y-%m-%d %H:%M:%S")  # noqa: E731
    trade = _trade("110001", at(int(window[0])), at(next_row), 0.0, 0.0, max_gain=closes[peak] / entry_price - 1)
    trade["entry_price"], trade["quantity"] = entry_price, 1000
    out = rv.detect_missed_sells(data, strategy_set, [trade])
    assert out["count"] == 1
    row = out["items"][0]
    assert row["peak_at"] == at(peak) and row["peak_price"] == round(float(closes[peak]), 4)
    assert row["max_gain"] >= rv.SWING_PCT and row["gap"] >= rv.SELL_GAP_PCT
    assert row["tp_price"] == round(float(frame.at[peak + 1, "open"]), 4)
    assert row["tp_ret"] == round(float(frame.at[peak + 1, "open"]) / entry_price - 1, 6)
    assert row["zone_bars"] >= 0 and out["marks"][0]["kind"] == "missed_sell_peak"
    # 收盘口径浮盈不足 0.8% 的回合不算"可落袋"
    small = {**trade, "trade_id": "small", "max_gain": 0.005, "entry_price": closes[peak] / 1.004}
    assert rv.detect_missed_sells(data, strategy_set, [small])["count"] == 0


def test_build_review_report_shape_and_marks(world):
    data, item, events = world
    strategy_set = presets.preset("rs_node_kdj")
    report = rv.build_review(data, strategy_set, item, events, version=3, day="2026-10-16")
    assert report["strategy_id"] == "rs_node_kdj" and report["version"] == 3 and report["day"] == "2026-10-16"
    assert report["summary"]["trades"] == len(item["trades"]) == sum(e["trades"] for e in report["summary"]["exits"])
    assert report["losses"]["trades"] == sum(1 for t in item["trades"] if t["pnl"] < 0)
    assert {"losses", "missed_buys", "missed_sells", "marks", "params", "notes"} <= set(report)
    assert len(report["marks"]) <= rv.MAX_MARKS and report["notes"]
    json.dumps(report, ensure_ascii=False, allow_nan=False)
