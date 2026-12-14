# -*- coding: utf-8 -*-
"""可转债个券画像与候选规律挖掘。

只读取 SQLite 已沉淀行情，不在研究扫描中触发网络抓取。
所有自动发现结果初始均为 research，不自动晋升、不生成交易信号或订单。
"""
from __future__ import annotations

import json
import math
import threading
from itertools import combinations
from datetime import datetime
from typing import Any

import numpy as np
import pandas as pd

from . import store
from .indicators import kdj, macd


PROFILE_VERSION = 1
DISCOVERY_VERSION = 1
DEFAULT_FORWARD_BARS = (3, 6)
_scan_lock = threading.Lock()
_scan_thread: threading.Thread | None = None
_scan_state = {
    "running": False, "phase": "idle", "total": 0, "processed": 0,
    "candidate_count": 0, "error_count": 0, "insufficient_count": 0, "offset": 0,
    "last_batch": [], "started_at": None, "finished_at": None, "error": None,
}


def _finite(value: Any) -> float | None:
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (TypeError, ValueError):
        return None


def _ensure_tables() -> None:
    conn = store.connect()
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS behavior_profile_snapshot(
      code TEXT NOT NULL, timeframe TEXT NOT NULL, as_of TEXT NOT NULL,
      profile_version INTEGER NOT NULL, payload TEXT NOT NULL,
      PRIMARY KEY(code,timeframe,as_of));
    CREATE INDEX IF NOT EXISTS idx_behavior_profile_code
      ON behavior_profile_snapshot(code,timeframe,as_of);
    CREATE TABLE IF NOT EXISTS behavior_discovery_candidate(
      candidate_id TEXT PRIMARY KEY, code TEXT NOT NULL, timeframe TEXT NOT NULL,
      discovered_at TEXT NOT NULL, source_as_of TEXT NOT NULL,
      discovery_version INTEGER NOT NULL, pattern_key TEXT NOT NULL,
      sample_count INTEGER NOT NULL, win_rate REAL, mean_return_3 REAL,
      mean_return_6 REAL, median_return_6 REAL, mean_max_drawdown REAL,
      status TEXT NOT NULL, evidence_json TEXT NOT NULL);
    CREATE INDEX IF NOT EXISTS idx_behavior_candidate_code
      ON behavior_discovery_candidate(code,pattern_key,discovered_at);
    CREATE INDEX IF NOT EXISTS idx_tick_stock_ts
      ON market_tick(stock_code,ts);
    """)


def _prepare_bars(df: pd.DataFrame | None) -> pd.DataFrame:
    if df is None or df.empty:
        return pd.DataFrame()
    out = df.copy()
    if "datetime" not in out:
        if "dt" in out:
            out = out.rename(columns={"dt": "datetime"})
        else:
            return pd.DataFrame()
    out["datetime"] = pd.to_datetime(out["datetime"], errors="coerce")
    for col in ("open", "high", "low", "close", "volume"):
        if col not in out:
            out[col] = np.nan
        out[col] = pd.to_numeric(out[col], errors="coerce")
    out = out.dropna(subset=["datetime", "open", "high", "low", "close", "volume"])
    out = out.sort_values("datetime").drop_duplicates("datetime").reset_index(drop=True)
    out["trade_date"] = out["datetime"].dt.date.astype(str)
    return out


def extract_intraday_features(df: pd.DataFrame) -> tuple[pd.DataFrame, dict]:
    """计算因果分钟特征；所有滚动基准均 shift(1)，不含当前 bar。"""
    bars = _prepare_bars(df)
    if len(bars) < 30:
        return pd.DataFrame(), {"available": False, "reason": "分钟样本不足30根",
                                "bars": len(bars)}
    close = bars["close"]
    previous_close = close.shift(1)
    bars["ret_1"] = bars.groupby("trade_date")["close"].pct_change()
    bars["ret_3"] = bars.groupby("trade_date")["close"].pct_change(3)
    bars["ret_6"] = bars.groupby("trade_date")["close"].pct_change(6)
    bars["range_pct"] = (bars["high"] - bars["low"]) / close.replace(0, np.nan)
    bars["volume_base"] = bars["volume"].shift(1).rolling(20, min_periods=8).median()
    bars["volume_ratio"] = bars["volume"] / bars["volume_base"].replace(0, np.nan)
    bars["ma5"] = close.rolling(5, min_periods=5).mean()
    bars["ma20"] = close.rolling(20, min_periods=20).mean()
    bars["ma20_slope"] = bars["ma20"].pct_change(3)
    bars["atr_pct"] = (bars["high"] - bars["low"]).rolling(14, min_periods=5).mean() / close
    m = macd(close)
    k = kdj(bars)
    bars["macd_dif"] = m["dif"]
    bars["macd_dea"] = m["dea"]
    bars["macd_hist"] = m["hist"]
    bars["macd_turn_up"] = (bars["macd_dif"] > bars["macd_dea"]) & (
        bars["macd_dif"].shift(1) <= bars["macd_dea"].shift(1))
    bars["kdj_k"] = k["k"]
    bars["kdj_d"] = k["d"]
    bars["kdj_j"] = k["j"]
    bars["kdj_turn_up"] = (k["k"] > k["d"]) & (k["k"].shift(1) <= k["d"].shift(1))
    bars["bar_index"] = bars.groupby("trade_date").cumcount()
    bars["bars_in_session"] = bars.groupby("trade_date")["close"].transform("size")
    bars["minute_of_day"] = bars["datetime"].dt.hour * 60 + bars["datetime"].dt.minute
    bars["session_bucket"] = pd.cut(
        bars["minute_of_day"], bins=[0, 600, 720, 840, 960],
        labels=["早盘前段", "早盘后段", "午盘前段", "午盘后段"], include_lowest=True
    ).astype("string")

    daily = bars.groupby("trade_date").agg(
        open=("open", "first"), high=("high", "max"), low=("low", "min"),
        close=("close", "last"), volume=("volume", "sum"), bars=("close", "size")
    ).reset_index()
    daily["prev_close"] = daily["close"].shift(1)
    daily["day_return"] = daily["close"].pct_change()
    daily["day_range_pct"] = (daily["high"] - daily["low"]) / daily["prev_close"]
    daily["opening_gap_pct"] = daily["open"] / daily["prev_close"] - 1
    daily["intraday_reversal"] = daily["close"] / daily["open"] - 1
    valid = daily.dropna(subset=["day_return", "day_range_pct"])
    session = bars.groupby("session_bucket", observed=False).agg(
        count=("close", "count"), mean_return=("ret_1", "mean"),
        mean_range=("range_pct", "mean"), mean_volume_ratio=("volume_ratio", "mean")
    ).reset_index()
    summary = {
        "available": True,
        "bars": int(len(bars)),
        "trading_days": int(bars["trade_date"].nunique()),
        "first_bar": str(bars["datetime"].iloc[0]),
        "last_bar": str(bars["datetime"].iloc[-1]),
        "source_as_of": str(bars["datetime"].iloc[-1]),
        "volatility_5m_mean_pct": _finite(bars["range_pct"].mean()),
        "volatility_5m_median_pct": _finite(bars["range_pct"].median()),
        "return_3bar_std": _finite(bars["ret_3"].std()),
        "volume_ratio_median": _finite(bars["volume_ratio"].median()),
        "ma20_hold_ratio": _finite((bars["close"] >= bars["ma20"]).mean()),
        "macd_bull_ratio": _finite((bars["macd_dif"] > bars["macd_dea"]).mean()),
        "kdj_oversold_ratio": _finite((bars["kdj_j"] < 20).mean()),
        "daily_mean_return": _finite(valid["day_return"].mean()),
        "daily_mean_range_pct": _finite(valid["day_range_pct"].mean()),
        "opening_gap_fade_rate": (
            _finite(((daily["opening_gap_pct"] > 0.01) &
                     (daily["intraday_reversal"] < -0.003)).sum() /
                    (daily["opening_gap_pct"] > 0.01).sum())
            if (daily["opening_gap_pct"] > 0.01).sum() else None
        ),
        "session_profile": [
            {k: (str(v) if isinstance(v, (np.generic,)) else _finite(v) if isinstance(v, (float, int)) else v)
             for k, v in row.items()}
            for row in session.to_dict("records")
        ],
    }
    return bars, summary


def _forward_metrics(bars: pd.DataFrame, signal_indices: list[int]) -> dict:
    # 内部调用方和测试均可传入原始行情；统一补齐 trade_date 并规范排序。
    bars = _prepare_bars(bars)
    samples = []
    # 六根bar持有窗口内不重复计数，避免高度重叠的收益样本虚增有效样本数。
    compact_indices = []
    for idx in sorted(set(int(i) for i in signal_indices)):
        if not compact_indices or idx - compact_indices[-1] >= 6:
            compact_indices.append(idx)
    for idx in compact_indices:
        if idx + 6 >= len(bars):
            continue
        entry = float(bars.iloc[idx]["close"])
        if not math.isfinite(entry) or entry <= 0:
            continue
        future3 = bars.iloc[idx + 1:idx + 4]
        future6 = bars.iloc[idx + 1:idx + 7]
        signal_day = bars.iloc[idx]["trade_date"]
        if future6.empty or not (future6["trade_date"] == signal_day).all():
            continue
        ret3 = float(future3.iloc[-1]["close"] / entry - 1)
        ret6 = float(future6.iloc[-1]["close"] / entry - 1)
        adverse = float(future6["low"].min() / entry - 1)
        favorable = float(future6["high"].max() / entry - 1)
        samples.append({
            "signal_time": str(bars.iloc[idx]["datetime"]),
            "return_3": ret3, "return_6": ret6,
            "max_adverse_6": adverse, "max_favorable_6": favorable,
        })
    if not samples:
        return {"sample_count": 0}
    df = pd.DataFrame(samples)
    returns = df["return_6"].astype(float)
    wins = returns[returns > 0]
    losses = returns[returns < 0]
    gross_profit = float(wins.sum())
    gross_loss = float(-losses.sum())
    avg_win = _finite(wins.mean()) if len(wins) else None
    avg_loss = _finite(losses.mean()) if len(losses) else None
    profit_factor = _finite(gross_profit / gross_loss) if gross_loss > 0 else None
    payoff_ratio = (
        _finite(avg_win / abs(avg_loss))
        if avg_win is not None and avg_loss is not None and avg_loss < 0 else None
    )
    return {
        "sample_count": len(df),
        "win_rate_3": _finite((df["return_3"] > 0).mean()),
        "win_rate_6": _finite((returns > 0).mean()),
        "mean_return_3": _finite(df["return_3"].mean()),
        "mean_return_6": _finite(returns.mean()),
        "median_return_6": _finite(returns.median()),
        "mean_max_drawdown": _finite(df["max_adverse_6"].mean()),
        "mean_max_adverse_6": _finite(df["max_adverse_6"].mean()),
        "mean_max_favorable_6": _finite(df["max_favorable_6"].mean()),
        "average_win_6": avg_win,
        "average_loss_6": avg_loss,
        "profit_factor_6": profit_factor,
        "payoff_ratio_6": payoff_ratio,
        "expectancy_6": _finite(returns.mean()),
        "gross_only": True,
        "cost_model_included": False,
        "events": samples,
    }


def _discover_double_bottom(bars: pd.DataFrame) -> dict:
    """二次探底候选：按交易日识别，局部低点在右侧两根bar后才确认。"""
    signals = []
    for _, day in bars.groupby("trade_date", sort=True):
        original_indices = day.index.to_list()
        day = day.reset_index(drop=True)
        if len(day) < 12:
            continue
        lows = day["low"].to_numpy(dtype=float)
        volumes = day["volume_ratio"].to_numpy(dtype=float)
        troughs = []
        for i in range(2, len(day) - 2):
            if lows[i] <= min(lows[i - 2:i + 3]):
                troughs.append((i, i + 2))
        for p in range(1, len(troughs)):
            first_i, _ = troughs[p - 1]
            second_i, second_confirm = troughs[p]
            if second_i - first_i < 3 or second_i - first_i > 18:
                continue
            first_low, second_low = lows[first_i], lows[second_i]
            if first_low <= 0 or second_low < first_low * 0.992 or second_low > first_low * 1.012:
                continue
            if second_confirm >= len(day) - 6:
                continue
            first_vol, second_vol = volumes[first_i], volumes[second_i]
            if not np.isfinite(first_vol) or not np.isfinite(second_vol) or first_vol <= 0:
                continue
            if second_vol <= first_vol * 1.05:
                signals.append(int(original_indices[second_confirm]))
    return _forward_metrics(bars, signals)

def _discover_ma_rebound(bars: pd.DataFrame) -> dict:
    near_ma = (bars["low"] <= bars["ma20"] * 1.003) & (
        bars["low"] >= bars["ma20"] * 0.985
    )
    held = (bars["close"] >= bars["ma20"]) & (bars["ma20_slope"] > 0)
    signals = (near_ma & held).fillna(False)
    # 相邻触发合并为一个事件，避免同一波反弹重复计数。
    idx = np.flatnonzero(signals.to_numpy())
    compact = []
    for i in idx:
        if not compact or i - compact[-1] >= 4:
            compact.append(int(i))
    return _forward_metrics(bars, compact)


def _discover_opening_fade(bars: pd.DataFrame) -> dict:
    signals = []
    for _, day in bars.groupby("trade_date", sort=True):
        if len(day) < 4:
            continue
        first = day.iloc[0]
        previous = bars[bars["datetime"] < first["datetime"]]
        if previous.empty:
            continue
        prev_day = previous[previous["trade_date"] != first["trade_date"]]
        if prev_day.empty:
            continue
        prev_close = float(prev_day.iloc[-1]["close"])
        opening_gap = float(first["open"] / prev_close - 1)
        first_15_return = float(day.iloc[min(2, len(day)-1)]["close"] / first["open"] - 1)
        if opening_gap >= 0.01 and first_15_return <= -0.003:
            signals.append(int(day.index[min(2, len(day)-1)]))
    return _forward_metrics(bars, signals)


def _discover_relative_weakness(bond: pd.DataFrame, stock: pd.DataFrame | None) -> dict:
    stock_bars = _prepare_bars(stock)
    if stock_bars.empty:
        return {"sample_count": 0, "unavailable": "本地没有对应正股分钟数据"}
    stock_bars["ret_3"] = stock_bars.groupby("trade_date")["close"].pct_change(3)
    stock_bars["stock_prior_rise"] = stock_bars["ret_3"].shift(3)
    left = bond[["datetime", "close", "ret_3"]].copy()
    right = stock_bars[["datetime", "close", "ret_3", "stock_prior_rise"]].copy()
    left = left.rename(columns={"close": "bond_close", "ret_3": "bond_ret_3"})
    right = right.rename(columns={"close": "stock_close", "ret_3": "stock_ret_3"})
    joined = left.merge(right, on="datetime", how="inner")
    if len(joined) < 30:
        return {"sample_count": 0, "unavailable": "正股与转债分钟时间戳重合样本不足"}
    joined["relative"] = joined["bond_ret_3"] - joined["stock_ret_3"]
    # 正股短线回落且转债进一步弱于正股，记录为弱势事件；信号之后评估转债继续回撤。
    signals = joined.index[
        (joined["stock_prior_rise"] > 0.002) &
        (joined["stock_ret_3"] < -0.002) &
        (joined["relative"] < -0.01)
    ].tolist()
    # 映射到转债原始 bars 的位置。
    positions = {ts: i for i, ts in enumerate(bond["datetime"])}
    indices = [positions[joined.iloc[i]["datetime"]] for i in signals
               if joined.iloc[i]["datetime"] in positions]
    return _forward_metrics(bond, indices)



def _mine_feature_patterns(bars: pd.DataFrame, min_events: int = 8,
                           max_candidates: int = 12) -> dict[str, dict]:
    """从特征状态中挖掘单因子/双因子候选组合，不预设固定交易规则。"""
    range_base = bars["range_pct"].shift(1).rolling(20, min_periods=8).median()
    masks = {
        "ret3_down": bars["ret_3"] <= -0.005,
        "ret3_up": bars["ret_3"] >= 0.005,
        "volume_surge": bars["volume_ratio"] >= 1.5,
        "volume_dry": bars["volume_ratio"] <= 0.7,
        "ma20_support": (bars["low"] <= bars["ma20"] * 1.003) &
                        (bars["close"] >= bars["ma20"]),
        "ma20_above": bars["close"] > bars["ma20"],
        "ma20_rising": bars["ma20_slope"] > 0,
        "ma20_falling": bars["ma20_slope"] < 0,
        "macd_bull": bars["macd_dif"] > bars["macd_dea"],
        "macd_turn_up": bars["macd_turn_up"],
        "macd_bear": bars["macd_dif"] < bars["macd_dea"],
        "kdj_oversold": bars["kdj_j"] < 20,
        "kdj_turn_up": bars["kdj_turn_up"],
        "range_expand": bars["range_pct"] > range_base * 1.5,
    }
    available = {
        key: value.fillna(False).astype(bool)
        for key, value in masks.items()
    }
    definitions = [(key, mask) for key, mask in available.items()]
    definitions.extend(
        (left + "+" + right, available[left] & available[right])
        for left, right in combinations(available, 2)
    )
    candidates = []
    for key, mask in definitions:
        indices = np.flatnonzero(mask.to_numpy())
        evidence = _forward_metrics(bars, indices.tolist())
        if evidence.get("sample_count", 0) < min_events:
            continue
        mean_return = evidence.get("mean_return_6")
        score = abs(mean_return or 0.0) * math.sqrt(evidence["sample_count"])
        evidence["discovery_kind"] = "automatic_feature_combination"
        evidence["feature_conditions"] = key.split("+")
        candidates.append((score, key, evidence))
    candidates.sort(key=lambda item: (item[0], item[2]["sample_count"]), reverse=True)
    return {key: evidence for _, key, evidence in candidates[:max_candidates]}



def discover_bond_patterns(code: str, bars: pd.DataFrame,
                           stock_bars: pd.DataFrame | None = None) -> list[dict]:
    prepared, summary = extract_intraday_features(bars)
    if not summary["available"]:
        return []
    discovered_at = datetime.now().isoformat(timespec="seconds")
    patterns = {
        "opening_gap_fade": _discover_opening_fade(prepared),
        "second_bottom_volume_contraction": _discover_double_bottom(prepared),
        "ma20_hold_rebound": _discover_ma_rebound(prepared),
        "bond_weak_vs_equity": _discover_relative_weakness(prepared, stock_bars),
    }
    # 自动特征组合挖掘：从本券历史bar中搜索此前未人工命名的候选行为。
    patterns.update({
        "auto:" + key: evidence
        for key, evidence in _mine_feature_patterns(prepared).items()
    })
    results = []
    for key, evidence in patterns.items():
        count = int(evidence.get("sample_count", 0))
        if count == 0:
            continue
        results.append({
            "candidate_id": f"{code}:{key}:v{DISCOVERY_VERSION}:{summary['source_as_of']}",
            "code": code,
            "timeframe": "5",
            "pattern_key": key,
            "status": "research",
            "sample_count": count,
            "win_rate": evidence.get("win_rate_6"),
            "mean_return_3": evidence.get("mean_return_3"),
            "mean_return_6": evidence.get("mean_return_6"),
            "median_return_6": evidence.get("median_return_6"),
            "mean_max_drawdown": evidence.get("mean_max_drawdown"),
            "discovered_at": discovered_at,
            "source_as_of": summary["source_as_of"],
            "evidence": evidence,
            "validation": {
                "validated": False,
                "reason": "仅为单券历史候选统计，尚未完成费用滑点、样本外、跨券和市场环境验证",
            },
        })
    return results


def _save_results(code: str, summary: dict, candidates: list[dict]) -> None:
    _ensure_tables()
    as_of = summary.get("source_as_of") or datetime.now().isoformat(timespec="seconds")
    payload = json.dumps(summary, ensure_ascii=False, allow_nan=False, default=str)
    with store.connect() as conn:
        # 新画像生成时，先将该券上一次仍活跃的候选标为 stale；
        # 本次重新发现的模式再以新 source_as_of 写入 research。
        conn.execute(
            """UPDATE behavior_discovery_candidate
               SET status='stale'
               WHERE code=? AND timeframe='5'
                 AND status IN (
                     'research',
                     'oos_passed_pending_cross_bond',
                     'insufficient_evidence'
                 )""",
            (code,),
        )
        conn.execute(
            """INSERT OR REPLACE INTO behavior_profile_snapshot
               (code,timeframe,as_of,profile_version,payload) VALUES (?,?,?,?,?)""",
            (code, "5", as_of, PROFILE_VERSION, payload),
        )
        for item in candidates:
            evidence = json.dumps(item["evidence"], ensure_ascii=False, allow_nan=False, default=str)
            conn.execute(
                """INSERT OR REPLACE INTO behavior_discovery_candidate
                   (candidate_id,code,timeframe,discovered_at,source_as_of,discovery_version,
                    pattern_key,sample_count,win_rate,mean_return_3,mean_return_6,
                    median_return_6,mean_max_drawdown,status,evidence_json)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (item["candidate_id"], code, "5", item["discovered_at"], item["source_as_of"],
                 DISCOVERY_VERSION, item["pattern_key"], item["sample_count"], item["win_rate"],
                 item["mean_return_3"], item["mean_return_6"], item["median_return_6"],
                 item["mean_max_drawdown"], "research", evidence),
            )


