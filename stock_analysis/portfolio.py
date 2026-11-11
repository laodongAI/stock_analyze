"""多转债组合回测 + 统计显著性检验。

资金均分到每只转债独立跑同一策略，资金曲线按时间对齐相加。
显著性：对全部单笔交易收益率做 单样本t检验（H0: 均值<=0）、
bootstrap 95% 置信区间（2000次重抽样）、与等权买入持有基准对比。
"""
import numpy as np
import pandas as pd
from scipy import stats

from .backtest import compute_metrics, run_backtest
from .config import BOND_COST
from .signals import build_signals


def run_portfolio(dfs: dict, p, market_mode: str, cash: float,
                  sh_index, cyb_index, bars_per_year: int,
                  index_min_df=None, entry_mode: str = "breakout") -> dict:
    codes = list(dfs.keys())
    per_cash = cash / len(codes)
    equities, all_trades, per_bond, bh_rets = [], [], [], []
    for code, df in dfs.items():
        # index_min_df：分钟周期回测必须带同周期大盘分钟线，否则拐点的大盘过滤
        # 完全失效（审计 A4.2）——与单标的 run_backtest 同口径
        sig = build_signals(df, p, sh_index, cyb_index, market_mode,
                            index_min_df=index_min_df)
        # entry_mode="turn"：底部拐点入场（审计 A4.3），与单标的回测语义一致
        if entry_mode == "turn":
            sig["entry"] = sig["turn_up"].fillna(False)
        res = run_backtest(sig, code, p, cost=BOND_COST, initial_cash=per_cash,
                           bars_per_year=bars_per_year)
        equities.append(res.equity)
        per_bond.append({"code": code, **res.metrics})
        if len(res.trades):
            t = res.trades.copy()
            t["code"] = code
            all_trades.append(t)
        bh_rets.append(df["close"].iloc[-1] / df["close"].iloc[0] - 1)

    eq_df = pd.concat(equities, axis=1).sort_index().ffill().fillna(per_cash)
    portfolio_eq = eq_df.sum(axis=1)
    metrics = compute_metrics(portfolio_eq, pd.concat(all_trades) if all_trades else pd.DataFrame(),
                              cash, bars_per_year)
    trades_df = pd.concat(all_trades, ignore_index=True) if all_trades else pd.DataFrame()

    sig_test = _significance(trades_df)
    sig_test["benchmark_buy_hold"] = round(float(np.mean(bh_rets)), 4)
    sig_test["strategy_return"] = metrics["total_return"]
    step = max(1, len(portfolio_eq) // 500)
    eq = portfolio_eq.iloc[::step]
    return {"metrics": metrics, "per_bond": per_bond, "significance": sig_test,
            "equity": {"times": eq.index.astype(str).tolist(), "values": eq.round(2).tolist()},
            "trades": trades_df.round(4).to_dict("records")}


def _significance(trades_df: pd.DataFrame) -> dict:
    if trades_df.empty or len(trades_df) < 2:
        return {"n": int(len(trades_df)), "verdict": "样本不足（<2笔），无法做统计检验",
                "t_stat": None, "p_value": None, "ci95": None, "mean_ret": None}
    rets = trades_df["ret"].values.astype(float)
    n = len(rets)
    mean = float(rets.mean())
    t_stat, p_two = stats.ttest_1samp(rets, 0.0)
    p_one = float(p_two / 2) if t_stat > 0 else float(1 - p_two / 2)
    rng = np.random.default_rng(42)
    boot = rng.choice(rets, size=(2000, n), replace=True).mean(axis=1)
    ci = [round(float(x), 4) for x in np.percentile(boot, [2.5, 97.5])]
    if n < 30:
        verdict = f"样本偏少（{n}笔），结论仅供参考"
    elif p_one < 0.05 and mean > 0:
        verdict = f"单笔均值显著为正（p={p_one:.3f}<0.05）"
    elif p_one < 0.05 and mean < 0:
        verdict = f"单笔均值显著为负（p={p_one:.3f}），策略亏钱"
    else:
        verdict = f"不显著（p={p_one:.3f}），无法证明规律有效"
    return {"n": n, "mean_ret": round(mean, 4), "t_stat": round(float(t_stat), 3),
            "p_value": round(p_one, 4), "ci95": ci, "verdict": verdict}
