"""多转债共享现金账户组合回测。

所有证券共用唯一现金余额、持仓账本和净值曲线。信号在各自 bar 收盘生成，
最早在该证券下一根 bar 开盘执行；同一时间多个买入信号按放量强度、代码排序分配资金。
"""
import numpy as np
import pandas as pd
from scipy import stats

from .backtest import _halt_mask, compute_metrics
from .config import BOND_COST
from .signals import build_signals



def _open_fill_mask(df: pd.DataFrame, limit_pct: float = 0.20) -> pd.Series:
    """保守判断下一根 bar 开盘是否可成交。

    日线无法重建盘中临停时刻：若开盘价已相对前收触及±20%临停阈值，
    不假设能在该开盘价成交；分钟线同样过滤开盘跳空直接触发阈值的 bar。
    这是开盘可成交性约束，不替代完整逐笔盘口/排队模型。
    """
    previous_close_by_day = df.groupby("date")["close"].last().shift(1)
    previous_close = df["date"].map(previous_close_by_day)
    open_price = pd.to_numeric(df["open"], errors="coerce")
    upper = previous_close * (1 + float(limit_pct))
    lower = previous_close * (1 - float(limit_pct))
    blocked_gap = previous_close.notna() & (
        (open_price >= upper) | (open_price <= lower)
    )
    # 成交量为0或缺失时，不允许假设有可成交数量；单位未确认不影响零值判断。
    if "volume" in df.columns:
        volume_ok = pd.to_numeric(df["volume"], errors="coerce").gt(0).fillna(False)
    else:
        volume_ok = pd.Series(True, index=df.index)
    return (~(blocked_gap | ~volume_ok)).fillna(False).reset_index(drop=True)


