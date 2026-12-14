# -*- coding: utf-8 -*-
"""可转债15分钟超跌止跌反弹策略：因果信号、前一日指数过滤、风险预算。"""
from __future__ import annotations
import math
import numpy as np
import pandas as pd
from .backtest import run_backtest
from .config import BOND_COST, BOND_MINUTE_PARAMS

DEFAULTS = {
    "lookback_bars": 80, "near_low_pct": 0.015, "rsi_period": 14,
    "rsi_oversold": 35.0, "stop_loss": 0.02, "take_profit": 0.0,
    "trail_activate": 0.015, "trail_drawdown": 0.01, "max_hold_bars": 16,
    "failure_exit_bars": 6, "risk_budget_pct": 0.005,
    "max_position_pct": 0.20, "weak_market_scale": 0.5,
}

def _rsi(close: pd.Series, period: int) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    rs = gain / loss.replace(0, np.nan)
    return (100 - 100 / (1 + rs)).where(loss.notna(), 100.0)

def _market_regime_by_prior_day(bars: pd.DataFrame, index_daily: pd.DataFrame) -> pd.Series:
    """盘中只映射前一已收盘交易日指数状态，禁止使用当日收盘信息。"""
    if index_daily is None or index_daily.empty:
        raise ValueError("缺少指数日线，市场环境过滤无法验证；拒绝默认放行")
    idx = index_daily.copy()
    date_col = "date" if "date" in idx.columns else "datetime" if "datetime" in idx.columns else None
    if date_col is None or "close" not in idx.columns:
        raise ValueError("指数日线必须包含date/datetime和close字段")
    idx["_day"] = pd.to_datetime(idx[date_col], errors="coerce").dt.normalize()
    idx["close"] = pd.to_numeric(idx["close"], errors="coerce")
    idx = idx.dropna(subset=["_day", "close"]).sort_values("_day").drop_duplicates("_day")
    idx["ma20"] = idx["close"].rolling(20, min_periods=20).mean()
    idx["ma20_prev3"] = idx["ma20"].shift(3)
    idx_days = idx["_day"].to_numpy(dtype="datetime64[ns]")
    result = []
    for day in pd.to_datetime(bars["datetime"]).dt.normalize():
        pos = int(np.searchsorted(idx_days, np.datetime64(day), side="left")) - 1
        if pos < 0 or pd.isna(idx.iloc[pos]["ma20"]):
            result.append("unknown")
            continue
        row = idx.iloc[pos]
        below = float(row["close"]) < float(row["ma20"])
        falling = pd.notna(row["ma20_prev3"]) and float(row["ma20"]) < float(row["ma20_prev3"])
        result.append("extreme" if below and falling else "weak" if below or falling else "normal")
    return pd.Series(result, index=bars.index, dtype="object")

