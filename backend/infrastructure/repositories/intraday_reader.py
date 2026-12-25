"""Closed intraday bars for the read-only risk view, in exchange local time."""
from datetime import datetime, timedelta
import math
import sqlite3

from application.services.risk_advisor import SHANGHAI
from backend.strategy_v2.infrastructure.v1_execution_constraints import V1ExecutionConstraintProvider, continuous_status
from domains.market.indicator_math import kdj_values, macd_values, rsi_values
from infrastructure.repositories.advisor_evidence import chart_evidence
from infrastructure.repositories.advisor_context import BENCHMARKS, describe, premium_history, profile_links
from infrastructure.repositories.risk_reader import snapshot
from infrastructure.repositories.structure_reader import _ends, _valid
from stock_analysis.store import is_trading_day


def _combine(group, period):
    if not all(r and _valid(r[1:]) for r in group):
        return None
    first, last = group[0], group[-1]
    bar = dict(time=last[0], ohlc=[first[1], last[2], min(r[3] for r in group), max(r[4] for r in group)],
               base=period, volume=None, provider=None, unit=None, ratio=None)
    if (len({r[6:] for r in group}) == 1 and first[6] and first[7] in ("手", "股", "张")
            and first[8] == "per_bar" and str(first[9]) == str(period)
            and all(type(r[5]) in (int, float) and math.isfinite(r[5]) and r[5] >= 0 for r in group)):
        total = sum(r[5] for r in group)
        if math.isfinite(total):
            bar.update(volume=total, provider=first[6], unit=first[7])
    return bar


def _closed_bars(db, asset, code, period, clock):
    # Prefer the continuous 15m feed for larger periods. Fall back only by whole
    # candles, never splice children of different durations into a single bar.
    bases = list(dict.fromkeys(p for p in (15, period, 5) if p <= period))
    start = (clock.date() - timedelta(days=90)).isoformat()
    end = clock.strftime("%Y-%m-%d %H:%M:%S")
    days = {r[0] for r in db.execute(
        "SELECT date FROM daily_bar WHERE asset='index' AND code='000001' AND date BETWEEN ? AND ?",
        (start, end[:10]))}
    feeds = {}
    for base in bases:
        feeds[base] = {}
        slots = _ends(base)
        for row in db.execute("""SELECT dt,open,close,low,high,volume,volume_source,volume_unit,
                volume_mode,volume_period FROM minute_bar WHERE asset=? AND code=? AND period=?
                AND dt BETWEEN ? AND ? ORDER BY dt""", (asset, code, str(base), start, end)):
            if row[0][11:] in slots:
                feeds[base][row[0]] = row
                days.add(row[0][:10])
    if is_trading_day(clock.date()):
        days.add(end[:10])

    slots = _ends(period)
    children = {}
    for base in bases:
        size = period // base
        ends = _ends(base)
        children[base] = [ends[i:i + size] for i in range(0, len(ends), size)]
    bars, gap, pending = [], None, None
    for day in sorted(days):
        for i, slot in enumerate(slots):
            stamp = day + " " + slot
            if stamp > end:
                break
            chosen = None
            for base in bases:
                candidate = _combine([feeds[base].get(day + " " + t) for t in children[base][i]], base)
                if candidate and (chosen is None or candidate["volume"] is not None):
                    chosen = candidate
                if chosen and chosen["volume"] is not None:
                    break
            if chosen is None:
                pending = stamp
                continue
            if pending:
                if bars:
                    gap = pending
                    bars.clear()
                pending = None
            bars.append(chosen)
    if not bars:
        raise ValueError("无已结束分钟线")
    return bars, gap, pending