def _ticks_to_bars(code: str, price_column: str = "price") -> pd.DataFrame:
    """将全市场10秒tick快照因果聚合为5分钟bar；成交量使用日内累计量差分。"""
    if price_column == "price":
        query = "SELECT ts,price,volume FROM market_tick WHERE code=? ORDER BY ts"
        raw = pd.read_sql_query(query, store.connect(), params=(code,))
    else:
        query = """SELECT ts,AVG(stock_price) AS price,NULL AS volume
                   FROM market_tick WHERE stock_code=? AND stock_price IS NOT NULL
                   GROUP BY ts ORDER BY ts"""
        raw = pd.read_sql_query(query, store.connect(), params=(code,))
    if raw.empty:
        return pd.DataFrame()
    raw["datetime"] = pd.to_datetime(raw["ts"], errors="coerce")
    raw["price"] = pd.to_numeric(raw["price"], errors="coerce")
    raw = raw.dropna(subset=["datetime", "price"])
    raw = raw[raw["price"] > 0].sort_values("datetime")
    if raw.empty:
        return pd.DataFrame()
    raw["trade_date"] = raw["datetime"].dt.date.astype(str)
    if "volume" in raw and raw["volume"].notna().any():
        raw["volume"] = pd.to_numeric(raw["volume"], errors="coerce")
        raw["volume_delta"] = raw.groupby("trade_date")["volume"].diff()
        first = raw.groupby("trade_date").cumcount() == 0
        raw.loc[first, "volume_delta"] = raw.loc[first, "volume"].clip(lower=0)
        raw["volume_delta"] = raw["volume_delta"].clip(lower=0).fillna(0)
    else:
        raw["volume_delta"] = 0.0
    minute = raw["datetime"].dt.hour * 60 + raw["datetime"].dt.minute
    raw = raw[(minute >= 570) & (((minute <= 690)) | ((minute >= 780) & (minute <= 900)))]
    if raw.empty:
        return pd.DataFrame()
    raw["bucket"] = raw["datetime"].dt.floor("5min")
    bars = raw.groupby("bucket", sort=True).agg(
        open=("price", "first"), high=("price", "max"), low=("price", "min"),
        close=("price", "last"), volume=("volume_delta", "sum")
    ).reset_index().rename(columns={"bucket": "datetime"})
    bars["date"] = bars["datetime"].dt.normalize()
    return bars


