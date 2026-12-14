# -*- coding: utf-8 -*-
"""策略库（strategy lab）：把研究文档里验证过的规律整理成统一、可回测、可调参的策略。

设计依据（三份研究文档的核心结论，见 docs/）：
  1. docs/五规律研究.md：5 分钟尺度接近随机游走（基线胜率 45.9%），MACD 红区首根、
     MA 金叉、多指标共振、突破/破位都没有正期望 —— **技术指标是状态描述器，不是预测器**；
     因此本模块不收录任何「单指标金叉」类策略，只收结构性条件组合。
  2. docs/波动规律研究.md：真正有效的是结构性信息 —— 日线放量突破 20 日前高次日
     +1.11%/胜率 64%（缩量 -1.99%/25%）、15 分钟天量上影下一根回调 59%（p=0.047）、
     转债由正股主导（相关中位 0.690）。
  3. docs/T0策略研究.md：5 分钟追涨负期望（-0.165%/39.2%），逆势拉升尾部肥 → 只在
     底部拐点介入 + 大盘/正股确认；卖出按拐点而不是固定百分比。

统一口径（避免「双引擎」）：
  - 所有可交易策略都走 backtest.run_backtest 同一执行引擎（含临停建模、T+1/滑点、
    下一根开盘成交），只是入场/离场信号由本模块生成；
  - 事件类策略（天量上影、市况分类）不产生交易，只做统计验证，用来回答「这条规律
    在当前数据上还成不成立」，避免把已被证伪的规律当成买入信号。
"""
import itertools
import json
import math
from dataclasses import dataclass, replace
from datetime import datetime

import numpy as np
import pandas as pd
from scipy import stats

from . import store
from .backtest import compute_metrics, run_backtest
from .config import BOND_COST, BOND_DAILY_PARAMS, BOND_MINUTE_PARAMS
from .indicators import kdj, macd
from .log import get_logger
from .signals import build_signals

# 模块日志器：info 记录运行/优化结果，debug 记录逐参数明细，error 记录异常
log = get_logger("strategy_lab")


@dataclass(frozen=True)
class ParamSpec:
    """单个可调参数的元信息（前端据此渲染输入框与候选值）。

    属性:
        values: 候选值元组（自动优化时的网格来源，默认值必须在其中）。
        default: 默认值（= 研究文档口径）。
        label: 中文说明，直接展示给前端。
    """
    values: tuple
    default: object
    label: str


@dataclass(frozen=True)
class StrategySpec:
    """一条策略的完整定义（注册表元素）。

    属性:
        key: 策略唯一标识（API 与前端使用）。
        name: 中文名称。
        timeframe: 数据周期："daily" 或 "1"/"5"/"15" 等分钟周期。
        kind: "trade"=可回测交易；"event"=只做事件统计验证，不产生交易。
        evidence: 研究文档里的证据（原文口径），用于在前端解释「为什么信这条」。
        description: 规则中文说明。
        params: 参数名 -> ParamSpec。
        min_trades: 过拟合护栏：训练集最小成交笔数，低于此值不参与择优。
        intraday_only: 是否仅日内持有（T+0，14:45 强制平仓）。
        optimizable: 是否支持自动优化（市况分类这类描述性验证不支持）。
        needs_macro: 是否需要宏观状态序列（宏观决定「能不能做、做多少」）。
            为 True 时调用方必须在 ctx 里注入 "macro"（macro.macro_history()）；
            缺失时策略自动降级为「不做宏观过滤」，避免因数据缺失直接不可用。
    """
    key: str
    name: str
    timeframe: str
    kind: str
    evidence: str
    description: str
    params: dict
    min_trades: int = 5
    intraday_only: bool = False
    optimizable: bool = True
    needs_macro: bool = False

    def defaults(self) -> dict:
        """返回策略默认参数（= 研究文档口径），供验证与「当前参数」列使用。

        返回:
            {参数名: 默认值}。
        """
        return {k: v.default for k, v in self.params.items()}


# ---------------- 通用指标辅助 ----------------

def _vol_ratio(volume: pd.Series, window: int = 30) -> pd.Series:
    """量比：当前 bar 成交量 / 过去 window 根均量（不含当前根，避免自我参照）。

    参数:
        volume: 成交量序列。
        window: 均量窗口根数。
    返回:
        与输入等长的量比序列（均量不足时为 NaN）。
    """
    avg = volume.shift(1).rolling(window, min_periods=5).mean()
    return volume / avg.replace(0, np.nan)


def _vwap(df: pd.DataFrame) -> pd.Series:
    """分时均价（VWAP）：按交易日累计成交额 / 累计成交量。

    参数:
        df: 含 close/volume；分钟线还需 date 列（用于按日重置累计）。
    返回:
        与 df 等长的 VWAP 序列；无量能时退化为收盘价。
    """
    amount = df["close"] * df["volume"].clip(lower=0)
    if "date" in df.columns:
        cum_amt = amount.groupby(df["date"]).cumsum()
        cum_vol = df["volume"].clip(lower=0).groupby(df["date"]).cumsum()
    else:
        cum_amt, cum_vol = amount.cumsum(), df["volume"].clip(lower=0).cumsum()
    return (cum_amt / cum_vol.replace(0, np.nan)).fillna(df["close"])


def _session_flag(df: pd.DataFrame, hour: int = 14, minute: int = 45) -> pd.Series:
    """开仓时点闸门：分钟线在指定时刻后不允许开新仓（T+0 不隔夜）；日线恒 True。

    参数:
        df: K线表。
        hour/minute: 尾盘禁开仓时刻（默认 14:45，与 t0.py 口径一致）。
    返回:
        布尔序列，True 表示该 bar 允许开仓。
    """
    if "datetime" not in df.columns:
        return pd.Series(True, index=df.index)
    cutoff = pd.Timestamp(f"2000-01-01 {hour:02d}:{minute:02d}:00").time()
    return pd.Series(df["datetime"].dt.time < cutoff, index=df.index)


def _align_macd_state(other: pd.DataFrame | None, target: pd.DataFrame):
    """把关联标的（大盘/正股）的 MACD 多空状态按时间对齐到目标 bar。

    参数:
        other: 关联标的同周期 K线（需含 close 与时间列）；None/空表示数据缺失。
        target: 目标转债 K线，用于提供时间轴。
    返回:
        (bull, bear) 两个布尔序列；数据缺失时均返回 None（调用方按「不确认」处理）。
    """
    if other is None or len(other) == 0:
        return None, None
    m = macd(other["close"])
    bull = (m["dif"] > m["dea"]).reset_index(drop=True)
    bear = (m["dif"] < m["dea"]).reset_index(drop=True)
    # 关联数据的时间列：分钟线是 datetime，日线是 date
    other_key = "datetime" if "datetime" in other.columns else "date"
    target_key = "datetime" if "datetime" in target.columns else "date"
    idx = pd.to_datetime(other[other_key]).values
    mapped_bull = pd.Series(bull.values, index=idx)
    mapped_bear = pd.Series(bear.values, index=idx)
    t = pd.to_datetime(target[target_key])
    # eq(True)：目标缺失的时间戳映射为 NaN，按「无信号」处理（同时避免 fillna 降级告警）
    return t.map(mapped_bull).eq(True), t.map(mapped_bear).eq(True)


def _event_row(name: str, mask: pd.Series, forward: pd.Series) -> dict:
    """把一组事件样本汇总成一行统计（事件研究口径）。

    参数:
        name: 分组名称（如「天量上影阳线」「震荡」）。
        mask: 事件掩码（True=该 bar 属于本组）。
        forward: 前向收益序列（与 mask 等长）。
    返回:
        {name, n, mean_next, win_rate, down_prob, samples}；samples 供跨标的池化 t 检验。
    """
    vals = forward[mask.reindex(forward.index).fillna(False)].dropna()
    n = int(len(vals))
    if n == 0:
        return {"name": name, "n": 0, "mean_next": None, "win_rate": None,
                "down_prob": None, "samples": np.array([])}
    return {"name": name, "n": n,
            "mean_next": round(float(vals.mean()), 5),
            "win_rate": round(float((vals > 0).mean()), 4),
            "down_prob": round(float((vals < 0).mean()), 4),
            "samples": vals.to_numpy(dtype=float)}


# ---------------- 宏观状态对齐（宏观 → 微观的桥） ----------------