def _enrich(bars, period):
    closes = [b["ohlc"][1] for b in bars]
    dif, dea, hist = macd_values(closes)
    k, d, j = kdj_values([b["ohlc"][3] for b in bars], [b["ohlc"][2] for b in bars], closes)
    rsi = rsi_values(closes)
    stride = 240 // period
    for i, bar in enumerate(bars):
        baseline = None
        if i >= 5 * stride and bar["volume"] is not None:
            prior = bars[i - 5 * stride:i:stride]
            if all(b["volume"] and all(b[key] == bar[key] for key in ("base", "provider", "unit"))
                   for b in prior):
                baseline = sum(b["volume"] for b in prior) / 5
                if baseline > 0 and math.isfinite(baseline) and math.isfinite(bar["volume"] / baseline):
                    bar["ratio"] = bar["volume"] / baseline
        bar.update(baseline=baseline if bar["ratio"] is not None else None, dif=dif[i] if i >= 25 else None, dea=dea[i] if i >= 33 else None,
                   hist=hist[i] if i >= 33 else None, k=k[i] if i >= 8 else None,
                   d=d[i] if i >= 8 else None, j=j[i] if i >= 8 else None, rsi=rsi[i] if i >= 14 else None)


def intraday_macd_inputs(reader, asset, code, period, now=None):
    """Lightweight MACD evidence from the same closed-Bar pipeline as the risk chart."""
    period = int(period)
    if period not in (5, 15, 30, 60):
        raise ValueError("不支持的分钟周期")
    clock = (now or datetime.now(SHANGHAI)).astimezone(SHANGHAI)
    with snapshot(reader.market) as db:
        bars, gap, pending = _closed_bars(db, asset, code, period, clock)
        _enrich(bars, period)
    latest = bars[-1] if bars else None
    if latest is None:
        raise ValueError("无已结束分钟线")
    return dict(
        asset=asset, code=code, period=str(period),
        bar_time=latest["time"], as_of=latest["time"],
        dif=latest.get("dif"), dea=latest.get("dea"),
        gap=gap, pending=pending, basis="closed_bar",
    )


def t_strategy_inputs(db, code, clock, limit=180):
    """Independent 5/15-minute windows; forming bars never enter the strategy."""
    result = dict(five=[], fifteen=[], daily=[], pending=None)
    for key, period in (("five", 5), ("fifteen", 15)):
        try:
            bars, _, pending = _closed_bars(db, "bond", code, period, clock)
            _enrich(bars, period)
            result[key] = bars[-limit:] if limit else bars
            if pending:
                result["pending"] = pending
        except (ValueError, sqlite3.Error):
            result["pending"] = "缺少完整分钟线"
    try:
        result["daily"] = [dict(time=r[0], close=r[1]) for r in db.execute(
            "SELECT date,close FROM daily_bar WHERE asset='bond' AND code=? AND date<? "
            "ORDER BY date DESC LIMIT 20", (code, clock.date().isoformat()))][::-1]
    except sqlite3.Error:
        pass
    return result


def _forming(db, asset, code, period, clock):
    # Only completed child bars, from the very start of the open interval.
    minute = clock.hour * 60 + clock.minute
    start = next((s for s in (570, 780) if s <= minute < s + 120), None)
    if start is None or not is_trading_day(clock.date()):
        return None
    left = start + (minute - start) // period * period

    def stamp(m):
        return f"{clock.date()} {m // 60:02d}:{m % 60:02d}:00"

    for base in (1, 5):
        slots = list(range(left + base, minute + 1, base))
        if not slots:
            continue
        rows = db.execute("""SELECT dt,open,close,low,high,volume,volume_source,volume_unit,
                volume_mode,volume_period FROM minute_bar WHERE asset=? AND code=? AND period=?
                AND dt BETWEEN ? AND ? ORDER BY dt""",
                (asset, code, str(base), stamp(slots[0]), stamp(slots[-1]))).fetchall()
        if [r[0] for r in rows] == [stamp(m) for m in slots]:
            bar = _combine(rows, base)
            if bar:
                return dict(**bar, ends=stamp(left + period))
    return None