def _load_research_bars(code: str) -> tuple[pd.DataFrame, str]:
    """合并本地精确5分钟bar与全市场tick重采样数据，精确bar优先。"""
    minute = store.load_minute("bond", code, "5")
    ticks = _ticks_to_bars(code)
    if minute.empty:
        return ticks, "market_tick_derived_5m"
    if ticks.empty:
        return minute, "minute_bar_5m"
    merged = pd.concat([ticks, minute], ignore_index=True)
    merged = merged.sort_values("datetime").drop_duplicates("datetime", keep="last")
    return merged.reset_index(drop=True), "minute_bar_plus_market_tick"


def _load_stock_research_bars(stock_code: str) -> pd.DataFrame:
    if not stock_code:
        return pd.DataFrame()
    minute = store.load_minute("stock", stock_code, "5")
    if len(minute) >= 30:
        return minute
    ticks = _ticks_to_bars(stock_code, price_column="stock_price")
    if minute.empty:
        return ticks
    if ticks.empty:
        return minute
    merged = pd.concat([ticks, minute], ignore_index=True)
    return merged.sort_values("datetime").drop_duplicates("datetime", keep="last").reset_index(drop=True)


def scan_bond_universe(limit: int = 100, offset: int = 0) -> dict:
    """扫描 universe 全部在市转债；优先分钟bar，缺失时从全市场tick重建5分钟bar。"""
    limit = max(1, min(int(limit), 300))
    offset = max(0, int(offset))
    conn = store.connect()
    rows = conn.execute(
        """SELECT code, COALESCE(name, '') AS name,
                  COALESCE(stock_code, '') AS stock_code
           FROM universe ORDER BY code LIMIT ? OFFSET ?""", (limit, offset)
    ).fetchall()
    total = conn.execute("SELECT COUNT(*) FROM universe").fetchone()[0]
    available = conn.execute(
        """SELECT COUNT(DISTINCT code) FROM (
             SELECT code FROM minute_bar WHERE asset='bond' AND period='5'
             UNION SELECT code FROM market_tick WHERE price IS NOT NULL
           )"""
    ).fetchone()[0]
    scanned, insufficient, errors, candidate_total = [], [], [], 0
    for code, name, stock_code in rows:
        try:
            bars, source = _load_research_bars(code)
            prepared, summary = extract_intraday_features(bars)
            if not summary["available"]:
                insufficient.append({
                    "code": code, "name": name, "bars": summary.get("bars", 0),
                    "source": source,
                })
                continue
            summary["source"] = source
            stock_bars = _load_stock_research_bars(stock_code)
            candidates = discover_bond_patterns(code, prepared, stock_bars)
            _save_results(code, summary, candidates)
            candidate_total += len(candidates)
            scanned.append({
                "code": code, "name": name, "bars": summary["bars"],
                "trading_days": summary["trading_days"],
                "source_as_of": summary["source_as_of"],
                "source": source,
                "candidate_count": len(candidates),
            })
        except Exception as exc:
            errors.append({"code": code, "error": str(exc)[:300]})
    return {
        "total_universe_bonds": int(total),
        "total_with_5m_data": int(available),
        "offset": offset,
        "requested": limit,
        "next_offset": offset + len(rows) if offset + len(rows) < total else None,
        "scanned_count": len(scanned),
        "insufficient_count": len(insufficient),
        "error_count": len(errors),
        "candidate_count": candidate_total,
        "scanned": scanned,
        "insufficient": insufficient,
        "errors": errors,
        "note": "扫描universe全部转债；优先使用本地5分钟bar，缺失时将全市场10秒tick按日内累计成交量差分重建5分钟bar。数据不足者明确列出。候选均为research，收益为毛收益且不含费用滑点。",
    }