def _macro_series(macro_df, df: pd.DataFrame) -> dict:
    """把宏观逐日状态按交易日对齐到每一根 bar（严格因果，无未来函数）。

    宏观只按「日」更新（收盘后才可知）：日线信号在收盘形成，可使用当日状态；
    分钟策略必须滞后一交易日，避免盘中偷看当日指数收盘数据。

    参数:
        macro_df: macro.macro_history() 的结果；None/空表示宏观数据不可用。
        df: 目标K线（含 date，或仅含 datetime）。
    返回:
        dict，键为 risk_on/risk_off/vol_high/vol_extreme/vol_break（布尔 Series）、
        vol_pct、position_mult、available；缺少任一关键字段时 available=False、仓位为0，
        宏观依赖策略禁止新开仓，不把未知风险降级成中性满仓。
    """
    # 目标 bar 的交易日：分钟线含 date 列时直接取日，否则从 datetime 归一
    if "date" in df.columns:
        bar_dates = pd.to_datetime(df["date"]).dt.normalize()
    else:
        bar_dates = pd.to_datetime(df["datetime"]).dt.normalize()
    defaults = {"risk_on": False, "risk_off": False, "vol_high": False,
                "vol_extreme": False, "vol_break": False}
    # 缺失宏观数据不能默认中性/满仓；分钟策略只能使用前一交易日收盘后已知的宏观值。
    if macro_df is None or len(macro_df) == 0 or "date" not in getattr(macro_df, "columns", []):
        out = {k: pd.Series(v, index=df.index) for k, v in defaults.items()}
        out["vol_pct"] = pd.Series(np.nan, index=df.index)
        out["position_mult"] = pd.Series(0.0, index=df.index)
        out["available"] = pd.Series(False, index=df.index)
        return out
    m = macro_df.copy()
    m["date"] = pd.to_datetime(m["date"]).dt.normalize()
    m = m.drop_duplicates("date").set_index("date").sort_index()
    if "datetime" in df.columns:
        # 当日宏观快照含当日指数收盘/波动，盘中不可提前获知；按实际交易日历补齐后滞后一交易日。
        # 补齐 bar 日期可确保最后一个宏观快照也能被下一交易日使用；缺失日仍保持不可用。
        calendar = pd.DatetimeIndex(sorted(pd.to_datetime(bar_dates).dropna().unique()))
        m = m.reindex(m.index.union(calendar)).sort_index().shift(1)
    required = ("risk_on", "risk_off", "vol_extreme", "vol_break", "vol_pct", "position_mult")
    if all(col in m.columns for col in required):
        available = pd.Series(True, index=df.index)
        for col in required:
            available &= bar_dates.map(m[col]).notna()
    else:
        available = pd.Series(False, index=df.index)
    out = {}
    for col, default in defaults.items():
        out[col] = bar_dates.map(m[col]).eq(True) if col in m.columns else pd.Series(default, index=df.index)
    out["vol_pct"] = (pd.to_numeric(bar_dates.map(m["vol_pct"]), errors="coerce")
                      if "vol_pct" in m.columns else pd.Series(np.nan, index=df.index))
    out["position_mult"] = (pd.to_numeric(bar_dates.map(m["position_mult"]), errors="coerce")
                            .fillna(0.0).clip(0.0, 1.0)
                            if "position_mult" in m.columns else pd.Series(0.0, index=df.index))
    out["available"] = available.fillna(False).astype(bool)
    return out


# ---------------- 策略构建器 ----------------
# 每个构建器签名统一为 (df, params, ctx) -> dict：
#   trade 类返回 {"entry": Series, "exit_sig": Series}
#   event 类返回 {"rows": [事件统计行], "note": 口径说明}

def _build_daily_breakout(df: pd.DataFrame, params: dict, ctx: dict | None) -> dict:
    """日线放量突破前高（波动规律研究 Q2 唯一的日线级正期望）。

    规则:
        入场：收盘价站上前 N 日最高价，且成交量 >= 前 N 日均量 × 放量倍数；
        离场：跌破前 M 日最低价（结构破坏）、固定止损、或最长持有到期。
    参数: breakout_window / vol_mult / exit_low_window。
    """
    window = int(params["breakout_window"])          # 前高参照窗口（日）
    vol_mult = float(params["vol_mult"])            # 放量倍数
    exit_low = int(params["exit_low_window"])       # 跌破前低窗口（日）
    prior_high = df["high"].rolling(window, min_periods=window).max().shift(1)
    avg_vol = df["volume"].rolling(window, min_periods=window).mean().shift(1)
    entry = (df["close"] > prior_high) & (df["volume"] >= vol_mult * avg_vol)
    prior_low = df["low"].rolling(exit_low, min_periods=2).min().shift(1)
    exit_sig = df["close"] < prior_low
    # 日线信号在收盘后确认，可使用当日宏观快照；risk_off/极端波动/指数破位时关闭新开仓。
    ctx = ctx or {}
    mac = _macro_series(ctx.get("macro"), df)
    # 日线突破必须有正股趋势确认：正股收盘站上 MA20 且 MA20 向上；不把转债自身放量当作孤立买点。
    stock_df = ctx.get("stock_min")
    if stock_df is None or stock_df.empty:
        stock_confirm = pd.Series(False, index=df.index)
    else:
        stock_key = "datetime" if "datetime" in stock_df.columns else "date"
        target_key = "datetime" if "datetime" in df.columns else "date"
        stock_dates = pd.to_datetime(stock_df[stock_key])
        stock_close = pd.to_numeric(stock_df["close"], errors="coerce")
        stock_ma20 = stock_close.rolling(20, min_periods=20).mean()
        stock_trend = (stock_close > stock_ma20) & (stock_ma20 > stock_ma20.shift(3))
        stock_state = pd.Series(stock_trend.fillna(False).to_numpy(), index=stock_dates)
        target_dates = pd.to_datetime(df[target_key])
        stock_confirm = target_dates.map(stock_state).eq(True)
    entry = (entry & stock_confirm & mac["available"] & ~mac["risk_off"]
             & ~mac["vol_extreme"] & ~mac["vol_break"])
    exit_sig = exit_sig | mac["risk_off"] | mac["vol_break"]
    return {"entry": entry.fillna(False), "exit_sig": exit_sig.fillna(False),
            "position_frac": mac["position_mult"]}


def _build_swing_low(df: pd.DataFrame, params: dict, ctx: dict | None) -> dict:
    """波段低点指纹（T0策略研究/五规律研究指向的「结构 + 位置」买点）。

    规则:
        入场：J < j_buy（超卖状态）+ 价 < 分时均价（位置在成本下方）
              + 量能枯竭（量比 < vol_ratio_max）+ MACD 柱止跌回升
              + 近 20 根回撤达到 drop20（过滤没有空间的假波段）；
        离场：J > j_exit（超买）、跌破分时均价（结构破坏）、或跟踪止盈（引擎实现）。
    参数: j_buy / j_exit / vol_ratio_max / drop20 / trail_activate / trail_dd。
    """
    m = macd(df["close"])                       # MACD（柱止跌判定）
    k = kdj(df)                                 # KDJ（超卖/超买状态）
    vol_ratio = _vol_ratio(df["volume"])        # 量比（地量判定）
    vwap = _vwap(df)                            # 分时均价（位置判定）
    # 近 20 根高点回撤：只抓有足够空间的波段（费用 0.05%/轮，太小空间被吃掉）
    drop20 = df["close"] / df["close"].rolling(20, min_periods=5).max() - 1
    entry = ((k["j"] < float(params["j_buy"]))
             & (df["close"] < vwap)
             & (vol_ratio < float(params["vol_ratio_max"]))
             & (m["hist"] > m["hist"].shift(1))
             & (drop20 <= float(params["drop20"]))
             & mac["available"]
             & _session_flag(df))
    # 跌破分时均价必须是「下穿事件」，否则入场当根就满足离场条件（价本来就在 VWAP 下方）
    vwap_break = (df["close"] < vwap) & (df["close"].shift(1) >= vwap.shift(1))
    exit_sig = (k["j"] > float(params["j_exit"])) | vwap_break
    # 宏观闸门：波动极端(≥90 分位)或上证跌破 20 日支撑时禁止低吸，持仓遇系统性风险直接离场
    mac = _macro_series((ctx or {}).get("macro"), df)
    entry = entry & ~mac["vol_extreme"] & ~mac["vol_break"] & mac["available"]
    exit_sig = exit_sig | mac["vol_break"]
    return {"entry": entry.fillna(False), "exit_sig": exit_sig.fillna(False),
            "position_frac": mac["position_mult"]}


