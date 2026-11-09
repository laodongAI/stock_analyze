"""事件驱动回测：信号在 bar i 收盘确认，bar i+1 开盘价成交（含滑点），杜绝未来函数。

A股规则：买入按100股整数手；T+1（当日买入不可卖出）；佣金双边+印花税仅卖出。
"""
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from .config import CostParams, SignalParams


@dataclass
class BacktestResult:
    symbol: str
    equity: pd.Series
    trades: pd.DataFrame
    metrics: dict = field(default_factory=dict)


def run_backtest(df: pd.DataFrame, symbol: str, p: SignalParams,
                 cost: CostParams = CostParams(), initial_cash=100_000.0,
                 bars_per_year=252) -> BacktestResult:
    has_time = "datetime" in df.columns
    time_col = "datetime" if has_time else "date"
    times = df[time_col].reset_index(drop=True)
    dates = df["date"].reset_index(drop=True) if has_time else times
    opens = df["open"].reset_index(drop=True)
    closes = df["close"].reset_index(drop=True)
    entry_sig = df["entry"].fillna(False).reset_index(drop=True)
    trend_break = df["trend_break"].fillna(False).reset_index(drop=True)
    stag_bear = df["stag_bear"].fillna(False).reset_index(drop=True)

    cash = initial_cash
    shares = 0
    entry_price = 0.0
    entry_time = None
    entry_date = None
    entry_cost_total = 0.0
    pending_entry = False
    pending_exit = None
    trades = []
    equity = np.empty(len(df))

    def buy_price(i):
        return opens[i] * (1 + cost.slippage)

    def sell_price(i):
        return opens[i] * (1 - cost.slippage)

    for i in range(len(df)):
        # 执行昨日信号（今日开盘）
        if pending_entry and shares == 0:
            px = buy_price(i)
            lots = int(cash / (px * (1 + cost.commission)) // cost.lot_size)
            if lots > 0:
                shares = lots * cost.lot_size
                gross = shares * px
                fee = max(gross * cost.commission, cost.min_commission)
                cash -= gross + fee
                entry_price = px
                entry_time = times[i]
                entry_date = dates[i]
                entry_cost_total = gross + fee
            pending_entry = False
        if pending_exit and shares > 0 and (not cost.t_plus_1 or dates[i] > entry_date):
            px = sell_price(i)
            gross = shares * px
            fee = max(gross * cost.commission, cost.min_commission) + gross * cost.stamp_tax_sell
            cash += gross - fee
            pnl = gross - fee - entry_cost_total
            trades.append({"entry_time": entry_time, "exit_time": times[i],
                           "entry_price": entry_price, "exit_price": px,
                           "shares": shares, "pnl": pnl,
                           "ret": pnl / entry_cost_total, "reason": pending_exit})
            shares = 0
            pending_exit = None
        elif pending_exit and shares > 0:
            pass  # T+1 限制，挂起到下一交易日

        equity[i] = cash + shares * closes[i]

        # 今日收盘生成明日信号
        if shares == 0 and entry_sig[i]:
            pending_entry = True
        if shares > 0 and pending_exit is None:
            if closes[i] <= entry_price * (1 - p.stop_loss):
                pending_exit = "stop_loss"
            elif p.take_profit > 0 and closes[i] >= entry_price * (1 + p.take_profit):
                pending_exit = "take_profit"
            elif trend_break[i]:
                pending_exit = "trend_break"
            elif stag_bear[i]:
                pending_exit = "stag_bear"

    # 数据末尾强制平仓（最后一根收盘价）
    if shares > 0:
        px = closes.iloc[-1] * (1 - cost.slippage)
        gross = shares * px
        fee = max(gross * cost.commission, cost.min_commission) + gross * cost.stamp_tax_sell
        cash += gross - fee
        pnl = gross - fee - entry_cost_total
        trades.append({"entry_time": entry_time, "exit_time": times.iloc[-1],
                       "entry_price": entry_price, "exit_price": px,
                       "shares": shares, "pnl": pnl,
                       "ret": pnl / entry_cost_total, "reason": "end_of_data"})
        equity[-1] = cash
        shares = 0

    eq = pd.Series(equity, index=times)
    tdf = pd.DataFrame(trades)
    metrics = _metrics(eq, tdf, initial_cash, bars_per_year)
    return BacktestResult(symbol, eq, tdf, metrics)


def _metrics(equity: pd.Series, trades: pd.DataFrame, initial_cash: float,
             bars_per_year: int) -> dict:
    ret = equity.iloc[-1] / initial_cash - 1
    roll_max = equity.cummax()
    dd = (equity / roll_max - 1).min()
    bar_ret = equity.pct_change().dropna()
    sharpe = float(bar_ret.mean() / bar_ret.std() * np.sqrt(bars_per_year)) if bar_ret.std() > 0 else 0.0
    n = len(trades)
    wins = int((trades["pnl"] > 0).sum()) if n else 0
    gross_win = float(trades.loc[trades["pnl"] > 0, "pnl"].sum()) if n else 0.0
    gross_loss = float(-trades.loc[trades["pnl"] <= 0, "pnl"].sum()) if n else 0.0
    return {"total_return": round(float(ret), 4),
            "max_drawdown": round(float(dd), 4),
            "sharpe": round(sharpe, 2),
            "trades": n,
            "win_rate": round(wins / n, 4) if n else 0.0,
            "profit_factor": round(gross_win / gross_loss, 2) if gross_loss > 0 else float("inf") if gross_win > 0 else 0.0,
            "final_equity": round(float(equity.iloc[-1]), 2)}