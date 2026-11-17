# -*- coding: utf-8 -*-
"""策略库测试：注册表契约、交易类回测、事件类统计、自动优化护栏。

全部使用合成数据，不触网、不依赖真实历史（保证 pytest 在干净环境可跑）。
"""
import numpy as np
import pandas as pd

from stock_analysis import strategy_lab
from stock_analysis.backtest import run_backtest
from stock_analysis.config import BOND_COST, SignalParams


def _daily(n: int = 200, seed: int = 1, trend: float = 0.0) -> pd.DataFrame:
    """构造日线合成数据：随机游走 + 可选趋势，成交量对数正态。"""
    rng = np.random.default_rng(seed)
    ret = rng.normal(0.0005 + trend, 0.02, n)
    close = 100 * np.cumprod(1 + ret)
    open_ = close * (1 + rng.normal(0, 0.003, n))
    high = np.maximum(open_, close) * (1 + abs(rng.normal(0, 0.006, n)))
    low = np.minimum(open_, close) * (1 - abs(rng.normal(0, 0.006, n)))
    return pd.DataFrame({"date": pd.bdate_range("2024-01-02", periods=n),
                         "open": open_, "high": high, "low": low, "close": close,
                         "volume": rng.lognormal(10, 0.6, n)})


def _minute(days: int = 6, seed: int = 2) -> pd.DataFrame:
    """构造 5 分钟合成数据（含 datetime/date 两列，覆盖上午与下午时段）。"""
    rng = np.random.default_rng(seed)
    rows = []
    for d in pd.bdate_range("2026-09-01", periods=days):
        times = pd.date_range(d + pd.Timedelta(hours=9, minutes=35),
                              d + pd.Timedelta(hours=15), freq="5min")
        times = times[(times.time <= pd.Timestamp("11:30").time())
                      | (times.time >= pd.Timestamp("13:00").time())]
        px = 100.0
        for t in times:
            o = px
            c = px * (1 + rng.normal(0, 0.002))
            h = max(o, c) * (1 + abs(rng.normal(0, 0.001)))
            low = min(o, c) * (1 - abs(rng.normal(0, 0.001)))
            rows.append((t, o, h, low, c, float(rng.lognormal(8, 0.7))))
            px = c
    df = pd.DataFrame(rows, columns=["datetime", "open", "high", "low", "close", "volume"])
    df["date"] = df["datetime"].dt.normalize()
    return df


def test_registry_contract():
    """注册表契约：默认值必须在候选值里，否则自动优化会漏掉「当前参数」。"""
    payload = strategy_lab.registry_payload()
    assert {"daily_vol_breakout", "macro_regime_hold", "swing_low", "t0_turn",
            "micro_vwap_reversion", "shadow_shrink", "market_regime"} <= \
        {s["key"] for s in payload}
    for spec in strategy_lab.STRATEGIES.values():
        assert spec.evidence and spec.description
        for key, p in spec.params.items():
            assert p.default in p.values, f"{spec.key}.{key} 默认值不在候选值中"
    # 宏观相关策略必须显式声明 needs_macro，调用方才会注入宏观状态序列
    for key in ("daily_vol_breakout", "macro_regime_hold", "micro_vwap_reversion", "swing_low", "t0_turn"):
        assert strategy_lab.STRATEGIES[key].needs_macro is True


def test_daily_breakout_run_returns_metrics():
    """交易类策略验证：应返回逐标的与组合绩效，且结构与前端契约一致。"""
    dfs = {"110001": _daily(seed=1), "110002": _daily(seed=2)}
    out = strategy_lab.run_spec_multi("daily_vol_breakout", dfs, cash=100_000)
    assert out["kind"] == "trade"
    assert len(out["per_code"]) == 2
    for key in ("total_return", "max_drawdown", "sharpe", "trades", "win_rate"):
        assert key in out["metrics"]
    assert set(out["equity"]) == {"times", "values"}


def test_daily_breakout_requires_underlying_stock_context():
    """日线放量突破必须有正股趋势锚；正股行情缺失时不允许仅凭转债量价开仓。"""
    df = _daily(n=120, seed=42, trend=0.002)
    macro_df = _macro_frame(df["date"], risk_on=True, vol_pct=40.0)
    built = strategy_lab._build_daily_breakout(
        df, strategy_lab.STRATEGIES["daily_vol_breakout"].defaults(),
        {"macro": macro_df, "stock_min": None})
    assert not built["entry"].any()