def _build_t0_turn(df: pd.DataFrame, params: dict, ctx: dict | None) -> dict:
    """T+0 拐点（t0.py 的盘中信号，回测层复现）。

    规则:
        入场：1/5 分钟底部拐点（MACD柱谷底翻转 + KDJ低位金叉 + RSI回升）
              + 量比 >= vol_ratio + 大盘或正股 MACD 多头（排除逆势拉升的肥尾）；
        离场：顶拐、大盘与正股 MACD 双空头、跌破分时均价且三连阴（尾盘强平由引擎执行）。
    参数: vol_ratio。
    """
    ctx = ctx or {}
    # 拐点信号复用 signals.build_signals：大盘分钟动量过滤在同周期上生效
    sig = build_signals(df, BOND_MINUTE_PARAMS, None, None,
                        market_mode="off", index_min_df=ctx.get("index_min"))
    vol_ok = _vol_ratio(df["volume"]) >= float(params["vol_ratio"])
    idx_bull, idx_bear = _align_macd_state(ctx.get("index_min"), df)
    stk_bull, stk_bear = _align_macd_state(ctx.get("stock_min"), df)
    bulls = [s for s in (idx_bull, stk_bull) if s is not None]
    bears = [s for s in (idx_bear, stk_bear) if s is not None]
    if bulls:
        confirm = bulls[0].copy()
        for s in bulls[1:]:
            confirm = confirm | s
    else:
        # 研究规则要求大盘或正股至少一个确认；两者都缺失不能把“未知”当作多头确认。
        confirm = pd.Series(False, index=df.index)
    if bears:
        both_bear = bears[0].copy()
        for s in bears[1:]:
            both_bear = both_bear & s
    else:
        both_bear = pd.Series(False, index=df.index)
    entry = sig["turn_up"].fillna(False) & vol_ok.fillna(False) & confirm.fillna(False)
    # 三连阴 + 跌破分时均价：分时结构走坏的离场条件
    three_down = ((df["close"] < df["open"])
                  & (df["close"].shift(1) < df["open"].shift(1))
                  & (df["close"].shift(2) < df["open"].shift(2)))
    vwap = _vwap(df)
    exit_sig = (sig["turn_dn"].fillna(False) | both_bear
                | ((df["close"] < vwap) & three_down.fillna(False)))
    # 宏观闸门（T0策略研究：波动高位逆势拉升尾部最肥）：波动极端或大盘破位时不开新仓，
    # 持仓遇到系统性风险立即离场；仓位按宏观系数缩放
    mac = _macro_series((ctx or {}).get("macro"), df)
    entry = entry & ~mac["vol_extreme"] & ~mac["vol_break"]
    exit_sig = exit_sig | mac["vol_break"] | mac["vol_extreme"]
    return {"entry": entry.fillna(False), "exit_sig": exit_sig.fillna(False),
            "position_frac": mac["position_mult"]}


def _build_macro_hold(df: pd.DataFrame, params: dict, ctx: dict | None) -> dict:
    """宏观择时持有（宏观模型负责「能不能做、做多少」，个股结构负责「买哪只」）。

    经济学逻辑:
        转债跟随正股、正股跟随大盘，因此「贝塔闸门」应当先于个股信号：
        只有在趋势向上（risk_on）且波动不极端时才持有，风险偏好转向（risk_off）
        或波动进入极端区（尾部风险）就撤出。这条策略是「选股 + 择时」在组合层的表达。

    规则:
        入场：宏观 risk_on（双指数趋势分 >=3）且波动分位 < vol_cap
              + 收盘价站上 ma_window 日均线（个股结构确认）；
        离场：宏观 risk_off / 波动分位 >= vol_exit / 上证跌破 20 日支撑 / 跌破 60 日均线。
        仓位：按宏观 position_mult 缩放（0.25/0.4/0.6/1.0）。
    参数: vol_cap / vol_exit / ma_window / stop_loss / max_hold_bars。
    """
    mac = _macro_series((ctx or {}).get("macro"), df)
    ma = df["close"].rolling(int(params["ma_window"]), min_periods=5).mean()
    ma60 = df["close"].rolling(60, min_periods=20).mean()
    entry = (mac["available"]
             & mac["risk_on"]
             & (mac["vol_pct"] < float(params["vol_cap"]))
             & (df["close"] > ma))
    exit_sig = (mac["risk_off"]
                | (mac["vol_pct"] >= float(params["vol_exit"]))
                | mac["vol_break"]
                | (df["close"] < ma60))
    return {"entry": entry.fillna(False), "exit_sig": exit_sig.fillna(False),
            "position_frac": mac["position_mult"]}


def _build_vwap_reversion(df: pd.DataFrame, params: dict, ctx: dict | None) -> dict:
    """微观日内低吸（VWAP 均值回复）+ 宏观波动约束（当日交易主力模型）。

    经济学逻辑:
        日内价格围绕成交均价（VWAP）做均值回复，偏离越远回归概率越高；
        「追涨」在 5 分钟尺度是负期望（T0策略研究 -0.165%/胜率 39.2%），
        但在价格显著低于 VWAP 且 KDJ 超卖时低吸，再回到 VWAP 即离场，
        赚的是「流动性冲击的补偿」而不是「趋势延续的幻觉」。

    规则:
        入场：价相对 VWAP 的偏离 <= -k_sigma × σ（σ=当日偏离标准差）+ J < j_buy
              + 未到 14:45；宏观波动极端(≥90 分位)或上证破位时禁止开仓；
        离场：价格回到 VWAP 上方 / J > j_exit / 宏观破位 / 止损 / 最长持有。
        仓位：按宏观 position_mult 缩放。
    参数: k_sigma / j_buy / j_exit / stop_loss / max_hold_bars。
    """
    vwap = _vwap(df)
    dev = (df["close"] / vwap - 1).fillna(0.0)          # 相对分时均价的偏离度
    if "date" in df.columns:
        # 当日内的偏离标准差：只用当日已完成 bar 的扩展窗口，避免跨日混算
        sigma = dev.groupby(df["date"]).transform(
            lambda s: s.expanding(min_periods=6).std())
    else:
        sigma = dev.rolling(30, min_periods=6).std()
    sigma = sigma.fillna(0.0).clip(lower=0.0005)        # 下限 0.05%，防止标准差为 0 时条件失效
    k = kdj(df)
    mac = _macro_series((ctx or {}).get("macro"), df)
    entry = ((dev <= -float(params["k_sigma"]) * sigma)
             & (k["j"] < float(params["j_buy"]))
             & ~mac["vol_extreme"]
             & ~mac["vol_break"]
             & mac["available"]
             & _session_flag(df))
    exit_sig = ((df["close"] >= vwap)
                | (k["j"] > float(params["j_exit"]))
                | mac["vol_break"])
    return {"entry": entry.fillna(False), "exit_sig": exit_sig.fillna(False),
            "position_frac": mac["position_mult"]}


def _event_shadow(df: pd.DataFrame, params: dict, ctx: dict | None) -> dict:
    """15 分钟天量上影事件验证（波动规律研究 Q5：下一根回调概率 59%，p=0.047）。

    规则: 天量阳线（量 >= vol_mult × 20 根均量）且上影占比 >= shadow_ratio，
          统计下一根 bar 的收益分布；同时给出「天量光头」对照组。
    参数: vol_mult / shadow_ratio。
    说明: 该策略只做验证（不产生交易），结论用于「盘中止盈/不追高」。
    """
    vol_ma = df["volume"].shift(1).rolling(20, min_periods=5).mean()
    tianliang = df["volume"] >= float(params["vol_mult"]) * vol_ma
    upper = df["high"] - df[["open", "close"]].max(axis=1)          # 上影线长度
    rng = (df["high"] - df["low"]).replace(0, np.nan)                # 当根振幅
    shadow = (upper / rng).fillna(0.0)                               # 上影占振幅比例
    bull = df["close"] > df["open"]                                  # 阳线
    forward = df["close"].shift(-1) / df["close"] - 1                # 下一根收益
    long_shadow = tianliang.fillna(False) & bull & (shadow >= float(params["shadow_ratio"]))
    bare = tianliang.fillna(False) & bull & (shadow < float(params["shadow_ratio"]))
    rows = [_event_row("天量上影阳线", long_shadow, forward),
            _event_row("天量光头阳线", bare, forward)]
    return {"rows": rows, "note": "事件类：统计下一根 15 分钟收益，回调概率越高说明越应止盈/不追高"}


