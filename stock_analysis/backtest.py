"""事件驱动回测：信号在 bar i 收盘确认，bar i+1 开盘价成交（含滑点），杜绝未来函数。

A股规则：买入按100股整数手；T+1（当日买入不可卖出）；佣金双边+印花税仅卖出。
"""
from dataclasses import dataclass, field
from datetime import time as dtime

import numpy as np
import pandas as pd

from .config import CostParams, SignalParams


@dataclass
class BacktestResult:
    symbol: str
    equity: pd.Series
    trades: pd.DataFrame
    metrics: dict = field(default_factory=dict)


def _volume_confirmed(volume: float, average: float, enabled: bool) -> bool:
    """成交量过滤开关关闭时必须放行；开启时要求当前量达到均量的 1.2 倍。"""
    if not enabled:
        return True
    return bool(np.isfinite(average) and volume >= average * 1.2)


def run_daytrade_backtest(df: pd.DataFrame, symbol: str, index_df: pd.DataFrame | None,
                          stock_df: pd.DataFrame | None, cost: CostParams,
                          initial_cash: float = 100_000.0,
                          use_kdj: bool = True, use_vol: bool = True,
                          use_index: bool = True, entry_mode: str = "turn",
                          opening_gate: bool = False) -> BacktestResult:
    """T+0 日内回放引擎（用户需求：取一天数据频繁操作，尾盘强制平仓不隔夜）。

    entry_mode:
      "turn"  = MACD拐点模式（等柱翻转/金叉事件确认，信号质量高、笔数少）；
      "swing" = 波段摆动模式（低点指纹买入：J<40 + 价<VWAP + 地量 + hist 止跌；
                依据 research_swing_low 统计——19 个波段低点 74% J<40、
                100% 在 VWAP 下方、63% 地量。不等拐点确认，抓波段起点；
                卖出更灵敏：回 VWAP 上方即走 / J>75 / 跟踪止盈 / 结构止损）。

    规则（bar i 收盘确认信号，i+1 开盘成交，无未来函数）：
      买入（空仓，全部满足）：
        - MACD 拐点：柱谷底翻转（hist 连降后首升）或 dif 上穿 dea；
        - KDJ（use_kdj）：低位金叉（K 上穿 D 且 J<45）；
        - 放量（use_vol）：量 >= 前 20 根均量 × 1.5；
        - 关联确认（use_index）：大盘或正股 MACD 柱改善或 dif>dea（Q3：91% 转债正股主导）。
      卖出（持仓，任一满足）：
        - MACD 柱峰顶翻转或 dif 死叉 dea；
        - KDJ 高位死叉（K 下穿 D 且 J>55）；
        - 关联恶化（use_index）：大盘与正股柱同时恶化；
        - 尾盘 14:45 后强制平仓（规则1：不持债过夜）。
    转债 T+0：t_plus_1=False；成本按转债口径（佣金万0.5、滑点0.1%、10张/手）。
    """
    from .indicators import kdj, macd as macd_fn

    has_time = "datetime" in df.columns
    time_col = "datetime" if has_time else "date"
    times = df[time_col].reset_index(drop=True)
    opens = df["open"].reset_index(drop=True)
    closes = df["close"].reset_index(drop=True)
    volumes = df["volume"].reset_index(drop=True)

    m = macd_fn(df["close"]).reset_index(drop=True)
    hist, dif, dea = m["hist"], m["dif"], m["dea"]
    K = kdj(df).reset_index(drop=True)
    kk, dd_, jj = K["k"], K["d"], K["j"]
    vol_ma = volumes.rolling(20, min_periods=5).mean()

    def with_macd(other):
        if other is None or len(other) == 0:
            return None
        om = macd_fn(other["close"]).reset_index(drop=True)
        return om

    idx_m = with_macd(index_df)
    stk_m = with_macd(stock_df)

    n = len(df)
    cash, shares = initial_cash, 0
    entry_price = entry_cost_total = 0.0
    entry_i = -1
    pending_entry = False
    pending_exit = False
    # 卖出原因：在“次日开盘成交”分支里回写到 trades；显式初始化，
    # 避免依赖“上一轮一定赋过值”的隐式路径（ruff F821 提示点）
    exit_reason = ""
    equity = np.empty(n)
    trades = []
    # 卖出后冷却与低吸约束（诊断修复：第1轮卖168.68→23分钟后168.84买回，来回损耗）
    COOLDOWN_BARS = 5          # 卖出后 N 根内不买
    last_exit_i = -10**9
    last_exit_price = None
    peak_since_entry = 0.0     # 持仓后最高价（跟踪止盈锚）
    vwap_num = vwap_den = 0.0  # 分时均价（结构止损锚）

    def buy_price(i):
        return opens[i] * (1 + cost.slippage)

    def sell_price(i):
        return opens[i] * (1 - cost.slippage)

    for i in range(n):
        t = times[i]
        if hasattr(t, "time"):
            hm = t.time()
        else:
            hm = t
        # ---- 先执行上一 bar 的挂起动作（开盘价成交）----
        if pending_entry and shares == 0:
            px = buy_price(i)
            lots = int(cash / (px * (1 + cost.commission)) // cost.lot_size)
            if lots > 0:
                shares = lots * cost.lot_size
                gross = shares * px
                fee = max(gross * cost.commission, cost.min_commission)
                cash -= gross + fee
                entry_price = px
                entry_i = i
                entry_cost_total = gross + fee
                peak_since_entry = closes[i - 1]
            pending_entry = False
        if pending_exit and shares > 0:
            px = sell_price(i)
            gross = shares * px
            fee = max(gross * cost.commission, cost.min_commission) + gross * cost.stamp_tax_sell
            cash += gross - fee
            pnl = gross - fee - entry_cost_total
            trades.append({"entry_time": times[entry_i], "exit_time": times[i],
                           "entry_price": entry_price, "exit_price": px,
                           "shares": shares, "pnl": pnl,
                           "ret": pnl / entry_cost_total, "reason": exit_reason})
            shares = 0
            pending_exit = False
            last_exit_i = i
            last_exit_price = px

        # 分时均价（VWAP）滚动更新
        vwap_num += closes[i] * max(volumes[i], 0)
        vwap_den += max(volumes[i], 0)
        vwap = vwap_num / vwap_den if vwap_den > 0 else closes[i]

        # ---- 当 bar 收盘评估新信号 ----
        if i < 3 or i >= n - 1:
            equity[i] = cash + shares * closes[i]
            continue
        hold_to_end = hasattr(t, "time") and hm >= dtime(14, 45)
        # 开盘观察期闸门（用户 2026-11-20）：9:45 首根 15 分钟K收线前不建仓。
        # 分钟 bar 时间戳 = 区间收盘时刻，hm>=09:45 即该信号在 9:45 收线后确认
        opening_ok = (not opening_gate) or not hasattr(t, "time") or hm >= dtime(9, 45)

        hist_up = hist[i] > hist[i - 1] and hist[i - 1] <= hist[i - 2] and hist[i - 2] < 0
        dif_cross_up = dif[i] > dea[i] and dif[i - 1] <= dea[i - 1]
        macd_buy = bool(hist_up or dif_cross_up)
        hist_dn = hist[i] < hist[i - 1] and hist[i - 1] >= hist[i - 2] and hist[i - 2] > 0
        dif_cross_dn = dif[i] < dea[i] and dif[i - 1] >= dea[i - 1]
        macd_sell = bool(hist_dn or dif_cross_dn)

        kdj_sell = False
        kdj_state_long = True
        if use_kdj:
            # 买入用「金叉状态」（K>D 持续中）而非当根事件——MACD 拐点是主触发，
            # KDJ 状态过滤方向；卖出用高位死叉事件。
            kdj_state_long = bool(kk[i] > dd_[i])
            kdj_sell = bool(kk[i] < dd_[i] and kk[i - 1] >= dd_[i - 1] and jj[i] > 55)
        vol_ok = _volume_confirmed(float(volumes[i]), float(vol_ma.iloc[i]), use_vol)

        idx_ok = idx_stk_bad = None
        if use_index:
            # 默认参数绑定当前 i：闭包在此轮内立即调用，绑定后语义不变，
            # 同时避免「循环变量晚绑定」的静态告警与未来误用
            def improving(mm, i=i):
                if mm is None:
                    return None
                h = mm["hist"]
                return bool(h.iloc[i] > h.iloc[i - 1] or mm["dif"].iloc[i] > mm["dea"].iloc[i])
            def worsening(mm, i=i):
                if mm is None:
                    return None
                h = mm["hist"]
                return bool(h.iloc[i] < h.iloc[i - 1] and mm["dif"].iloc[i] < mm["dea"].iloc[i])
            idx_ok = improving(idx_m)
            stk_ok = improving(stk_m)
            confirm = True if (idx_ok is None and stk_ok is None) else (bool(idx_ok) or bool(stk_ok))
            idx_stk_bad = (worsening(idx_m) is True) and (worsening(stk_m) in (True, None))

        if shares == 0 and not pending_entry:
            # 诊断修复1：买入排除「MACD 空头排列且柱仍为负」的弱反弹
            # （第1轮 dif=-0.12<dea=-0.10 且 hist=-0.05 买入后阴跌）；hist 翻正
            # 或金叉状态均可接受——动能转正比排列位置更本质
            momentum_ok = dif[i] > dea[i] or hist[i] > 0
            # 诊断修复4：卖出后 5 根冷却 + 只在不高上轮卖价时接回（避免卖低买高）
            cooldown_ok = i - last_exit_i > COOLDOWN_BARS
            dip_ok = (last_exit_price is None) or (closes[i] <= last_exit_price)
            # 1 分钟级 J 波动剧烈（常 >100），用 K 值上限代替 J 判超买
            j_not_overbought = (not use_kdj) or kk[i] < 80
            if entry_mode == "swing":
                # 波段摆动买入（低点指纹，见模块 docstring 统计）：J<40 +
                # 价<VWAP + 地量(<1.0×) + hist 止跌收敛——不等拐点确认。
                # 大波段过滤：近20根回撤>=0.5%（只抓足够空间的波段，小波动
                # 被 0.21%/轮的费用吃光——13笔全抓的实验已证实）
                drop20 = closes[i] / max(closes[max(0, i - 20):i + 1]) - 1
                swing_buy = (jj[i] < 40 and closes[i] < vwap
                             and volumes[i] < vol_ma.iloc[i]
                             and hist[i] > hist[i - 1] and drop20 <= -0.005)
                if swing_buy and cooldown_ok and not hold_to_end and opening_ok:
                    pending_entry = True
            elif macd_buy and kdj_state_long and momentum_ok and j_not_overbought \
               and vol_ok and (not use_index or confirm) and not hold_to_end \
               and cooldown_ok and dip_ok and opening_ok:
                pending_entry = True
        elif shares > 0 and not pending_exit:
            peak_since_entry = max(peak_since_entry, closes[i])
            force = hold_to_end
            if force:
                exit_reason = "尾盘强平(不隔夜)"
            elif (entry_mode == "swing" and closes[i] > entry_price * 1.004
                  and closes[i] / peak_since_entry - 1 <= -0.0035):
                # swing 卖出：浮盈>0.4% 后高点回落 0.35% 即落袋（波段完成）
                exit_reason = "波段跟踪止盈"
            elif entry_mode == "swing" and use_kdj and jj[i] > 75:
                exit_reason = "J超买止盈"
            elif macd_sell:
                exit_reason = "MACD顶拐"
            elif kdj_sell:
                exit_reason = "KDJ高位死叉"
            elif use_index and idx_stk_bad:
                exit_reason = "大盘正股双恶化"
            # 诊断修复2：负区恶化离场（仅浮亏时）——hist 负区连续下行且空头排列；
            # 浮盈时给趋势空间（第1轮 hist 9/9 根负区旧顶拐永不触发、扛单98分钟）
            elif closes[i] < entry_price and hist[i] < 0 and \
                    hist[i] < hist[i - 1] < hist[i - 2] and dif[i] < dea[i]:
                exit_reason = "负区柱恶化止损"
            # 诊断修复3：跟踪止盈（浮盈>0.5%后激活）——从持仓后最高收盘回落
            # 0.35% 离场，先让利润奔跑（第2轮浮盈1.13%只拿0.61%）
            elif closes[i] > entry_price * 1.005 and \
                    closes[i] / peak_since_entry - 1 <= -0.0035:
                exit_reason = "跟踪止盈(高点回落0.35%)"
            # 诊断修复3b：结构止损——跌破分时均价且浮亏0.15%（结构位+浮亏双确认）
            elif closes[i] < vwap and closes[i] / entry_price - 1 <= -0.0015:
                exit_reason = "破分时均价止损"
            else:
                exit_reason = None
            if exit_reason:
                pending_exit = True

        equity[i] = cash + shares * closes[i]

    # 收盘仍有持仓：按最后收盘强平（不隔夜）
    if shares > 0:
        px = closes.iloc[-1] * (1 - cost.slippage)
        gross = shares * px
        fee = max(gross * cost.commission, cost.min_commission) + gross * cost.stamp_tax_sell
        cash += gross - fee
        pnl = gross - fee - entry_cost_total
        trades.append({"entry_time": times[entry_i], "exit_time": times.iloc[-1],
                       "entry_price": entry_price, "exit_price": px,
                       "shares": shares, "pnl": pnl,
                       "ret": pnl / entry_cost_total, "reason": "收盘强平(不隔夜)"})
        equity[-1] = cash

    tdf = pd.DataFrame(trades)
    total_ret = cash / initial_cash - 1
    bh_ret = closes.iloc[-1] / opens[0] - 1
    eq = pd.Series(equity, index=times)
    # 日内回放同样把初始资金纳入高水位，避免第一笔开仓即亏损时漏算回撤。
    eq_with_initial = pd.concat(
        [pd.Series([initial_cash]), eq.reset_index(drop=True)], ignore_index=True
    )
    dd = float((eq_with_initial / eq_with_initial.cummax() - 1).min()) if len(eq) else 0.0
    metrics = {
        "total_return": total_ret,
        "buy_hold": bh_ret,
        "trades": len(tdf),
        "win_rate": float((tdf["ret"] > 0).mean()) if len(tdf) else 0.0,
        "avg_ret": float(tdf["ret"].mean()) if len(tdf) else 0.0,
        "max_drawdown": dd,
        "final_cash": round(cash, 2),
    }
    return BacktestResult(symbol=symbol, equity=eq, trades=tdf, metrics=metrics)


def _halt_mask(df: pd.DataFrame, limit_pct: float = 0.20, limit_pct2: float = 0.30) -> pd.Series:
    """可交易掩码（审计 A4.5）：转债临停的简化建模。

    沪深转债规则：触及 ±20% 起 临停 30 分钟；触及 ±30% 起 停至 14:57。
    分钟线按触发时刻进入停牌窗口（首次触及触发，停牌期内的 bar 不重复触发）；
    日线只有「一字板且触及阈值」才整日不可成交（其它情况尾盘仍可进出）。

    返回:
        bool 序列，True = 该 bar 可正常成交（可进可出）。
    简化:
        以 bar 的 high/low 是否触及阈值判定，不建模集合竞价与笼子价。
    """
    n = len(df)
    mask = pd.Series(True, index=df.index)
    # 涨跌幅基准 = 前一交易日收盘（按 date 分组后移一天）
    last_close_by_day = df.groupby("date")["close"].last()
    prev_close = df["date"].map(last_close_by_day.shift(1))
    up20, up30 = prev_close * (1 + limit_pct), prev_close * (1 + limit_pct2)
    dn20, dn30 = prev_close * (1 - limit_pct), prev_close * (1 - limit_pct2)

    has_time = "datetime" in df.columns
    if not has_time:
        # 日线：一字板（high==low）且触及 ±20%/±30% → 全日不可成交
        flat_touch = (df["high"] == df["low"]) & (
            (df["high"] >= up20) | (df["low"] <= dn20)
            | (df["high"] >= up30) | (df["low"] <= dn30)).fillna(False)
        mask = mask & ~flat_touch
        return mask.reset_index(drop=True)

    halt_until = None          # ±20% 临停截止时刻（首次触及 +30 分钟）
    halted_to_close = False    # ±30% 停至 14:57
    current_day = None
    for i in range(n):
        d = df["date"].iloc[i]
        if d != current_day:      # 新交易日重置停牌状态
            current_day = d
            halt_until = None
            halted_to_close = False
        t = df["datetime"].iloc[i]
        tradable = not halted_to_close and (
            halt_until is None or t >= halt_until)
        if halted_to_close and t.time() >= dtime(14, 57):
            tradable = True       # 14:57 复牌集合竞价
        if tradable:
            # 首次触及触发临停（停牌期 bar 自身不触发）
            if pd.notna(up20.iloc[i]) and (df["high"].iloc[i] >= up20.iloc[i]
                                           or df["low"].iloc[i] <= dn20.iloc[i]):
                halt_until = t + pd.Timedelta(minutes=30)
            if pd.notna(up30.iloc[i]) and (df["high"].iloc[i] >= up30.iloc[i]
                                           or df["low"].iloc[i] <= dn30.iloc[i]):
                halted_to_close = True
        mask.iloc[i] = tradable
    return mask.reset_index(drop=True)


def run_backtest(df: pd.DataFrame, symbol: str, p: SignalParams,
                 cost: CostParams | None = None, initial_cash=100_000.0,
                 bars_per_year=252, exit_sig: pd.Series | None = None,
                 max_hold_bars: int = 0, intraday_only: bool = False,
                 trail_activate: float = 0.0, trail_dd: float = 0.0,
                 position_frac: pd.Series | None = None,
                 intrabar_stop: bool = False,
                 failure_exit_bars: int = 0) -> BacktestResult:
    """通用事件驱动回测引擎（策略库统一执行口径）。

    参数:
        df: K线表，至少含 open/close/high/low/date；分钟线还需 datetime。
            可选列 entry/trend_break/stag_bear：缺省视为全 False（策略自定义信号）。
        symbol: 标的代码，仅用于结果标识。
        p: 信号参数（止损/止盈等执行口径）。
        cost: 成本参数，缺省用股票口径；转债调用方应传 BOND_COST。
        initial_cash: 初始资金（元）。
        bars_per_year: 年化折算用的每年 bar 数。
        exit_sig: 策略自定义离场信号（与 df 等长）；True 且持仓时在下一根开盘卖出。
        max_hold_bars: 最长持有根数，0=不限制；到期后下一根开盘强制离场。
        intraday_only: 仅日内持有（T+0）：14:45 后不再开仓，且持仓强制平仓不隔夜。
        trail_activate: 跟踪止盈激活阈值（浮盈比例），0=不启用。
        trail_dd: 跟踪止盈回撤阈值（自持仓期最高价回落比例），0=不启用。
        position_frac: 每根 bar 的下单资金占比（0~1，与 df 等长）。宏观模型用它把
            「建议仓位系数」落成实际下单金额；None 表示每笔满仓（旧口径不变）。
        intrabar_stop: True 时保护性止损在当前 bar 内触发成交；默认 False 保持旧策略口径。
        failure_exit_bars: 持仓达到指定 bar 数仍未反弹至成本+0.2%时，下一 bar 开盘退出；0=关闭。
    返回:
        BacktestResult（资金曲线/成交明细/绩效指标）。
    """
    if not 0 <= int(failure_exit_bars) <= 64:
        raise ValueError("failure_exit_bars需在0~64之间")
    cost = cost or CostParams()
    halts = _halt_mask(df).reset_index(drop=True)
    has_time = "datetime" in df.columns
    time_col = "datetime" if has_time else "date"
    times = df[time_col].reset_index(drop=True)
    dates = df["date"].reset_index(drop=True) if has_time else times
    opens = df["open"].reset_index(drop=True)
    closes = df["close"].reset_index(drop=True)
    lows = df["low"].reset_index(drop=True)
    highs = df["high"].reset_index(drop=True)
    # 仓位系数序列：缺省全 1.0（满仓），并由宏观模型按市况缩放；越界值夹到 [0,1]，
    # 保证不会因为异常系数出现超额下单（不加杠杆）
    frac = (position_frac.fillna(1.0).clip(0.0, 1.0).reset_index(drop=True)
            if position_frac is not None else pd.Series(1.0, index=df.index))
    # 信号列容错：策略库的自定义策略只提供 entry/exit_sig，不一定有 trend_break/stag_bear，
    # 缺失时按「不触发」处理，避免 KeyError（不改变原有调用方的行为）
    empty_sig = pd.Series(False, index=df.index)
    entry_sig = (df["entry"] if "entry" in df.columns else empty_sig).fillna(False).reset_index(drop=True)
    trend_break = (df["trend_break"] if "trend_break" in df.columns else empty_sig).fillna(False).reset_index(drop=True)
    stag_bear = (df["stag_bear"] if "stag_bear" in df.columns else empty_sig).fillna(False).reset_index(drop=True)
    # 策略自定义离场信号：缺省为空，保持旧口径不变
    custom_exit = (exit_sig.fillna(False).reset_index(drop=True)
                   if exit_sig is not None else pd.Series(False, index=df.index))

    def bar_time_of_day(i):
        """取第 i 根 bar 的时分（分钟线用 datetime，日线返回 None）。

        返回 None 表示日线：日线不存在「尾盘强平」概念。
        """
        tv = times[i]
        return tv.time() if hasattr(tv, "time") else None

    cash = initial_cash
    shares = 0
    entry_price = 0.0
    entry_time = None
    entry_date = None
    entry_cost_total = 0.0
    entry_bar_idx = -1        # 建仓所在 bar 下标（最长持有与跟踪止盈的计时锚点）
    peak_since_entry = 0.0    # 持仓期最高价（跟踪止盈锚点，用盘中 high 更贴近真实回撤）
    pending_entry = False
    pending_exit = None
    trades = []
    equity = np.empty(len(df))

    def buy_price(i):
        return opens[i] * (1 + cost.slippage)

    def sell_price(i):
        return opens[i] * (1 - cost.slippage)

    for i in range(len(df)):
        # 执行昨日信号（今日开盘）；临停 bar 不可成交，信号挂起顺延（审计 A4.5）
        if pending_entry and shares == 0 and halts[i]:
            px = buy_price(i)
            # 下单预算 = 可用资金 × 宏观仓位系数（position_frac）；不足一手的部分留在现金
            budget = cash * float(frac.iloc[i]) if i < len(frac) else cash
            lots = int(budget / (px * (1 + cost.commission)) // cost.lot_size)
            if lots > 0:
                shares = lots * cost.lot_size
                gross = shares * px
                fee = max(gross * cost.commission, cost.min_commission)
                cash -= gross + fee
                entry_price = px
                entry_time = times[i]
                entry_date = dates[i]
                entry_cost_total = gross + fee
                entry_bar_idx = i                      # 记录建仓 bar，供最长持有判定
                peak_since_entry = closes[i]           # 跟踪止盈锚点从建仓 bar 收盘起算
            pending_entry = False
        if (pending_exit and shares > 0 and halts[i]
                and (not cost.t_plus_1 or dates[i] > entry_date)):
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
            entry_bar_idx = -1          # 清仓后重置建仓锚点
            peak_since_entry = 0.0      # 清仓后重置跟踪止盈锚点
        elif pending_exit and shares > 0:
            pass  # T+1 限制，挂起到下一交易日

        # 可选保护性止损：bar内触及即执行；跳空穿越按开盘价，其他情况按止损价。
        # 默认关闭以保持既有策略结果不变；超跌反弹策略显式开启。
        if shares > 0 and intrabar_stop and lows[i] <= entry_price * (1 - p.stop_loss):
            stop_price = entry_price * (1 - p.stop_loss)
            if not halts[i]:
                # 停牌/无可交易量时只记录退出意图，下一可执行bar再成交。
                pending_exit = pending_exit or "protective_stop_pending"
            else:
                raw_fill = min(float(opens[i]), stop_price)
                px = raw_fill * (1 - cost.slippage)
                gross = shares * px
                fee = max(gross * cost.commission, cost.min_commission) + gross * cost.stamp_tax_sell
                cash += gross - fee
                pnl = gross - fee - entry_cost_total
                trades.append({"entry_time": entry_time, "exit_time": times[i],
                               "entry_price": entry_price, "exit_price": px,
                               "shares": shares, "pnl": pnl,
                               "ret": pnl / entry_cost_total, "reason": "protective_stop_intrabar"})
                shares = 0
                pending_exit = None
                entry_bar_idx = -1
                peak_since_entry = 0.0

        equity[i] = cash + shares * closes[i]

        # 当前 bar 的时分（日线为 None）：用于 T+0 尾盘强平与开仓时点限制
        hm = bar_time_of_day(i)
        # 14:45 及之后不再开新仓（T+0 规则：不持债过夜，尾盘不追）
        late_session = bool(intraday_only and hm is not None and hm >= dtime(14, 45))

        # 今日收盘生成明日信号
        if shares == 0 and entry_sig[i] and not late_session:
            pending_entry = True
        if shares > 0 and pending_exit is None:
            # 持仓期最高价（含盘中最高），跟踪止盈按真实回撤而不是收盘回撤
            peak_since_entry = max(peak_since_entry, float(highs[i]))
            # 止损/止盈按盘中触及判定（审计 A4.4）：收盘价判定会漏掉盘中砸穿止损线
            # 但收盘拉回的真实风险，回测因此系统性低估最大回撤
            if lows[i] <= entry_price * (1 - p.stop_loss):
                pending_exit = "stop_loss"
            elif p.take_profit > 0 and highs[i] >= entry_price * (1 + p.take_profit):
                pending_exit = "take_profit"
            elif (trail_activate > 0 and trail_dd > 0
                  and closes[i] >= entry_price * (1 + trail_activate)
                  and closes[i] <= peak_since_entry * (1 - trail_dd)):
                pending_exit = "trailing_stop"      # 浮盈达标后自最高价回落即落袋
            elif trend_break[i]:
                pending_exit = "trend_break"
            elif stag_bear[i]:
                pending_exit = "stag_bear"
            elif custom_exit[i]:
                pending_exit = "strategy_exit"      # 策略自定义离场（顶拐/双空头等）
            elif (failure_exit_bars > 0 and entry_bar_idx >= 0
                  and i - entry_bar_idx >= failure_exit_bars
                  and closes[i] <= entry_price * 1.002):
                pending_exit = "rebound_failure_time_stop"  # 到期仍无有效反弹，下一可执行bar退出
            elif late_session:
                pending_exit = "尾盘强平(不隔夜)"    # T+0：14:45 后一律离场
            elif max_hold_bars > 0 and entry_bar_idx >= 0 and i - entry_bar_idx >= max_hold_bars:
                pending_exit = "max_hold"           # 最长持有到期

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
    metrics = compute_metrics(eq, tdf, initial_cash, bars_per_year)
    return BacktestResult(symbol, eq, tdf, metrics)


def compute_metrics(equity: pd.Series, trades: pd.DataFrame, initial_cash: float,
                    bars_per_year: int) -> dict:
    """统一计算回测指标；回撤高水位包含初始资金，所有返回值均可 JSON 序列化。"""
    if equity is None or equity.empty:
        return {"total_return": 0.0, "annualized_return": 0.0,
                "max_drawdown": 0.0, "sharpe": 0.0, "trades": 0,
                "win_rate": 0.0, "profit_factor": None,
                "avg_trade_return": None, "expectancy": None,
                "avg_win": None, "avg_loss": None,
                "final_equity": round(float(initial_cash), 2),
                "max_drawdown_bars": 0}

    initial_cash = float(initial_cash)
    final_equity = float(equity.iloc[-1])
    total_return = final_equity / initial_cash - 1 if initial_cash > 0 else 0.0

    # 初始资金必须进入净值高水位，否则首根 bar 已经亏损时会漏算最大回撤。
    equity_with_initial = pd.concat(
        [pd.Series([initial_cash]), equity.reset_index(drop=True)], ignore_index=True
    )
    high_water = equity_with_initial.cummax()
    drawdowns = equity_with_initial / high_water - 1
    max_drawdown = float(drawdowns.min())

    bar_returns = equity.pct_change().replace([np.inf, -np.inf], np.nan).dropna()
    std = float(bar_returns.std()) if len(bar_returns) > 1 else 0.0
    sharpe = (float(bar_returns.mean() / std * np.sqrt(max(int(bars_per_year), 1)))
              if std > 0 else 0.0)
    if not np.isfinite(sharpe):
        sharpe = 0.0

    periods = max(len(equity) - 1, 1)
    if initial_cash > 0 and final_equity > 0 and bars_per_year > 0:
        annualized_return = float((final_equity / initial_cash) **
                                  (float(bars_per_year) / periods) - 1)
    else:
        annualized_return = -1.0 if final_equity <= 0 else 0.0

    n = len(trades) if trades is not None else 0
    pnl = trades["pnl"].astype(float) if n and "pnl" in trades else pd.Series(dtype=float)
    wins = pnl[pnl > 0]
    losses = pnl[pnl < 0]
    gross_win = float(wins.sum()) if len(wins) else 0.0
    gross_loss = float(-losses.sum()) if len(losses) else 0.0
    profit_factor = round(gross_win / gross_loss, 2) if gross_loss > 0 else None

    trade_returns = (trades["ret"].astype(float).replace([np.inf, -np.inf], np.nan).dropna()
                     if n and "ret" in trades else pd.Series(dtype=float))
    avg_trade_return = float(trade_returns.mean()) if len(trade_returns) else None
    expectancy = float(pnl.mean()) if len(pnl) else None
    avg_win = float(wins.mean()) if len(wins) else None
    avg_loss = float(losses.mean()) if len(losses) else None

    # 最大回撤持续时间按 bar 计，包含初始资金锚点。
    trough_idx = int(drawdowns.to_numpy().argmin())
    peak_idx = int(high_water.iloc[:trough_idx + 1].reset_index(drop=True).to_numpy().argmax())
    max_drawdown_bars = max(0, trough_idx - peak_idx)

    return {
        "total_return": round(float(total_return), 4),
        "annualized_return": round(float(annualized_return), 4),
        "max_drawdown": round(max_drawdown, 4),
        "max_drawdown_bars": max_drawdown_bars,
        "sharpe": round(sharpe, 2),
        "trades": int(n),
        "win_rate": round(float((pnl > 0).mean()), 4) if len(pnl) else 0.0,
        "profit_factor": profit_factor,
        "avg_trade_return": (round(avg_trade_return, 4)
                             if avg_trade_return is not None else None),
        "expectancy": round(expectancy, 2) if expectancy is not None else None,
        "avg_win": round(avg_win, 2) if avg_win is not None else None,
        "avg_loss": round(avg_loss, 2) if avg_loss is not None else None,
        "gross_profit": round(gross_win, 2),
        "gross_loss": round(gross_loss, 2),
        "final_equity": round(final_equity, 2),
    }
