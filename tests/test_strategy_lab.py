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
    assert {"daily_vol_breakout", "swing_low", "t0_turn",
            "shadow_shrink", "market_regime"} <= {s["key"] for s in payload}
    for spec in strategy_lab.STRATEGIES.values():
        assert spec.evidence and spec.description
        for key, p in spec.params.items():
            assert p.default in p.values, f"{spec.key}.{key} 默认值不在候选值中"


def test_daily_breakout_run_returns_metrics():
    """交易类策略验证：应返回逐标的与组合绩效，且结构与前端契约一致。"""
    dfs = {"110001": _daily(seed=1), "110002": _daily(seed=2)}
    out = strategy_lab.run_spec_multi("daily_vol_breakout", dfs, cash=100_000)
    assert out["kind"] == "trade"
    assert len(out["per_code"]) == 2
    for key in ("total_return", "max_drawdown", "sharpe", "trades", "win_rate"):
        assert key in out["metrics"]
    assert set(out["equity"]) == {"times", "values"}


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