def _event_regime(df: pd.DataFrame, params: dict, ctx: dict | None) -> dict:
    """市况分类验证：震荡 / 单边 / 阴跌 三种市况下的前向收益差异。

    分类只用「前一交易日」信息（无未来函数）：
        前一日跌幅 <= -0.5% → 阴跌；前一日 |涨跌| >= trend_pct → 单边；其余 → 震荡。
    参数: trend_pct / fwd_bars。
    说明: 该策略只做验证，用于回答「策略应该在什么市况下运行」。
    """
    if "date" not in df.columns:
        return {"rows": [], "note": "市况分类需要日线/分钟线日期列，当前数据缺失"}
    daily_close = df.groupby("date")["close"].last()
    daily_ret = daily_close.pct_change()
    prev_ret = daily_ret.shift(1)                     # 前一交易日收益（当日开盘即可知）
    trend_pct = float(params["trend_pct"])            # 单边市况阈值
    regime = pd.Series(
        np.where(prev_ret <= -0.005, "阴跌",
                 np.where(prev_ret.abs() >= trend_pct, "单边", "震荡")),
        index=daily_close.index)
    bar_regime = df["date"].map(regime)
    fwd_bars = int(params["fwd_bars"])                # 前向观察根数
    forward = df["close"].shift(-fwd_bars) / df["close"] - 1
    rows = [_event_row(name, bar_regime == name, forward) for name in ("震荡", "单边", "阴跌")]
    return {"rows": rows, "note": f"按前一交易日判定当日市况，统计之后 {fwd_bars} 根 bar 的前向收益"}


# ---------------- 策略注册表 ----------------
# 每条策略都注明证据来源：只有文档里被统计验证过的规律才进入可交易策略；
# 被证伪的单指标/共振规律不收录（避免用「看起来合理」的规则污染回测）。
STRATEGIES: dict[str, StrategySpec] = {
    "daily_vol_breakout": StrategySpec(
        key="daily_vol_breakout",
        name="日线放量破前高",
        timeframe="daily",
        kind="trade",
        evidence="波动规律研究 Q2：放量突破 20 日前高 → 次日 +1.11%/胜率 64%；缩量突破 -1.99%/25%。正股 MA20 趋势确认是额外风险过滤，需扩样复验",
        description="收盘站上前 N 日最高且成交量≥N 日均量×倍数时次日开盘买入；"
                    "跌破前低/止损/最长持有离场。量能是突破有效性的核心判别。",
        params={
            "breakout_window": ParamSpec((10, 20, 30), 20, "前高窗口（日）"),
            "vol_mult": ParamSpec((1.2, 1.5, 1.8, 2.2), 1.5, "放量倍数"),
            "exit_low_window": ParamSpec((5, 10, 15), 10, "跌破前低窗口（日）"),
            "stop_loss": ParamSpec((0.02, 0.03, 0.05), 0.03, "止损比例"),
            "max_hold_bars": ParamSpec((3, 5, 10), 5, "最长持有（日）"),
        },
        min_trades=5,
        needs_macro=True,
    ),
    "macro_regime_hold": StrategySpec(
        key="macro_regime_hold",
        name="宏观择时持有（贝塔闸门）",
        timeframe="daily",
        kind="trade",
        evidence="波动规律研究：正股主导转债（相关中位 0.690），市况决定胜负；"
                 "T0策略研究：大盘走坏时个股信号胜率系统性下降",
        description="宏观风险偏好向上（双指数趋势分≥3）且波动分位低于阈值、个股站上均线时持有；"
                    "风险偏好转向、波动进入极端区或上证跌破 20 日支撑时离场。"
                    "仓位按宏观系数缩放（0.25~1.0），不加杠杆。",
        params={
            "vol_cap": ParamSpec((60, 70, 80, 90), 80, "入场波动分位上限"),
            "vol_exit": ParamSpec((85, 90, 95), 90, "离场波动分位下限"),
            "ma_window": ParamSpec((10, 20, 30), 20, "个股均线窗口（日）"),
            "stop_loss": ParamSpec((0.03, 0.05, 0.08), 0.05, "止损比例"),
            "max_hold_bars": ParamSpec((0, 20, 40), 0, "最长持有（日，0=不限）"),
        },
        min_trades=5,
        needs_macro=True,
    ),
    "swing_low": StrategySpec(
        key="swing_low",
        name="波段低点指纹（T+0）",
        timeframe="5",
        kind="trade",
        evidence="五规律研究：低点指纹 J<40+价<VWAP+地量在震荡段 4 连胜；"
                 "低点结构比指标共振有效",
        description="J 超卖 + 价在分时均价下方 + 地量 + MACD 柱止跌 + 近 20 根回撤达标时买入；"
                    "J 超买/下穿分时均价/跟踪止盈离场，尾盘强平不隔夜。",
        params={
            "j_buy": ParamSpec((30, 40, 50), 40, "买入 J 上限（超卖）"),
            "j_exit": ParamSpec((70, 75, 85), 75, "卖出 J 下限（超买）"),
            "vol_ratio_max": ParamSpec((0.8, 1.0, 1.2), 1.0, "地量量比上限"),
            "drop20": ParamSpec((-0.003, -0.005, -0.010), -0.005, "近 20 根回撤阈值"),
            "stop_loss": ParamSpec((0.015, 0.02, 0.03), 0.02, "止损比例"),
            "trail_activate": ParamSpec((0.003, 0.004, 0.006), 0.004, "跟踪止盈激活浮盈"),
            "trail_dd": ParamSpec((0.003, 0.0035, 0.005), 0.0035, "跟踪止盈回撤"),
        },
        min_trades=8,
        intraday_only=True,
        needs_macro=True,
    ),
    "t0_turn": StrategySpec(
        key="t0_turn",
        name="T+0 底部拐点（大盘/正股确认）",
        timeframe="5",
        kind="trade",
        evidence="T0策略研究：5 分钟追涨 -0.165%/39.2%；拐点+大盘/正股 MACD 确认才正期望",
        description="底部拐点（MACD柱谷底翻转+KDJ低位金叉+RSI回升）+ 量比≥阈值 + "
                    "大盘或正股 MACD 多头确认；顶拐/双空头/跌破分时均价三连阴离场，尾盘强平。",
        params={
            "vol_ratio": ParamSpec((1.5, 2.0, 2.5), 2.0, "量比阈值"),
            "stop_loss": ParamSpec((0.015, 0.02, 0.03), 0.02, "止损比例"),
        },
        min_trades=8,
        intraday_only=True,
        needs_macro=True,
    ),
    "micro_vwap_reversion": StrategySpec(
        key="micro_vwap_reversion",
        name="微观 VWAP 低吸（当日交易）",
        timeframe="5",
        kind="trade",
        evidence="T0策略研究：5 分钟追涨负期望（-0.165%/39.2%），逆势拉升尾部最肥；"
                 "只有「位置在成本下方」的低吸才有正期望",
        description="价格低于分时均价 k_sigma 倍标准差且 KDJ 超卖时低吸，回到分时均价或 J 超买离场；"
                    "宏观波动极端（≥90 分位）或上证跌破 20 日支撑时禁止开仓，"
                    "仓位按宏观系数缩放，尾盘强平不隔夜。",
        params={
            "k_sigma": ParamSpec((1.0, 1.5, 2.0, 2.5), 1.5, "偏离分时均价的 σ 倍数"),
            "j_buy": ParamSpec((20, 30, 40), 30, "买入 J 上限（超卖）"),
            "j_exit": ParamSpec((60, 70, 80), 70, "卖出 J 下限（超买）"),
            "stop_loss": ParamSpec((0.01, 0.015, 0.02), 0.015, "止损比例"),
            "max_hold_bars": ParamSpec((3, 6, 12), 6, "最长持有（分钟 bar）"),
        },
        min_trades=8,
        intraday_only=True,
        needs_macro=True,
    ),
    "shadow_shrink": StrategySpec(
        key="shadow_shrink",
        name="15 分钟天量上影（验证）",
        timeframe="15",
        kind="event",
        evidence="波动规律研究 Q5：天量阳线上影≥40% → 下一根回调 59%（t=-1.99 p=0.047）；光头仅 50%",
        description="事件类验证：统计天量上影阳线之后下一根 15 分钟 bar 的收益与回调概率，"
                    "用于盘中止盈/不追高的依据（不产生交易）。",
        params={
            "vol_mult": ParamSpec((2.0, 3.0, 5.0), 3.0, "天量倍数"),
            "shadow_ratio": ParamSpec((0.3, 0.4, 0.5), 0.4, "上影占振幅比例"),
        },
        min_trades=0,
    ),
    "market_regime": StrategySpec(
        key="market_regime",
        name="市况分类（验证）",
        timeframe="5",
        kind="event",
        evidence="五规律研究/波动规律研究：市况（震荡/单边/阴跌）决定策略是否适用，"
                 "比信号本身重要",
        description="事件类验证：按前一交易日收益把当日分为震荡/单边/阴跌，统计各市况下"
                    "前向收益差异，用于决定策略在哪些市况下启用（不产生交易）。",
        params={
            "trend_pct": ParamSpec((0.008, 0.010, 0.015), 0.010, "单边市况阈值"),
            "fwd_bars": ParamSpec((3, 6, 12), 6, "前向观察根数"),
        },
        min_trades=0,
        optimizable=False,
    ),
}

