# -*- coding: utf-8 -*-
"""策略集引擎：账本、成交因果性、分批建仓、门禁拦截、止损/强平、冷却与回合上限、回放确定性。"""
from __future__ import annotations

import json
from dataclasses import replace

import numpy as np
import pandas as pd
import pytest

from rs_helpers import META_1, META_5, expand_to_1m, make_bars, make_code_data, normalize_volume
from stock_analysis import strategy_set_engine as eng
from stock_analysis import strategy_set_presets as presets
from stock_analysis import strategy_set_rules as rs
from stock_analysis.config import BOND_COST

CODE = "110001"


def make_data(codes=(CODE,), days=14, seed=7, **kwargs) -> dict[str, eng.CodeData]:
    return make_code_data(codes, days, seed, **kwargs)


def patched(data: eng.CodeData, p: rs.RuleParams, **overrides) -> dict[str, np.ndarray]:
    """关掉全部真实触发，只保留指定行上的指定信号（用于确定性地驱动账本逻辑）。"""
    sig = {k: v.copy() for k, v in rs.rule_signals(data.frame, p).items()}
    n = len(data.frame)
    for key in ("t1", "t2", "t3", "sell_rule", "gate_green", "habit_late_exit", "habit_morning_exit"):
        sig[key] = np.zeros(n, dtype=bool)
    sig["gate_ok"] = np.ones(n, dtype=bool)
    sig["time_ok"] = np.ones(n, dtype=bool)
    for key, rows in overrides.items():
        sig[key] = np.zeros(n, dtype=bool)
        sig[key][sorted(rows)] = True
    data.signals = lambda params, _sig=sig: _sig   # type: ignore[method-assign]
    return sig


def slot(data: eng.CodeData, day: int, hhmm: str) -> int:
    days = sorted(data.frame["day"].unique())
    mod = int(hhmm[:2]) * 60 + int(hhmm[3:])
    hit = data.frame.index[(data.frame["day"] == days[day]) & (data.frame["mod"] == mod)]
    assert len(hit) == 1
    return int(hit[0])


def day_end(data: eng.CodeData, day: int) -> int:
    days = sorted(data.frame["day"].unique())
    return int(data.frame.index[data.frame["day"] == days[day]].max())


def drive(session: eng.Session, data: eng.CodeData, until: int | None = None) -> None:
    """逐决策点驱动 Session（与 replay 对单券的循环一致）。"""
    frame = data.frame
    step = rs.BAR_MINUTES
    for i in range(len(frame)):
        t = pd.Timestamp(frame.at[i, "dt"])
        if session.day != t.normalize():
            session.start_day(t)
            session.set_pool([data.code], t)
        for bar_end in data.exec_ends(t - pd.Timedelta(minutes=step), t):
            bar = data.bar(bar_end)
            if bar is not None:
                session.on_exec_bar(data, bar, now=t)
        session.on_slot(t, {data.code: i}, {data.code: data})
        if until is not None and i >= until:
            break


