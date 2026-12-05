# -*- coding: utf-8 -*-
"""策略集规则引擎：决策帧因果性、节点相位、KDJ、买卖信号、原因清单、选债。"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from rs_helpers import make_market
from stock_analysis import strategy_set_rules as rs
from stock_analysis.indicators import kdj


@pytest.fixture(scope="module")
def market():
    return make_market(days=14, seed=7, panic_day=9)


@pytest.fixture(scope="module")
def frame(market):
    return rs.build_decision_frame(market["bond"], market["stock"], market["index"])


def test_frame_has_expected_grid_and_columns(frame):
    assert list(frame.columns) == rs.FRAME_COLUMNS
    assert len(frame) == 14 * 48
    assert frame["dt"].is_monotonic_increasing and frame["dt"].is_unique
    morning = frame[frame["day"] == frame["day"].iloc[3]]
    assert list(morning["phase"].iloc[:3]) == ["POST", "PRE", "AT"]   # 09:35 / 09:40 / 09:45
    assert list(morning["node_mod"].iloc[:3]) == [570, 585, 585]
    assert set(frame["phase"]) == {"PRE", "AT", "POST"}
    # 13:05 是 13:00 节点后的第一根
    pm_first = morning[morning["mod"] == 785].iloc[0]
    assert pm_first["phase"] == "POST" and pm_first["node_mod"] == 780


def test_frame_is_causal(market):
    """截断到任意决策点后重建，该时点之前的所有特征必须逐值相同（不读未来数据）。"""
    full = rs.build_decision_frame(market["bond"], market["stock"], market["index"])
    cut = full["dt"].iloc[300]
    part = rs.build_decision_frame(market["bond"][market["bond"]["datetime"] <= cut],
                                   market["stock"][market["stock"]["datetime"] <= cut],
                                   market["index"][market["index"]["datetime"] <= cut])
    left = full[full["dt"] <= cut].reset_index(drop=True)
    assert len(part) == len(left)
    for col in rs.FRAME_COLUMNS:
        if col == "pd_turn_mods":
            assert part[col].tolist() == left[col].tolist()
            continue
        a = pd.to_numeric(part[col], errors="coerce").to_numpy(dtype=float)
        b = pd.to_numeric(left[col], errors="coerce").to_numpy(dtype=float)
        assert np.array_equal(np.isnan(a), np.isnan(b)), col
        finite = ~np.isnan(a)
        assert np.allclose(a[finite], b[finite], rtol=1e-9, atol=1e-9), col
    for col in ("phase", "idx_regime15"):
        assert part[col].tolist() == left[col].tolist(), col


def test_forming_kdj_equals_standard_recompute(frame, market):
    """PRE 相位的"形成中15分钟K线"必须等于：已完成15分钟序列 + 部分Bar 后按标准KDJ重算。"""
    row = frame[(frame["phase"] == "PRE") & (frame["f15_bars"] == 2)
                & frame["k15l"].notna() & frame["k15l_prev"].notna()].iloc[40]
    t = row["dt"]
    node_time = t.normalize() + pd.Timedelta(minutes=int(row["node_mod"]))
    key = node_time - pd.Timedelta(minutes=15)
    completed = rs._aggregate_15m(rs._to_bars(market["bond"]))
    completed = completed[completed["c15_end"] <= key][["open", "high", "low", "close", "volume"]]
    bars = rs._to_bars(market["bond"])
    partial = bars[(bars["dt"] > key) & (bars["dt"] <= t)]
    assert len(partial) == 2
    last = pd.DataFrame([{
        "open": partial["open"].iloc[0], "high": partial["high"].max(),
        "low": partial["low"].min(), "close": partial["close"].iloc[-1],
        "volume": partial["volume"].sum()}])
    expected = kdj(pd.concat([completed, last], ignore_index=True)).iloc[-1]
    assert row["k15l"] == pytest.approx(float(expected["k"]), abs=1e-9)
    assert row["d15l"] == pytest.approx(float(expected["d"]), abs=1e-9)
    assert row["j15l"] == pytest.approx(float(expected["j"]), abs=1e-9)
    # 节点当根使用的是已完成Bar自身的KDJ
    at = frame[frame["phase"] == "AT"].iloc[40]
    assert at["f15_bars"] == 0 and at["j15l"] == at["c15_j"] and at["c15_age"] == 0


def test_completed_15m_alignment(frame):
    """决策点只能看到结束时刻<=t 的15分钟Bar。"""
    done = frame.dropna(subset=["c15_end"])
    assert (done["c15_end"] <= done["dt"]).all()
    assert frame["c15_end"].isna().sum() == 2   # 首根15分钟Bar完成前没有已完成Bar
    continuous = frame[~frame["mod"].isin([575, 580, 785, 790])]   # 排除隔夜/午休后的前两根
    assert set(continuous["c15_age"].dropna()) <= {0.0, 5.0, 10.0}
    # 午休后第一根（13:05）看到的最后一根已完成15分钟Bar是 11:30，不能当成"刚完成"
    pm_first = frame[frame["mod"] == 785].iloc[1]
    assert pm_first["c15_age"] == 95.0
    # 午休/隔夜处形成中的KDJ仍可用（前一根取Bucket起点之前最后一根已完成Bar）
    assert frame.loc[frame["mod"].isin([785, 575, 580]), "j15l"].iloc[48:].notna().all()


def test_slot_volume_ratio_uses_same_time_of_day(market):
    f = rs._to_bars(market["bond"])
    f["day"] = f["dt"].dt.normalize()
    f["mod"] = f["dt"].dt.hour * 60 + f["dt"].dt.minute
    ratio = rs._slot_vol_ratio(f)
    # 第6日同一时刻的基准 = 前5日同一时刻成交量的中位数
    days = sorted(f["day"].unique())
    mod = f["mod"].iloc[300]
    same = f[(f["mod"] == mod) & (f["day"] < days[6])]
    expected = f["volume"].iloc[300] / same["volume"].tail(5).median()
    assert ratio.iloc[300] == pytest.approx(expected, rel=1e-9)
    assert ratio.iloc[:48].isna().all()   # 首日没有同日基准


def _row(**overrides):
    base = {c: np.nan for c in rs.FRAME_COLUMNS}
    base.update({
        "dt": pd.Timestamp("2026-10-05 10:00"), "day": pd.Timestamp("2026-10-05"), "mod": 600,
        "phase": "AT", "node_mod": 600, "open": 130.0, "high": 130.5, "low": 129.8, "close": 130.2,
        "volume": 1000.0, "prev_low5": 129.9, "prev_close5": 130.0, "bar_up": 1.0, "vr5": 1.4,
        "c15_end": pd.Timestamp("2026-10-05 10:00"), "c15_age": 0.0, "c15_open": 129.5,
        "c15_high": 130.5, "c15_low": 129.4, "c15_close": 130.2, "c15_k": 17.0, "c15_d": 14.0,
        "c15_j": 23.0, "c15_k_prev": 12.0, "c15_d_prev": 15.0, "c15_j_prev": 6.0,
        "c15_close_prev": 129.6, "c15_vr": 1.6, "c15_ma20": 129.0, "c15_ma5": 129.8,
        "k15l": 17.0, "d15l": 14.0, "j15l": 23.0, "k15l_prev": 12.0, "d15l_prev": 15.0,
        "j15l_prev": 6.0, "f15_bars": 0.0,
        "idx_regime15": "red", "idx_available": 1.0, "idx_vr15": 1.3, "idx_hist15": 2.0,
        "idx_hist5": 1.0, "idx_hist5_prev": 0.5, "idx_day_ret": -0.004, "idx_enter_red_vol": 0.0,
        "day_ret": 0.004, "stk_day_ret": 0.012, "stk_ret3": 0.004, "stk_hist15": 0.2,
        "hist": 0.3, "hist_prev5": 0.2, "pd_low_mod": np.nan, "pd_high_mod": np.nan,
        "pd_morning_high": 0.0, "pd_pm_rebound_streak": 0.0, "pd_late_selloff_streak": 0.0,
        "pd_turn_mods": [],
    })
    base.update(overrides)
    return pd.DataFrame([base])


def test_probe_tranche_uses_kdj_near_bottom_inside_node_window():
    p = rs.RuleParams()
    sig = rs.rule_signals(_row(), p)
    assert sig["t1"][0] and sig["t2"][0] and sig["t3"][0]
    # J 在底部但 K 偏高：不是真低位
    assert not rs.rule_signals(_row(k15l=60.0), p)["kdj_near_bottom"][0]
    # 快到底：J 仍下行但降幅收窄
    decel = rs.rule_signals(_row(j15l=32.0, j15l_prev=38.0, k15l=40.0), p)
    assert decel["kdj_decel"][0] and decel["kdj_near_bottom"][0] and not decel["kdj_at_bottom"][0]
    # 仍在快速下探：不算快到底
    assert not rs.rule_signals(_row(j15l=32.0, j15l_prev=45.0, k15l=40.0), p)["kdj_near_bottom"][0]
    # 没有放量反弹：不允许加仓
    assert not rs.rule_signals(_row(c15_vr=1.05), p)["t2"][0]
    # 正股走弱：不允许满仓
    assert not rs.rule_signals(_row(stk_day_ret=-0.01, stk_ret3=-0.004, stk_hist15=-0.1), p)["t3"][0]
    assert rs.rule_signals(_row(stk_day_ret=-0.01, stk_ret3=-0.004, stk_hist15=-0.1),
                           p.with_overrides(require_stock_strong=False))["t3"][0]


def test_node_window_phases_are_configurable():
    p = rs.RuleParams()
    pre = _row(phase="PRE", c15_age=10.0)
    assert rs.rule_signals(pre, p)["t1"][0]
    assert not rs.rule_signals(pre, p.with_overrides(entry_phases=("AT", "POST")))["t1"][0]
    post = _row(phase="POST", c15_age=5.0)
    assert rs.rule_signals(post, p.with_overrides(entry_phases=("AT", "POST")))["t1"][0]


def test_opening_freeze_and_index_gate_block_entries():
    p = rs.RuleParams()
    # 09:45 起允许，09:40 仍冻结（开盘15分钟观察期）
    assert rs.rule_signals(_row(mod=585, node_mod=585), p)["time_ok"][0]
    assert not rs.rule_signals(_row(mod=580, node_mod=585, phase="PRE", c15_age=10.0), p)["time_ok"][0]
    assert not rs.rule_signals(_row(mod=875, node_mod=870, phase="POST", c15_age=5.0), p)["time_ok"][0]
    green = rs.rule_signals(_row(idx_regime15="green", idx_hist15=-1.0), p)
    assert green["gate_green"][0] and not green["gate_ok"][0]
    assert green["t1"][0] and not green["buy1"][0]   # 规则触发但被门禁拦截 → 归因"为什么没买"
    missing = rs.rule_signals(_row(idx_regime15=None, idx_hist15=np.nan), p)
    assert not missing["gate_ok"][0]
    strict = rs.rule_signals(_row(idx_vr15=1.05), p.with_overrides(gate_mode="red_volume"))
    assert not strict["gate_ok"][0]
    relaxed = rs.rule_signals(_row(idx_regime15="green", idx_hist15=-1.0, idx_hist5=0.4,
                                   idx_hist5_prev=-0.2), p.with_overrides(gate_mode="relaxed"))
    assert relaxed["gate_ok"][0]


def test_sell_rule_requires_all_three_confirmations():
    p = rs.RuleParams()
    top = _row(j15l=85.0, j15l_prev=92.0, k15l=88.0, k15l_prev=90.0, hist=-0.4, close=129.8,
               prev_low5=129.9, open=130.1)
    top["bar_up"] = 0.0
    sig = rs.rule_signals(top, p)
    assert sig["kdj_top_turn"][0] and sig["macd_green"][0] and sig["break_prev_low"][0]
    assert sig["sell_rule"][0]
    # 缺任一条件都不卖出
    assert not rs.rule_signals(_row(j15l=85.0, j15l_prev=92.0, k15l=88.0, k15l_prev=90.0,
                                    hist=-0.4, close=129.95, prev_low5=129.9), p)["sell_rule"][0]
    assert not rs.rule_signals(_row(j15l=85.0, j15l_prev=92.0, k15l=88.0, k15l_prev=90.0,
                                    hist=0.4, hist_prev5=-0.2, close=129.8, prev_low5=129.9), p)["sell_rule"][0]
    assert not rs.rule_signals(_row(j15l=85.0, j15l_prev=80.0, k15l=88.0, k15l_prev=86.0,
                                    hist=-0.4, close=129.8, prev_low5=129.9), p)["sell_rule"][0]
    # 放宽"跌破前低"后，其余两条成立即可
    loose = p.with_overrides(require_break_prev_low=False)
    assert rs.rule_signals(_row(j15l=85.0, j15l_prev=92.0, k15l=88.0, k15l_prev=90.0,
                                hist=-0.4, close=129.95, prev_low5=129.9), loose)["sell_rule"][0]
    # 由红转绿口径：一直处于绿柱不算"出现"
    cross = rs.rule_signals(_row(j15l=85.0, j15l_prev=92.0, k15l=88.0, k15l_prev=90.0,
                                 hist=-0.4, hist_prev5=-0.6, close=129.8, prev_low5=129.9),
                            p.with_overrides(green_mode="cross"))
    assert not cross["sell_rule"][0]


def test_reason_notes_explain_met_and_missed_conditions():
    p = rs.RuleParams()
    f = _row(idx_regime15="green", idx_hist15=-1.0)
    sig = rs.rule_signals(f, p)
    met, missed = rs.requirement_notes(p, "t1", sig, 0, f)
    assert met and all("创业板" not in m or "红区" in m for m in met)
    assert any("创业板指门禁放行" in m and "绿区" in m for m in missed)
    notes = rs.checklist(f, 0, p)
    gate = next(g for g in notes if g["group"] == "市场门禁")
    assert gate["items"][0]["ok"] is False and "绿区" in gate["items"][0]["value"]
    # 满足时全部必要条件都出现在"已满足"里
    ok = _row()
    sig_ok = rs.rule_signals(ok, p)
    met_ok, missed_ok = rs.requirement_notes(p, "t2", sig_ok, 0, ok)
    assert not missed_ok and len(met_ok) == 5


def test_params_roundtrip_digest_and_clamping():
    p = rs.RuleParams()
    import json
    assert rs.RuleParams.from_dict(json.loads(json.dumps(p.to_dict()))) == p
    with pytest.raises(ValueError):
        rs.RuleParams.from_dict({"nope": 1})
    assert rs.clamp_param("vol_ratio_min", 1.37) == 1.35
    with pytest.raises(ValueError):
        rs.clamp_param("vol_ratio_min", 2.4)
    with pytest.raises(ValueError):
        rs.clamp_param("gate_mode", "anything")
    with pytest.raises(ValueError):
        rs.clamp_param("engine", "x")
    assert rs.clamp_param("entry_phases", ["AT", "POST"]) == ("AT", "POST")
    assert rs.clamp_param("max_hold_bars", 13) == 12.0
    assert p.with_overrides(vol_ratio_min=1.4).digest() != p.digest()
    with pytest.raises(ValueError):
        rs.RuleParams(stop_loss_pct=0).validate()
    with pytest.raises(ValueError):
        rs.RuleParams(entry_phases=("NOON",)).validate()


def test_habit_features_come_from_previous_day(frame, market):
    """前一日的日内高点/低点时刻与尾盘15分钟涨跌只依赖此前数据。"""
    days = sorted(frame["day"].unique())
    row = frame[(frame["day"] == days[5])].iloc[0]
    prev = market["bond"][market["bond"]["datetime"].dt.normalize() == days[4]]
    assert row["pd_high_mod"] == int(prev.loc[prev["high"].idxmax(), "datetime"].hour * 60
                                     + prev.loc[prev["high"].idxmax(), "datetime"].minute)
    assert row["pd_low_mod"] == int(prev.loc[prev["low"].idxmin(), "datetime"].hour * 60
                                    + prev.loc[prev["low"].idxmin(), "datetime"].minute)
    last15 = prev["close"].iloc[-1] / prev.loc[prev["datetime"].dt.hour * 60 + prev["datetime"].dt.minute == 885,
                                                "close"].iloc[0] - 1
    assert row["pd_last15_ret"] == pytest.approx(last15, rel=1e-9)
    first_day = frame[frame["day"] == days[0]].iloc[0]
    assert np.isnan(first_day["pd_high_mod"]) and first_day["pd_pm_rebound_streak"] == 0.0


def test_select_pool_ranks_with_reasons(frame):
    day = sorted(frame["day"].unique())[6]
    rows = []
    for code, shift in (("110001", 0), ("110002", 1), ("110003", 2)):
        row = frame[(frame["day"] == day) & (frame["mod"] == 585)].iloc[0].to_dict()
        row["code"] = code
        row["sel_amount5"] = [5e7, 3e7, 1e5][shift]
        rows.append(row)
    picked = rs.select_pool(pd.DataFrame(rows), {}, pool_size=2, min_amount=2e7)
    assert [item["code"] for item in picked] == ["110001", "110002"]
    assert picked[0]["rank"] == 1 and picked[0]["components"]
    assert rs.select_pool(pd.DataFrame(rows), {}, pool_size=5, min_amount=1e9) == []