def test_optimize_returns_guards_and_recommendation():
    """自动优化：必须给出推荐参数、训练/样本外两段指标与四项护栏。"""
    dfs = {"110001": _daily(seed=3), "110002": _daily(seed=4)}
    out = strategy_lab.optimize_spec("daily_vol_breakout", dfs, max_evals=12)
    if out.get("error"):
        # 合成数据可能一笔都不成交；此时必须给出可读原因而不是抛异常
        assert "成交笔数" in out["error"]
        return
    assert set(out["recommended_params"]) == set(out["current_params"])
    assert out["guards"] and len(out["guards"]) == 5
    assert {"样本量", "样本外收益", "参数稳定性", "费用敏感性",
            "统计显著性"} == {g["name"] for g in out["guards"]}
    assert isinstance(out["passed"], bool) and out["verdict"]
    assert out["test"]["n"] >= 0 and out["train"]["n"] >= 0


def test_optimizer_uses_common_calendar_cut_and_embargo():
    """不同标的必须按同一市场时间边界切分，训练尾部留出 embargo。"""
    a = _daily(n=120, seed=40)
    b = _daily(n=100, seed=41).iloc[10:].reset_index(drop=True)
    cuts = strategy_lab._split_dfs({"110001": a, "110002": b}, 0.7, embargo_bars=5)
    assert set(cuts) == {"110001", "110002"}
    boundary_a = a["date"].iloc[cuts["110001"]["test_start"]]
    boundary_b = b["date"].iloc[cuts["110002"]["test_start"]]
    assert boundary_a == boundary_b
    assert cuts["110001"]["test_start"] - cuts["110001"]["train_end"] == 5
    assert cuts["110002"]["test_start"] - cuts["110002"]["train_end"] == 5


def test_trade_significance_aggregates_same_day_trades():
    """同一交易日多券交易不能被当作完全独立样本夸大统计显著性。"""
    trades = pd.DataFrame([
        {"ret": 0.01, "exit_time": "2026-01-02 10:00:00"},
        {"ret": 0.02, "exit_time": "2026-01-02 11:00:00"},
        {"ret": -0.01, "exit_time": "2026-01-03 10:00:00"},
    ])
    stats = strategy_lab._trade_stats(trades)
    assert stats["n"] == 3
    assert stats["effective_periods"] == 2


def test_event_shadow_pooled_and_diff():
    """事件类策略：池化统计应返回分组样本数与组间差异检验。"""
    dfs = {"110001": _minute(seed=5), "110002": _minute(seed=6)}
    out = strategy_lab.run_spec_multi("shadow_shrink", dfs)
    assert out["kind"] == "event"
    names = [r["name"] for r in out["event"]]
    assert "天量上影阳线" in names
    assert all("samples" not in r for r in out["event"])   # 原始样本不入 JSON
    if out["diff"]:
        assert "p_value" in out["diff"]


def test_intraday_only_flattens_same_day():
    """T+0 引擎：intraday_only=True 时每笔交易必须当日了结（不隔夜）。"""
    df = _minute(days=2, seed=7)
    df["entry"] = True                      # 每根都允许开仓，靠尾盘强平收口
    res = run_backtest(df, "110001", SignalParams(stop_loss=0.5, take_profit=0.0),
                       cost=BOND_COST, intraday_only=True)
    assert not res.trades.empty
    for _, row in res.trades.iterrows():
        assert str(row["entry_time"])[:10] == str(row["exit_time"])[:10]


def test_max_hold_bars_exits():
    """最长持有：信号在第 5 根 → 第 6 根开盘买入；持有 2 根后第 9 根开盘离场。"""
    n = 20
    df = pd.DataFrame({"date": pd.bdate_range("2025-01-02", periods=n),
                       "open": [100.0] * n, "high": [100.0] * n,
                       "low": [100.0] * n, "close": [100.0] * n,
                       "volume": [1e6] * n})
    df["entry"] = False
    df.loc[5, "entry"] = True
    res = run_backtest(df, "110001", SignalParams(stop_loss=0.5, take_profit=0.0),
                       cost=BOND_COST, max_hold_bars=2)
    assert len(res.trades) == 1
    trade = res.trades.iloc[0]
    assert str(trade["entry_time"])[:10] == str(df["date"].iloc[6])[:10]
    assert str(trade["exit_time"])[:10] == str(df["date"].iloc[9])[:10]
    assert trade["reason"] == "max_hold"


