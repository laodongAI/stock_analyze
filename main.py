"""股票规律分析 + 回测系统（研究用途，不构成投资建议，不接实盘）。

用法：
  python main.py daily --symbols 600519,000001,300750 --start 20220101 --end 20261107
  python main.py minute --symbols 600519 --period 15
  python main.py analyze --symbol 600519 --start 20240101
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "backend"))

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd

from stock_analysis.backtest import run_backtest
from stock_analysis.config import DAILY_PARAMS, MINUTE_PARAMS
from stock_analysis.data import fetch_daily, fetch_index_daily, fetch_minute
from stock_analysis.signals import build_signals, market_filter

RESULTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "results")
os.makedirs(RESULTS, exist_ok=True)
plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei"]
plt.rcParams["axes.unicode_minus"] = False

BARS_PER_YEAR_MIN = {"1": 240 * 252, "5": 48 * 252, "15": 16 * 252,
                     "30": 8 * 252, "60": 4 * 252}


def save_result(res, tag):
    res.trades.to_csv(os.path.join(RESULTS, f"{tag}_trades.csv"), index=False, encoding="utf-8-sig")
    fig, ax = plt.subplots(figsize=(12, 5))
    ax.plot(res.equity.index, res.equity.values)
    ax.set_title(f"{res.symbol} 资金曲线  收益{res.metrics['total_return']:.1%} "
                 f"回撤{res.metrics['max_drawdown']:.1%} 交易{res.metrics['trades']}次 "
                 f"胜率{res.metrics['win_rate']:.0%}")
    fig.tight_layout()
    fig.savefig(os.path.join(RESULTS, f"{tag}_equity.png"), dpi=120)
    plt.close(fig)


def cmd_daily(args):
    index_df = fetch_index_daily(args.start, args.end)
    rows = []
    for sym in args.symbols.split(","):
        sym = sym.strip()
        df = fetch_daily(sym, args.start, args.end)
        if len(df) < 60:
            print(f"[跳过] {sym} 数据不足({len(df)}条)")
            continue
        sig = build_signals(df, DAILY_PARAMS, index_df)
        res = run_backtest(sig, sym, DAILY_PARAMS, initial_cash=args.cash)
        save_result(res, f"daily_{sym}")
        rows.append({"symbol": sym, **res.metrics})
        print(f"[完成] {sym}: {res.metrics}")
    summary = pd.DataFrame(rows)
    summary.to_csv(os.path.join(RESULTS, "daily_summary.csv"), index=False, encoding="utf-8-sig")
    print("\n===== 日线回测汇总 =====")
    print(summary.to_string(index=False))


def cmd_minute(args):
    end = pd.Timestamp.today().strftime("%Y%m%d")
    start = (pd.Timestamp.today() - pd.Timedelta(days=400)).strftime("%Y%m%d")
    index_df = fetch_index_daily(start, end)
    params = MINUTE_PARAMS
    rows = []
    for sym in args.symbols.split(","):
        sym = sym.strip()
        df = fetch_minute(sym, args.period)
        if len(df) < 60:
            print(f"[跳过] {sym} 分钟数据不足({len(df)}条)")
            continue
        sig = build_signals(df, params, index_df)
        res = run_backtest(sig, sym, params, initial_cash=args.cash,
                           bars_per_year=BARS_PER_YEAR_MIN[args.period])
        save_result(res, f"min{args.period}_{sym}")
        rows.append({"symbol": sym, "bars": len(df),
                     "range": f"{df['datetime'].iloc[0]} ~ {df['datetime'].iloc[-1]}",
                     **res.metrics})
        print(f"[完成] {sym}: {res.metrics}")
    summary = pd.DataFrame(rows)
    summary.to_csv(os.path.join(RESULTS, f"minute{args.period}_summary.csv"),
                   index=False, encoding="utf-8-sig")
    print(f"\n===== {args.period}分钟回测汇总 =====")
    print(summary.to_string(index=False))


def cmd_analyze(args):
    end = pd.Timestamp.today().strftime("%Y%m%d")
    df = fetch_daily(args.symbol, args.start, end)
    index_df = fetch_index_daily(args.start, end)
    sig = build_signals(df, DAILY_PARAMS, index_df)
    cols = ["date", "close", "bottom", "stag_bull", "stag_bear", "breakout", "market_ok", "entry"]
    print("最近10个交易日信号：")
    print(sig[cols].tail(10).to_string(index=False))
    print(f"\n大盘当前 MACD 过滤状态: {'允许做多' if market_filter(index_df).iloc[-1] else '不允许做多'}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("daily", help="日线回测")
    d.add_argument("--symbols", required=True)
    d.add_argument("--start", default="20220101")
    d.add_argument("--end", default=pd.Timestamp.today().strftime("%Y%m%d"))
    d.add_argument("--cash", type=float, default=500000)
    d.set_defaults(fn=cmd_daily)
    m = sub.add_parser("minute", help="分钟线回测")
    m.add_argument("--symbols", required=True)
    m.add_argument("--period", default="15", choices=["1", "5", "15", "30", "60"])
    m.add_argument("--cash", type=float, default=500000)
    m.set_defaults(fn=cmd_minute)
    a = sub.add_parser("analyze", help="查看个股当前信号")
    a.add_argument("--symbol", required=True)
    a.add_argument("--start", default="20240101")
    a.set_defaults(fn=cmd_analyze)
    args = ap.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