def build_oversold_rebound_signals(bars: pd.DataFrame, index_daily: pd.DataFrame,
                                   params: dict | None = None) -> dict:
    cfg = {**DEFAULTS, **(params or {})}
    lookback, period = int(cfg["lookback_bars"]), int(cfg["rsi_period"])
    if not 30 <= lookback <= 240:
        raise ValueError("超跌观察窗口必须在30~240根之间")
    if not 5 <= period <= 30:
        raise ValueError("RSI周期必须在5~30之间")
    for key in ("near_low_pct", "stop_loss", "risk_budget_pct", "max_position_pct"):
        value = float(cfg[key])
        if not math.isfinite(value) or value <= 0:
            raise ValueError(f"{key}必须是有限正数")
    if float(cfg["stop_loss"]) > 0.02 + 1e-12:
        raise ValueError("该策略止损上限固定为2%，不得放宽")
    if not 0 < float(cfg["risk_budget_pct"]) <= 0.02:
        raise ValueError("单笔账户风险预算必须在0~2%之间")
    if not 0 < float(cfg["max_position_pct"]) <= 0.5:
        raise ValueError("单券最大仓位必须在0~50%之间")
    if not 0 <= float(cfg["take_profit"]) <= 1:
        raise ValueError("止盈比例必须在0~100%之间")
    if not 0 <= float(cfg["trail_activate"]) <= 0.5 or not 0 <= float(cfg["trail_drawdown"]) <= 0.5:
        raise ValueError("移动止盈参数必须在0~50%之间")
    if not 0 < float(cfg["weak_market_scale"]) <= 1:
        raise ValueError("弱势市场仓位系数必须在0~1之间")
    if not 1 <= int(cfg["failure_exit_bars"]) <= 64:
        raise ValueError("反弹失败退出bar数必须在1~64之间")
    if not 1 <= int(cfg["max_hold_bars"]) <= 64:
        raise ValueError("最长持有bar数必须在1~64之间")
    work = bars.copy().reset_index(drop=True)
    if "datetime" not in work.columns:
        if "date" not in work.columns:
            raise ValueError("15分钟行情缺少datetime/date字段")
        work["datetime"] = pd.to_datetime(work["date"])
    work["datetime"] = pd.to_datetime(work["datetime"], errors="coerce")
    for col in ("open", "high", "low", "close", "volume"):
        if col not in work.columns:
            raise ValueError(f"15分钟行情缺少{col}字段")
        work[col] = pd.to_numeric(work[col], errors="coerce")
    work = work.dropna(subset=["datetime", "open", "high", "low", "close"]).reset_index(drop=True)
    if len(work) < lookback + period + 5:
        raise ValueError(f"15分钟行情不足，需要至少{lookback + period + 5}根")
    work["date"] = work["datetime"].dt.normalize()
    prior_low = work["low"].shift(1).rolling(lookback, min_periods=lookback).min()
    rsi = _rsi(work["close"], period)
    ema12 = work["close"].ewm(span=12, adjust=False).mean()
    ema26 = work["close"].ewm(span=26, adjust=False).mean()
    dif = ema12 - ema26
    dea = dif.ewm(span=9, adjust=False).mean()
    hist = (dif - dea) * 2
    prev_high = work["high"].shift(1)
    near_low = work["close"].between(prior_low * (1 - float(cfg["near_low_pct"])),
                                     prior_low * (1 + float(cfg["near_low_pct"])))
    structure = (work["close"] > prev_high) & (work["close"] > work["open"])
    rsi_turn = (rsi.shift(1) < float(cfg["rsi_oversold"])) & (rsi > rsi.shift(1))
    macd_improving = (hist < 0) & (hist > hist.shift(1)) & (hist.shift(1) > hist.shift(2))
    momentum = rsi_turn | macd_improving
    regimes = _market_regime_by_prior_day(work, index_daily)
    entry = near_low & structure & momentum & regimes.isin(["normal", "weak"])
    swing_floor = work["low"].shift(1).rolling(6, min_periods=6).min()
    weak_failure = (work["close"] < swing_floor) & (work["close"] < work["close"].rolling(5).mean())
    exit_sig = weak_failure.fillna(False)
    work["entry"] = entry.fillna(False).astype(bool)
    position_frac = pd.Series(np.where(regimes.eq("normal"), 1.0,
        np.where(regimes.eq("weak"), float(cfg["weak_market_scale"]), 0.0)),
        index=work.index, dtype=float)
    return {
        "bars": work, "entry": entry.fillna(False).astype(bool),
        "exit_sig": exit_sig.astype(bool), "regime": regimes,
        "position_frac": position_frac,
        "summary": {"bars": int(len(work)), "entry_signals": int(entry.sum()),
            "regime_counts": {str(k): int(v) for k, v in regimes.value_counts().items()},
            "unknown_regime_bars": int(regimes.eq("unknown").sum())},
        "config": cfg,
    }

