"""Read-only market context. Never forward-fill missing closes or order evidence."""
from datetime import datetime
import math
import json
from pathlib import Path
import re
import sqlite3

from infrastructure.repositories.risk_reader import rows, snapshot

BENCHMARKS = {"000001": "上证指数", "399001": "深证成指", "399006": "创业板指"}


def profile_links(reader, code):
    with snapshot(reader.store) as db:
        row = db.execute("""SELECT u.stock_code,u.name,p.industry FROM universe u LEFT JOIN bond_profile p
            ON p.code=u.code AND p.stock_code=u.stock_code WHERE u.code=?""", (code,)).fetchone()
        if not row or not re.fullmatch(r"\d{6}", row[0] or ""):
            raise ValueError("缺少正股映射")
        return dict(row)


def premium_history(db, code, day):
    """Previous twenty exchange sessions, one observed closing premium per day."""
    result = []
    try:
        dates = db.execute("""SELECT date FROM daily_bar WHERE asset='index' AND code='000001'
                                AND date<? ORDER BY date DESC LIMIT 20""", (day,)).fetchall()
        for (date,) in dates:
            tick = db.execute("""SELECT premium,convert_price FROM market_tick
                WHERE code=? AND ts BETWEEN ? AND ? ORDER BY ts DESC LIMIT 1""",
                (code, date+" 15:00:00", date+" 15:03:00")).fetchone()
            if tick and all(type(v) in (int, float) and math.isfinite(v) for v in tick) and tick[0] > -100 and tick[1] > 0:
                result.append(dict(day=date, premium=tick[0], conversion=tick[1]))
    except sqlite3.Error:
        return []
    return result


def describe(db, asset, code, name, bars, at):
    row = dict(code=code, name=name, time=bars[-1]["time"] if bars else None)
    if not bars or bars[-1]["time"] != at:
        return row
    close = bars[-1]["ohlc"][1]
    today = [b for b in bars if b["time"][:10] == at[:10]]
    prev = None
    try:
        prior = db.execute("""SELECT close FROM daily_bar WHERE asset=? AND code=? AND date=(
            SELECT max(date) FROM daily_bar WHERE asset='index' AND code='000001' AND date<?)""",
            (asset, code, at[:10])).fetchone()
        if prior and prior[0] and prior[0] > 0:
            prev = prior[0]
    except sqlite3.Error:
        pass
    prices = [b["ohlc"][1] for b in bars]
    high = max(b["ohlc"][3] for b in today)
    vwap = None
    if (all(b.get("volume") is not None for b in today)
            and len({(b["provider"], b["unit"], b["base"]) for b in today}) == 1):
        volume = sum(b["volume"] for b in today)
        if volume > 0:
            vwap = sum(b["volume"]*sum(b["ohlc"][1:])/3 for b in today)/volume
    row.update(price=close, change=(close / prev - 1)*100 if prev else None,
               trend=prices[-20:], ma20=sum(prices[-20:])/20 if len(prices)>=20 else None,
               drawdown=(close / high - 1)*100, ratio=bars[-1].get("ratio"),
               prior=prev, opening=today[0]["ohlc"][0],vwap=vwap)
    return row


def sector_proof(reader, sector, stock, now):
    """Optional full-universe breadth and verified stock status supplied by a trusted feed."""
    try:
        item = json.loads(Path(reader.store).with_name("risk_context_snapshot.json").read_text(
            encoding="utf8"))[stock]
        stamp = datetime.strptime(item["time"], "%Y-%m-%d %H:%M:%S")
        if (not 0 <= (now.replace(tzinfo=None)-stamp).total_seconds() <= 15 or
                not sector or item["sector"] != sector or not isinstance(item["source"],str)
                or not item["source"].strip() or type(item["leader_broken"]) is not bool
                or item["stock_status"] not in ("continuous","suspended","locked")
                or any(type(item[k]) is not int for k in ("rising","total"))
                or not (0<=item["rising"]<=item["total"] and item["total"]>0)):
            return None
        return {k:item[k] for k in ("time","sector","source","leader_broken","stock_status","rising","total")}
    except (OSError, ValueError, KeyError, TypeError):
        return None


def broker_snapshot(reader, code, now):
    """Check visible orders against same-day fills. OCR alone cannot prove full coverage."""
    result = dict(as_of=None, orders=[], complete=False, reason="未同步当日委托")
    day = now.date().isoformat()
    try:
        with snapshot(reader.store) as db:
            log = db.execute("SELECT ts,ok,id FROM em_sync_log WHERE kind='order' ORDER BY id DESC LIMIT 1").fetchone()
            if not log:
                return result
            result["as_of"] = log[0]
            age = (now.replace(tzinfo=None) - datetime.fromisoformat(log[0])).total_seconds()
            fresh = bool(log[1] and log[0][:10] == day and 0 <= age <= 15)
            deals = db.execute("SELECT ts,ok,id FROM em_sync_log WHERE kind='deal' ORDER BY id DESC LIMIT 1").fetchone()
            fresh = fresh and bool(deals and deals[1] and deals[0][:10] == day and
                                   0 <= (now.replace(tzinfo=None)-datetime.fromisoformat(deals[0])).total_seconds() <= 15)
            result["reason"] = "仅逐笔核对，未证明全量覆盖" if fresh else "委托或成交快照过期、缺失"
            if fresh:
                result["as_of"] = min(log[0], deals[0])
            for order in rows(db, """SELECT order_no,side,price,num,filled_num,status,raw FROM em_order
                                     WHERE trade_date=? AND code=? ORDER BY id DESC LIMIT 30""", day, code):
                number = order.pop("order_no")
                seen = json.loads(order.pop("raw") or "{}").get("_sync_id") == log[2]
                size, done = order["num"], order["filled_num"]
                matched = False
                if (fresh and seen and number and number.strip() and type(size) is int and type(done) is int
                        and size>0 and 0<=done<=size and order["price"] and order["price"]>0 and order["side"]):
                    count = db.execute("SELECT count(*) FROM em_order WHERE trade_date=? AND order_no=?",
                                       (day,number)).fetchone()[0]
                    fills = db.execute("""SELECT deal_no,num,code,side,raw FROM em_deal
                        WHERE trade_date=? AND order_no=?""",(day,number)).fetchall()
                    matched = bool(count==1 and all(d[0] and type(d[1]) is int and d[1]>0 and d[2]==code
                                   and d[3]==order["side"] and json.loads(d[4] or "{}").get("_sync_id")==deals[2] for d in fills)
                                   and len({d[0] for d in fills})==len(fills) and sum(d[1] for d in fills)==done)
                active = order["status"] in ("已报","部成","部分成交","已申报")
                order.update(matched=matched, remaining=size-done if active and matched and size>done else None)
                result["orders"].append(order)
    except (sqlite3.Error, TypeError, ValueError, OSError, AttributeError):
        result.update(orders=[], reason="委托证据不可读")
    return result
