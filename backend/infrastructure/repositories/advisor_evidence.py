"""Point-in-time term evidence for chart overlays. No order permissions."""
from datetime import datetime
import json
from pathlib import Path
import sqlite3

from infrastructure.repositories.risk_reader import snapshot

# Optional reviewed daily inputs. No interpolation across missing review dates.
def reviewed_terms(path, code, clock):
    if not path.exists():
        return {}
    try:
        records = json.loads(path.read_text(encoding="utf8"))
        record = records[clock.date().isoformat()][code]
        stamp = datetime.strptime(record["reviewed_at"], "%Y-%m-%dT%H:%M:%S")
        if stamp.date() != clock.date() or stamp > clock.replace(tzinfo=None):
            return {}
        if not all(isinstance(record.get(k), str) and record[k].strip() for k in ("source", "operator")):
            return {}
        counts = ("call_days", "call_required_days", "reset_days", "weak_days_after_refusal", "days_to_exit", "months_to_maturity")
        flags = ("terms_verified", "call_announced", "floor_limited", "pending_adjustment",
                 "conversion_open", "rating_warning", "delist_warning", "ex_date_today")
        for key in counts:
            if key in record and (type(record[key]) is not int or record[key] < 0 or
                                  (key in ("call_days", "reset_days") and record[key] > 30) or
                                  (key == "call_required_days" and not 1 <= record[key] <= 30)):
                return {}
        if any(type(record[k]) is not bool for k in flags if k in record):
            return {}
        for k in ("effective_conversion","clause_cap","clause_floor","tick_size","coverage"):
            if k in record and (type(record[k]) not in (int,float) or not 0 < record[k] <= (1 if k=="coverage" else 100000)):
                return {}
        if "effective_date" in record:
            datetime.strptime(record["effective_date"], "%Y-%m-%d")
        fields = (*counts, *flags, "source", "operator", "reviewed_at", "type","effective_conversion",
                  "effective_date","clause_cap","clause_floor","tick_size","coverage")
        return {k: record[k] for k in fields if k in record}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


def chart_evidence(reader, code, clock, tick):
    result = dict(review=reviewed_terms(Path(reader.store).with_name("risk_terms_review.json"), code, clock),
                  conflict=False, call_hint=False, sellback=None, premium_before=None)
    info = reader._market([code])[code]
    events = [e for e in info.get("events", []) if e["observed_at"] and
              e["observed_at"].replace(" ", "T")[:19] <= clock.strftime("%Y-%m-%dT%H:%M:%S")]
    call = next((e for e in events if e["event_type"] == "redeem"), None)
    if call:
        last, redeem = call["last_trade_date"], call["redemption_date"]
        result["conflict"] = bool(last and redeem and last[:10] > redeem[:10])
        result["call_hint"] = bool(redeem)
    resale = next((e for e in events if e.get("sellback_end")), None)
    if resale and resale["sellback_end"] >= clock.date().isoformat():
        result["sellback"] = [resale["effective_date"], resale["sellback_end"]]
    if not tick or not tick.get("ts"):
        return result
    with snapshot(reader.market) as db:
        try:
            day = db.execute("""SELECT max(date) FROM daily_bar WHERE asset='index'
                AND code='000001' AND date<?""", (tick["ts"][:10],)).fetchone()[0]
            if day:
                row = db.execute("""SELECT premium FROM market_tick WHERE code=? AND ts BETWEEN ? AND ?
                    ORDER BY ts DESC LIMIT 1""", (code, day+" 14:57:00", day+" 15:03:00")).fetchone()
                if row:
                    result["premium_before"] = row[0]
        except sqlite3.Error:
            pass
    return result