def run_oversold_rebound_backtest(bars: pd.DataFrame, index_daily: pd.DataFrame,
                                  code: str, cash: float = 100000.0,
                                  params: dict | None = None,
                                  cost_multiplier: float = 1.0) -> dict:
    signals = build_oversold_rebound_signals(bars, index_daily, params)
    cfg = signals["config"]
    stop = float(cfg["stop_loss"])
    effective_stop_risk = stop + 2 * BOND_COST.slippage + 2 * BOND_COST.commission
    position_fraction = min(float(cfg["max_position_pct"]), float(cfg["risk_budget_pct"]) / effective_stop_risk)
    fractions = signals["position_frac"] * position_fraction
    if not math.isfinite(float(cost_multiplier)) or not 1.0 <= float(cost_multiplier) <= 3.0:
        raise ValueError("成本压力倍数必须在1~3之间")
    cost_model = __import__("dataclasses").replace(
        BOND_COST, commission=BOND_COST.commission * float(cost_multiplier),
        slippage=BOND_COST.slippage * float(cost_multiplier))
    execution = __import__("dataclasses").replace(
        BOND_MINUTE_PARAMS, stop_loss=stop, take_profit=float(cfg["take_profit"]))
    result = run_backtest(
        signals["bars"], str(code), execution, cost=cost_model, initial_cash=float(cash),
        bars_per_year=48 * 242, exit_sig=signals["exit_sig"],
        max_hold_bars=int(cfg["max_hold_bars"]), intraday_only=False,
        failure_exit_bars=int(cfg["failure_exit_bars"]),
        trail_activate=float(cfg["trail_activate"]), trail_dd=float(cfg["trail_drawdown"]),
        position_frac=fractions, intrabar_stop=True)
    trades = result.trades.copy()
    over_2pct_losses = int((pd.to_numeric(trades.get("ret", pd.Series(dtype=float)), errors="coerce") < -0.02).sum()) if not trades.empty else 0
    worst_trade_return = float(pd.to_numeric(trades["ret"], errors="coerce").min()) if not trades.empty else None
    stop_trade_count = int(trades["reason"].astype(str).str.contains("stop", case=False).sum()) if not trades.empty and "reason" in trades else 0
    for col in ("entry_time", "exit_time"):
        if col in trades:
            trades[col] = trades[col].astype(str)
    # 以每个交易日最后一根15分钟Bar的账户权益计算日收益，包含未平仓持仓的盯市盈亏。
    # 首个交易日相对初始资金计算，不把未平仓浮盈/浮亏误当成零。
    daily_equity = result.equity.groupby(pd.to_datetime(result.equity.index).date).last()
    daily_dates = pd.to_datetime(daily_equity.index)
    daily_values = daily_equity.astype(float).to_numpy()
    previous = np.concatenate(([float(cash)], daily_values[:-1]))
    daily_pnl = daily_values - previous
    daily_return = np.divide(daily_pnl, previous, out=np.zeros_like(daily_pnl), where=previous > 0)
    daily_curve = [
        {"date": day.strftime("%Y-%m-%d"), "equity": round(float(value), 2),
         "daily_pnl": round(float(pnl), 2), "daily_return": round(float(ret), 8)}
        for day, value, pnl, ret in zip(daily_dates, daily_values, daily_pnl, daily_return)
    ]
    return {
        "strategy": "oversold_rebound_v1", "code": str(code), "metrics": result.metrics,
        "daily_curve": daily_curve,
        "trades": trades.round(6).to_dict("records"),
        "signal_count": signals["summary"]["entry_signals"], "bars": signals["summary"]["bars"],
        "data_range": [str(signals["bars"]["datetime"].iloc[0]), str(signals["bars"]["datetime"].iloc[-1])],
        "market_regime": signals["summary"]["regime_counts"],
        "risk": {"risk_budget_pct": float(cfg["risk_budget_pct"]), "stop_loss_pct": stop,
            "max_position_pct": float(cfg["max_position_pct"]),
            "risk_sized_position_pct": position_fraction,
            "actual_losses_over_2pct": over_2pct_losses,
            "worst_trade_return": worst_trade_return,
            "stop_trade_count": stop_trade_count,
            "actual_trade_loss_may_exceed_budget": True,
            "reason": "跳空、临停、流动性和成交量约束可能导致实际损失超过预算"},
        "execution": {"timeframe": "15m", "signal_confirmation": "15分钟bar收盘确认",
            "entry_fill": "下一根可执行bar开盘价加买入滑点",
            "protective_stop": "bar内触发；跳空穿越按开盘价，其他情况按止损价，计入卖出滑点",
            "max_hold_bars": int(cfg["max_hold_bars"]), "cost_model": "BOND_COST x " + str(float(cost_multiplier)),
            "partial_fills": "未建模；成交量单位确认后再实现"},
        "summary": signals["summary"],
        "note": "指数环境仅使用前一交易日已收盘数据；缺失指数历史时拒绝回测。"}



