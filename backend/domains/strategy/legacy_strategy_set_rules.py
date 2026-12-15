# -*- coding: utf-8 -*-
"""策略集规则引擎（研究/模拟专用）：决策帧 + 规则参数 + 买卖信号 + 选债打分。

约定（回放与实时模拟严格共用，任何改动都会同时影响两者）：
- 决策网格是已完成的5分钟Bar，时间戳为Bar结束时刻 t；决策点 t 只使用 dt<=t 的数据；
- 15分钟Bar由5分钟Bar聚合，结束时刻 09:45/10:00/.../11:30/13:15/.../15:00；
- 节点相位：AT=节点当根（15分钟Bar刚完成）、POST=节点后5分钟、PRE=节点前5分钟。
  PRE 相位用"形成中的15分钟Bar"（节点未走完的部分）计算KDJ——底部确认前即可开始试探；
- 本模块是纯函数：不下单、不读写数据库、不读取未来Bar。
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import asdict, dataclass, fields, replace
from typing import Any, Callable

import numpy as np
import pandas as pd

from domains.market.indicators import kdj, macd

RULE_ENGINE_VERSION = "rule_set_v1"
BAR_MINUTES = 5
NODE_MINUTES = 15
PHASES = ("PRE", "AT", "POST")
ENTRY_STYLES = ("kdj_node", "panic_rebound", "ma_breakout", "relative_strength",
                "intraday_habit", "growth_sync")
INDEX_CODE = "399006"
INDEX_NAME = "创业板指"
# 连续竞价时段（Bar结束时刻口径）：09:35..11:30 / 13:05..15:00
_SESSIONS = ((9 * 60 + 30, 11 * 60 + 30), (13 * 60, 15 * 60))


@dataclass(frozen=True)
class RuleParams:
    """策略集买卖规则参数。全部字段可调、可 JSON 序列化；调参只能走 PARAM_BOUNDS/PARAM_OPTIONS。"""

    engine: str = RULE_ENGINE_VERSION
    entry_style: str = "kdj_node"
    # ---- 节点窗口：允许建仓的相位 ----
    entry_phases: tuple[str, ...] = ("PRE", "AT", "POST")
    # ---- KDJ 底部（"快到达底部"）----
    j_bottom: float = 25.0          # J 低于此值视为已在底部区
    j_decel: float = 40.0           # J 低于此值且下行减速视为快到底
    j_decel_drop: float = 8.0       # 单根J降幅不超过此值视为减速
    k_bottom_max: float = 45.0      # K 必须处于低位区，过滤K高J低的假低位
    # ---- 放量确认 ----
    vol_ratio_min: float = 1.25     # 反弹放量：同时刻量比下限
    # ---- 趋势 / 正股 ----
    require_above_ma20: bool = True
    require_stock_strong: bool = True
    require_stock_entry: bool = False  # 试探建仓也要求正股走强（"正股强则转债强"）
    stock_strong_day_ret: float = 0.0
    # ---- 卖出：15分钟KDJ到顶拐头 + 5分钟MACD绿柱 + 跌破前一根5分钟低点 ----
    j_top: float = 80.0
    k_top: float = 80.0
    green_mode: str = "state"       # state=处于绿柱；cross=由红转绿的那一根
    require_break_prev_low: bool = True
    # ---- 创业板指门禁 ----
    gate_mode: str = "red"          # red=红区可开仓；red_volume=红区且放量；relaxed=红区或5分钟刚翻红
    gate_vol_ratio: float = 1.15
    exit_on_index_green: str = "all"  # all=转绿清仓；half=转绿减半；off=不处理
    # ---- 风控 ----
    stop_loss_pct: float = 0.015
    take_profit_pct: float = 0.0    # 0=不启用
    max_hold_bars: int = 24         # 最长持有（5分钟Bar数）
    reentry_cooldown_bars: int = 3  # 卖出后同一券的再入场冷却
    max_rounds_per_day: int = 4     # 同一券单日最多回合数
    no_buy_before: int = 945        # 开盘观察期（用户规则：9:30~9:45 买入冻结）
    last_entry: int = 1430          # 最晚买入时点（HHMM）
    force_exit: int = 1455          # 尾盘强平信号时点（不过夜）
    # ---- 分批建仓：(增量比例, 阶段名) ----
    tranches: tuple[tuple[float, str], ...] = ((0.20, "试探"), (0.30, "加仓"), (0.50, "满仓"))
    # ---- 暴跌反抽 ----
    panic_drop_pct: float = 1.2
    panic_vol_ratio: float = 2.0
    panic_confirm_vol_ratio: float = 1.5
    # ---- 日内习惯 ----
    habit_window_minutes: int = 15
    habit_afternoon_buy: tuple[int, int] = (780, 825)    # 13:00~13:45
    habit_morning_high: tuple[int, int] = (630, 660)    # 10:30~11:00
    habit_late_exit: int = 1430                         # 前一日尾盘杀跌 → 提前离场时点

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        return json.loads(json.dumps(data, ensure_ascii=False, allow_nan=False))

    @staticmethod
    def from_dict(data: dict[str, Any] | None) -> "RuleParams":
        data = dict(data or {})
        known = {f.name for f in fields(RuleParams)}
        unknown = sorted(set(data) - known)
        if unknown:
            raise ValueError(f"未知规则参数：{unknown}")
        # JSON 往返后 tuple 变 list，这里统一还原成 tuple 以保持 frozen dataclass 语义
        for name in ("entry_phases", "tranches", "habit_afternoon_buy", "habit_morning_high"):
            value = data.get(name)
            if isinstance(value, list):
                data[name] = tuple(tuple(x) if isinstance(x, list) else x for x in value)
        return RuleParams(**data)

    def with_overrides(self, **changes: Any) -> "RuleParams":
        return replace(self, **changes)

    def digest(self) -> str:
        return hashlib.sha256(json.dumps(self.to_dict(), sort_keys=True, ensure_ascii=False,
                                         allow_nan=False).encode("utf-8")).hexdigest()[:16]

    def cumulative_tranches(self) -> tuple[float, ...]:
        """各批次的累计目标仓位，例如 (0.20, 0.50, 1.00)。"""
        out, total = [], 0.0
        for ratio, _name in self.tranches:
            total += float(ratio)
            out.append(min(1.0, total))
        return tuple(out)

    def validate(self) -> None:
        if self.engine != RULE_ENGINE_VERSION:
            raise ValueError(f"规则引擎版本不匹配：{self.engine}")
        if self.entry_style not in ENTRY_STYLES:
            raise ValueError(f"未知建仓样式：{self.entry_style}")
        if not self.entry_phases or any(x not in PHASES for x in self.entry_phases):
            raise ValueError("entry_phases 只能由 PRE/AT/POST 组成且不能为空")
        if not self.tranches or any(r <= 0 for r, _ in self.tranches):
            raise ValueError("分批比例必须为正")
        if sum(r for r, _ in self.tranches) > 1.0 + 1e-9:
            raise ValueError("分批比例合计不能超过1")
        if self.green_mode not in ("state", "cross"):
            raise ValueError("green_mode 只能是 state 或 cross")
        if self.gate_mode not in ("red", "red_volume", "relaxed"):
            raise ValueError("gate_mode 只能是 red/red_volume/relaxed")
        if self.exit_on_index_green not in ("all", "half", "off"):
            raise ValueError("exit_on_index_green 只能是 all/half/off")
        if not 0 < self.stop_loss_pct <= 0.1:
            raise ValueError("stop_loss_pct 必须在(0,10%]内")
        if self.take_profit_pct < 0 or self.take_profit_pct > 0.5:
            raise ValueError("take_profit_pct 必须在[0,50%]内")
        hhmm = lambda value: value // 100 * 60 + value % 100  # noqa: E731
        if not hhmm(930) <= hhmm(self.no_buy_before) <= hhmm(self.last_entry) <= hhmm(self.force_exit) <= hhmm(1500):
            raise ValueError("时间参数必须满足 930<=no_buy_before<=last_entry<=force_exit<=1500")
        if self.vol_ratio_min <= 0 or self.panic_drop_pct <= 0 or self.panic_vol_ratio <= 0:
            raise ValueError("量比与跌幅阈值必须为正")
        if self.max_hold_bars < 1 or self.reentry_cooldown_bars < 0 or self.max_rounds_per_day < 1:
            raise ValueError("持有/冷却/回合数参数必须为正")


# 可调参数的取值范围与步长（自动迭代只能在这些边界内单步移动）
PARAM_BOUNDS: dict[str, tuple[float, float, float]] = {
    "vol_ratio_min": (1.0, 2.0, 0.15),
    "j_bottom": (15.0, 35.0, 5.0),
    "j_decel": (30.0, 50.0, 5.0),
    "k_bottom_max": (35.0, 60.0, 5.0),
    "j_top": (70.0, 95.0, 5.0),
    "stop_loss_pct": (0.008, 0.03, 0.005),
    "max_hold_bars": (6.0, 48.0, 6.0),
    "reentry_cooldown_bars": (0.0, 6.0, 1.0),
    "gate_vol_ratio": (1.0, 1.6, 0.15),
    "panic_drop_pct": (0.8, 2.0, 0.2),
    "panic_vol_ratio": (1.5, 3.0, 0.25),
    "take_profit_pct": (0.0, 0.03, 0.005),
}
PARAM_OPTIONS: dict[str, tuple[Any, ...]] = {
    "entry_phases": (("AT",), ("AT", "POST"), ("PRE", "AT", "POST")),
    "require_break_prev_low": (True, False),
    "exit_on_index_green": ("all", "half", "off"),
    "gate_mode": ("red", "red_volume"),
    "require_stock_strong": (True, False),
    "require_stock_entry": (False, True),
    "require_above_ma20": (True, False),
    "green_mode": ("state", "cross"),
}
TUNABLE_PARAMS: tuple[str, ...] = tuple(PARAM_BOUNDS) + tuple(PARAM_OPTIONS)


def clamp_param(name: str, value: Any) -> Any:
    """把参数值收敛到允许网格上；越界或不在选项内时抛 ValueError，由调参方放弃该候选。"""
    if name in PARAM_BOUNDS:
        low, high, step = PARAM_BOUNDS[name]
        snapped = round(float(value) / step) * step
        if snapped < low - 1e-9 or snapped > high + 1e-9:
            raise ValueError(f"{name}={value} 超出可调范围 [{low}, {high}]")
        return round(snapped, 6)
    if name in PARAM_OPTIONS:
        options = PARAM_OPTIONS[name]
        normalized = tuple(value) if name == "entry_phases" else value
        if normalized not in options:
            raise ValueError(f"{name} 不在可选项内：{value}")
        return normalized
    raise ValueError(f"参数不可调：{name}")


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------
_OHLCV = ("open", "high", "low", "close", "volume")
_IND_COLS = ("k", "d", "j", "dif", "dea", "hist", "ma5", "ma20")


def _to_bars(bars: pd.DataFrame | None, bar_minutes: int = BAR_MINUTES) -> pd.DataFrame:
    """整理成 dt=Bar结束时刻 的 OHLCV 帧；只保留连续竞价时段内的Bar。"""
    cols = ["dt", *_OHLCV]
    if bars is None or len(bars) == 0:
        return pd.DataFrame(columns=cols)
    time_col = next((c for c in ("datetime", "dt", "date") if c in bars.columns), None)
    if time_col is None or not set(_OHLCV).issubset(bars.columns):
        return pd.DataFrame(columns=cols)
    stamps = pd.to_datetime(bars[time_col], errors="coerce")
    if getattr(stamps.dt, "tz", None) is not None:
        stamps = stamps.dt.tz_localize(None)
    out = pd.DataFrame({"dt": stamps.to_numpy()})
    for c in _OHLCV:
        out[c] = pd.to_numeric(bars[c], errors="coerce").to_numpy()
    out = out.dropna().sort_values("dt").drop_duplicates("dt", keep="last").reset_index(drop=True)
    if out.empty:
        return out
    end_mod = out["dt"].dt.hour * 60 + out["dt"].dt.minute
    start_mod = end_mod - int(bar_minutes)
    in_session = (((start_mod >= _SESSIONS[0][0]) & (end_mod <= _SESSIONS[0][1]))
                  | ((start_mod >= _SESSIONS[1][0]) & (end_mod <= _SESSIONS[1][1])))
    return out.loc[in_session.to_numpy()].reset_index(drop=True)


def _add_indicators(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    if out.empty:
        for c in _IND_COLS:
            out[c] = np.nan
        return out
    k = kdj(out)
    m = macd(out["close"])
    out["k"], out["d"], out["j"] = k["k"].to_numpy(), k["d"].to_numpy(), k["j"].to_numpy()
    out["dif"], out["dea"], out["hist"] = m["dif"].to_numpy(), m["dea"].to_numpy(), m["hist"].to_numpy()
    out["ma5"] = out["close"].rolling(5, min_periods=5).mean()
    out["ma20"] = out["close"].rolling(20, min_periods=20).mean()
    return out


def _slot_vol_ratio(df: pd.DataFrame, window: int = 5, min_periods: int = 2) -> pd.Series:
    """同时刻量比：当前Bar成交量 / 之前各日同一时段成交量的中位数。"""
    base = df.groupby("mod")["volume"].transform(
        lambda s: s.shift(1).rolling(window, min_periods=min_periods).median())
    return df["volume"] / base.where(base > 0)


def _roll_vol_ratio(df: pd.DataFrame, window: int = 20, min_periods: int = 8) -> pd.Series:
    base = df["volume"].shift(1).rolling(window, min_periods=min_periods).median()
    return df["volume"] / base.where(base > 0)


def _bucket_end(dt: pd.Series, minutes: int = NODE_MINUTES) -> pd.Series:
    """Bar结束时刻 -> 所属15分钟桶的结束时刻（恰好落在边界上的Bar属于刚结束的桶）。"""
    return (dt - pd.Timedelta(seconds=1)).dt.floor(f"{minutes}min") + pd.Timedelta(minutes=minutes)


def _aggregate_15m(f5: pd.DataFrame) -> pd.DataFrame:
    """5分钟Bar -> 15分钟Bar（结束时刻标签），附指标与"前一根"列。"""
    out = f5[["dt", *_OHLCV]].copy()
    out["c15_end"] = _bucket_end(out["dt"])
    agg = (out.groupby("c15_end", sort=True)
           .agg(open=("open", "first"), high=("high", "max"), low=("low", "min"),
                close=("close", "last"), volume=("volume", "sum"), n=("close", "size"))
           .reset_index())
    agg = _add_indicators(agg)
    agg["mod"] = agg["c15_end"].dt.hour * 60 + agg["c15_end"].dt.minute
    agg["ret"] = agg["close"] / agg["open"] - 1
    agg["mid"] = (agg["open"] + agg["close"]) / 2
    agg["vr_slot"] = _slot_vol_ratio(agg)
    agg["vr"] = agg["vr_slot"].fillna(_roll_vol_ratio(agg))
    for c in ("low", "high", "close", "k", "d", "j", "hist", "ret", "mid", "vr"):
        agg[f"{c}_prev"] = agg[c].shift(1)
    # 形成中Bar的9周期窗口 = 最近8根已完成Bar(含本行) + 形成中Bar，故不shift
    agg["ll8"] = agg["low"].rolling(8, min_periods=1).min()
    agg["hh8"] = agg["high"].rolling(8, min_periods=1).max()
    agg["breakout_high"] = agg["high"].shift(1).rolling(8, min_periods=1).max()
    above = (agg["close"] >= agg["ma20"]).astype(float).where(agg["ma20"].notna())
    agg["above_ratio"] = above.rolling(16, min_periods=8).mean()
    agg["vr_roll"] = _roll_vol_ratio(agg)
    agg["bar_no"] = np.arange(1, len(agg) + 1)
    return agg


def _prefixed(c15: pd.DataFrame, prefix: str, keep: tuple[str, ...]) -> pd.DataFrame:
    cols = ["c15_end", *[c for c in c15.columns if c in keep]]
    out = c15[cols].copy()
    return out.rename(columns={c: f"{prefix}{c}" for c in keep})


def _prev_day_close(df: pd.DataFrame) -> pd.Series:
    last = df.groupby("day")["close"].last()
    return df["day"].map(last.shift(1))


def _day_context(df: pd.DataFrame) -> pd.DataFrame:
    """当日开盘/最高/最低/均价与涨跌幅（全部只用当日已完成的Bar）。"""
    out = df.copy()
    day = out.groupby("day")
    out["day_open"] = day["open"].transform("first")
    out["day_high"] = day["high"].cummax()
    out["day_low"] = day["low"].cummin()
    out["prev_day_close"] = _prev_day_close(out)
    out["day_ret"] = out["close"] / out["prev_day_close"] - 1
    typ = (out["high"] + out["low"] + out["close"]) / 3
    out["vwap_day"] = ((typ * out["volume"]).groupby(out["day"]).cumsum()
                       / out["volume"].groupby(out["day"]).cumsum())
    return out


def _stock_frame(stock_5m: pd.DataFrame | None) -> pd.DataFrame:
    s = _to_bars(stock_5m)
    cols = ["dt", "stk_day_ret", "stk_ret3", "stk_hist5", "stk_bar_up", "stk_close", "stk_hist15"]
    if s.empty:
        return pd.DataFrame(columns=cols)
    s["day"] = s["dt"].dt.normalize()
    s["mod"] = s["dt"].dt.hour * 60 + s["dt"].dt.minute
    s = _add_indicators(s)
    s = _day_context(s)
    s15 = _prefixed(_aggregate_15m(s), "stk15_", ("hist",))
    s = pd.merge_asof(s.sort_values("dt"), s15.sort_values("c15_end"), left_on="dt",
                      right_on="c15_end", direction="backward").drop(columns=["c15_end"])
    s["stk_day_ret"] = s["day_ret"]
    s["stk_ret3"] = s["close"] / s["close"].shift(3) - 1
    s["stk_hist5"] = s["hist"]
    s["stk_bar_up"] = (s["close"] > s["open"]).astype(float)
    s["stk_close"] = s["close"]
    s["stk_hist15"] = s["stk15_hist"]
    return s[cols]


def _index_frame(index_5m: pd.DataFrame | None, lookback: int = 35) -> pd.DataFrame:
    """创业板指：5分钟/15分钟 MACD 红绿区、同时刻量比、进入红区事件。"""
    x = _to_bars(index_5m)
    cols = ["dt", "idx_close", "idx_prev_close5", "idx_day_ret", "idx_hist5", "idx_hist5_prev",
            "idx_hist15", "idx_hist15_prev", "idx_regime15", "idx_vr15", "idx_bar_no",
            "idx_enter_red_vol", "idx_available"]
    if x.empty:
        empty = pd.DataFrame(columns=cols)
        empty["idx_regime15"] = empty["idx_regime15"].astype(object)
        return empty
    x["day"] = x["dt"].dt.normalize()
    x["mod"] = x["dt"].dt.hour * 60 + x["dt"].dt.minute
    x = _add_indicators(x)
    x = _day_context(x)
    x15 = _prefixed(_aggregate_15m(x), "x15_",
                    ("hist", "hist_prev", "vr_slot", "vr_roll", "bar_no"))
    x = pd.merge_asof(x.sort_values("dt"), x15.sort_values("c15_end"), left_on="dt",
                      right_on="c15_end", direction="backward").drop(columns=["c15_end"])
    x["idx_close"] = x["close"]
    x["idx_prev_close5"] = x["close"].shift(1)
    x["idx_day_ret"] = x["day_ret"]
    x["idx_hist5"] = x["hist"]
    x["idx_hist5_prev"] = x["hist"].shift(1)
    x["idx_hist15"] = x["x15_hist"]
    x["idx_hist15_prev"] = x["x15_hist_prev"]
    x["idx_vr15"] = x["x15_vr_slot"].fillna(x["x15_vr_roll"])
    x["idx_bar_no"] = x["x15_bar_no"]
    regime = np.where(x["idx_hist15"] > 0, "red", np.where(x["idx_hist15"] < 0, "green", None))
    x["idx_regime15"] = np.where(x["idx_hist15"].notna().to_numpy(), regime, None)
    x["idx_available"] = (x["idx_bar_no"] >= lookback).astype(float)
    x["idx_enter_red_vol"] = ((x["idx_hist15"] > 0) & (x["idx_hist15_prev"] <= 0)
                              & (x["idx_vr15"] >= 1.15)).astype(float)
    return x[cols]


def _close_at(day_5m: pd.DataFrame, mod: int) -> float:
    rows = day_5m.loc[day_5m["mod"] == mod, "close"]
    return float(rows.iloc[-1]) if len(rows) else np.nan


def _day_habits(day_5m: pd.DataFrame, day_15m: pd.DataFrame, prev_close: float | None,
                index_day_15m: pd.DataFrame | None) -> dict[str, Any]:
    """单个交易日的日内习惯特征（供次日使用）。"""
    first_open = float(day_5m["open"].iloc[0])
    last_close = float(day_5m["close"].iloc[-1])
    am_close, first15, last15_base = _close_at(day_5m, 690), _close_at(day_5m, 585), _close_at(day_5m, 885)
    high_mod = int(day_5m.loc[day_5m["high"].idxmax(), "mod"])
    low_mod = int(day_5m.loc[day_5m["low"].idxmin(), "mod"])
    gap = first_open / prev_close - 1 if prev_close else np.nan
    first15_ret = first15 / first_open - 1 if np.isfinite(first15) else np.nan
    am_ret = am_close / first_open - 1 if np.isfinite(am_close) else np.nan
    last15_ret = last_close / last15_base - 1 if np.isfinite(last15_base) else np.nan
    pm_ret = last_close / am_close - 1 if np.isfinite(am_close) else np.nan
    c15 = day_15m["close"].to_numpy(dtype=float)
    turns = [int(day_15m["mod"].iloc[i]) for i in range(1, len(c15) - 1)
             if (c15[i] > c15[i - 1] and c15[i] > c15[i + 1])
             or (c15[i] < c15[i - 1] and c15[i] < c15[i + 1])]
    support_total = support_hold = 0
    if index_day_15m is not None and len(index_day_15m) == len(day_15m):
        idx_close = index_day_15m["close"].to_numpy(dtype=float)
        lows = day_15m["low"].to_numpy(dtype=float)
        prev_lows = day_15m["low_prev"].to_numpy(dtype=float)
        closes = day_15m["close"].to_numpy(dtype=float)
        for i in range(1, len(idx_close)):
            if idx_close[i] < idx_close[i - 1]:
                support_total += 1
                if np.isfinite(prev_lows[i]) and (lows[i] >= prev_lows[i] or closes[i] >= prev_lows[i]):
                    support_hold += 1
    return {
        "pd_high_mod": high_mod, "pd_low_mod": low_mod, "pd_gap": gap,
        "pd_first15_ret": first15_ret,
        "pd_open_fade": float(np.isfinite(gap) and gap >= 0.005 and np.isfinite(first15_ret)
                              and first15_ret <= -0.003),
        "pd_morning_high": float(630 <= high_mod <= 660),
        "pd_am_ret": am_ret,
        "pd_pm_rebound": float(np.isfinite(am_ret) and am_ret <= -0.005 and np.isfinite(pm_ret)
                               and pm_ret >= 0.005),
        "pd_late_selloff": float(np.isfinite(last15_ret) and last15_ret <= -0.005),
        "pd_last15_ret": last15_ret,
        "pd_support_ratio": support_hold / support_total if support_total >= 3 else np.nan,
        "pd_turn_mods": turns,
        "pd_15m_closes": c15.tolist(),
    }


def _path_similarity(prev2: list[float] | None, prev1: list[float] | None) -> float:
    """前一日与前两日 15分钟收盘路径的相关系数（"走势接近"）。"""
    if not prev2 or not prev1 or len(prev2) < 6 or len(prev1) < 6:
        return np.nan
    n = min(len(prev2), len(prev1))
    a = np.asarray(prev2[-n:], dtype=float)
    b = np.asarray(prev1[-n:], dtype=float)
    if np.std(a) == 0 or np.std(b) == 0:
        return np.nan
    return float(np.corrcoef(a, b)[0, 1])


def _selection_features(f5: pd.DataFrame, c15: pd.DataFrame) -> pd.DataFrame:
    """逐日选债特征：只依赖此前各日（当日 09:45 决策时可用）。"""
    traded = (f5["close"] * f5["volume"]).groupby(f5["day"]).sum()
    days = sorted(f5["day"].unique())
    c15_days = c15["c15_end"].dt.normalize()
    amount5, above_ratio = {}, {}
    for i, day in enumerate(days):
        prior = days[max(0, i - 5):i]
        amount5[day] = float(traded.reindex(prior).median()) if prior else np.nan
        prev_days = days[max(0, i - 2):i]
        sub = c15[c15_days.isin(prev_days)] if prev_days else c15.iloc[0:0]
        above_ratio[day] = float(sub["above_ratio"].iloc[-1]) if len(sub) else np.nan
    return pd.DataFrame({"day": days,
                         "sel_amount5": [amount5[d] for d in days],
                         "sel_above_ratio": [above_ratio[d] for d in days],
                         "sel_hist_days": [float(i) for i in range(len(days))]})


def _add_habits(f: pd.DataFrame, c15: pd.DataFrame) -> pd.DataFrame:
    """把前一日的日内习惯特征挂到当日每一行（首日无前一日，特征留空）。"""
    days = sorted(f["day"].unique())
    c15 = c15.copy()
    c15["day"] = c15["c15_end"].dt.normalize()
    idx15 = pd.DataFrame()
    if "idx_close" in f.columns:
        part = f[["dt", "idx_close"]].dropna()
        if not part.empty:
            tmp = part.assign(b=_bucket_end(part["dt"]).to_numpy())
            idx15 = tmp.groupby("b", sort=True).agg(close=("idx_close", "last")).reset_index()
            idx15["day"] = idx15["b"].dt.normalize()
    last_close = f.groupby("day")["close"].last()
    streak = {"pd_open_fade": 0, "pd_pm_rebound": 0, "pd_late_selloff": 0}
    rows: list[dict[str, Any]] = []
    for i, day in enumerate(days):
        if i == 0:
            rec = {c: np.nan for c in HABIT_COLUMNS}
            rec["pd_turn_mods"] = []
            rec["pd_15m_closes"] = []
            for c in HABIT_COLUMNS:
                if c.endswith("_streak"):
                    rec[c] = 0.0
            rows.append(rec)
            continue
        prev = f[f["day"] == days[i - 1]]
        prev15 = c15[c15["day"] == days[i - 1]]
        idx_prev15 = idx15[idx15["day"] == days[i - 1]] if not idx15.empty else None
        prev_close = last_close.get(days[i - 2]) if i >= 2 else None
        hab = _day_habits(prev, prev15, prev_close, idx_prev15)
        bond_ret = float(prev["day_ret"].iloc[-1])
        index_ret = (float(prev["idx_day_ret"].iloc[-1]) if "idx_day_ret" in prev.columns
                     and np.isfinite(prev["idx_day_ret"].iloc[-1]) else np.nan)
        hab["pd_rs"] = bond_ret - index_ret if np.isfinite(bond_ret) and np.isfinite(index_ret) else np.nan
        hab["pd_day_ret"] = bond_ret
        for key in streak:
            streak[key] = streak[key] + 1 if hab[key] >= 1 else 0
            hab[f"{key}_streak"] = float(streak[key])
        hab["pd_path_sim"] = _path_similarity(rows[-1].get("pd_15m_closes"), hab["pd_15m_closes"])
        rows.append(hab)
    table = pd.DataFrame(rows)
    table["day"] = days[:len(table)]
    table["pd_turn_mods"] = table["pd_turn_mods"].astype(object)
    for col in HABIT_COLUMNS:
        if col not in table.columns:
            table[col] = np.nan
    return f.merge(table[["day", *HABIT_COLUMNS]], on="day", how="left").reset_index(drop=True)


BASE_COLUMNS = [
    "dt", "day", "mod", "phase", "node_mod",
    "open", "high", "low", "close", "volume",
    "k", "d", "j", "hist", "hist_prev5", "prev_low5", "prev_high5", "prev_close5", "ret3",
    "vr5_slot", "vr5", "bar_up",
    "day_open", "day_high", "day_low", "prev_day_close", "day_ret", "vwap_day",
]
C15_COLUMNS = [
    "c15_end", "c15_age", "c15_open", "c15_high", "c15_low", "c15_close", "c15_volume",
    "c15_k", "c15_d", "c15_j", "c15_hist", "c15_k_prev", "c15_d_prev", "c15_j_prev",
    "c15_hist_prev", "c15_ma5", "c15_ma20", "c15_low_prev", "c15_high_prev", "c15_close_prev",
    "c15_ret", "c15_ret_prev", "c15_mid", "c15_mid_prev", "c15_breakout_high",
    "c15_above_ratio", "c15_vr_slot", "c15_vr_roll", "c15_vr", "c15_vr_prev", "c15_bar_no",
]
FORMING_COLUMNS = [
    "f15_bars", "f15_close", "k15l", "d15l", "j15l", "k15l_prev", "d15l_prev", "j15l_prev",
]
STOCK_COLUMNS = ["stk_day_ret", "stk_ret3", "stk_hist5", "stk_bar_up", "stk_close", "stk_hist15"]
INDEX_COLUMNS = [
    "idx_close", "idx_prev_close5", "idx_day_ret", "idx_hist5", "idx_hist5_prev",
    "idx_hist15", "idx_hist15_prev", "idx_regime15", "idx_vr15", "idx_bar_no",
    "idx_enter_red_vol", "idx_available",
]
HABIT_COLUMNS = [
    "pd_high_mod", "pd_low_mod", "pd_gap", "pd_first15_ret", "pd_open_fade", "pd_morning_high",
    "pd_am_ret", "pd_pm_rebound", "pd_late_selloff", "pd_last15_ret", "pd_support_ratio",
    "pd_rs", "pd_open_fade_streak", "pd_pm_rebound_streak", "pd_late_selloff_streak",
    "pd_day_ret", "pd_path_sim",
]
SELECTION_COLUMNS = ["sel_amount5", "sel_above_ratio", "sel_hist_days"]
FRAME_COLUMNS = [*BASE_COLUMNS, *C15_COLUMNS, *FORMING_COLUMNS, *STOCK_COLUMNS,
                 *INDEX_COLUMNS, *HABIT_COLUMNS, "pd_turn_mods", *SELECTION_COLUMNS]


def build_decision_frame(bond_5m: pd.DataFrame | None, stock_5m: pd.DataFrame | None = None,
                         index_5m: pd.DataFrame | None = None) -> pd.DataFrame:
    """构建决策帧：每行=一个已完成的5分钟Bar（决策点），列=该时点可见的全部特征。

    所有滚动/递推指标只依赖 <=t 的Bar，因此整帧预计算后按行取值等价于逐时点重算。
    """
    f = _to_bars(bond_5m)
    if len(f) < 30:
        return empty_frame()
    f["day"] = f["dt"].dt.normalize()
    f["mod"] = f["dt"].dt.hour * 60 + f["dt"].dt.minute
    f = _add_indicators(f)
    f = _day_context(f)
    for c in ("low", "high", "close"):
        f[f"prev_{c}5"] = f[c].shift(1)
    f["hist_prev5"] = f["hist"].shift(1)
    f["ret3"] = f["close"] / f["close"].shift(3) - 1
    f["vr5_slot"] = _slot_vol_ratio(f)
    f["vr5"] = f["vr5_slot"].fillna(_roll_vol_ratio(f))
    f["bar_up"] = (f["close"] > f["open"]).astype(float)

    # ---- 15分钟：已完成Bar（按结束时刻向后对齐到决策点）----
    c15 = _aggregate_15m(f)
    c15p = _prefixed(c15, "c15_", tuple(c for c in c15.columns if c not in ("c15_end", "mod")))
    f = pd.merge_asof(f.sort_values("dt"), c15p.sort_values("c15_end"), left_on="dt",
                      right_on="c15_end", direction="backward")
    f["c15_age"] = (f["dt"] - f["c15_end"]).dt.total_seconds() / 60

    # ---- 15分钟：形成中的Bar（节点未走完的部分），用标准KDJ递推公式计算 ----
    f["b15"] = _bucket_end(f["dt"])
    grp = f.groupby("b15", sort=False)
    f["f15_bars"] = grp.cumcount() + 1
    f["f15_high"] = grp["high"].cummax()
    f["f15_low"] = grp["low"].cummin()
    f["f15_close"] = f["close"]
    at_node = (f["dt"] == f["b15"]).to_numpy()
    # 形成中Bar的前一根 = 本桶起点之前最后一根已完成的15分钟Bar。
    # 不能直接用"桶起点-15分钟"当键：午休与隔夜处该时刻不存在任何Bar。
    bucket_start = (f["b15"] - pd.Timedelta(minutes=NODE_MINUTES)).to_numpy(dtype="datetime64[ns]")
    c15_ends = c15p["c15_end"].to_numpy(dtype="datetime64[ns]")
    prev_pos = np.searchsorted(c15_ends, bucket_start, side="right") - 1
    valid = prev_pos >= 0

    def _lookup(column: str) -> np.ndarray:
        values = c15p[column].to_numpy(dtype=float)
        out = np.full(len(f), np.nan)
        out[valid] = values[prev_pos[valid]]
        return out

    f["f_kprev"], f["f_dprev"] = _lookup("c15_k"), _lookup("c15_d")
    ll = np.fmin(_lookup("c15_ll8"), f["f15_low"].to_numpy(dtype=float))
    hh = np.fmax(_lookup("c15_hh8"), f["f15_high"].to_numpy(dtype=float))
    with np.errstate(divide="ignore", invalid="ignore"):
        rsv = (f["f15_close"].to_numpy(dtype=float) - ll) / (hh - ll) * 100
    f["f_rsv"] = np.where(np.isfinite(rsv), rsv, 50.0)
    f["f_k"] = f["f_kprev"] + (f["f_rsv"] - f["f_kprev"]) / 3
    f["f_d"] = f["f_dprev"] + (f["f_k"] - f["f_dprev"]) / 3
    f["f_j"] = 3 * f["f_k"] - 2 * f["f_d"]
    forming = (f["f15_bars"].to_numpy() > 0) & ~at_node
    f["k15l"] = np.where(forming, f["f_k"], f["c15_k"])
    f["d15l"] = np.where(forming, f["f_d"], f["c15_d"])
    f["j15l"] = np.where(forming, f["f_j"], f["c15_j"])
    f["k15l_prev"] = np.where(forming, f["c15_k"], f["c15_k_prev"])
    f["d15l_prev"] = np.where(forming, f["c15_d"], f["c15_d_prev"])
    f["j15l_prev"] = np.where(forming, f["c15_j"], f["c15_j_prev"])
    f.loc[at_node, "f15_bars"] = 0
    f.loc[at_node, ["f15_close", "f15_high", "f15_low"]] = np.nan

    # ---- 节点相位：slot=0 节点当根(AT)；5 节点后5分钟(POST)；10 节点前5分钟(PRE) ----
    mod = f["mod"].to_numpy()
    slot = mod % NODE_MINUTES
    f["phase"] = np.where(slot == 0, "AT", np.where(slot == BAR_MINUTES, "POST", "PRE"))
    f["node_mod"] = mod + np.where(slot == 10, 5, 0) - np.where(slot == 5, 5, 0)

    f = _merge_external(f, _stock_frame(stock_5m))
    f = _merge_external(f, _index_frame(index_5m))
    f = _add_habits(f, c15)
    f = f.merge(_selection_features(f[["day", "close", "volume"]], c15), on="day", how="left")
    if "pd_turn_mods" not in f.columns:
        f["pd_turn_mods"] = pd.Series([[] for _ in range(len(f))], index=f.index, dtype=object)
    for col in FRAME_COLUMNS:
        if col not in f.columns:
            f[col] = np.nan
    return f[FRAME_COLUMNS].reset_index(drop=True)


def empty_frame() -> pd.DataFrame:
    return pd.DataFrame({c: pd.Series(dtype=object if c in ("phase", "idx_regime15", "pd_turn_mods")
                                      else "float64") for c in FRAME_COLUMNS})


def _merge_external(f: pd.DataFrame, ext: pd.DataFrame) -> pd.DataFrame:
    """把正股/指数的同一时刻特征并到决策帧；只接受时刻完全一致的Bar，缺失保持NaN。"""
    if ext is None or ext.empty:
        return f
    return pd.merge_asof(f.sort_values("dt"), ext.sort_values("dt"), on="dt",
                         direction="backward", tolerance=pd.Timedelta(seconds=1))


# ---------------------------------------------------------------------------
# 规则信号（向量化、无状态）
# ---------------------------------------------------------------------------
def _num(frame: pd.DataFrame, name: str) -> np.ndarray:
    return pd.to_numeric(frame[name], errors="coerce").to_numpy(dtype=float)


def _hhmm_to_minutes(value: int) -> int:
    return int(value) // 100 * 60 + int(value) % 100


def rule_signals(frame: pd.DataFrame, p: RuleParams) -> dict[str, np.ndarray]:
    """计算全部布尔信号。返回 dict[信号名 -> 与frame等长的bool数组]。

    每个信号只依赖同一行的特征，因此既可整帧批量计算，也可对单行调用。
    """
    p.validate()
    mod = _num(frame, "mod")
    phase = frame["phase"].to_numpy(dtype=object)
    in_window = np.isin(phase, np.asarray(p.entry_phases, dtype=object))
    time_ok = ((mod >= _hhmm_to_minutes(p.no_buy_before))
               & (mod <= _hhmm_to_minutes(p.last_entry)))
    regime = frame["idx_regime15"].to_numpy(dtype=object)
    idx_ok = _num(frame, "idx_available") >= 1
    red = (regime == "red") & idx_ok
    green = (regime == "green") & idx_ok
    idx_vr = _num(frame, "idx_vr15")
    gate_strong = red & (idx_vr >= p.gate_vol_ratio)
    hist5, hist5_prev = _num(frame, "idx_hist5"), _num(frame, "idx_hist5_prev")
    if p.gate_mode == "red":
        gate_ok = red
    elif p.gate_mode == "red_volume":
        gate_ok = gate_strong
    else:
        gate_ok = red | (idx_ok & (hist5 > 0) & (hist5_prev <= 0))

    j, jp, k = _num(frame, "j15l"), _num(frame, "j15l_prev"), _num(frame, "k15l")
    d, dp, kp = _num(frame, "d15l"), _num(frame, "d15l_prev"), _num(frame, "k15l_prev")
    low_k = k <= p.k_bottom_max
    kdj_at_bottom = (j <= p.j_bottom) & low_k
    kdj_decel = (j <= p.j_decel) & (j < jp) & ((j - jp) >= -p.j_decel_drop) & low_k
    kdj_near_bottom = kdj_at_bottom | kdj_decel
    kdj_bottom_turn = (j <= p.j_bottom) & (j >= jp)

    age = _num(frame, "c15_age")
    fresh = (age >= 0) & (age <= BAR_MINUTES)
    ck, ck_prev = _num(frame, "c15_k"), _num(frame, "c15_k_prev")
    cj, cj_prev = _num(frame, "c15_j"), _num(frame, "c15_j_prev")
    cd, cd_prev = _num(frame, "c15_d"), _num(frame, "c15_d_prev")
    turn_up = (((cj > cj_prev) & (ck > ck_prev))
               | ((ck > cd) & (ck_prev <= cd_prev)))
    c_close, c_open = _num(frame, "c15_close"), _num(frame, "c15_open")
    rebound = (c_close > c_open) & (c_close > _num(frame, "c15_close_prev"))
    vr15 = _num(frame, "c15_vr")
    vol_ok = vr15 >= p.vol_ratio_min
    close, open_ = _num(frame, "close"), _num(frame, "open")
    bar_up = close > open_
    vr5 = _num(frame, "vr5")
    momentum_up = bar_up & (close > _num(frame, "prev_close5")) & (vr5 >= p.vol_ratio_min)

    stock_strong = ((_num(frame, "stk_day_ret") > p.stock_strong_day_ret)
                    & (_num(frame, "stk_ret3") > 0)) | (_num(frame, "stk_hist15") > 0)
    above_ma = c_close >= _num(frame, "c15_ma20")
    breakout15 = fresh & (c_close > _num(frame, "c15_breakout_high")) & vol_ok
    ma5 = _num(frame, "c15_ma5")
    pullback_hold = (_num(frame, "low") <= ma5) & (close >= ma5) & (ck >= cd)

    drop = p.panic_drop_pct / 100
    panic_now = (_num(frame, "c15_ret") <= -drop) & (vr15 >= p.panic_vol_ratio)
    panic_prev = ((_num(frame, "c15_ret_prev") <= -drop)
                  & (_num(frame, "c15_vr_prev") >= p.panic_vol_ratio)
                  & (age <= 2 * BAR_MINUTES))
    recent_panic = panic_now | panic_prev
    panic_mid = np.where(panic_now, _num(frame, "c15_mid"),
                         np.where(panic_prev, _num(frame, "c15_mid_prev"), np.nan))
    panic_recovered = np.where(np.isfinite(panic_mid), close >= panic_mid,
                               close > _num(frame, "prev_close5"))
    panic_vol5 = vr5 >= p.panic_confirm_vol_ratio

    prev15_low = _num(frame, "c15_low_prev")
    support_hold = (_num(frame, "low") >= prev15_low) | (close >= prev15_low)
    idx5_turn_red = idx_ok & (hist5 > 0) & (hist5_prev <= 0)
    day_ret, idx_day_ret = _num(frame, "day_ret"), _num(frame, "idx_day_ret")
    rs_setup = support_hold & idx5_turn_red & (idx_day_ret < 0) & ((day_ret - idx_day_ret) > 0)

    window = p.habit_window_minutes
    afternoon = (mod >= p.habit_afternoon_buy[0]) & (mod <= p.habit_afternoon_buy[1])
    habit_buy = ((np.abs(mod - _num(frame, "pd_low_mod")) <= window)
                 | ((_num(frame, "pd_pm_rebound_streak") >= 1) & afternoon))
    morning_high = (mod >= p.habit_morning_high[0]) & (mod <= p.habit_morning_high[1])
    habit_avoid = ((np.abs(mod - _num(frame, "pd_high_mod")) <= window)
                   | ((_num(frame, "pd_morning_high") >= 1) & morning_high))
    habit_window = habit_buy & ~habit_avoid
    stock_strict = (_num(frame, "stk_day_ret") >= 0.01) | ((_num(frame, "stk_hist15") > 0)
                                                           & (_num(frame, "stk_ret3") > 0))
    sync_trigger = ((_num(frame, "idx_enter_red_vol") > 0) & idx_ok
                    & np.isin(phase, np.asarray(("AT", "POST"), dtype=object))
                    & stock_strict & (day_ret > 0))

    if p.entry_style == "kdj_node":
        t1 = in_window & kdj_near_bottom
    elif p.entry_style == "panic_rebound":
        t1 = in_window & recent_panic & kdj_bottom_turn
    elif p.entry_style == "ma_breakout":
        t1 = in_window & (breakout15 | pullback_hold)
    elif p.entry_style == "relative_strength":
        t1 = in_window & rs_setup
    elif p.entry_style == "intraday_habit":
        t1 = in_window & habit_window & kdj_near_bottom
    else:  # growth_sync
        t1 = in_window & sync_trigger
    if p.require_stock_entry:
        t1 = t1 & stock_strong

    if p.entry_style in ("kdj_node", "intraday_habit"):
        t2 = fresh & turn_up & rebound & vol_ok & bar_up
    elif p.entry_style == "panic_rebound":
        t2 = bar_up & panic_vol5 & panic_recovered
    else:
        t2 = momentum_up
    always = np.ones(len(frame), dtype=bool)
    t3 = (stock_strong if p.require_stock_strong else always) & (above_ma if p.require_above_ma20 else always)

    hist, hist_prev = _num(frame, "hist"), _num(frame, "hist_prev5")
    macd_green = (hist < 0) if p.green_mode == "state" else ((hist < 0) & (hist_prev >= 0))
    break_prev_low = close < _num(frame, "prev_low5")
    kdj_top_turn = ((j >= p.j_top) & (j < jp)) | ((k >= p.k_top) & (k < d) & (kp >= dp))
    sell_rule = kdj_top_turn & macd_green & (break_prev_low if p.require_break_prev_low else always)
    # 实际可下单的买入信号 = 规则触发 且 时段允许 且 市场门禁放行
    buy1 = t1 & time_ok & gate_ok
    buy2 = t2 & gate_ok
    buy3 = t3 & gate_ok
    return {
        "in_window": in_window, "time_ok": time_ok,
        "gate_red": red, "gate_green": green, "gate_strong": gate_strong, "gate_ok": gate_ok,
        "kdj_at_bottom": kdj_at_bottom, "kdj_decel": kdj_decel, "kdj_near_bottom": kdj_near_bottom,
        "kdj_bottom_turn": kdj_bottom_turn,
        "turn_up": turn_up, "rebound": rebound, "vol_ok": vol_ok, "bar_up": bar_up,
        "momentum_up": momentum_up, "fresh": fresh,
        "stock_strong": stock_strong, "above_ma": above_ma,
        "breakout15": breakout15, "pullback_hold": pullback_hold,
        "recent_panic": recent_panic, "rs_setup": rs_setup,
        "habit_window": habit_window, "sync_trigger": sync_trigger,
        "panic_vol5": panic_vol5, "panic_recovered": panic_recovered,
        "t1": t1, "t2": t2, "t3": t3, "buy1": buy1, "buy2": buy2, "buy3": buy3,
        "kdj_top_turn": kdj_top_turn, "macd_green": macd_green, "break_prev_low": break_prev_low,
        "sell_rule": sell_rule,
        "habit_late_exit": ((_num(frame, "pd_late_selloff_streak") >= 1)
                            & (mod >= _hhmm_to_minutes(p.habit_late_exit))),
        "habit_morning_exit": (_num(frame, "pd_morning_high") >= 1) & morning_high,
    }


# ---------------------------------------------------------------------------
# 原因清单
# ---------------------------------------------------------------------------
def _f(value: Any, digits: int = 2) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "缺失"
    return "缺失" if not np.isfinite(number) else f"{number:.{digits}f}"


def _pct(value: Any, digits: int = 2) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "缺失"
    return "缺失" if not np.isfinite(number) else f"{number * 100:+.{digits}f}%"


def hhmm(value: Any) -> str:
    """分钟数 -> "HH:MM"；缺失值显示"缺失"。"""
    try:
        minutes = int(value)
    except (TypeError, ValueError):
        return "缺失"
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


_hhmm = hhmm


def row_values(frame: pd.DataFrame, i: int) -> dict[str, Any]:
    """第 i 行特征的可 JSON 化视图（NaN -> None，时间 -> 字符串）。"""
    row = frame.iloc[i].to_dict()
    out: dict[str, Any] = {}
    for key, value in row.items():
        if isinstance(value, (pd.Timestamp,)):
            out[key] = value.strftime("%Y-%m-%d %H:%M:%S")
        elif isinstance(value, (np.generic,)):
            out[key] = None if pd.isna(value) else value.item()
        elif isinstance(value, float) and not np.isfinite(value):
            out[key] = None
        elif isinstance(value, list):
            out[key] = [int(x) for x in value]
        else:
            out[key] = value
    return out


ConditionFmt = Callable[[dict[str, Any]], str]

# (分组, 信号名, 中文说明, 取值格式)
CHECKLIST: tuple[tuple[str, str, str, ConditionFmt], ...] = (
    ("市场门禁", "gate_red", "创业板指15分钟MACD红区",
     lambda v: f"{'红区' if (v.get('idx_hist15') or 0) > 0 else '绿区' if (v.get('idx_hist15') or 0) < 0 else '数据缺失'}"
               f"，柱值 {_f(v.get('idx_hist15'))}"),
    ("市场门禁", "gate_strong", "红区且放量", lambda v: f"同时刻量比 {_f(v.get('idx_vr15'))}"),
    ("时间窗口", "in_window", "处于15分钟节点窗口",
     lambda v: f"{v.get('phase')} 相位，节点 {_hhmm(v.get('node_mod'))}"),
    ("时间窗口", "time_ok", "在允许建仓时段内", lambda v: f"当前 {_hhmm(v.get('mod'))}"),
    ("KDJ底部", "kdj_at_bottom", "15分钟KDJ已在底部区",
     lambda v: f"J {_f(v.get('j15l'), 1)} / K {_f(v.get('k15l'), 1)}"
               f"{'（形成中K线）' if (v.get('f15_bars') or 0) > 0 else ''}"),
    ("KDJ底部", "kdj_decel", "KDJ下行减速·快到底",
     lambda v: f"J {_f(v.get('j15l_prev'), 1)}→{_f(v.get('j15l'), 1)}"),
    ("KDJ底部", "kdj_bottom_turn", "暴跌后KDJ到底反抽",
     lambda v: f"J {_f(v.get('j15l_prev'), 1)}→{_f(v.get('j15l'), 1)}"),
    ("拐头放量", "turn_up", "15分钟KDJ拐头",
     lambda v: f"J {_f(v.get('c15_j_prev'), 1)}→{_f(v.get('c15_j'), 1)}，"
               f"K {_f(v.get('c15_k'), 1)} / D {_f(v.get('c15_d'), 1)}"),
    ("拐头放量", "rebound", "15分钟反弹收阳",
     lambda v: f"收 {_f(v.get('c15_close'), 3)}，开 {_f(v.get('c15_open'), 3)}"),
    ("拐头放量", "vol_ok", "反弹放量",
     lambda v: f"同时刻量比 {_f(v.get('c15_vr'))}（需≥{_f(v.get('_vol_ratio_min'))}）"),
    ("拐头放量", "bar_up", "5分钟收阳",
     lambda v: f"收 {_f(v.get('close'), 3)}，开 {_f(v.get('open'), 3)}"),
    ("拐头放量", "momentum_up", "5分钟放量上攻",
     lambda v: f"量比 {_f(v.get('vr5'))}，收 {_f(v.get('close'), 3)}"),
    ("正股与趋势", "stock_strong", "正股强势",
     lambda v: f"正股当日 {_pct(v.get('stk_day_ret'))}，近15分钟 {_pct(v.get('stk_ret3'))}"),
    ("正股与趋势", "above_ma", "转债站上15分钟MA20",
     lambda v: f"收 {_f(v.get('c15_close'), 3)}，MA20 {_f(v.get('c15_ma20'), 3)}"),
    ("正股与趋势", "breakout15", "放量突破近8根15分钟高点",
     lambda v: f"收 {_f(v.get('c15_close'), 3)}，前高 {_f(v.get('c15_breakout_high'), 3)}"),
    ("正股与趋势", "pullback_hold", "回踩15分钟MA5不破",
     lambda v: f"低 {_f(v.get('low'), 3)}，MA5 {_f(v.get('c15_ma5'), 3)}"),
    ("正股与趋势", "sync_trigger", "创业板进入红区且放量·正股联动",
     lambda v: f"正股当日 {_pct(v.get('stk_day_ret'))}，转债当日 {_pct(v.get('day_ret'))}"),
    ("暴跌反抽", "recent_panic", "近30分钟出现15分钟放量暴跌",
     lambda v: f"上一根15分钟 {_pct(v.get('c15_ret'))}，量比 {_f(v.get('c15_vr'))}"),
    ("暴跌反抽", "panic_vol5", "5分钟放量确认",
     lambda v: f"5分钟量比 {_f(v.get('vr5'))}"),
    ("暴跌反抽", "panic_recovered", "收复暴跌K线中点",
     lambda v: f"收 {_f(v.get('close'), 3)}，暴跌K线中点 {_f(v.get('c15_mid'), 3)}"),
    ("逆势抗跌", "rs_setup", "指数下跌而转债守住前一根15分钟低点",
     lambda v: f"指数当日 {_pct(v.get('idx_day_ret'))}，转债当日 {_pct(v.get('day_ret'))}"),
    ("日内习惯", "habit_window", "处于前一日规律对应的买入时段",
     lambda v: f"前一日低点 {_hhmm(v.get('pd_low_mod'))}，高点 {_hhmm(v.get('pd_high_mod'))}"),
    ("卖出条件", "kdj_top_turn", "15分钟KDJ高位拐头",
     lambda v: f"J {_f(v.get('j15l_prev'), 1)}→{_f(v.get('j15l'), 1)}，K {_f(v.get('k15l'), 1)} / D {_f(v.get('d15l'), 1)}"),
    ("卖出条件", "macd_green", "5分钟MACD绿柱", lambda v: f"柱值 {_f(v.get('hist'))}"),
    ("卖出条件", "break_prev_low", "跌破前一根5分钟最低点",
     lambda v: f"收 {_f(v.get('close'), 3)}，前低 {_f(v.get('prev_low5'), 3)}"),
)

# 各批次必须满足的信号；元组表示"任一满足即可"。
# t1 末尾的 stock_strong 只在 require_stock_entry 打开时生效（见 _required_keys）。
STAGE_REQUIREMENTS: dict[str, dict[str, tuple[Any, ...]]] = {
    "kdj_node": {"t1": ("gate_ok", "in_window", "time_ok", "kdj_near_bottom", "stock_strong"),
                 "t2": ("gate_ok", "turn_up", "rebound", "vol_ok", "bar_up"),
                 "t3": ("gate_ok", "stock_strong", "above_ma")},
    "intraday_habit": {"t1": ("gate_ok", "in_window", "time_ok", "habit_window", "kdj_near_bottom",
                              "stock_strong"),
                       "t2": ("gate_ok", "turn_up", "rebound", "vol_ok", "bar_up"),
                       "t3": ("gate_ok", "stock_strong", "above_ma")},
    "panic_rebound": {"t1": ("gate_ok", "in_window", "time_ok", "recent_panic", "kdj_bottom_turn",
                             "stock_strong"),
                      "t2": ("gate_ok", "bar_up", "panic_vol5", "panic_recovered"),
                      "t3": ("gate_ok", "stock_strong", "above_ma")},
    "ma_breakout": {"t1": ("gate_ok", "in_window", "time_ok", ("breakout15", "pullback_hold"),
                           "stock_strong"),
                    "t2": ("gate_ok", "momentum_up"),
                    "t3": ("gate_ok", "stock_strong", "above_ma")},
    "relative_strength": {"t1": ("gate_ok", "in_window", "time_ok", "rs_setup", "stock_strong"),
                          "t2": ("gate_ok", "momentum_up"),
                          "t3": ("gate_ok", "stock_strong", "above_ma")},
    "growth_sync": {"t1": ("gate_ok", "in_window", "time_ok", "sync_trigger", "stock_strong"),
                    "t2": ("gate_ok", "momentum_up"),
                    "t3": ("gate_ok", "stock_strong", "above_ma")},
}
SELL_REQUIREMENTS: tuple[Any, ...] = ("kdj_top_turn", "macd_green", "break_prev_low")
# 只出现在"必要条件"里、不单列清单项的复合条件
def _regime_text(value: Any) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "数据缺失"
    if not np.isfinite(number):
        return "数据缺失"
    return "红区" if number > 0 else "绿区" if number < 0 else "零轴"


EXTRA_NOTES: dict[str, tuple[str, ConditionFmt]] = {
    "gate_ok": ("创业板指门禁放行",
                lambda v: f"{_regime_text(v.get('idx_hist15'))}，柱值 {_f(v.get('idx_hist15'))}，"
                          f"量比 {_f(v.get('idx_vr15'))}"),
    "kdj_near_bottom": ("15分钟KDJ接近底部",
                        lambda v: f"J {_f(v.get('j15l'), 1)} / K {_f(v.get('k15l'), 1)}"),
}
_LABELS = {**{key: label for _group, key, label, _fmt in CHECKLIST},
           **{key: label for key, (label, _fmt) in EXTRA_NOTES.items()}}
_FORMATS = {**{key: fmt for _group, key, _label, fmt in CHECKLIST},
            **{key: fmt for key, (_label, fmt) in EXTRA_NOTES.items()}}


def checklist(frame: pd.DataFrame, i: int, p: RuleParams) -> list[dict[str, Any]]:
    """单个决策点的条件清单：每条条件是否满足 + 实际值（"为什么买/为什么没买"的原始依据）。"""
    sig = rule_signals(frame.iloc[[i]].reset_index(drop=True), p)
    values = row_values(frame, i)
    values["_vol_ratio_min"] = p.vol_ratio_min
    groups: dict[str, list[dict[str, Any]]] = {}
    for group, key, label, fmt in CHECKLIST:
        groups.setdefault(group, []).append({
            "key": key, "label": label, "ok": bool(sig[key][0]), "value": fmt(values),
        })
    return [{"group": name, "items": items} for name, items in groups.items()]


def _required_keys(p: RuleParams, stage: str) -> tuple[Any, ...]:
    keys = STAGE_REQUIREMENTS[p.entry_style][stage]
    if stage == "t1":
        keys = tuple(k for k in keys if k != "stock_strong" or p.require_stock_entry)
    if stage == "t3":
        keys = tuple(k for k in keys if k != "stock_strong" or p.require_stock_strong)
        keys = tuple(k for k in keys if k != "above_ma" or p.require_above_ma20)
    return keys


def requirement_notes(p: RuleParams, stage: str, sig: dict[str, np.ndarray], i: int,
                      frame: pd.DataFrame) -> tuple[list[str], list[str]]:
    """返回 (已满足条件的说明, 未满足条件及实际值)。stage 取 t1/t2/t3/sell。"""
    if stage == "sell":
        keys = SELL_REQUIREMENTS if p.require_break_prev_low else SELL_REQUIREMENTS[:2]
    else:
        keys = _required_keys(p, stage)
    values = row_values(frame, i)
    values["_vol_ratio_min"] = p.vol_ratio_min
    met, missed = [], []
    for item in keys:
        options = item if isinstance(item, tuple) else (item,)
        texts = [(key, f"{_LABELS[key]}（{_FORMATS[key](values)}）") for key in options]
        passed = [text for key, text in texts if bool(sig[key][i])]
        if passed:
            met.extend(passed if isinstance(item, tuple) else passed[:1])
        else:
            missed.append("或".join(text for _key, text in texts))
    return met, missed


def blocked_reason(p: RuleParams, sig: dict[str, np.ndarray], i: int, frame: pd.DataFrame) -> str:
    """建仓条件"差一点"时的拦截原因：列出首个未满足的必要条件。"""
    _met, missed = requirement_notes(p, "t1", sig, i, frame)
    return "；".join(missed[:2]) if missed else "条件满足"


# ---------------------------------------------------------------------------
# 选债
# ---------------------------------------------------------------------------
SELECTION_FEATURES: dict[str, tuple[str, float]] = {
    # 特征名: (中文说明, 缺省权重)
    "sel_amount5": ("近5日成交额", 0.30),
    "sel_above_ratio": ("均线之上运行占比", 0.20),
    "pd_rs": ("强于大盘", 0.15),
    "pd_support_ratio": ("抗跌不破前低", 0.15),
    "pd_pm_rebound_streak": ("午后反弹习惯", 0.10),
    "pd_path_sim": ("走势与前日接近", 0.10),
}


def select_pool(rows: pd.DataFrame, weights: dict[str, float], *, pool_size: int = 8,
                min_amount: float = 2e7, min_hist_days: float = 3) -> list[dict[str, Any]]:
    """对"当日 09:45 决策行"打分排序，返回带原因的选债结果。

    rows: 各候选债券在决策时刻的帧行（含 sel_*/pd_* 特征，每券一行）。
    """
    if rows is None or rows.empty:
        return []
    data = rows.reset_index(drop=True).copy()
    data["sel_amount5"] = pd.to_numeric(data["sel_amount5"], errors="coerce")
    data["sel_hist_days"] = pd.to_numeric(data["sel_hist_days"], errors="coerce")
    eligible = data[(data["sel_amount5"] >= float(min_amount))
                    & (data["sel_hist_days"] >= float(min_hist_days))]
    if eligible.empty:
        return []
    total = sum(max(0.0, float(w)) for w in weights.values()) or 1.0
    score = pd.Series(0.0, index=eligible.index)
    for feature, (label, default_weight) in SELECTION_FEATURES.items():
        weight = float(weights.get(feature, default_weight))
        if weight <= 0:
            continue
        rank = pd.to_numeric(eligible[feature], errors="coerce").rank(pct=True).fillna(0.0)
        score = score + weight * rank / total
    eligible = eligible.assign(score=score).sort_values("score", ascending=False).head(int(pool_size))
    out = []
    for position, (_idx, row) in enumerate(eligible.iterrows(), start=1):
        components = []
        for feature, (label, _w) in SELECTION_FEATURES.items():
            if float(weights.get(feature, SELECTION_FEATURES[feature][1])) <= 0:
                continue
            value = pd.to_numeric(pd.Series([row.get(feature)]), errors="coerce").iloc[0]
            if not np.isfinite(value):
                continue
            if feature == "sel_amount5":
                components.append(f"{label} {value / 1e8:.2f} 亿")
            elif feature == "pd_rs":
                components.append(f"{label} {value * 100:+.2f}%")
            elif feature.endswith("_streak"):
                components.append(f"{label} 连续{int(value)}日")
            else:
                components.append(f"{label} {value * 100:.0f}%")
        out.append({"code": str(row["code"]), "score": round(float(row["score"]), 4),
                    "rank": position, "components": components})
    return out