def get_bond_behavior(code: str) -> dict:
    _ensure_tables()
    conn = store.connect()
    profile = conn.execute(
        """SELECT as_of,payload FROM behavior_profile_snapshot
           WHERE code=? AND timeframe='5' ORDER BY as_of DESC LIMIT 1""", (code,)
    ).fetchone()
    rows = conn.execute(
        """SELECT candidate_id,pattern_key,sample_count,win_rate,mean_return_3,
                  mean_return_6,median_return_6,mean_max_drawdown,status,
                  discovered_at,source_as_of,evidence_json
           FROM behavior_discovery_candidate WHERE code=? ORDER BY discovered_at DESC,pattern_key""",
        (code,)
    ).fetchall()
    candidates = [{
        "candidate_id": r[0], "pattern_key": r[1], "sample_count": r[2],
        "win_rate": r[3], "mean_return_3": r[4], "mean_return_6": r[5],
        "median_return_6": r[6], "mean_max_drawdown": r[7], "status": r[8],
        "discovered_at": r[9], "source_as_of": r[10], "evidence": json.loads(r[11]),
    } for r in rows]
    return {
        "code": code,
        "profile": json.loads(profile[1]) if profile else None,
        "profile_as_of": profile[0] if profile else None,
        "candidates": candidates,
        "note": "历史画像和候选规律来自本地实际分钟数据；候选规律未经样本外和成本验证，不是交易建议。",
    }


