"""开盘规律：按开盘/收盘时段对15分钟线判势，识别"开盘上穿"行情。

开盘上穿定义：首根15分钟收盘低于当日开盘价（先抑），随后在10:30前
某根收盘重新上穿开盘价（后扬），且上穿根成交量 ≥ 此前均量×1.3（放量确认）。
"""
import pandas as pd

# 时段按K线结束时间标签划分：09:45/10:00两根覆盖9:30-10:00，以此类推
SESSIONS = [("开盘", 0, 1000), ("早盘", 1000, 1130), ("午盘", 1300, 1400), ("尾盘", 1400, 1501)]


def session_trend(day: pd.DataFrame) -> str:
    """按时段判断当日走势：开盘↑ 早盘→ 午盘↓ 尾盘↑ 形式。"""
    t = day["datetime"].dt.hour * 100 + day["datetime"].dt.minute
    parts = []
    for label, lo, hi in SESSIONS:
        seg = day[(t > lo) & (t <= hi)]
        if seg.empty:
            continue
        r = seg["close"].iloc[-1] / seg["open"].iloc[0] - 1
        parts.append(label + ("↑" if r > 0.003 else "↓" if r < -0.003 else "→"))
    return " ".join(parts)


def opening_cross(day: pd.DataFrame, vol_mult: float = 1.3, max_idx: int = 3):
    """返回 (上穿根下标, info) 或 None。max_idx=3 即最晚10:30那根。"""
    if len(day) < 2:
        return None
    o = float(day["open"].iloc[0])
    if o <= 0 or not day["close"].iloc[0] < o:
        return None
    for i in range(1, min(max_idx + 1, len(day))):
        if day["close"].iloc[i - 1] <= o < day["close"].iloc[i]:
            v_avg = day["volume"].iloc[:i].mean()
            ratio = float(day["volume"].iloc[i] / v_avg) if v_avg > 0 else 0.0
            if ratio < vol_mult:
                return None
            return i, {"time": day["datetime"].iloc[i].strftime("%H:%M"),
                       "open_px": o, "vol_ratio": round(ratio, 2),
                       "cross_close": float(day["close"].iloc[i])}
    return None


def today_cross(df15: pd.DataFrame):
    """最新交易日（盘中可为不完整日）的开盘上穿；info.recent 表示刚发生（最近3根内）。"""
    if df15.empty:
        return None
    day = df15[df15["date"] == df15["date"].max()].reset_index(drop=True)
    oc = opening_cross(day)
    if not oc:
        return None
    i, info = oc
    info["recent"] = i >= len(day) - 3
    return i, info


def analyze_history(df15: pd.DataFrame) -> dict:
    """逐日复盘：开盘上穿是否发生、分时走势、当日涨跌、上穿买入持有到收盘的收益。"""
    days = []
    for d, day in df15.groupby("date"):
        day = day.reset_index(drop=True)
        if len(day) < 14:  # 不完整交易日不计入统计
            continue
        oc = opening_cross(day)
        row = {"date": f"{d:%Y-%m-%d}", "sessions": session_trend(day),
               "day_ret": round(float(day["close"].iloc[-1] / day["open"].iloc[0] - 1) * 100, 2),
               "crossed": oc is not None, "cross_time": None, "vol_ratio": None, "after_ret": None}
        if oc:
            _, info = oc
            row.update(cross_time=info["time"], vol_ratio=info["vol_ratio"],
                       after_ret=round(float(day["close"].iloc[-1] / info["cross_close"] - 1) * 100, 2))
        days.append(row)
    days.reverse()
    crossed = [r for r in days if r["crossed"]]
    n, nc = len(days), len(crossed)
    wins = sum(1 for r in crossed if r["after_ret"] > 0)
    stats = {"n_days": n, "n_cross": nc,
             "win_rate": round(wins / nc * 100, 1) if nc else None,
             "avg_after_ret": round(sum(r["after_ret"] for r in crossed) / nc, 2) if nc else None}
    note = ("本地沉淀不足20个交易日，统计仅供参考；系统每日自动沉淀15分钟线，样本逐日累积。"
            if n < 20 else "")
    return {"days": days, "stats": stats, "note": note}