def run_oversold_rebound_portfolio(dfs: dict[str, pd.DataFrame], index_daily: pd.DataFrame,
                                   cash: float = 100000.0, params: dict | None = None,
                                   max_positions: int = 5,
                                   max_total_exposure: float = 0.80) -> dict:
    """多只可转债共享现金的超跌反弹组合回测。"""
    from dataclasses import replace
    from .portfolio import run_portfolio

    if not isinstance(dfs, dict) or len(dfs) < 2:
        raise ValueError("组合回测至少需要2只可转债")
    if not 1000 <= float(cash) <= 100_000_000:
        raise ValueError("回测资金需在1000~1亿元之间")
    cfg = dict(params or {})
    prepared, overrides, summaries = {}, {}, {}
    for code, bars in dfs.items():
        signals = build_oversold_rebound_signals(bars, index_daily, cfg)
        frame = signals["bars"].reset_index(drop=True)
        prepared[str(code)] = frame
        overrides[str(code)] = {
            "entry": signals["entry"].reset_index(drop=True).to_numpy(dtype=bool),
            "exit": signals["exit_sig"].reset_index(drop=True).to_numpy(dtype=bool),
            "position_frac": signals["position_frac"].reset_index(drop=True).to_numpy(dtype=float),
        }
        summaries[str(code)] = signals["summary"]
    cfg = signals["config"]
    stop = float(cfg["stop_loss"])
    effective_stop_risk = stop + 2 * BOND_COST.slippage + 2 * BOND_COST.commission
    risk_position = min(float(cfg["max_position_pct"]),
                        float(cfg["risk_budget_pct"]) / effective_stop_risk)
    execution = replace(BOND_MINUTE_PARAMS, stop_loss=stop,
                        take_profit=float(cfg["take_profit"]))
    result = run_portfolio(
        prepared, execution, "off", float(cash), None, None, 48 * 242,
        max_positions=int(max_positions), max_position_pct=risk_position,
        max_total_exposure=float(max_total_exposure), signal_overrides=overrides,
        max_hold_bars=int(cfg["max_hold_bars"]), intraday_only=False,
        intrabar_stop=True, failure_exit_bars=int(cfg["failure_exit_bars"]),
        trail_activate=float(cfg["trail_activate"]),
        trail_dd=float(cfg["trail_drawdown"]),
    )
    trade_frame = pd.DataFrame(result["trades"])
    returns = pd.to_numeric(trade_frame.get("ret", pd.Series(dtype=float)), errors="coerce")
    return {
        **result,
        "strategy": "oversold_rebound_portfolio_v1",
        "signals": summaries,
        "risk": {
            "risk_budget_pct": float(cfg["risk_budget_pct"]),
            "stop_loss_pct": stop,
            "risk_sized_position_pct": risk_position,
            "max_position_pct": float(cfg["max_position_pct"]),
            "actual_losses_over_2pct": int((returns < -0.02).sum()),
            "worst_trade_return": float(returns.min()) if returns.notna().any() else None,
            "actual_trade_loss_may_exceed_budget": True,
            "note": "共享资金按风险预算与市场状态缩放；跳空、临停和流动性仍可能使实际损失超过2%。",
        },
        "execution": {
            "timeframe": "15m", "signal_confirmation": "bar_close",
            "entry_fill": "next_available_tradable_bar_open",
            "protective_stop": "intrabar_stop_price_or_worse_gap_open",
            "trailing_stop": {"activation": float(cfg["trail_activate"]),
                              "drawdown": float(cfg["trail_drawdown"])},
            "partial_fills": "not_modeled_volume_unit_requires_validation",
        },
    }


