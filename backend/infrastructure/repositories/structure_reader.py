"""Closed-session evidence for the chart's existing Pivot High/Low detector."""
from dataclasses import asdict
from datetime import date, datetime, timedelta
import math
import sqlite3

from application.services.risk_advisor import SHANGHAI
from infrastructure.repositories.risk_reader import rows, snapshot
from stock_analysis.config import BOND_COST, CostParams


def _ends(period):
    return [f"{minute // 60:02d}:{minute % 60:02d}:00" for start in (570, 780)
            for minute in range(start + period, start + 121, period)]


def _valid(row):
    o, c, low, high = row[:4]
    return (all(type(v) in (int, float) and math.isfinite(v) and v > 0 for v in (o, c, low, high))
            and low <= min(o, c) <= max(o, c) <= high)


def _days(db, asset, code, cutoff):
    bars = []
    for row in db.execute("""SELECT date,open,close,low,high,volume FROM daily_bar
            WHERE asset=? AND code=? AND date<=? ORDER BY date DESC LIMIT 155""",
                          (asset, code, cutoff)):
        if date.fromisoformat(row[0]).isoformat() != row[0] or not _valid(row[1:5]):
            raise ValueError("日线价格或日期异常")
        bars.append({"time": row[0], "ohlc": row[1:5],
                     "has_volume": type(row[5]) in (int, float) and math.isfinite(row[5]) and row[5] > 0})
    return bars[::-1]


def _sessions(db, asset, code, days, period):
    groups = {}
    try:
        for row in db.execute("""SELECT dt,open,close,low,high,volume,volume_source,volume_unit,
                    volume_mode,volume_period FROM minute_bar WHERE asset=? AND code=? AND period=?
                    AND dt>=? AND dt<=? ORDER BY dt""",
                              (asset, code, str(period), days[0], days[-1] + " 15:00:00")):
            groups.setdefault(row[0][:10], []).append(row)
    except sqlite3.OperationalError:
        return {}
    slots = _ends(period)
    return {day: bars for day, bars in groups.items()
            if [r[0][11:] for r in bars] == slots and all(_valid(r[1:]) for r in bars)}


def _volume_windows(groups, days, period):
    # A gap, revised source, changed unit or zero volume resets the comparison window.
    windows, recent = {}, []
    for day in days:
        bars = groups.get(day, [])
        if (not bars or len({r[6:] for r in bars}) != 1 or not bars[0][6]
                or bars[0][7] not in ("手", "张", "股") or bars[0][8] != "per_bar"
                or str(bars[0][9]) != str(period)
                or not all(type(r[5]) in (float, int) and math.isfinite(r[5]) and r[5] >= 0 for r in bars)):
            recent.clear()
            continue
        total = sum(r[5] for r in bars)
        if total <= 0 or not math.isfinite(total):
            recent.clear()
            continue
        recent = (recent + [(bars[0][6:], total)])[-6:]
        if len(recent) == 6 and len({v[0] for v in recent}) == 1:
            windows[day] = {"ratio": total * 5 / sum(v[1] for v in recent[:-1]),
                            "volume": total, "period": period, "provider": bars[0][6], "unit": bars[0][7]}
    return windows


def _intraday(db, asset, code, days):
    parts = {"15": [], "30": [], "60": []}
    groups = _sessions(db, asset, code, days, 15)
    windows = _volume_windows(groups, days, 15)
    if any(day not in windows for day in days[5:]):
        fallback = _volume_windows(_sessions(db, asset, code, days, 5), days, 5)
        windows = {**fallback, **windows}
    for day in days[-30:]:
        bars = groups.get(day)
        if not bars:
            for series in parts.values():
                series.clear()
            continue
        for period, series in parts.items():
            size = int(period) // 15
            for i in range(0, 16, size):
                group = bars[i:i + size]
                series.append(dict(time=group[-1][0], ohlc=[
                    group[0][1], group[-1][2], min(r[3] for r in group), max(r[4] for r in group)]))
    return parts, windows


def structure_inputs(reader, asset, code, now=None):
    clock = (now or datetime.now(SHANGHAI)).astimezone(SHANGHAI)
    cutoff = (clock.date() - timedelta(days=int(clock.hour < 15))).isoformat()
    profile = {}
    if asset == "bond":
        try:
            with snapshot(reader.store) as db:
                profile = next(iter(rows(db, """SELECT name,stock_code,stock_name FROM bond_profile
                    WHERE code=?""", code)), {})
        except sqlite3.Error:
            pass
    with snapshot(reader.market) as db:
        daily = _days(db, asset, code, cutoff)
        if not daily:
            raise ValueError("本地没有该标的的已收盘日线")
        day = daily[-1]["time"]
        periods, windows = _intraday(db, asset, code, [b["time"] for b in daily[-35:]])
        current = windows.get(day, {})
        source = " · ".join((current["provider"], current["unit"], f'{current["period"]} 分钟')) if current else None

        def related(kind, symbol):
            if not symbol:
                return []
            try:
                return _days(db, kind, symbol, day)
            except ValueError:
                return []

        stock = related("stock", profile.get("stock_code"))
        index = related("index", "000001")
        latest = db.execute("SELECT MAX(date) FROM daily_bar WHERE asset='index' AND code='000001' AND date<=?",
                            (cutoff,)).fetchone()[0]
    return dict(asset=asset, code=code, **profile, daily=daily[-125:], warmup=daily[:-125], periods=periods,
                stock=stock, volume_windows=windows, costs=asdict(BOND_COST if asset == "bond" else CostParams()),
                index=index, latest_session=latest, volume_ratio=current.get("ratio"), volume_source=source,
                as_of=day, basis="closed_session")