def research_status() -> dict:
    _ensure_tables()
    conn = store.connect()
    total = conn.execute("SELECT COUNT(*) FROM universe").fetchone()[0]
    available = conn.execute(
        """SELECT COUNT(DISTINCT code) FROM (
             SELECT code FROM minute_bar WHERE asset='bond' AND period='5'
             UNION SELECT code FROM market_tick WHERE price IS NOT NULL
           )"""
    ).fetchone()[0]
    profiled = conn.execute(
        "SELECT COUNT(DISTINCT code) FROM behavior_profile_snapshot WHERE timeframe='5'"
    ).fetchone()[0]
    candidates = conn.execute(
        "SELECT COUNT(*) FROM behavior_discovery_candidate WHERE status IN ('research','oos_passed_pending_cross_bond','insufficient_evidence')"
    ).fetchone()[0]
    return {
        "timeframe": "5",
        "total_universe_bonds": int(total),
        "total_with_5m_data": int(available),
        "profiled_bonds": int(profiled),
        "research_candidates": int(candidates),
        "coverage_ratio": round(profiled / total, 4) if total else 0.0,
        "auto_validation": False,
        "auto_strategy_change": False,
        "scan": scan_progress(),
        "data_source": "local_sqlite_only",
    }




def evaluate_event_samples(events: list[dict], cost_bps: float = 30.0,
                           min_train: int = 20, min_test: int = 20) -> dict:
    """按时间先后切分训练/样本外事件；只给出单券OOS证据，不晋升全局规律。"""
    if cost_bps < 0 or cost_bps > 500:
        raise ValueError("round-trip cost bps must be between 0 and 500")
    ordered = sorted(events or [], key=lambda item: item.get("signal_time", ""))
    n = len(ordered)
    split = int(n * 0.6)
    train, test = ordered[:split], ordered[split:]
    if len(train) < min_train or len(test) < min_test:
        return {
            "status": "insufficient_evidence",
            "event_count": n, "train_count": len(train), "test_count": len(test),
            "cost_bps": cost_bps,
            "reason": "时间外样本不足；不能判断规律有效",
            "global_rule_promotion_allowed": False,
        }

    cost = cost_bps / 10000.0

    def metrics(rows):
        returns = np.asarray([float(row["return_6"]) - cost for row in rows], dtype=float)
        wins = int((returns > 0).sum())
        count = len(returns)
        win_rate = wins / count if count else 0.0
        # Wilson 95% lower bound，避免小样本高胜率造成过度乐观。
        z = 1.96
        denom = 1 + z * z / count
        center = win_rate + z * z / (2 * count)
        margin = z * math.sqrt((win_rate * (1 - win_rate) + z * z / (4 * count)) / count)
        lower = (center - margin) / denom
        return {
            "count": count,
            "win_rate_net": round(win_rate, 4),
            "mean_return_6_net": _finite(returns.mean()),
            "median_return_6_net": _finite(np.median(returns)),
            "wilson_95_lower": round(lower, 4),
            "mean_max_adverse": _finite(np.mean([float(row["max_adverse_6"]) for row in rows])),
        }

    train_metrics, test_metrics = metrics(train), metrics(test)
    passed = (
        train_metrics["mean_return_6_net"] is not None and
        train_metrics["mean_return_6_net"] > 0 and
        test_metrics["mean_return_6_net"] is not None and
        test_metrics["mean_return_6_net"] > 0 and
        test_metrics["win_rate_net"] >= 0.60 and
        test_metrics["wilson_95_lower"] >= 0.40
    )
    return {
        "status": "oos_passed_pending_cross_bond" if passed else "research",
        "event_count": n, "train_count": len(train), "test_count": len(test),
        "split_method": "chronological_60_40",
        "cost_bps": cost_bps,
        "train": train_metrics,
        "out_of_sample": test_metrics,
        "reason": (
            "单券时间外样本初步通过；仍需跨券复现、跨市场环境、成本压力和多重检验"
            if passed else "未达到样本外正期望/胜率/置信下界门槛"
        ),
        "global_rule_promotion_allowed": False,
    }