def _macro_frame(dates, risk_on=True, vol_pct=50.0, vol_break=False,
                 position_mult=1.0) -> pd.DataFrame:
    """构造宏观状态序列的最小结构（与 macro.macro_history() 的列口径一致）。"""
    n = len(dates)
    return pd.DataFrame({
        "date": pd.to_datetime(list(dates)),
        "trend_score": [4 if risk_on else 0] * n,
        "risk_on": [risk_on] * n,
        "risk_off": [not risk_on] * n,
        "vol_pct": [vol_pct] * n,
        "vol_high": [vol_pct >= 80] * n,
        "vol_extreme": [vol_pct >= 90] * n,
        "vol_break": [vol_break] * n,
        "position_mult": [position_mult] * n,
        "index_close": [3600.0] * n,
        "price_high": [3800.0] * n,
        "price_low": [3500.0] * n,
    })


def test_macro_series_aligns_by_trading_day():
    """宏观序列对齐：分钟 bar 应按交易日复用当日宏观状态，缺失日降级为不过滤。"""
    df = _minute(days=3, seed=11)
    days = sorted(df["date"].unique())
    macro_df = _macro_frame(days[:2], risk_on=False, position_mult=0.25)
    mac = strategy_lab._macro_series(macro_df, df)
    # 分钟线当日不能使用当日收盘后才计算的宏观快照：首日无前一日数据，次日起使用前一日状态。
    first_day = df["date"] == days[0]
    second_day = df["date"] == days[1]
    third_day = df["date"] == days[2]
    assert not mac["available"][first_day].any()
    assert (mac["position_mult"][first_day] == 0.0).all()
    assert mac["available"][second_day].all()
    assert mac["risk_off"][second_day].all()
    assert (mac["position_mult"][second_day] == 0.25).all()
    # 第三日映射第二日快照；即使当前日没有快照也不影响因果性。
    assert mac["available"][third_day].all()
    assert mac["risk_off"][third_day].all()
    # 宏观缺失（None）时必须 fail-closed：不可用、零开仓仓位，而不是默认满仓。
    empty = strategy_lab._macro_series(None, df)
    assert not empty["risk_off"].any()
    assert not empty["available"].any()
    assert (empty["position_mult"] == 0.0).all()


def test_t0_turn_requires_market_or_stock_confirmation():
    """T+0 研究规则：大盘与正股关联行情都缺失时，不允许裸底拐触发交易。"""
    df = _minute(days=6, seed=31)
    built = strategy_lab._build_t0_turn(df, strategy_lab.STRATEGIES["t0_turn"].defaults(), {})
    assert not built["entry"].any()


def test_macro_hold_blocks_when_risk_off():
    """宏观闸门：risk_off 市况下宏观择时策略不应产生任何交易。"""
    df = _daily(seed=8, trend=0.002)
    days = df["date"]
    macro_off = _macro_frame(days, risk_on=False, position_mult=0.25)
    out = strategy_lab.run_spec_multi(
        "macro_regime_hold", {"110001": df},
        ctx_map={"110001": {"macro": macro_off}})
    assert out["metrics"]["trades"] == 0
    # risk_on + 低波动时才允许持有
    macro_on = _macro_frame(days, risk_on=True, vol_pct=40.0, position_mult=1.0)
    out_on = strategy_lab.run_spec_multi(
        "macro_regime_hold", {"110001": df},
        ctx_map={"110001": {"macro": macro_on}})
    assert out_on["metrics"]["trades"] >= 1


def test_vwap_reversion_blocked_by_extreme_vol():
    """微观低吸：宏观波动极端时禁止开仓；正常市况下应有交易。"""
    df = _minute(days=6, seed=12)
    days = sorted(df["date"].unique())
    extreme = _macro_frame(days, risk_on=True, vol_pct=95.0)
    out_bad = strategy_lab.run_spec_multi(
        "micro_vwap_reversion", {"110001": df},
        ctx_map={"110001": {"macro": extreme}})
    assert out_bad["metrics"]["trades"] == 0
    normal = _macro_frame(days, risk_on=True, vol_pct=40.0)
    out_ok = strategy_lab.run_spec_multi(
        "micro_vwap_reversion", {"110001": df},
        ctx_map={"110001": {"macro": normal}})
    assert out_ok["metrics"]["trades"] >= 1