# 各周期每年的 bar 数（年化换算口径，与 server/helpers.py 的 BARS_PER_YEAR_MIN 保持一致）
_BARS_PER_YEAR = {"daily": 252, "weekly": 52, "1": 240 * 252, "5": 48 * 252,
                  "15": 16 * 252, "30": 8 * 252, "60": 4 * 252}


# ---------------- 执行与汇总 ----------------

def _signal_params(spec: StrategySpec, params: dict):
    """把策略参数映射为执行引擎需要的 SignalParams（只取执行相关字段）。

    参数:
        spec: 策略定义（决定使用日线还是分钟基线参数）。
        params: 当前参数（可含 stop_loss / take_profit）。
    返回:
        SignalParams 实例（dataclasses.replace 生成，不修改全局基线）。
    """
    base = BOND_DAILY_PARAMS if spec.timeframe == "daily" else BOND_MINUTE_PARAMS
    return replace(base,
                   stop_loss=float(params.get("stop_loss", base.stop_loss)),
                   take_profit=float(params.get("take_profit", 0.0)))


def _run_slice(spec: StrategySpec, df: pd.DataFrame, exit_sig: pd.Series,
               params: dict, cash: float, cost, position_frac: pd.Series | None = None):
    """在给定数据切片上执行一次回测（策略库内部统一入口）。

    参数:
        spec: 策略定义。
        df: 已带 entry 列的 K线切片（索引已重置）。
        exit_sig: 与 df 等长的自定义离场信号。
        params: 策略参数。
        cash: 本切片分配的资金。
        cost: 成本参数。
        position_frac: 仓位系数序列（宏观 position_mult），None=满仓。
    返回:
        BacktestResult。
    """
    return run_backtest(
        df, spec.key, _signal_params(spec, params), cost=cost,
        initial_cash=cash, bars_per_year=_BARS_PER_YEAR.get(spec.timeframe, 252),
        exit_sig=exit_sig,
        max_hold_bars=int(params.get("max_hold_bars", 0)),
        intraday_only=spec.intraday_only,
        trail_activate=float(params.get("trail_activate", 0.0)),
        trail_dd=float(params.get("trail_dd", 0.0)),
        position_frac=position_frac,
    )