def latest_tick(reader, code, end=None):
    from infrastructure.repositories.risk_reader import rows
    with snapshot(reader.market) as db:
        result = rows(db, """SELECT ts, price, best_bid, best_ask, stock_code, stock_price, stock_chg, high, low, trading_status, market_phase,
                      convert_price, convert_value, premium FROM market_tick WHERE code=? AND ts<=?
                      ORDER BY ts DESC LIMIT 1""", code, end or datetime.now(SHANGHAI).strftime("%Y-%m-%d %H:%M:%S"))
    if not result:
        return None
    tick = result[0]
    tick["status_verified"] = False
    if continuous_status(tick["trading_status"], tick["market_phase"]):
        try:
            at = datetime.fromisoformat(tick["ts"])
            if at.tzinfo is None:
                at = at.replace(tzinfo=SHANGHAI)
            provider = V1ExecutionConstraintProvider(str(reader.market))
            proof = provider.for_timestamp(code=code, timestamp=at)
            tick["status_verified"] = proof.status_trusted and proof.limits_trusted and not proof.is_suspended
        except (ValueError, TypeError, sqlite3.Error, OSError):
            pass
    return tick


def _profile(reader, asset, code):
    if asset == "bond":
        try:
            with snapshot(reader.store) as db:
                row = db.execute("""SELECT name,stock_code,stock_name,convert_price,updated_at
                                  FROM universe WHERE code=?""", (code,)).fetchone()
                if row:
                    return dict(row)
        except (sqlite3.Error, TypeError):
            pass
    return None


def intraday_inputs(reader, asset, code, period, now=None, since=None):
    period = int(period)
    if period not in (1, 5, 15, 30, 60):
        raise ValueError("不支持的分钟周期")
    clock = (now or datetime.now(SHANGHAI)).astimezone(SHANGHAI)
    profile = _profile(reader, asset, code)
    related = {}
    context = None
    if profile:
        try:
            profile["industry"] = profile_links(reader, code)["industry"]
        except (sqlite3.Error, ValueError):
            profile["industry"] = None
    with snapshot(reader.market) as db:
        bars, gap, pending = _closed_bars(db, asset, code, period, clock)
        t_strategy = t_strategy_inputs(db, code, clock) if asset == "bond" else None
        forming = _forming(db, asset, code, period, clock) if period > 1 else None
        if profile and profile["stock_code"]:
            at = bars[-1]["time"]
            cutoff = datetime.fromisoformat(at).replace(tzinfo=SHANGHAI)

            def series(kind, symbol, name):
                items = []
                if symbol and symbol != "未知":
                    try:
                        items, _, _ = _closed_bars(db, kind, symbol, period, cutoff)
                        _enrich(items, period)
                    except (ValueError, sqlite3.Error):
                        items = []
                return describe(db, kind, symbol, name, items, at), items

            info, stock = series("stock", profile["stock_code"], profile["stock_name"])
            related = {b["time"]: b["ohlc"][1] for b in stock[-180:]}
            industry = profile["industry"]
            context = dict(indices=[series("index", k, v)[0] for k, v in BENCHMARKS.items()],
                           sector=series("sector", industry, industry or "行业未映射")[0],
                           stock=info, stock_bars=[dict(time=b["time"], ohlc=b["ohlc"], ratio=b["ratio"])
                                                  for b in stock[-128:]],
                           history=premium_history(db, code, at[:10]))
    _enrich(bars, period)
    # Include the previous tail on every poll to pick up provider corrections.
    window = bars[-180:]
    offset = next((i for i, b in enumerate(window) if b["time"] == since), 0)
    minute = clock.hour * 60 + clock.minute
    active = is_trading_day(clock.date()) and (570 <= minute < 695 or 780 <= minute < 905)
    tail = window[max(0, offset - 2):]
    for bar in tail:
        bar["stock"] = related.get(bar["time"])
    try:
        tick = latest_tick(reader, code, clock.strftime("%Y-%m-%d %H:%M:%S")) if asset == "bond" else None
    except sqlite3.Error:
        tick = None
    return dict(asset=asset, code=code, period=str(period), bars=tail, profile=profile, tick=tick, context=context,
                t_strategy=t_strategy,
                evidence=chart_evidence(reader, code, clock, tick) if asset == "bond" else None,
                incremental=offset > 2, forming=forming, active=active,
                checked=clock.strftime("%Y-%m-%d %H:%M:%S"), as_of=bars[-1]["time"],
                gap=gap, pending=pending, basis="closed_bar")