def test_position_frac_scales_order_size():
    """仓位系数：0.25 仓位下的持股数应约为满仓的 1/4（资金曲线按比例缩小）。"""
    n = 12
    df = pd.DataFrame({"date": pd.bdate_range("2025-01-02", periods=n),
                       "open": [100.0] * n, "high": [100.0] * n,
                       "low": [100.0] * n, "close": [100.0] * n,
                       "volume": [1e6] * n})
    df["entry"] = False
    df.loc[1, "entry"] = True          # 第 2 根开盘买入
    full = run_backtest(df, "110001", SignalParams(stop_loss=0.5),
                        cost=BOND_COST, max_hold_bars=2)
    half = run_backtest(df, "110001", SignalParams(stop_loss=0.5),
                        cost=BOND_COST, max_hold_bars=2,
                        position_frac=pd.Series(0.25, index=df.index))
    full_shares = int(full.trades.iloc[0]["shares"])
    half_shares = int(half.trades.iloc[0]["shares"])
    assert half_shares > 0 and abs(half_shares - full_shares * 0.25) <= BOND_COST.lot_size



def test_walk_forward_cuts_use_common_non_overlapping_windows_and_embargo():
    a = _daily(n=200, seed=61)
    b = _daily(n=230, seed=62).iloc[30:].reset_index(drop=True)
    folds = strategy_lab._walk_forward_cuts(
        {"110001": a, "110002": b}, n_splits=4,
        initial_train_ratio=0.5, embargo_bars=5)

    assert len(folds) == 4
    previous_end = None
    for fold in folds:
        ca, cb = fold["cuts"]["110001"], fold["cuts"]["110002"]
        assert a["date"].iloc[ca["test_start"]] == b["date"].iloc[cb["test_start"]]
        assert ca["test_start"] - ca["train_end"] == 5
        assert cb["test_start"] - cb["train_end"] == 5
        assert ca["test_end"] > ca["test_start"]
        assert cb["test_end"] > cb["test_start"]
        if previous_end is not None:
            assert pd.Timestamp(fold["test_start"]) > previous_end
        previous_end = pd.Timestamp(fold["test_end"])


def test_eval_params_respects_explicit_walk_forward_test_end(monkeypatch):
    from types import SimpleNamespace

    df = _daily(n=100, seed=63)
    lengths = []
    monkeypatch.setattr(
        strategy_lab, "_build_for",
        lambda spec, source, params, ctx: {
            "entry": pd.Series(False, index=source.index),
            "exit_sig": pd.Series(False, index=source.index),
        },
    )

    def fake_run_slice(spec, work, exit_sig, params, cash, cost, position_frac=None):
        lengths.append(len(work))
        return SimpleNamespace(trades=pd.DataFrame(), metrics={"total_return": 0.0})

    monkeypatch.setattr(strategy_lab, "_run_slice", fake_run_slice)
    strategy_lab._eval_params(
        strategy_lab.STRATEGIES["daily_vol_breakout"], {"110001": df},
        {"110001": {"train_end": 50, "test_start": 55, "test_end": 70}},
        strategy_lab.STRATEGIES["daily_vol_breakout"].defaults(),
        {}, 100_000, BOND_COST,
    )

    assert lengths == [50, 15]


def test_walk_forward_spec_reselects_parameters_per_window(monkeypatch):
    df = _daily(n=200, seed=64)
    spec = strategy_lab.STRATEGIES["daily_vol_breakout"]
    monkeypatch.setattr(strategy_lab, "_iter_grid", lambda spec, max_evals: [
        {"lookback": 20, "vol_mult": 1.5},
    ])
    calls = []

    def fake_eval(spec, dfs, cuts, params, ctx_map, cash, cost):
        calls.append(cuts)
        return {
            "train": {"n": 10, "mean_ret": 0.01, "t_stat": 2.5},
            "test": {"n": 3, "mean_ret": 0.005, "total_return": 0.01},
        }

    monkeypatch.setattr(strategy_lab, "_eval_params", fake_eval)
    out = strategy_lab.walk_forward_spec(
        "daily_vol_breakout", {"110001": df}, max_evals=10, n_splits=3)

    assert len(out["folds"]) == 3
    assert len(calls) == 3
    assert out["oos_summary"]["trades"] == 9
    assert out["oos_summary"]["valid_folds"] == 3
    assert out["passed"] is False
    assert "不是共享现金" in out["return_basis"]