def validate_bond_candidate(code: str, pattern_key: str,
                            cost_bps: float = 30.0) -> dict:
    """对单券候选执行时间外验证；通过也只进入待跨券复现状态。"""
    bars, source = _load_research_bars(code)
    prepared, summary = extract_intraday_features(bars)
    if not summary.get("available"):
        return {"code": code, "pattern_key": pattern_key,
                "status": "insufficient_evidence", "reason": "分钟历史不足", "source": source}
    stock_code = ""
    row = store.connect().execute(
        "SELECT stock_code FROM universe WHERE code=?", (code,)
    ).fetchone()
    if row:
        stock_code = row[0] or ""
    stock = _load_stock_research_bars(stock_code) if stock_code else None
    pattern_functions = {
        "opening_gap_fade": lambda: _discover_opening_fade(prepared),
        "second_bottom_volume_contraction": lambda: _discover_double_bottom(prepared),
        "ma20_hold_rebound": lambda: _discover_ma_rebound(prepared),
        "bond_weak_vs_equity": lambda: _discover_relative_weakness(prepared, stock),
    }
    # 自动挖掘规律使用 auto: 前缀，不属于固定命名规则表；必须先分流，
    # 否则前端对截图中大量 auto:* 候选点击“样本外验证”会被错误地 400 拒绝。
    if pattern_key.startswith("auto:"):
        feature_key = pattern_key[5:]
        if not feature_key:
            raise ValueError("candidate pattern key is empty")
        evidence = _mine_feature_patterns(prepared).get(feature_key)
    elif pattern_key in pattern_functions:
        evidence = pattern_functions[pattern_key]()
    else:
        raise ValueError("unknown behavior discovery pattern")
    if evidence is None:
        raise ValueError("candidate pattern no longer exists in current source data")
    result = evaluate_event_samples(evidence.get("events", []), cost_bps=cost_bps)
    result.update({
        "code": code, "pattern_key": pattern_key, "source": source,
        "source_as_of": summary.get("source_as_of"),
        "gross_evidence": {k: v for k, v in evidence.items() if k != "events"},
    })
    _ensure_tables()
    conn = store.connect()
    row = conn.execute(
        """SELECT candidate_id,evidence_json FROM behavior_discovery_candidate
           WHERE code=? AND pattern_key=? ORDER BY discovered_at DESC LIMIT 1""",
        (code, pattern_key),
    ).fetchone()
    if row:
        stored = json.loads(row[1])
        stored["validation"] = result
        conn.execute(
            "UPDATE behavior_discovery_candidate SET status=?,evidence_json=? WHERE candidate_id=?",
            (result["status"], json.dumps(stored, ensure_ascii=False, allow_nan=False, default=str), row[0]),
        )
    return result