def run_oversold_rebound_cost_stress(bars: pd.DataFrame, index_daily: pd.DataFrame,
                                     code: str, cash: float = 100000.0,
                                     params: dict | None = None,
                                     multipliers: tuple[float, ...] = (1.0, 1.5, 2.0)) -> dict:
    """固定信号与参数，仅放大佣金/滑点，评估成本敏感性。"""
    scenarios = []
    for multiplier in multipliers:
        result = run_oversold_rebound_backtest(bars, index_daily, code,
            cash=cash, params=params, cost_multiplier=float(multiplier))
        scenarios.append({"cost_multiplier": float(multiplier),
            "commission": BOND_COST.commission * float(multiplier),
            "slippage": BOND_COST.slippage * float(multiplier),
            "metrics": result["metrics"], "trades": len(result["trades"])})
    return {"strategy": "oversold_rebound_v1", "code": str(code),
        "scenarios": scenarios,
        "note": "各场景使用相同信号、标的与参数，只放大佣金和滑点；不是样本外验证。"}


def run_oversold_rebound_walk_forward(bars: pd.DataFrame, index_daily: pd.DataFrame,
                                      code: str, cash: float = 100000.0,
                                      params: dict | None = None,
                                      n_splits: int = 3,
                                      initial_history_ratio: float = 0.5) -> dict:
    """冻结规则的滚动样本外验证；每折只执行测试区间。"""
    if not 2 <= int(n_splits) <= 6:
        raise ValueError("样本外窗口数必须在2~6之间")
    if not 0.3 <= float(initial_history_ratio) <= 0.8:
        raise ValueError("初始历史占比必须在0.3~0.8之间")
    signals = build_oversold_rebound_signals(bars, index_daily, params)
    total = len(signals["bars"])
    first_test = int(total * float(initial_history_ratio))
    remaining = total - first_test
    if remaining < int(n_splits) * 20:
        raise ValueError("样本外数据不足，每个验证窗口至少需要20根bar")
    cfg = signals["config"]
    stop = float(cfg["stop_loss"])
    effective_stop_risk = stop + 2 * BOND_COST.slippage + 2 * BOND_COST.commission
    position_fraction = min(float(cfg["max_position_pct"]), float(cfg["risk_budget_pct"]) / effective_stop_risk)
    execution = __import__("dataclasses").replace(
        BOND_MINUTE_PARAMS, stop_loss=stop, take_profit=float(cfg["take_profit"]))
    folds = []
    for fold in range(int(n_splits)):
        start = first_test + remaining * fold // int(n_splits)
        end = first_test + remaining * (fold + 1) // int(n_splits)
        frame = signals["bars"].iloc[start:end].copy().reset_index(drop=True)
        frame["entry"] = signals["entry"].iloc[start:end].reset_index(drop=True)
        fractions = signals["position_frac"].iloc[start:end].reset_index(drop=True) * position_fraction
        result = run_backtest(frame, str(code), execution, cost=BOND_COST,
            initial_cash=float(cash), bars_per_year=48 * 242,
            exit_sig=signals["exit_sig"].iloc[start:end].reset_index(drop=True),
            max_hold_bars=int(cfg["max_hold_bars"]), intraday_only=False,
            failure_exit_bars=int(cfg["failure_exit_bars"]),
            trail_activate=float(cfg["trail_activate"]),
            trail_dd=float(cfg["trail_drawdown"]), position_frac=fractions,
            intrabar_stop=True)
        folds.append({"fold": fold + 1, "test_start": str(frame["datetime"].iloc[0]),
            "test_end": str(frame["datetime"].iloc[-1]), "metrics": result.metrics,
            "trades": int(result.metrics.get("trades", 0))})
    returns = [float(x["metrics"]["total_return"]) for x in folds]
    drawdowns = [float(x["metrics"]["max_drawdown"]) for x in folds]
    return {"strategy": "oversold_rebound_v1",
        "validation": {"method": "frozen_rule_rolling_out_of_sample",
            "initial_history_ratio": float(initial_history_ratio),
            "total_folds": int(n_splits), "completed_folds": len(folds),
            "positive_folds": sum(x > 0 for x in returns),
            "positive_fold_ratio": sum(x > 0 for x in returns) / len(returns) if returns else None,
            "mean_fold_return": float(np.mean(returns)) if returns else None,
            "worst_fold_return": min(returns) if returns else None,
            "mean_fold_max_drawdown": float(np.mean(drawdowns)) if drawdowns else None,
            "worst_fold_max_drawdown": min(drawdowns) if drawdowns else None},
        "folds": folds,
        "note": "规则在测试折中保持冻结；指标预热使用测试区间之前的历史bar，不使用未来bar。"}