def _equity_payload(eq: pd.Series, max_points: int = 400) -> dict:
    """把资金曲线压缩为前端可用的 {times, values}（最多 max_points 个采样点）。"""
    step = max(1, len(eq) // max_points)
    sample = eq.iloc[::step]
    return {"times": [str(t) for t in sample.index],
            "values": [round(float(v), 2) for v in sample.values]}


def _trades_payload(tdf: pd.DataFrame) -> list[dict]:
    """成交明细转 JSON 友好结构（时间转字符串、数值保留 4 位）。"""
    if tdf is None or tdf.empty:
        return []
    out = tdf.copy()
    for col in ("entry_time", "exit_time"):
        if col in out.columns:
            out[col] = out[col].astype(str)
    return out.round(4).to_dict("records")


def _trade_stats(tdf: pd.DataFrame) -> dict:
    """成交统计：胜率按交易笔数；显著性按退出交易日聚合，降低同日多券相关性造成的虚高。"""
    if tdf is None or tdf.empty or "ret" not in tdf.columns:
        return {"n": 0, "win_rate": None, "mean_ret": None, "t_stat": 0.0,
                "effective_periods": 0}
    work = tdf.copy()
    rets = pd.to_numeric(work["ret"], errors="coerce").replace([np.inf, -np.inf], np.nan).dropna()
    n = int(len(rets))
    if n == 0:
        return {"n": 0, "win_rate": None, "mean_ret": None, "t_stat": 0.0,
                "effective_periods": 0}
    mean = float(rets.mean())
    if "exit_time" in work.columns:
        exit_day = pd.to_datetime(work.loc[rets.index, "exit_time"], errors="coerce").dt.date
        daily = rets.groupby(exit_day).mean().dropna()
    else:
        daily = rets
    effective_n = int(len(daily))
    std = float(daily.std(ddof=1)) if effective_n > 1 else 0.0
    t_stat = float(daily.mean() / std * math.sqrt(effective_n)) if std > 0 else 0.0
    return {"n": n, "win_rate": round(float((rets > 0).mean()), 4),
            "mean_ret": round(mean, 5), "t_stat": round(t_stat, 3),
            "effective_periods": effective_n}


def _build_for(spec: StrategySpec, df: pd.DataFrame, params: dict, ctx: dict | None) -> dict:
    """按策略类型调用对应构建器（trade 用信号构建，event 用统计构建）。"""
    builder = {
        "daily_vol_breakout": _build_daily_breakout,
        "macro_regime_hold": _build_macro_hold,
        "swing_low": _build_swing_low,
        "t0_turn": _build_t0_turn,
        "micro_vwap_reversion": _build_vwap_reversion,
        "shadow_shrink": _event_shadow,
        "market_regime": _event_regime,
    }[spec.key]
    return builder(df, params, ctx)


def run_spec_multi(key: str, dfs: dict, params: dict | None = None,
                   ctx_map: dict | None = None, cash: float = 100_000.0,
                   cost=None) -> dict:
    """多标的一次性验证某条策略的当前参数（不调参）。

    参数:
        key: 策略标识（STRATEGIES 的键）。
        dfs: {代码: K线表}（已由调用方加载，便于测试注入）。
        params: 策略参数；None 表示用注册表默认值。
        ctx_map: {代码: {"index_min": df, "stock_min": df}} 关联行情（T+0 确认用）。
        cash: 总资金（按标的数均分）。
        cost: 成本参数，默认转债口径 BOND_COST。
    返回:
        {strategy, params, per_code, metrics, trades, equity}（event 类返回 {event}）。
    异常:
        KeyError: 策略标识不存在。
    """
    spec = STRATEGIES[key]
    params = dict(spec.defaults()) if params is None else {**spec.defaults(), **params}
    if spec.kind == "event":
        return _run_event_multi(spec, dfs, params, ctx_map or {})
    cost = cost or BOND_COST
    per_code, all_trades, eq_frames = [], [], []
    per_cash = cash / max(1, len(dfs))
    for code, df in dfs.items():
        built = _build_for(spec, df, params, (ctx_map or {}).get(code))
        work = df.copy()
        work["entry"] = built["entry"]
        exit_sig = built["exit_sig"].reset_index(drop=True)
        # 宏观仓位系数（builder 未提供时按满仓执行）
        frac = built.get("position_frac")
        res = _run_slice(spec, work, exit_sig, params, per_cash, cost,
                         position_frac=None if frac is None else frac.reset_index(drop=True))
        tdf = res.trades.copy()
        if not tdf.empty:
            tdf["code"] = code
            all_trades.append(tdf)
        per_code.append({"code": code, **res.metrics})
        eq_frames.append(res.equity)
        log.debug("策略验证 %s %s：交易 %d 笔，收益 %.4f", key, code,
                  res.metrics.get("trades", 0), res.metrics.get("total_return", 0.0))
    # 组合资金曲线：各标的（等额资金）按时间对齐相加
    eq_df = pd.concat(eq_frames, axis=1).sort_index().ffill().fillna(per_cash)
    portfolio_eq = eq_df.sum(axis=1)
    trades_df = pd.concat(all_trades, ignore_index=True) if all_trades else pd.DataFrame()
    metrics = compute_metrics(portfolio_eq, trades_df, cash,
                              _BARS_PER_YEAR.get(spec.timeframe, 252))
    metrics.update(_trade_stats(trades_df))
    log.info("策略验证完成 %s：%d 只，总收益 %.2f%%，交易 %d 笔",
             key, len(dfs), metrics.get("total_return", 0) * 100, metrics.get("trades", 0))
    return {"strategy": key, "name": spec.name, "kind": spec.kind, "params": params,
            "per_code": per_code, "metrics": metrics,
            "trades": _trades_payload(trades_df),
            "equity": _equity_payload(portfolio_eq)}


def _run_event_multi(spec: StrategySpec, dfs: dict, params: dict, ctx_map: dict) -> dict:
    """事件类策略：跨标的池化统计（不产生交易）。

    参数:
        spec: 策略定义（kind="event"）。
        dfs: {代码: K线表}。
        params: 参数。
        ctx_map: 关联行情（事件类当前不用，保留统一签名）。
    返回:
        {strategy, params, kind:"event", event:[池化统计行], per_code, note}。
    """
    pooled: dict[str, list[np.ndarray]] = {}
    per_code, notes = [], ""
    for code, df in dfs.items():
        built = _build_for(spec, df, params, ctx_map.get(code))
        notes = built.get("note", notes)
        per_code.append({"code": code, "rows": [
            {k: v for k, v in row.items() if k != "samples"} for row in built["rows"]]})
        for row in built["rows"]:
            pooled.setdefault(row["name"], []).append(row["samples"])
    # 跨标的池化：样本拼接后重算均值/胜率/回调概率
    event_rows = []
    for name, arrays in pooled.items():
        valid = [a for a in arrays if a.size]          # 过滤空样本，避免 concatenate 报错
        vals = np.concatenate(valid) if valid else np.array([])
        if vals.size == 0:
            event_rows.append({"name": name, "n": 0, "mean_next": None,
                               "win_rate": None, "down_prob": None})
            continue
        event_rows.append({"name": name, "n": int(vals.size),
                           "mean_next": round(float(vals.mean()), 5),
                           "win_rate": round(float((vals > 0).mean()), 4),
                           "down_prob": round(float((vals < 0).mean()), 4)})
    # 组间差异 t 检验（第一组 vs 第二组，用于验证「上影 vs 光头」是否真的不同）
    diff = None
    names = [r["name"] for r in event_rows]
    if len(names) >= 2:
        a_list = [x for x in pooled.get(names[0], []) if x.size]
        b_list = [x for x in pooled.get(names[1], []) if x.size]
        a = np.concatenate(a_list) if a_list else np.array([])
        b = np.concatenate(b_list) if b_list else np.array([])
        if a.size > 2 and b.size > 2:
            t_stat, p_val = stats.ttest_ind(a, b, equal_var=False)
            diff = {"pair": f"{names[0]} vs {names[1]}",
                    "t_stat": round(float(t_stat), 3), "p_value": round(float(p_val), 4),
                    "verdict": ("两组差异显著（p<0.05）" if p_val < 0.05
                                else "两组差异不显著（p>=0.05），规律可能已衰减")}
    return {"strategy": spec.key, "name": spec.name, "kind": "event",
            "params": params, "event": event_rows, "diff": diff,
            "per_code": per_code, "note": notes}


# ---------------- 自动优化（网格/随机搜索 + 样本外 + 过拟合护栏） ----------------

def _iter_grid(spec: StrategySpec, max_evals: int = 80) -> list[dict]:
    """生成参数组合列表：网格不超过 max_evals 时全量枚举，否则固定种子随机采样。

    参数:
        spec: 策略定义（params 里给出候选值）。
        max_evals: 最大评估次数（控制 API 延迟）。
    返回:
        参数组合列表（第一个是默认参数，保证「当前参数」一定被评估）。
    """
    keys = list(spec.params)
    all_values = [list(spec.params[k].values) for k in keys]
    total = math.prod(len(v) for v in all_values)
    default = dict(spec.defaults())
    if total <= max_evals:
        combos = [dict(zip(keys, combo, strict=True)) for combo in itertools.product(*all_values)]
    else:
        rng = np.random.default_rng(42)          # 固定种子：同样输入得到同样推荐，便于复现
        seen = {tuple(default[k] for k in keys)}
        combos = [default]
        while len(combos) < max_evals:
            combo = {k: spec.params[k].values[int(rng.integers(0, len(spec.params[k].values)))]
                     for k in keys}
            sig = tuple(combo[k] for k in keys)
            if sig in seen:
                continue
            seen.add(sig)
            combos.append(combo)
    return combos


def _split_dfs(dfs: dict, split: float, embargo_bars: int = 1) -> dict:
    """按全市场共同时间边界切分，并在训练/测试间留 embargo，避免各券不同步切分。"""
    valid = {code: df for code, df in dfs.items() if len(df) >= 40}
    for code, df in dfs.items():
        if len(df) < 40:
            log.warning("策略优化跳过 %s：数据仅 %d 根（<40），无法切分样本内外", code, len(df))
    if not valid:
        return {}
    all_times = []
    for df in valid.values():
        col = "datetime" if "datetime" in df.columns else "date"
        all_times.extend(pd.to_datetime(df[col]).dropna().tolist())
    timeline = pd.Index(sorted(set(all_times)))
    if len(timeline) < 20:
        return {}
    boundary_idx = max(1, min(int(len(timeline) * split), len(timeline) - 1))
    boundary = timeline[boundary_idx]
    embargo = max(1, int(embargo_bars))
    cuts = {}
    for code, df in valid.items():
        col = "datetime" if "datetime" in df.columns else "date"
        times = pd.to_datetime(df[col])
        if not times.is_monotonic_increasing:
            log.warning("策略优化跳过 %s：时间序列未按升序排列", code)
            continue
        test_start = int(times.searchsorted(boundary, side="left"))
        train_end = max(0, test_start - embargo)
        if train_end < 20 or len(df) - test_start < 10:
            log.warning("策略优化跳过 %s：共同切分边界后样本不足", code)
            continue
        cuts[code] = {"train_end": train_end, "test_start": test_start}
    return cuts


def _eval_params(spec: StrategySpec, dfs: dict, cuts: dict, params: dict,
                 ctx_map: dict, cash: float, cost) -> dict:
    """评估一组参数：分别在训练段与测试段回测，返回两段统计。

    参数:
        spec: 策略定义。
        dfs: {代码: 全量K线}。
        cuts: {代码: 切分下标}。
        params: 待评估参数。
        ctx_map: 关联行情。
        cash: 总资金（按标的均分）。
        cost: 成本参数。
    返回:
        {"train": 统计, "test": 统计}；统计含 n/mean_ret/t_stat/win_rate/total_return。
    """
    per_cash = cash / max(1, len(cuts))
    buckets = {"train": {"trades": [], "rets": []},
               "test": {"trades": [], "rets": []}}
    for code, cut in cuts.items():
        df = dfs[code]
        built = _build_for(spec, df, params, ctx_map.get(code))
        entry = built["entry"].reset_index(drop=True)
        exit_sig = built["exit_sig"].reset_index(drop=True)
        frac = built.get("position_frac")                 # 宏观仓位系数（可能为 None）
        frac = None if frac is None else frac.reset_index(drop=True)
        test_end = int(cut.get("test_end", len(df)))
        for part, start, end in (("train", 0, cut["train_end"]),
                                 ("test", cut["test_start"], test_end)):
            work = df.iloc[start:end].copy().reset_index(drop=True)
            work["entry"] = entry.iloc[start:end].reset_index(drop=True)
            if len(work) < 10:
                continue
            res = _run_slice(spec, work, exit_sig.iloc[start:end].reset_index(drop=True),
                             params, per_cash, cost,
                             position_frac=None if frac is None else frac.iloc[start:end])
            if not res.trades.empty:
                buckets[part]["trades"].append(res.trades)
            buckets[part]["rets"].append(res.metrics.get("total_return", 0.0))
    out = {}
    for part in ("train", "test"):
        tdf = (pd.concat(buckets[part]["trades"], ignore_index=True)
               if buckets[part]["trades"] else pd.DataFrame())
        stats_ = _trade_stats(tdf)
        rets = buckets[part]["rets"]
        stats_["total_return"] = round(float(np.mean(rets)), 4) if rets else 0.0
        out[part] = stats_
    return out


def _walk_forward_cuts(dfs: dict, n_splits: int = 4,
                        initial_train_ratio: float = 0.5,
                        embargo_bars: int = 1) -> list[dict]:
    """按全市场共同时间轴构建 expanding-window 滚动样本外窗口。"""
    if not 2 <= int(n_splits) <= 10:
        raise ValueError("Walk-forward 窗口数需在2~10之间")
    if not 0.4 <= float(initial_train_ratio) <= 0.8:
        raise ValueError("初始训练占比需在0.4~0.8之间")
    valid = {code: df for code, df in dfs.items() if len(df) >= 60}
    if not valid:
        return []
    all_times = []
    for df in valid.values():
        col = "datetime" if "datetime" in df.columns else "date"
        all_times.extend(pd.to_datetime(df[col]).dropna().tolist())
    timeline = pd.Index(sorted(set(all_times)))
    if len(timeline) < 80:
        return []
    first_test = max(40, int(len(timeline) * initial_train_ratio))
    remaining = len(timeline) - first_test
    test_size = remaining // int(n_splits)
    if test_size < 10:
        return []
    embargo = max(1, int(embargo_bars))
    folds = []
    for fold_idx in range(int(n_splits)):
        start_idx = first_test + fold_idx * test_size
        end_idx = len(timeline) if fold_idx == int(n_splits) - 1 else start_idx + test_size
        start_time = timeline[start_idx]
        end_time = timeline[end_idx] if end_idx < len(timeline) else None
        cuts = {}
        for code, df in valid.items():
            col = "datetime" if "datetime" in df.columns else "date"
            times = pd.to_datetime(df[col])
            if not times.is_monotonic_increasing:
                continue
            test_start = int(times.searchsorted(start_time, side="left"))
            test_end = (len(df) if end_time is None else
                        int(times.searchsorted(end_time, side="left")))
            train_end = max(0, test_start - embargo)
            if train_end < 40 or test_end - test_start < 10:
                continue
            cuts[code] = {"train_end": train_end, "test_start": test_start,
                          "test_end": test_end}
        if cuts:
            folds.append({
                "fold": fold_idx + 1, "test_start": str(start_time),
                "test_end": str(timeline[end_idx - 1]),
                "cuts": cuts,
            })
    return folds


def walk_forward_spec(key: str, dfs: dict, cash: float = 100_000.0,
                      ctx_map: dict | None = None, max_evals: int = 60,
                      n_splits: int = 4, initial_train_ratio: float = 0.5,
                      cost=None) -> dict:
    """Expanding-window Walk-forward：每窗只用训练段选参，再评估独立测试段。

    注意：当前统计沿用逐标的等额资金研究口径，不等同于共享现金组合净值。
    """
    if key not in STRATEGIES:
        raise ValueError(f"未知策略：{key}")
    spec = STRATEGIES[key]
    if not spec.optimizable or spec.kind != "trade":
        raise ValueError(f"策略 {spec.name} 不支持交易类 Walk-forward")
    if cash < 1000:
        raise ValueError("资金需 >= 1000")
    cost = cost or BOND_COST
    max_hold = max((int(v) for v in spec.params.get(
        "max_hold_bars", ParamSpec((1,), 1, "")).values), default=1)
    folds = _walk_forward_cuts(
        dfs, n_splits=n_splits, initial_train_ratio=initial_train_ratio,
        embargo_bars=max_hold)
    if len(folds) < 2:
        raise ValueError("有效历史不足：至少需要80个共同时间点，并能形成2个以上测试窗口")
    combos = _iter_grid(spec, max(10, min(int(max_evals), 120)))
    results = []
    for fold in folds:
        fold_cuts = fold["cuts"]
        best = None
        for params in combos:
            stats_ = _eval_params(spec, dfs, fold_cuts, params,
                                  ctx_map or {}, cash, cost)
            score = _score(stats_["train"], spec.min_trades)
            if best is None or score > best["score"]:
                best = {"params": params, "score": score, "stats": stats_}
        if best is None or best["score"] <= -9.0:
            results.append({
                "fold": fold["fold"], "test_start": fold["test_start"],
                "test_end": fold["test_end"], "status": "训练样本不足",
                "evaluated": len(combos), "train": None, "test": None,
                "selected_params": None,
            })
            continue
        train, test = best["stats"]["train"], best["stats"]["test"]
        results.append({
            "fold": fold["fold"], "test_start": fold["test_start"],
            "test_end": fold["test_end"],
            "status": "有样本" if test["n"] else "测试窗无交易",
            "evaluated": len(combos), "train": train, "test": test,
            "selected_params": best["params"],
            "train_score": round(float(best["score"]), 4),
        })
    valid_tests = [r["test"] for r in results if r.get("test") and r["test"]["n"]]
    trade_count = sum(int(x["n"]) for x in valid_tests)
    weighted_mean = (sum(float(x["mean_ret"] or 0) * int(x["n"])
                         for x in valid_tests) / trade_count) if trade_count else None
    fold_returns = [float(x["total_return"]) for x in valid_tests]
    positive_folds = sum(x > 0 for x in fold_returns)
    enough = len(valid_tests) >= 3 and trade_count >= max(10, spec.min_trades)
    verdict = ("多个滚动样本外窗口均有交易；结果仍需更长历史、成本压力和独立组合账户复核"
               if enough else
               "滚动样本外证据不足：有效窗口或交易样本不足，不得据此认定策略有效")
    return {
        "strategy": key, "name": spec.name, "method": "expanding_window",
        "initial_train_ratio": float(initial_train_ratio),
        "n_splits": int(n_splits), "embargo_bars": max_hold,
        "evaluated_per_fold": len(combos), "folds": results,
        "oos_summary": {
            "valid_folds": len(valid_tests), "total_folds": len(results),
            "trades": trade_count, "weighted_mean_trade_return":
                None if weighted_mean is None else round(weighted_mean, 5),
            "positive_folds": positive_folds,
            "positive_fold_ratio": (round(positive_folds / len(valid_tests), 4)
                                    if valid_tests else None),
            "mean_fold_security_return":
                round(float(np.mean(fold_returns)), 5) if fold_returns else None,
        },
        "return_basis": "逐标的等额资金研究代理；不是共享现金组合账户收益",
        "verdict": verdict, "passed": False,
    }


def _score(stats_: dict, min_trades: int) -> float:
    """参数择优目标：单笔收益 t 统计量（同时惩罚「笔数太少」的偶然高收益）。

    参数:
        stats_: _trade_stats 的结果（训练段）。
        min_trades: 最小成交笔数（低于此值直接判负分，不参与择优）。
    返回:
        目标分（越大越好）；样本不足返回 -9.9。
    """
    if stats_["n"] < min_trades:
        return -9.9
    return float(stats_["t_stat"] or 0.0)


def _param_key(params: dict) -> tuple:
    """把参数字典转成可哈希的元组键（用于邻居查找）。"""
    return tuple(sorted(params.items()))


def _neighbors(spec: StrategySpec, params: dict) -> list[dict]:
    """返回参数空间中与当前组合「仅一个参数相邻」的邻居（参数稳定性检查用）。"""
    out = []
    for k, v in params.items():
        vals = list(spec.params[k].values)
        if v not in vals:
            continue
        idx = vals.index(v)
        for j in (idx - 1, idx + 1):
            if 0 <= j < len(vals):
                nb = dict(params)
                nb[k] = vals[j]
                out.append(nb)
    return out


def optimize_spec(key: str, dfs: dict, cash: float = 100_000.0, split: float = 0.7,
                  ctx_map: dict | None = None, max_evals: int = 80,
                  cost=None) -> dict:
    """自动优化：网格/随机搜索 + 训练/测试切分 + 过拟合护栏。

    流程:
        1. 按注册表候选值生成参数组合（默认参数一定参与评估）；
        2. 每个组合在训练段评估，取得分最高的组合作为推荐；
        3. 用推荐参数在样本外（测试段）重跑，检查是否失效；
        4. 五项护栏：样本量、样本外收益、参数稳定性、费用敏感性、统计显著性；
        5. 输出「当前参数 vs 推荐参数 + 训练/测试指标 + 护栏结论」，默认只建议不启用。
    参数:
        key: 策略标识。
        dfs: {代码: K线表}。
        cash: 总资金。
        split: 训练段占比。
        ctx_map: 关联行情。
        max_evals: 最大参数评估次数。
        cost: 成本参数。
    返回:
        优化结果字典（可直接 JSON 序列化）。
    异常:
        ValueError: 策略不存在 / 不支持优化 / 有效标的不足。
    """
    if key not in STRATEGIES:
        raise ValueError(f"未知策略：{key}")
    spec = STRATEGIES[key]
    if not spec.optimizable:
        raise ValueError(f"策略 {spec.name} 只做验证，不支持自动优化")
    if spec.kind != "trade":
        return _scan_event(spec, dfs, ctx_map or {}, max_evals)
    cost = cost or BOND_COST
    max_hold = max((int(v) for v in spec.params.get("max_hold_bars", ParamSpec((1,), 1, "")).values),
                   default=1)
    cuts = _split_dfs(dfs, split, embargo_bars=max_hold)
    if len(cuts) < 1:
        raise ValueError("有效标的不足：需要至少 1 只、且每只 >=40 根K线")
    combos = _iter_grid(spec, max_evals)
    scores: dict[tuple, dict] = {}
    best = None
    for i, params in enumerate(combos):
        stats_ = _eval_params(spec, dfs, cuts, params, ctx_map or {}, cash, cost)
        sc = _score(stats_["train"], spec.min_trades)
        scores[_param_key(params)] = {"params": params, "score": sc, "stats": stats_}
        if best is None or sc > best["score"]:
            best = {"params": params, "score": sc, "stats": stats_}
        if (i + 1) % 10 == 0:
            log.debug("策略优化 %s 进度 %d/%d，当前最优分 %.3f", key, i + 1, len(combos), best["score"])
    if best is None or best["score"] <= -9.0:
        log.warning("策略优化 %s：所有参数组合都未达到最小样本量 %d 笔", key, spec.min_trades)
        return {"strategy": key, "name": spec.name, "params_default": spec.defaults(),
                "error": f"所有参数组合在训练段的成交笔数都少于 {spec.min_trades} 笔，"
                         "无法给出可靠推荐（请换更长历史或更多标的）",
                "evaluated": len(combos)}

    # ---- 过拟合护栏 ----
    # 参数稳定性需要「相邻参数」的得分；随机搜索时邻居可能没被采样到，
    # 这里按需补评一轮（最多 2×参数个数，代价可控），避免护栏被静默跳过
    for nb in _neighbors(spec, best["params"]):
        nb_key = _param_key(nb)
        if nb_key in scores:
            continue
        nb_stats = _eval_params(spec, dfs, cuts, nb, ctx_map or {}, cash, cost)
        scores[nb_key] = {"params": nb, "score": _score(nb_stats["train"], spec.min_trades),
                          "stats": nb_stats}
    train = best["stats"]["train"]
    test = best["stats"]["test"]
    guards = []

    # 1）样本量：训练段与样本外都要有足够成交
    guards.append({"name": "样本量",
                   "ok": train["n"] >= spec.min_trades and test["n"] >= 2,
                   "detail": f"训练 {train['n']} 笔 / 样本外 {test['n']} 笔"
                             f"（要求 ≥{spec.min_trades} / ≥2）"})

    # 2）样本外收益：推荐参数必须在没见过的数据上仍然为正
    guards.append({"name": "样本外收益",
                   "ok": (test["mean_ret"] or 0) > 0,
                   "detail": f"样本外单笔均值 {_fmt_pct(test['mean_ret'])}"
                             f"（要求 >0，否则是过拟合）"})

    # 3）参数稳定性：最优点的相邻参数也要能打，孤立尖峰视为噪声
    nb_scores = []
    for nb in _neighbors(spec, best["params"]):
        hit = scores.get(_param_key(nb))
        if hit:
            nb_scores.append(hit["score"])
    if len(nb_scores) >= 2:
        nb_median = float(np.median(nb_scores))
        stable = nb_median > 0
        detail = f"相邻参数得分中位 {nb_median:.2f}（要求 >0，避免孤立尖峰）"
    else:
        stable = True
        detail = "可比较的相邻参数不足 2 个，跳过稳定性检查"
    guards.append({"name": "参数稳定性", "ok": stable, "detail": detail})

    # 4）费用敏感性：滑点与佣金翻倍后仍要为正，否则利润只是费用假设的产物
    stress_cost = replace(cost, slippage=cost.slippage * 2, commission=cost.commission * 2)
    stress = _eval_params(spec, dfs, cuts, best["params"], ctx_map or {}, cash, stress_cost)
    stress_ok = (stress["test"]["mean_ret"] or 0) > 0
    guards.append({"name": "费用敏感性", "ok": stress_ok,
                   "detail": f"滑点/佣金翻倍后样本外单笔均值 "
                             f"{_fmt_pct(stress['test']['mean_ret'])}（要求 >0）"})

    # 5）统计显著性：样本外单笔 t >= 2（约 p<0.05），否则只能说「方向一致」而不是「有效」
    test_t = float(test.get("t_stat") or 0.0)
    guards.append({"name": "统计显著性", "ok": test_t >= 2.0,
                   "detail": f"样本外单笔 t={test_t:.2f}（要求 ≥2，即约 p<0.05；"
                             "不足时只能算初步线索，不能当结论）"})

    passed = all(g["ok"] for g in guards)
    failed = [g["name"] for g in guards if not g["ok"]]
    verdict = ("全部护栏通过：参数可进入人工复核（系统不会自动启用）" if passed
               else "不建议采用：未通过 " + "、".join(failed))
    log.info("策略优化完成 %s：默认分 %.2f → 推荐分 %.2f，护栏%s",
             key, scores.get(_param_key(dict(spec.defaults())), {}).get("score", -9.9),
             best["score"], "全部通过" if passed else "未通过(" + ",".join(failed) + ")")
    return {
        "strategy": key, "name": spec.name, "kind": "trade",
        "split": split, "evaluated": len(combos),
        "current_params": spec.defaults(),
        "recommended_params": best["params"],
        "train": train, "test": test,
        "stress_test": {"mean_ret": stress["test"]["mean_ret"],
                        "total_return": stress["test"]["total_return"]},
        "guards": guards, "verdict": verdict, "passed": passed,
    }


def _scan_event(spec: StrategySpec, dfs: dict, ctx_map: dict, max_evals: int) -> dict:
    """事件类策略的参数扫描（不产生交易，只报告各组合的统计表现）。

    参数:
        spec: 事件类策略定义。
        dfs: {代码: K线表}。
        ctx_map: 关联行情（保留）。
        max_evals: 最大评估次数。
    返回:
        {strategy, kind:"event", scan:[{params, rows}], verdict}。
    """
    combos = _iter_grid(spec, max_evals)
    scan = []
    for params in combos:
        res = _run_event_multi(spec, dfs, params, ctx_map)
        scan.append({"params": params, "event": res["event"], "diff": res["diff"]})
    log.info("事件策略扫描完成 %s：%d 组参数", spec.key, len(scan))
    return {"strategy": spec.key, "name": spec.name, "kind": "event",
            "evaluated": len(scan), "scan": scan,
            "verdict": "事件类策略只做统计验证，不产生交易；参数仅供参考"}


def _fmt_pct(v) -> str:
    """把小数收益格式化为百分比文本（None 显示为“-”）。"""
    return "-" if v is None else f"{float(v) * 100:.3f}%"


def registry_payload() -> list[dict]:
    """导出策略注册表（前端策略库页面使用，全 JSON 友好）。

    返回:
        每个策略的元信息 + 参数候选值与默认值。
    """
    out = []
    for spec in STRATEGIES.values():
        out.append({
            "key": spec.key, "name": spec.name, "timeframe": spec.timeframe,
            "kind": spec.kind, "evidence": spec.evidence,
            "description": spec.description, "min_trades": spec.min_trades,
            "optimizable": spec.optimizable, "needs_macro": spec.needs_macro,
            "params": [{"key": k, "label": p.label, "default": p.default,
                        "values": list(p.values)} for k, p in spec.params.items()],
        })
    return out


# ---------------- 结果持久化（SQLite：与系统其它数据同库） ----------------

def _ensure_table(conn):
    """确保优化结果表存在（表结构在主库 DDL 中定义，这里做幂等兜底）。"""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS strategy_opt(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          created_at TEXT NOT NULL,
          strategy TEXT NOT NULL,
          codes TEXT NOT NULL,
          evaluated INTEGER,
          current_params TEXT,
          recommended_params TEXT,
          train_metrics TEXT,
          test_metrics TEXT,
          guards TEXT,
          passed INTEGER,
          verdict TEXT)""")


def save_opt_run(result: dict, codes: list[str]) -> int:
    """把一次优化结果落库，便于前端回看「历史推荐」与复盘。

    参数:
        result: optimize_spec 的返回字典。
        codes: 参与优化的代码列表。
    返回:
        新记录 id。
    """
    conn = store.connect()
    _ensure_table(conn)
    with conn:
        cur = conn.execute(
            """INSERT INTO strategy_opt(created_at, strategy, codes, evaluated,
               current_params, recommended_params, train_metrics, test_metrics,
               guards, passed, verdict) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (datetime.now().isoformat(timespec="seconds"), result.get("strategy"),
             ",".join(codes), int(result.get("evaluated", 0)),
             json.dumps(result.get("current_params"), ensure_ascii=False),
             json.dumps(result.get("recommended_params"), ensure_ascii=False),
             json.dumps(result.get("train"), ensure_ascii=False),
             json.dumps(result.get("test"), ensure_ascii=False),
             json.dumps(result.get("guards"), ensure_ascii=False),
             1 if result.get("passed") else 0, result.get("verdict")))
        return int(cur.lastrowid)


def list_opt_runs(limit: int = 20) -> list[dict]:
    """读取最近的优化记录（新→旧），供前端展示历史推荐。

    参数:
        limit: 返回条数上限（1~100）。
    返回:
        记录列表（JSON 字段已解析）。
    """
    conn = store.connect()
    _ensure_table(conn)
    limit = max(1, min(int(limit), 100))
    rows = conn.execute(
        """SELECT id, created_at, strategy, codes, evaluated, current_params,
                  recommended_params, train_metrics, test_metrics, guards, passed, verdict
           FROM strategy_opt ORDER BY id DESC LIMIT ?""", (limit,)).fetchall()
    cols = ["id", "created_at", "strategy", "codes", "evaluated", "current_params",
            "recommended_params", "train_metrics", "test_metrics", "guards", "passed", "verdict"]
    out = []
    for row in rows:
        item = store.row_to_dict(cols, row)
        for field in ("current_params", "recommended_params", "train_metrics",
                      "test_metrics", "guards"):
            try:
                item[field] = json.loads(item[field]) if item[field] else None
            except (TypeError, ValueError):
                item[field] = None
        item["passed"] = bool(item["passed"])
        out.append(item)
    return out
