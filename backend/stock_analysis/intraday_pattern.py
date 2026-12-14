# -*- coding: utf-8 -*-
"""盘中形态分析（需求1+2，2026-12-01）。

分析两类日内形态，数据源为本地沉淀的 1 分钟 K 线（minute_bar 表，1m 保留 5 个交易日）：

一、跳空形态（需要前收盘，逐日计算）：
  - 高开低走：开盘缺口 ≥ GAP_TH 且 收盘 < 开盘（高开后全天走弱）；
  - 低开高走：开盘缺口 ≤ -GAP_TH 且 收盘 > 开盘（低开后全天走强）。

二、时段急变形态（各窗口内收盘价相对窗口起点）：
  - 早盘拉升 / 早盘跳水：09:30~10:00 收盘价相对开盘价的最大涨幅 / 最大跌幅；
  - 尾盘拉升 / 尾盘跳水：14:30~15:00 收盘价相对 14:30 时点的涨幅 / 跌幅。

统计口径：每只转债取最近 N 个交易日（默认 5），输出各形态出现次数与逐日明细。
阈值说明：GAP_TH=0.3%（转债日内跳空的有效门槛）、MOVE_TH=1.5%（半小时级别的
急变幅度，对应东财转债活跃品种的常见拉升/跳水量级），均为模块常量，可经
API 参数临时覆盖（仅影响本次计算，不改代码默认值）。
"""
import threading
import time
from datetime import datetime

import pandas as pd

from . import store
from .log import get_logger

# 模块日志器
log = get_logger("intraday_pattern")

# 高开低走/低开高走的开盘缺口门槛（0.3%）
GAP_TH = 0.003
# 早盘/尾盘拉升跳水的急变幅度门槛（1.5%）
MOVE_TH = 0.015
# 早盘窗口上界（不含）：09:30 ~ 10:00
MORNING_END = "10:00"
# 尾盘窗口下界（含）：14:30 ~ 15:00
LATE_START = "14:30"
# 单日至少多少根分钟线才计入统计（剔除半日停牌等残缺交易日）
MIN_BARS_PER_DAY = 30
# 全市场扫描结果的进程内缓存 TTL（秒）：盘中 1 分钟刷新一次足够
_SCAN_TTL = 60.0

# 形态键 → 中文名（前端表头与明细共用，避免两处硬编码漂移）
PATTERN_LABELS = {
    "gap_up_fade": "高开低走",
    "gap_down_recover": "低开高走",
    "morning_surge": "早盘拉升",
    "morning_plunge": "早盘跳水",
    "late_surge": "尾盘拉升",
    "late_plunge": "尾盘跳水",
}

# 缓存：(过期时间戳, 天数, 阈值签名, 结果)
_cache: tuple[float, int, tuple, dict] | None = None
_cache_lock = threading.Lock()


def _load_recent_minutes(days: int) -> pd.DataFrame:
    """一次 SQL 载入最近 N 个有 1 分钟数据的交易日的全市场分钟线。

    参数:
        days: 统计窗口（交易日数，按 minute_bar 中实际出现的日期倒序取）。
    返回:
        DataFrame[code, dt, open, close, high, low, volume]；无数据时返回空表。
    """
    conn = store.connect()
    # 取最近 days 个有数据的交易日（1m 保留窗口本身就是 5 天，这里再按天去重）
    dates = [r[0] for r in conn.execute(
        "SELECT DISTINCT substr(dt, 1, 10) AS d FROM minute_bar "
        "WHERE asset='bond' AND period='1' ORDER BY d DESC LIMIT ?", (days,))]
    if not dates:
        log.warning("minute_bar 无 1 分钟数据，无法做盘中形态统计")
        return pd.DataFrame()
    marks = ",".join("?" * len(dates))
    df = pd.read_sql_query(
        f"SELECT code, dt, open, close, high, low, volume FROM minute_bar "
        f"WHERE asset='bond' AND period='1' AND substr(dt,1,10) IN ({marks}) "
        f"ORDER BY code, dt",
        conn, params=dates)
    log.debug("载入 1 分钟线 %d 行（%d 个交易日）", len(df), len(dates))
    return df