def full_target(close: float, account) -> int:
    return int(account.initial_cash * account.position_pct / close // account.lot_size) * account.lot_size


@pytest.fixture(scope="module")
def data():
    return make_data()


def test_fill_happens_only_on_the_bar_after_signal(data):
    d = data[CODE]
    base = presets.preset("rs_node_kdj")
    k = slot(d, 3, "10:00")
    patched(d, base.rules, t1={k})
    session = eng.Session(base, 1, source="replay")
    drive(session, d, until=k + 3)
    signals = [e for e in session.events if e["event_type"] == "signal"]
    assert len(signals) == 1
    signal = signals[0]
    assert signal["side"] == "BUY" and signal["stage"] == "t1"
    assert signal["occurred_at"].endswith("10:00:00") and "试探建仓至目标仓位20%" in signal["reason"]
    assert signal["detail"]["met"] and "phase" in signal["detail"]
    fill = session.fills[0]
    bar_open = float(d.frame.at[k + 1, "open"])
    bar_volume = float(d.frame.at[k + 1, "volume"])
    assert fill["bar_at"].endswith("10:00:00") and fill["bar_end"].endswith("10:05:00")
    assert fill["price"] == pytest.approx(bar_open * (1 + BOND_COST.slippage))
    assert fill["quantity"] == min(signal["quantity"], int(bar_volume * 0.10) // 10 * 10)
    assert signal["quantity"] == int(full_target(float(d.frame.at[k, "close"]), base.account) * 0.20 // 10) * 10
    fee = fill["price"] * fill["quantity"] * BOND_COST.commission
    assert session.cash == pytest.approx(base.account.initial_cash - fill["price"] * fill["quantity"] - fee)
    assert fill["reason"] == signal["reason"]


def test_tranches_build_up_and_inflight_order_is_upgraded(data):
    d = make_data(seed=11)[CODE]
    base = presets.preset("rs_node_kdj")
    base = replace(base, account=replace(base.account, max_participation=1.0))
    k = slot(d, 3, "10:00")
    patched(d, base.rules, t1={k}, t2={k + 1}, t3={k + 2})
    session = eng.Session(base, 1, source="replay")
    drive(session, d, until=k + 3)
    buys = [e for e in session.events if e["event_type"] == "signal" and e["side"] == "BUY"]
    assert [e["stage"] for e in buys] == ["t1", "t2", "t3"]
    pos = session.positions[CODE]
    target = full_target(float(d.frame.at[k + 2, "close"]), base.account)
    assert pos.quantity == target
    assert pos.stage_index == 3 and len(pos.entry_reasons) == 3
    # 在途委托升级：T2 的量还没成交完就来了 T3，不新开委托而是把在途委托加量
    d2 = make_data(seed=11)[CODE]
    patched(d2, base.rules, t1={k}, t2={k + 1}, t3={k + 2})
    d2.frame.loc[k + 1, "volume"] = 10_000_000      # T1 一次性成交
    tight = replace(base, account=replace(base.account, max_participation=0.00001))
    patched(d2, tight.rules, t1={k}, t2={k + 1}, t3={k + 2})
    session2 = eng.Session(tight, 1, source="replay")
    drive(session2, d2, until=k + 2)
    assert CODE in session2.pending and session2.pending[CODE].stage == "t3"
    assert any(e.get("detail", {}).get("upgraded") for e in session2.events if e["event_type"] == "signal")


def test_index_gate_blocks_entry_and_records_why(data):
    d = data[CODE]
    base = presets.preset("rs_node_kdj")
    k = slot(d, 3, "10:00")
    sig = patched(d, base.rules, t1={k, k + 1, k + 2})
    sig["gate_ok"][:] = False
    sig["gate_green"][:] = True
    session = eng.Session(base, 1, source="replay")
    drive(session, d, until=k + 5)
    assert not session.fills and not [e for e in session.events if e["event_type"] == "signal"]
    blocked = [e for e in session.events if e["event_type"] == "blocked"]
    assert len(blocked) == 1                      # 连续三根同一原因只记一次
    assert blocked[0]["category"] == "gate" and "门禁" in blocked[0]["reason"]
    assert blocked[0]["occurred_at"].endswith("10:00:00")


def test_opening_freeze_and_last_entry_are_enforced(data):
    d = data[CODE]
    base = presets.preset("rs_node_kdj")
    first, last = slot(d, 3, "09:35"), day_end(d, 3)
    sig = patched(d, base.rules, t1=set(range(first, last + 1)), t2=set(range(first, last + 1)),
                  t3=set(range(first, last + 1)))
    sig["time_ok"] = rs.rule_signals(d.frame, base.rules)["time_ok"]   # 保留真实的时段冻结
    session = eng.Session(base, 1, source="replay")
    drive(session, d, until=last)
    times = [e["occurred_at"][-8:] for e in session.events if e["event_type"] == "signal" and e["side"] == "BUY"]
    assert times and all("09:45:00" <= t <= "14:30:00" for t in times)
    early = [e for e in session.events if e["event_type"] == "blocked" and e["category"] == "time"]
    assert early and early[0]["occurred_at"].endswith("09:35:00")


def test_stop_loss_closes_position_with_reason(data):
    d = make_data(seed=3)[CODE]
    base = presets.preset("rs_node_kdj")
    k = slot(d, 4, "10:00")
    patched(d, base.rules, t1={k})
    end = day_end(d, 4)
    d.frame.loc[k + 2:end, "close"] *= 0.97      # 入场后一路下跌，触发止损
    session = eng.Session(base, 1, source="replay")
    drive(session, d, until=end)
    assert len(session.trades) == 1
    trade = session.trades[0]
    assert trade["pnl"] < 0 and trade["exit_at"].endswith("10:15:00")
    assert "止损" in trade["exit_reason"] and trade["exit_reason"].startswith("止损：收盘")
    assert trade["entry_reason"].endswith("试探建仓至目标仓位20%") and trade["quantity"] > 0
    assert not session.positions
    sell = next(e for e in session.events if e["event_type"] == "signal" and e["side"] == "SELL")
    assert sell["detail"]["exit_kind"] == "stop_loss" and sell["occurred_at"].endswith("10:10:00")


def test_forced_exit_before_close_never_holds_overnight(data):
    d = data[CODE]
    base = presets.preset("rs_node_kdj")
    base = base.with_rules(base.rules.with_overrides(max_hold_bars=100))   # 排除"最长持有"离场
    k = slot(d, 5, "10:00")
    patched(d, base.rules, t1={k})
    session = eng.Session(base, 1, source="replay")
    drive(session, d, until=slot(d, 5, "15:00"))
    assert len(session.trades) == 1
    trade = session.trades[0]
    assert trade["exit_at"].endswith("15:00:00") and "尾盘强平" in trade["exit_reason"]
    assert not session.positions and not session.pending
    result = session.result({"days": 14})
    assert result["open_positions"] == 0 and result["metrics"]["trades"] == 1
    assert result["metrics"]["final_equity"] == pytest.approx(session.cash, abs=0.01)


def test_max_hold_exit(data):
    d = data[CODE]
    base = presets.preset("rs_node_kdj")           # max_hold_bars=24 → 入场后第24根5分钟离场
    k = slot(d, 5, "10:00")
    patched(d, base.rules, t1={k})
    session = eng.Session(base, 1, source="replay")
    drive(session, d, until=slot(d, 5, "15:00"))
    trade = session.trades[0]
    assert trade["entry_at"].endswith("10:05:00") and trade["exit_at"].endswith("13:35:00")
    assert trade["bars_held"] == 24 and "最长持有" in trade["exit_reason"]


def test_reentry_cooldown_and_daily_round_limit(data):
    d = make_data(seed=5)[CODE]
    base = presets.preset("rs_node_kdj")
    strict = base.with_rules(base.rules.with_overrides(reentry_cooldown_bars=2, max_rounds_per_day=1))
    a, end = slot(d, 6, "09:45"), day_end(d, 6)
    patched(d, strict.rules, t1=set(range(a, end + 1)))
    d.frame.loc[a + 2:end, "close"] *= 0.97   # 入场后立刻止损，之后 KDJ 条件每个时点都"成立"
    session = eng.Session(strict, 1, source="replay")
    drive(session, d, until=end)
    assert len(session.trades) == 1
    blocked = [e for e in session.events if e["event_type"] == "blocked"]
    categories = [e["category"] for e in blocked]
    assert categories == ["cooldown", "rounds"]


def test_rule_sell_records_three_confirmations(data):
    d = data[CODE]
    base = presets.preset("rs_node_kdj")
    k = slot(d, 7, "10:00")
    patched(d, base.rules, t1={k}, sell_rule={k + 4}, kdj_top_turn={k + 4}, macd_green={k + 4},
            break_prev_low={k + 4})
    session = eng.Session(base, 1, source="replay")
    drive(session, d, until=k + 6)
    sell = next(e for e in session.events if e["event_type"] == "signal" and e["side"] == "SELL")
    assert sell["detail"]["exit_kind"] == "rule_sell" and sell["occurred_at"].endswith("10:20:00")
    assert len(sell["detail"]["met"]) == 3 and "三条件同时成立" in sell["reason"]
    assert session.fills[-1]["side"] == "SELL" and session.fills[-1]["bar_at"].endswith("10:20:00")


def test_decisions_are_identical_across_execution_bar_granularity(data):
    """同一组信号下，用1分钟Bar撮合与用5分钟Bar撮合的决策序列、成交量完全一致（只差成交价）。"""
    base = presets.preset("rs_node_kdj")
    five = normalize_volume(make_bars(14, 9, start_price=130.0))
    index = make_bars(14, 209, start_price=2600.0, amp=0.006)
    stock = make_bars(14, 109, start_price=8.0, amp=0.02)
    frame = rs.build_decision_frame(five, stock, index)
    d5 = eng.CodeData(code=CODE, frame=frame, listing_date="2020-01-01", status="active", volume_meta=META_5)
    k = slot(d5, 3, "10:00")
    patched(d5, base.rules, t1={k}, t2={k + 1}, t3={k + 2}, sell_rule={k + 6})

    d1 = eng.CodeData(code=CODE, frame=frame.copy(), listing_date="2020-01-01", status="active",
                      bar_minutes=1, exec_bars=expand_to_1m(five), volume_meta=META_1)
    patched(d1, base.rules, t1={k}, t2={k + 1}, t3={k + 2}, sell_rule={k + 6})
    s5, s1 = eng.Session(base, 1, source="replay"), eng.Session(base, 1, source="replay")
    drive(s5, d5, until=k + 8)
    drive(s1, d1, until=k + 8)

    def key(events):
        return [(e["side"], e["stage"], e["occurred_at"]) for e in events if e["event_type"] == "signal"]
    assert key(s5.events) == key(s1.events)
    for side in ("BUY", "SELL"):
        assert sum(f["quantity"] for f in s5.fills if f["side"] == side) == \
            sum(f["quantity"] for f in s1.fills if f["side"] == side)
    assert len(s1.fills) >= len(s5.fills)
    assert s1.fills[0]["bar_end"].endswith("10:01:00")   # 信号后第一分钟即开始成交
    assert s5.fills[0]["bar_end"].endswith("10:05:00")   # 5分钟口径要等整根Bar走完
    assert s1.fills[0]["price"] == s5.fills[0]["price"]  # 首笔都以5分钟Bar的开盘价成交


def test_replay_runs_all_presets_deterministically():
    market = make_data(("110001", "110002", "110003"), days=12)
    progress_log = []
    first = eng.replay(market, list(presets.PRESETS), progress=lambda a, b, c: progress_log.append((a, b, c)))
    second = eng.replay(make_data(("110001", "110002", "110003"), days=12), list(presets.PRESETS))
    assert json.dumps(first, sort_keys=True) == json.dumps(second, sort_keys=True)
    assert [s["strategy_id"] for s in first["sets"]] == [p.strategy_id for p in presets.PRESETS]
    assert first["window"]["days"] == 12 and first["window"]["universe"] == 3
    assert first["paper_only"] is True and progress_log and progress_log[-1][0] == progress_log[-1][1]
    for item in first["sets"]:
        assert item["metrics"]["trades"] == len(item["trades"])
        assert item["open_positions"] == 0                    # 不过夜
        assert {"total_return", "max_drawdown", "win_rate", "profit_factor"} <= set(item["metrics"])
        for trade in item["trades"]:
            assert trade["entry_at"] < trade["exit_at"]
            assert trade["entry_reason"] and trade["exit_reason"] and trade["stages"]
    assert any(s["events"].get("pool") for s in first["sets"])
    total_trades = sum(len(s["trades"]) for s in first["sets"])
    assert total_trades > 0, "真实规则在合成行情上应至少产生一笔完整回合"
    first_trade = next(t for s in first["sets"] for t in s["trades"])
    assert first_trade["stages"][0]["stage"] == "t1" and first_trade["stages"][0]["reason"]


def test_replay_rejects_empty_window():
    with pytest.raises(ValueError):
        eng.replay({}, [presets.preset("rs_node_kdj")])
    with pytest.raises(ValueError):
        eng.replay(make_data(), [presets.preset("rs_node_kdj")], days=["1999-01-04"])


def test_presets_roundtrip_and_presets_are_valid():
    for item in presets.PRESETS:
        item.rules.validate()
        again = presets.StrategySet.from_definition(item.to_definition())
        assert again == item and again.digest() == item.digest()
        assert item.selection.weights and item.selection.pool_size > 0
    with pytest.raises(ValueError):
        presets.StrategySet.from_definition({**presets.PRESETS[0].to_definition(), "definition_version": 99})
    assert len({p.strategy_id for p in presets.PRESETS}) == 6
    assert {p.rules.entry_style for p in presets.PRESETS} == set(rs.ENTRY_STYLES)
