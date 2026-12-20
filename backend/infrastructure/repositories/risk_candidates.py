"""Bounded, local-only candidate scan. No trade eligibility is inferred."""
from datetime import datetime

from application.services.risk_advisor import SHANGHAI
from domains.market.bond_event_dates import split_historical_events
from infrastructure.repositories.intraday_reader import _combine
from infrastructure.repositories.risk_reader import rows, snapshot
from infrastructure.repositories.structure_reader import _ends, _valid


def _breakout(db, code, days, period, end):
    # Check the exact same slots for all six sessions. Never compare partial candles.
    slots = _ends(period)
    stamps = [day + " " + slot for day in days for slot in slots if day + " " + slot <= end]
    if len(stamps) <= len(slots) * 5:
        return None
    current = stamps[-1]
    keys = sorted(set(stamps[-21:] + [day + current[10:] for day in days]))
    found = {r[0]: r for r in db.execute("""SELECT dt,open,close,low,high,volume,volume_source,
        volume_unit,volume_mode,volume_period FROM minute_bar WHERE asset='bond' AND code=?
        AND period=? AND dt IN (""" + ",".join("?" for _ in keys) + ")",
        (code, str(period), *keys))}
    if any(t not in found or not _valid(found[t][1:]) for t in keys):
        return None
    history = [found[d + current[10:]] for d in days]
    totals = _combine(history, period)
    if not totals or not totals["volume"] or any(r[5] <= 0 for r in history[:-1]):
        return None
    ratio = history[-1][5] / (sum(r[5] for r in history[:-1]) / 5)
    return dict(time=current, ratio=ratio, close=found[current][2],
                above_high=found[current][2] > max(found[t][4] for t in stamps[-21:-1]))


def candidates(reader, period, now=None):
    clock = (now or datetime.now(SHANGHAI)).astimezone(SHANGHAI)
    end = clock.strftime("%Y-%m-%d %H:%M:%S")
    period = int(period)
    if period not in (5, 15):
        raise ValueError("候选周期错误")
    items = []
    with snapshot(reader.store) as db:
        universe = rows(db, """SELECT u.code,u.name,u.stock_code,p.issue_scale
              FROM universe u LEFT JOIN bond_profile p ON p.code=u.code ORDER BY u.code""")
        for item in universe:
            evidence = rows(db, """SELECT event_type,event_status,effective_date,last_trade_date,
                 redemption_date,source,raw_json FROM bond_profile_event_history
                 WHERE code=? AND event_type='redeem' ORDER BY observed_at DESC,id DESC LIMIT 1""",
                 item["code"])
            event = next(iter(split_historical_events(evidence)), None)
            item["event"] = ("待核公告" if event["event_status"] == "notice_unverified" else
                             "赎回线索") if event else "未核实"
            if event and event["redemption_date"]:
                item["event"] = "赎回日期线索"
    with snapshot(reader.market) as db:
        ticks = {r["code"]: r for r in rows(db, """SELECT code,ts,price,chg_pct,premium,stock_chg
                    FROM market_tick WHERE ts=(SELECT MAX(ts) FROM market_tick WHERE ts<=?)""", end)}
        days = [r[0] for r in db.execute("""SELECT date FROM daily_bar WHERE asset='index'
            AND code='000001' AND date<=? ORDER BY date DESC LIMIT 7""", (end[:10],))][::-1]
        if clock.weekday() < 5 and end[:10] not in days:
            days.append(end[:10])
        days = [day for day in days if day + " " + _ends(period)[0] <= end][-6:]
        for item in universe:
            code = item["code"]
            item.update(ticks.get(code, {}))
            item["breakout"] = _breakout(db, code, days, period, end) if len(days) == 6 else None
            items.append(item)
    return dict(items=items, checked=end, period=period)