def run_portfolio(dfs: dict, p, market_mode: str, cash: float,
                  sh_index, cyb_index, bars_per_year: int,
                  index_min_df=None, entry_mode: str = "breakout",
                  max_positions: int = 5, max_position_pct: float = 0.20,
                  max_total_exposure: float = 0.95,
                  signal_overrides: dict | None = None,
                  max_hold_bars: int | None = None,
                  intraday_only: bool = False,
                  cost=None, start_date: str | None = None,
                  end_date: str | None = None,
                  universe_membership: dict[str, set[str]] | None = None,
                  intrabar_stop: bool = False,
                  trail_activate: float = 0.0,
                  trail_dd: float = 0.0,
                  failure_exit_bars: int = 0) -> dict:
    """共享现金组合回测；不再为每只转债复制一份初始资金。"""
    cost = cost or BOND_COST
    if not 1 <= int(max_positions) <= 20:
        raise ValueError("最大持仓数需在1~20之间")
    if not 0.01 <= float(max_position_pct) <= 1:
        raise ValueError("单券仓位上限需在1%~100%之间")
    if not 0.1 <= float(max_total_exposure) <= 1:
        raise ValueError("组合总仓位上限需在10%~100%之间")
    if not dfs:
        raise ValueError("没有可回测的证券数据")
    if max_hold_bars is not None and not 1 <= int(max_hold_bars) <= 240:
        raise ValueError("最长持有bar数需在1~240之间")
    if not 0 <= float(trail_activate) <= 0.5 or not 0 <= float(trail_dd) <= 0.5:
        raise ValueError("移动止盈参数需在0~50%之间")
    if bool(trail_activate) != bool(trail_dd):
        raise ValueError("移动止盈启动比例与回撤比例必须同时设置")
    if not 0 <= int(failure_exit_bars) <= 64:
        raise ValueError("反弹失败退出bar数需在0~64之间")
    if universe_membership is not None:
        universe_membership = {
            pd.Timestamp(day).date().isoformat(): set(map(str, codes))
            for day, codes in universe_membership.items()
        }

    signal_dfs = {}
    for code, source in dfs.items():
        df = source.copy().reset_index(drop=True)
        if df.empty:
            continue
        time_col = "datetime" if "datetime" in df.columns else "date"
        if time_col not in df or not pd.to_datetime(df[time_col]).is_monotonic_increasing:
            raise ValueError(f"{code} 行情时间缺失或未按升序排列")
        if df[time_col].duplicated().any():
            raise ValueError(f"{code} 行情存在重复时间bar")
        required = {"open", "high", "low", "close", "volume", "date"}
        missing = required.difference(df.columns)
        if missing:
            raise ValueError(f"{code} 行情缺少字段：{','.join(sorted(missing))}")
        prices = df[["open", "high", "low", "close"]].apply(pd.to_numeric, errors="coerce")
        valid_ohlc = (prices.notna().all(axis=1) & (prices > 0).all(axis=1)
                      & (prices["high"] >= prices[["open", "close", "low"]].max(axis=1))
                      & (prices["low"] <= prices[["open", "close", "high"]].min(axis=1)))
        if not bool(valid_ohlc.all()):
            raise ValueError(f"{code} 存在无效OHLC行情，拒绝执行组合回测")
        if not pd.to_numeric(df["volume"], errors="coerce").notna().all():
            raise ValueError(f"{code} 成交量存在无效值，拒绝执行组合回测")
        override = (signal_overrides or {}).get(str(code))
        if override is not None:
            # 融合策略已完成指标与信号计算，组合执行层直接消费信号，避免重复计算指标。
            sig = df.copy()
            entry = pd.Series(override.get("entry", []), dtype=bool).reset_index(drop=True)
            exit_sig = pd.Series(override.get("exit", []), dtype=bool).reset_index(drop=True)
            if len(entry) != len(df) or len(exit_sig) != len(df):
                raise ValueError(f"{code} 融合信号长度与行情长度不一致")
            sig["entry"] = entry
            sig["_fusion_exit"] = exit_sig
            raw_fraction = override.get("position_frac", np.ones(len(df)))
            position_frac = pd.Series(raw_fraction, dtype=float).reset_index(drop=True)
            if len(position_frac) != len(df) or not np.isfinite(position_frac).all() or not position_frac.between(0, 1).all():
                raise ValueError(f"{code} position_frac长度或数值范围不合法")
            sig["_position_frac"] = position_frac
            sig["trend_break"] = False
            sig["stag_bear"] = False
        else:
            sig = build_signals(df, p, sh_index, cyb_index, market_mode,
                                index_min_df=index_min_df)
            sig["_fusion_exit"] = False
            sig["_position_frac"] = 1.0
            if entry_mode == "turn":
                sig["entry"] = sig["turn_up"].fillna(False)
            elif entry_mode != "breakout":
                raise ValueError("不支持的入场模式")
        sig = sig.copy()
        prior_vol = sig["volume"].shift(1).rolling(20, min_periods=5).mean()
        sig["_entry_strength"] = (sig["volume"] / prior_vol.replace(0, np.nan)).replace(
            [np.inf, -np.inf], np.nan).fillna(0)
        tradable = _halt_mask(sig).to_numpy(dtype=bool)
        if "volume" in sig.columns:
            tradable &= pd.to_numeric(sig["volume"], errors="coerce").gt(0).fillna(False).to_numpy(dtype=bool)
        sig["_tradable"] = tradable
        sig["_open_tradable"] = _open_fill_mask(sig).to_numpy(dtype=bool)
        # 指标和信号先在完整历史上计算，再裁剪执行区间，保留区间开始前的指标预热数据。
        if start_date or end_date:
            bar_dates = pd.to_datetime(sig["date"]).dt.date
            if start_date:
                start_bound = pd.Timestamp(start_date).date()
                sig = sig.loc[bar_dates >= start_bound].copy()
            if end_date:
                end_bound = pd.Timestamp(end_date).date()
                sig = sig.loc[pd.to_datetime(sig["date"]).dt.date <= end_bound].copy()
            sig = sig.reset_index(drop=True)
        if not sig.empty:
            signal_dfs[str(code)] = sig

    if len(signal_dfs) < 2:
        raise ValueError("有效行情不足2只，无法执行组合回测")

    # 每只证券按时间戳索引，组合只遍历所有证券时间戳的并集。
    rows = {}
    timeline = set()
    last_close = {}
    for code, df in signal_dfs.items():
        key = "datetime" if "datetime" in df.columns else "date"
        ts = pd.to_datetime(df[key])
        rows[code] = {t: i for i, t in enumerate(ts)}
        timeline.update(ts.tolist())
        last_close[code] = None
    timeline = sorted(timeline)

    account_cash = float(cash)
    holdings = {}  # code -> 持仓账本
    pending_entry = set()
    pending_exit = {}
    trades = []
    equity_values = []
    equity_times = []
    max_exposure_seen = 0.0
    rejected_entries = 0
    realized_by_code = {code: 0.0 for code in signal_dfs}
    trades_by_code = {code: [] for code in signal_dfs}

    def marked_equity(current_rows, use_open=False):
        value = account_cash
        for held_code, pos in holdings.items():
            bar = current_rows.get(held_code)
            mark = (float(signal_dfs[held_code].iloc[bar]["open"]) if use_open and bar is not None
                    else last_close.get(held_code))
            if mark is None:
                mark = pos["entry_price"]
            value += pos["shares"] * float(mark)
        return value

    def close_position(code, timestamp, price, reason):
        nonlocal account_cash
        pos = holdings.pop(code)
        gross = pos["shares"] * price
        fee = max(gross * cost.commission, cost.min_commission)
        fee += gross * cost.stamp_tax_sell
        account_cash += gross - fee
        pnl = gross - fee - pos["entry_cost"]
        trade = {
            "code": code, "entry_time": pos["entry_time"], "exit_time": timestamp,
            "entry_price": pos["entry_price"], "exit_price": price,
            "shares": pos["shares"], "pnl": pnl,
            "ret": pnl / pos["entry_cost"] if pos["entry_cost"] else 0.0,
            "reason": reason, "entry_cost": pos["entry_cost"],
            "exit_fee": fee,
        }
        trades.append(trade)
        trades_by_code[code].append(trade)
        realized_by_code[code] += pnl

    for timestamp in timeline:
        current = {code: idx_map[timestamp] for code, idx_map in rows.items()
                   if timestamp in idx_map}
        day_key = pd.Timestamp(timestamp).date().isoformat()
        day_members = None
        if universe_membership is not None:
            if day_key not in universe_membership:
                raise ValueError(f"动态标的池缺少 {day_key} 的收盘成员快照，拒绝使用旧成员补齐")
            day_members = universe_membership[day_key]

        # 先更新各券当前开盘可估值价格，再执行卖单释放现金。
        for code, i in current.items():
            last_close[code] = float(signal_dfs[code].iloc[i]["open"])

        for code in sorted(list(pending_exit)):
            if code not in current or code not in holdings:
                continue
            i = current[code]
            df = signal_dfs[code]
            pending = pending_exit[code]
            reason = pending["reason"] if isinstance(pending, dict) else pending
            signal_time = pending.get("signal_time") if isinstance(pending, dict) else None
            # 日内退出若遇到当日后续bar缺失，不把仓位带到下一个交易日。
            if (pending.get("intraday_deadline", reason == "intraday_close")
                    and signal_time is not None
                    and pd.Timestamp(timestamp).date() > pd.Timestamp(signal_time).date()):
                px = float(pending["signal_close"]) * (1 - cost.slippage)
                close_position(code, signal_time, px, "intraday_close_data_gap")
                pending_exit.pop(code, None)
                continue
            if bool(df.iloc[i]["_tradable"]) and bool(df.iloc[i]["_open_tradable"]):
                px = float(df.iloc[i]["open"]) * (1 - cost.slippage)
                close_position(code, timestamp, px, reason)
                pending_exit.pop(code, None)

        # 同时触发的开仓先按放量强度排序；同分按代码，结果可复现。
        candidates = []
        for code in pending_entry:
            if code in current and code not in holdings:
                i = current[code]
                row = signal_dfs[code].iloc[i]
                if bool(row["_tradable"]) and bool(row["_open_tradable"]):
                    candidates.append((float(row["_entry_strength"]), code, i))
        candidates.sort(key=lambda item: (-item[0], item[1]))
        pending_entry.difference_update(code for _, code, _ in candidates)

        for strength, code, i in candidates:
            if len(holdings) >= int(max_positions):
                rejected_entries += 1
                continue
            row = signal_dfs[code].iloc[i]
            px = float(row["open"]) * (1 + cost.slippage)
            if not np.isfinite(px) or px <= 0:
                rejected_entries += 1
                continue
            equity_at_open = marked_equity(current, use_open=True)
            invested = sum(pos["shares"] * float(
                current_price if current_price is not None else pos["entry_price"])
                for held_code, pos in holdings.items()
                for current_price in [last_close.get(held_code)])
            total_room = max(0.0, equity_at_open * float(max_total_exposure) - invested)
            regime_scale = float(row.get("_position_frac", 1.0))
            budget = min(account_cash, equity_at_open * float(max_position_pct) * regime_scale, total_room)
            lot_cost = px * cost.lot_size * (1 + cost.commission)
            lots = int(budget // lot_cost)
            if lots <= 0:
                rejected_entries += 1
                continue
            shares = lots * cost.lot_size
            gross = shares * px
            fee = max(gross * cost.commission, cost.min_commission)
            if gross + fee > account_cash + 1e-8:
                rejected_entries += 1
                continue
            account_cash -= gross + fee
            holdings[code] = {
                "shares": shares, "entry_price": px, "entry_time": timestamp,
                "entry_cost": gross + fee, "entry_idx": i, "peak": px,
            }

        # 收盘估值及信号生成。所有信号只在当前 bar 收盘后进入待执行队列。
        for code, i in current.items():
            df = signal_dfs[code]
            row = df.iloc[i]
            close = float(row["close"])
            last_close[code] = close
            if code in holdings and day_members is not None and code not in day_members:
                pending_exit[code] = {
                    "reason": "universe_removed", "signal_time": timestamp,
                    "signal_close": close, "intraday_deadline": False,
                }
            elif code in holdings and code not in pending_exit:
                pos = holdings[code]
                # 当前bar的high/low先后顺序未知；止损只能使用前序bar已确认的峰值。
                prior_peak = float(pos["peak"])
                reason = None
                stop_level = pos["entry_price"] * (1 - float(p.stop_loss))
                stop_reason = "stop_loss"
                if trail_activate > 0 and trail_dd > 0 and prior_peak >= pos["entry_price"] * (1 + trail_activate):
                    trailing_level = prior_peak * (1 - trail_dd)
                    if trailing_level > stop_level:
                        stop_level = trailing_level
                        stop_reason = "trailing_stop"
                if float(row["low"]) <= stop_level:
                    if intrabar_stop and bool(row["_tradable"]):
                        # OHLC无法还原止损触发顺序：按止损价成交；若开盘已跳空穿越则按更差开盘价。
                        raw_fill = min(float(row["open"]), float(stop_level))
                        close_position(code, timestamp, raw_fill * (1 - cost.slippage), stop_reason)
                        pending_exit.pop(code, None)
                        continue
                    reason = stop_reason
                elif p.take_profit > 0 and float(row["high"]) >= pos["entry_price"] * (1 + p.take_profit):
                    reason = "take_profit"
                elif max_hold_bars is not None and i - int(pos["entry_idx"]) >= int(max_hold_bars):
                    reason = "max_hold_bars"
                elif intraday_only and "datetime" in df.columns and pd.to_datetime(row["datetime"]).time() >= pd.Timestamp("14:45").time():
                    reason = "intraday_close"
                elif bool(row.get("_fusion_exit", False)):
                    reason = "fusion_exit"
                elif (failure_exit_bars > 0
                      and i - int(pos["entry_idx"]) >= int(failure_exit_bars)
                      and close <= float(pos["entry_price"]) * 1.002):
                    reason = "rebound_failure_time_stop"
                elif bool(row.get("trend_break", False)):
                    reason = "trend_break"
                elif bool(row.get("stag_bear", False)):
                    reason = "stag_bear"
                # 当前bar结束后才把其high纳入下一根bar可用的跟踪峰值，避免同bar高低点顺序偏差。
                pos["peak"] = max(prior_peak, float(row["high"]))
                if reason:
                    pending_exit[code] = {
                        "reason": reason, "signal_time": timestamp,
                        "signal_close": close,
                        "intraday_deadline": bool(
                            intraday_only and "datetime" in df.columns
                            and pd.to_datetime(row["datetime"]).time() >= pd.Timestamp("14:45").time()
                        ),
                    }
            elif (code not in holdings and code not in pending_entry
                  and (day_members is None or code in day_members)):
                entry_allowed = (
                    not intraday_only or "datetime" not in df.columns
                    or pd.to_datetime(row["datetime"]).time() < pd.Timestamp("14:45").time()
                )
                                # 信号确认 bar 本身必须可交易；否则不能把零成交量/临停 bar 上的
                # 指标事件排入下一根 bar 的开仓队列。
                if (entry_allowed and bool(row.get("entry", False))
                        and bool(row.get("_tradable", False))):
                    pending_entry.add(code)

        if day_members is not None:
            # 动态池成员资格在当日收盘确认：未持仓的待开仓信号若已被移出池则取消；
            # 已持仓但当日没有该证券bar时，也排队等待下一可执行bar退出。
            for pending_code in list(pending_entry):
                if pending_code not in day_members:
                    pending_entry.discard(pending_code)
            for held_code in list(holdings):
                if held_code not in day_members and held_code not in pending_exit:
                    pending_exit[held_code] = {
                        "reason": "universe_removed", "signal_time": timestamp,
                        "signal_close": float(last_close.get(held_code) or holdings[held_code]["entry_price"]),
                        "intraday_deadline": False,
                    }

        # 更新当前时间点净值；若最后一根bar处于临停状态，保留未平仓持仓并按收盘价估值。

        eq = marked_equity(current, use_open=False)
        equity_times.append(timestamp)
        equity_values.append(eq)
        exposure = max(0.0, (eq - account_cash) / eq) if eq > 0 else 0.0
        max_exposure_seen = max(max_exposure_seen, exposure)

    # 对每只证券在其自身最后一根可交易bar上收尾；不同证券数据终点可能不一致。
    for code in list(holdings):
        df = signal_dfs[code]
        last_row = df.iloc[-1]
        if bool(last_row["_tradable"]):
            last_timestamp = pd.to_datetime(
                last_row["datetime"] if "datetime" in df.columns else last_row["date"])
            close_position(code, last_timestamp,
                           float(last_row["close"]) * (1 - cost.slippage), "end_of_data")
            pending_exit.pop(code, None)

    equity = pd.Series(equity_values, index=pd.Index(equity_times))
    trades_df = pd.DataFrame(trades)
    metrics = compute_metrics(equity, trades_df, cash, bars_per_year)
    metrics.update({
        "initial_cash": round(float(cash), 2),
        "cash": round(float(account_cash), 2),
        "open_positions": len(holdings),
        "max_exposure": round(max_exposure_seen, 4),
        "rejected_entries": int(rejected_entries),
        "account_model": "shared_cash",
        "execution_model": {
            "signal_confirmation": "bar_close",
            "entry_execution": "next_available_tradable_bar_open",
            "exit_execution": "next_available_tradable_bar_open",
            "gap_handling": "use_actual_next_open_plus_or_minus_slippage",
            "halt_handling": "convertible_bond_intraday_halt_20pct_30min_30pct_until_1457",
            "daily_open_gap_limit": "skip_open_fill_when_gap_reaches_20pct",
            "zero_volume_bar": "no_signal_or_fill",
            "same_bar_stop_take_profit_priority": "stop_loss_first",
            "intrabar_stop": bool(intrabar_stop),
            "trailing_stop": {"activation": float(trail_activate), "drawdown": float(trail_dd)},
            "failure_exit_bars": int(failure_exit_bars),
            "partial_fills": "not_modeled",
            "volume_participation": "not_modeled_volume_unit_requires_validation",
            "costs": {
                "commission_rate": float(cost.commission),
                "minimum_commission": float(cost.min_commission),
                "sell_stamp_tax_rate": float(cost.stamp_tax_sell),
                "slippage_rate": float(cost.slippage),
                "lot_size": int(cost.lot_size),
            },
        },
    })
    per_bond = []
    for code, code_trades in trades_by_code.items():
        pnl = float(realized_by_code[code])
        rets = [float(t["ret"]) for t in code_trades]
        per_bond.append({
            "code": code, "total_return": round(pnl / cash, 4),
            "max_drawdown": None, "sharpe": None,
            "trades": len(code_trades),
            "win_rate": round(float(np.mean([r > 0 for r in rets])), 4) if rets else 0.0,
            "realized_pnl": round(pnl, 2),
        })
    open_holdings = []
    for code, pos in holdings.items():
        mark = float(last_close.get(code) or pos["entry_price"])
        market_value = pos["shares"] * mark
        open_holdings.append({
            "code": code, "shares": int(pos["shares"]),
            "entry_time": str(pos["entry_time"]),
            "entry_price": round(float(pos["entry_price"]), 4),
            "mark_price": round(mark, 4),
            "market_value": round(market_value, 2),
            "unrealized_pnl": round(market_value - float(pos["entry_cost"]), 2),
        })
    significance = _significance(trades_df)
    bh_returns = []
    for df in signal_dfs.values():
        bh_returns.append(float(df["close"].iloc[-1] / df["close"].iloc[0] - 1))
    significance["benchmark_buy_hold"] = round(float(np.mean(bh_returns)), 4)
    significance["strategy_return"] = metrics["total_return"]
    significance["method_note"] = "已按退出交易日聚类；仍未处理跨日自相关与同券重复交易相关性，显著性仅作描述"
    step = max(1, len(equity) // 500)
    sampled = equity.iloc[::step]
    return {
        "metrics": metrics, "per_bond": per_bond, "significance": significance,
        "universe_model": "daily_historical_snapshots" if universe_membership is not None else "fixed_codes",
        "equity": {"times": sampled.index.astype(str).tolist(),
                   "values": sampled.round(2).tolist()},
        "trades": trades_df.round(4).to_dict("records"),
        "account": {
            "model": "shared_cash", "initial_cash": round(float(cash), 2),
            "ending_cash": round(float(account_cash), 2),
            "open_positions": len(holdings), "max_positions": int(max_positions),
            "max_position_pct": float(max_position_pct),
            "max_total_exposure": float(max_total_exposure),
            "max_exposure_seen": round(max_exposure_seen, 4),
            "execution_model": metrics["execution_model"],
            "max_hold_bars": int(max_hold_bars) if max_hold_bars is not None else None,
            "intraday_only": bool(intraday_only),
            "rejected_entries": int(rejected_entries),
            "open_holdings": open_holdings,
        },
    }


def _significance(trades_df: pd.DataFrame) -> dict:
    """以退出交易日为聚类单元，避免同日多券交易被误当成独立样本。"""
    if trades_df.empty or "ret" not in trades_df:
        return {"n": 0, "clusters": 0, "verdict": "样本不足，无法做统计检验",
                "t_stat": None, "p_value": None, "ci95": None, "mean_ret": None}
    work = trades_df.copy()
    work["ret"] = pd.to_numeric(work["ret"], errors="coerce").replace(
        [np.inf, -np.inf], np.nan)
    work = work.dropna(subset=["ret"])
    rets = work["ret"].to_numpy(dtype=float)
    n = len(rets)
    if n == 0:
        return {"n": 0, "clusters": 0, "verdict": "无有效交易收益样本",
                "t_stat": None, "p_value": None, "ci95": None, "mean_ret": None}
    if "exit_time" in work:
        dates = pd.to_datetime(work["exit_time"], errors="coerce").dt.date
        cluster_means = work.assign(_exit_day=dates).dropna(
            subset=["_exit_day"]).groupby("_exit_day")["ret"].mean()
        clustered = cluster_means.to_numpy(dtype=float)
    else:
        clustered = rets.copy()
    cluster_n = int(len(clustered))
    t_stat = p_one = None
    ci = None
    if cluster_n >= 2:
        std = float(np.std(clustered, ddof=1))
        if std > 0:
            t_stat_raw, p_two = stats.ttest_1samp(clustered, 0.0)
            if np.isfinite(t_stat_raw) and np.isfinite(p_two):
                t_stat = round(float(t_stat_raw), 3)
                p_one = round(float(p_two / 2 if t_stat_raw > 0 else 1 - p_two / 2), 4)
        rng = np.random.default_rng(42)
        boot = rng.choice(clustered, size=(2000, cluster_n), replace=True).mean(axis=1)
        ci = [round(float(x), 4) for x in np.percentile(boot, [2.5, 97.5])]
    mean = float(rets.mean())
    if cluster_n < 2:
        verdict = "退出交易日聚类样本不足（<2天），无法做统计检验"
    elif cluster_n < 20:
        verdict = f"聚类样本偏少（{cluster_n}个退出交易日），统计结果仅供参考"
    elif p_one is not None and p_one < 0.05 and float(np.mean(clustered)) > 0:
        verdict = f"按退出交易日聚类后均值显著为正（p={p_one:.3f}）"
    elif p_one is not None and p_one < 0.05 and float(np.mean(clustered)) < 0:
        verdict = f"按退出交易日聚类后均值显著为负（p={p_one:.3f}）"
    elif p_one is None:
        verdict = "聚类收益无有效方差，无法估计统计显著性"
    else:
        verdict = f"按退出交易日聚类后不显著（p={p_one:.3f}），不能证明规律有效"
    return {"n": n, "clusters": cluster_n, "mean_ret": round(mean, 4),
            "cluster_mean_ret": round(float(np.mean(clustered)), 4) if cluster_n else None,
            "t_stat": t_stat, "p_value": p_one, "ci95": ci, "verdict": verdict}