def _daily_frame(df: pd.DataFrame, gap_th: float = GAP_TH,
                 move_th: float = MOVE_TH) -> pd.DataFrame:
    """把分钟线聚合成「每债每日」的形态判定底表（含全部布尔形态列）。

    参数:
        df: _load_recent_minutes 的输出。
        gap_th: 跳空门槛（小数）；默认用模块常量。
        move_th: 急变门槛（小数）；默认用模块常量。
    返回:
        DataFrame[code, date, bars, open, close, high, low, prev_close,
                  gap_pct, day_return, 以及 PATTERN_LABELS 的 6 个布尔列]。
    """
    out = df.copy()
    out["date"] = out["dt"].str[:10]          # 交易日（YYYY-MM-DD）
    out["hm"] = out["dt"].str[11:16]          # 时:分（窗口切分用）
    # 日级 OHLC：开盘取当日第一根、收盘取最后一根、高低取全日极值
    daily = out.groupby(["code", "date"]).agg(
        bars=("close", "size"), open=("open", "first"), close=("close", "last"),
        high=("high", "max"), low=("low", "min")).reset_index()
    # 前收盘：同券上一交易日收盘（跨日 shift，首日前收盘为 NaN → 跳空形态不判定）
    daily = daily.sort_values(["code", "date"])
    daily["prev_close"] = daily.groupby("code")["close"].shift(1)
    daily["gap_pct"] = daily["open"] / daily["prev_close"] - 1
    daily["day_return"] = daily["close"] / daily["prev_close"] - 1

    # 早盘窗口（09:30~10:00）：收盘价相对开盘价的最大涨/跌幅
    early = out[out["hm"] < MORNING_END].groupby(["code", "date"]).agg(
        early_max=("close", "max"), early_min=("close", "min")).reset_index()
    # 尾盘窗口（14:30~15:00）：收盘价相对 14:30 时点的涨跌（捕捉临近收盘的方向动作）
    late = out[out["hm"] >= LATE_START].groupby(["code", "date"]).agg(
        late_first=("close", "first"), late_max=("close", "max"),
        late_min=("close", "min"), late_last=("close", "last")).reset_index()
    daily = daily.merge(early, on=["code", "date"], how="left") \
                 .merge(late, on=["code", "date"], how="left")

    # 剔除残缺交易日（停牌/半日数据不足），避免把「没数据」算成「没形态」
    daily = daily[daily["bars"] >= MIN_BARS_PER_DAY].copy()

    # ---- 形态判定（全部向量化） ----
    # 高开低走：缺口≥gap_th 且收在开盘下方
    daily["gap_up_fade"] = (daily["gap_pct"] >= gap_th) & (daily["close"] < daily["open"])
    # 低开高走：缺口≤-gap_th 且收在开盘上方
    daily["gap_down_recover"] = (daily["gap_pct"] <= -gap_th) & (daily["close"] > daily["open"])
    # 早盘拉升：早盘任意时点较开盘涨幅 ≥ move_th
    daily["morning_surge"] = (daily["early_max"] / daily["open"] - 1) >= move_th
    # 早盘跳水：早盘任意时点较开盘跌幅 ≥ move_th
    daily["morning_plunge"] = (daily["early_min"] / daily["open"] - 1) <= -move_th
    # 尾盘拉升：14:30→收盘涨幅 ≥ move_th（用 late_last 而非 max，强调收盘动作方向）
    daily["late_surge"] = (daily["late_last"] / daily["late_first"] - 1) >= move_th
    # 尾盘跳水：14:30→收盘跌幅 ≥ move_th
    daily["late_plunge"] = (daily["late_last"] / daily["late_first"] - 1) <= -move_th
    return daily