def start_universe_scan(batch_size: int = 100) -> dict:
    """启动后台全市场扫描；重复点击不会并发启动第二个扫描器。"""
    global _scan_thread
    batch_size = max(10, min(int(batch_size), 200))
    with _scan_lock:
        if _scan_state["running"]:
            return {"started": False, "reason": "already_running", "scan": dict(_scan_state)}
        _scan_state.update({
            "running": True, "phase": "scanning", "total": 0, "processed": 0,
            "candidate_count": 0, "error_count": 0, "insufficient_count": 0, "offset": 0,
            "last_batch": [], "started_at": datetime.now().isoformat(timespec="seconds"),
            "finished_at": None, "error": None,
        })

        def worker():
            try:
                first = scan_bond_universe(limit=batch_size, offset=0)
                with _scan_lock:
                    _scan_state["total"] = first["total_universe_bonds"]
                    _scan_state["processed"] += first["scanned_count"] + first["insufficient_count"] + first["error_count"]
                    _scan_state["candidate_count"] += first["candidate_count"]
                    _scan_state["error_count"] += first["error_count"]
                    _scan_state["insufficient_count"] += first["insufficient_count"]
                    _scan_state["offset"] = first["next_offset"] if first["next_offset"] is not None else first["total_universe_bonds"]
                    _scan_state["last_batch"] = first["scanned"][-20:]
                next_offset = first["next_offset"]
                while next_offset is not None:
                    result = scan_bond_universe(limit=batch_size, offset=next_offset)
                    with _scan_lock:
                        _scan_state["processed"] += (
                            result["scanned_count"] + result["insufficient_count"] + result["error_count"]
                        )
                        _scan_state["candidate_count"] += result["candidate_count"]
                        _scan_state["error_count"] += result["error_count"]
                        _scan_state["insufficient_count"] += result["insufficient_count"]
                        _scan_state["offset"] = result["next_offset"] if result["next_offset"] is not None else result["total_universe_bonds"]
                        _scan_state["last_batch"] = result["scanned"][-20:]
                    next_offset = result["next_offset"]
                with _scan_lock:
                    _scan_state["running"] = False
                    _scan_state["phase"] = "completed"
                    _scan_state["finished_at"] = datetime.now().isoformat(timespec="seconds")
            except Exception as exc:
                with _scan_lock:
                    _scan_state["running"] = False
                    _scan_state["phase"] = "failed"
                    _scan_state["error"] = str(exc)[:500]
                    _scan_state["finished_at"] = datetime.now().isoformat(timespec="seconds")

        _scan_thread = threading.Thread(target=worker, name="bond-behavior-research", daemon=True)
        _scan_thread.start()
        return {"started": True, "scan": dict(_scan_state)}