def scan(days: int = 5, gap_th: float | None = None, move_th: float | None = None,
         use_cache: bool = True) -> dict:
    """全市场盘中形态统计（带 60 秒进程内缓存）。

    参数:
        days: 统计窗口交易日数（默认 5，minute_bar 1m 保留上限即 5）。
        gap_th: 临时覆盖跳空门槛（小数，如 0.005=0.5%）；None=用常量 GAP_TH。
        move_th: 临时覆盖急变门槛；None=用常量 MOVE_TH。
        use_cache: False=强制重算（设置变更后立即刷新时用）。
    返回:
        {as_of, days, thresholds, labels, rows:[{code,name,days_analyzed,
         counts:{形态:次数}, total_events}], bond_count}。
    """
    global _cache
    gap = GAP_TH if gap_th is None else float(gap_th)
    move = MOVE_TH if move_th is None else float(move_th)
    key = (days, gap, move)
    with _cache_lock:
        if use_cache and _cache and _cache[1] == key[0] and _cache[2] == key[1:] \
                and time.time() < _cache[0]:
            return _cache[3]

    df = _load_recent_minutes(days)
    if df.empty:
        return {"as_of": None, "days": days, "bond_count": 0, "rows": [],
                "labels": PATTERN_LABELS,
                "thresholds": {"gap_pct": gap, "move_pct": move},
                "msg": "本地暂无 1 分钟数据（需交易时段沉淀或手动同步分钟线）"}

    # 阈值以参数传入 _daily_frame（线程安全，不改全局常量）
    daily = _daily_frame(df, gap_th=gap, move_th=move)

    # 每券计数 + 名称回填（universe 表）
    counts = daily.groupby("code")[list(PATTERN_LABELS)].sum().reset_index()
    counts["days_analyzed"] = daily.groupby("code")["date"].nunique().values
    conn = store.connect()
    names = dict(conn.execute("SELECT code, COALESCE(name,'') FROM universe").fetchall())
    rows = []
    for r in counts.to_dict("records"):
        item = {"code": str(r["code"]), "name": names.get(str(r["code"]), ""),
                "days_analyzed": int(r["days_analyzed"]),
                "counts": {k: int(r[k]) for k in PATTERN_LABELS}}
        item["total_events"] = sum(item["counts"].values())
        rows.append(item)
    rows.sort(key=lambda x: x["total_events"], reverse=True)
    result = {"as_of": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
              "days": int(daily["date"].nunique()), "bond_count": len(rows),
              "thresholds": {"gap_pct": gap, "move_pct": move},
              "labels": PATTERN_LABELS, "rows": rows}
    with _cache_lock:
        _cache = (time.time() + _SCAN_TTL, days, (gap, move), result)
    log.info("盘中形态统计完成：%d 只转债 × %d 个交易日（gap=%.1f%% move=%.1f%%）",
             len(rows), result["days"], gap * 100, move * 100)
    return result


def bond_detail(code: str, days: int = 5) -> dict:
    """单只转债的逐日形态明细（供前端下钻/悬停展示）。

    参数:
        code: 转债代码。
        days: 统计窗口交易日数。
    返回:
        {code, name, days, daily:[{date, open, close, prev_close, gap_pct,
         day_return, flags:[中文名]}]}。
    """
    conn = store.connect()
    name_row = conn.execute("SELECT name FROM universe WHERE code=?", (code,)).fetchone()
    df = _load_recent_minutes(days)
    if df.empty:
        return {"code": code, "name": "", "days": 0, "daily": [],
                "msg": "本地暂无 1 分钟数据"}
    mine = df[df["code"].astype(str) == str(code)]
    if mine.empty:
        return {"code": code, "name": (name_row[0] if name_row else ""),
                "days": 0, "daily": [], "msg": "该券最近无 1 分钟数据"}
    daily = _daily_frame(mine)
    out = []
    for r in daily.to_dict("records"):
        out.append({
            "date": r["date"], "bars": int(r["bars"]),
            "open": round(float(r["open"]), 3), "close": round(float(r["close"]), 3),
            "prev_close": round(float(r["prev_close"]), 3) if pd.notna(r["prev_close"]) else None,
            "gap_pct": round(float(r["gap_pct"]) * 100, 2) if pd.notna(r["gap_pct"]) else None,
            "day_return": round(float(r["day_return"]) * 100, 2) if pd.notna(r["day_return"]) else None,
            "flags": [PATTERN_LABELS[k] for k in PATTERN_LABELS if bool(r[k])],
        })
    return {"code": str(code), "name": (name_row[0] if name_row else ""),
            "days": len(out), "daily": out}