def scan_progress() -> dict:
    with _scan_lock:
        return dict(_scan_state)


def list_research_candidates(limit: int = 100) -> list[dict]:
    """返回候选规律，并附加按转债等权统计的跨券发现稳定性（不是样本外证明）。"""
    _ensure_tables()
    limit = max(1, min(int(limit), 500))
    conn = store.connect()
    active = ("research", "oos_passed_pending_cross_bond", "insufficient_evidence")
    rows = conn.execute(
        """SELECT candidate_id,code,pattern_key,sample_count,win_rate,mean_return_3,mean_return_6,
                  mean_max_drawdown,source_as_of,status,discovered_at
           FROM behavior_discovery_candidate
           WHERE status IN (?,?,?)
           ORDER BY discovered_at DESC,sample_count DESC""", active
    ).fetchall()

    # 每只转债、每种规律只取最新一版；跨券统计采用转债等权，
    # 避免历史样本较长的个券凭借更多事件支配总体结论。
    latest = {}
    for row in rows:
        latest.setdefault((row[1], row[2]), row)
    by_pattern = {}
    for row in latest.values():
        by_pattern.setdefault(row[2], []).append(row)
    cross = {}
    for pattern_key, items in by_pattern.items():
        means = np.asarray(
            [float(item[6]) for item in items if item[6] is not None and math.isfinite(float(item[6]))],
            dtype=float,
        )
        if not len(means):
            cross[pattern_key] = {
                "bond_count": 0, "positive_bond_ratio": None,
                "mean_bond_return_6": None, "median_bond_return_6": None,
            }
            continue
        cross[pattern_key] = {
            "bond_count": int(len(means)),
            "positive_bond_ratio": _finite((means > 0).mean()),
            "mean_bond_return_6": _finite(means.mean()),
            "median_bond_return_6": _finite(np.median(means)),
        }

    selected = rows[:limit]
    evidence_by_id = {}
    if selected:
        ids = [row[0] for row in selected]
        placeholders = ",".join("?" for _ in ids)
        evidence_rows = conn.execute(
            f"SELECT candidate_id,evidence_json FROM behavior_discovery_candidate WHERE candidate_id IN ({placeholders})",
            ids,
        ).fetchall()
        evidence_by_id = {row[0]: json.loads(row[1] or "{}") for row in evidence_rows}

    result = []
    for row in selected:
        evidence = evidence_by_id.get(row[0], {})
        result.append({
            "code": row[1], "pattern_key": row[2], "sample_count": row[3],
            "win_rate": row[4], "mean_return_3": row[5], "mean_return_6": row[6],
            "mean_max_drawdown": row[7], "source_as_of": row[8], "status": row[9],
            "quality": {
                key: evidence.get(key) for key in (
                    "mean_max_favorable_6", "mean_max_adverse_6",
                    "average_win_6", "average_loss_6",
                    "profit_factor_6", "payoff_ratio_6", "expectancy_6",
                )
            },
            "cross_bond_discovery": cross.get(row[2]),
        })
    return result
