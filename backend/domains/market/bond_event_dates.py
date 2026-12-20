"""Separate issuer redemption (SH) from holder sellback (HS) evidence."""
from datetime import date
import json


def _day(value):
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value[:10]).isoformat()
    except ValueError:
        return None


def sellback_window(raw):
    # A general execution end cannot be assigned to redemption when the only
    # dated execution is a sellback. Leave ambiguous dual-execution rows alone.
    if not isinstance(raw, dict):
        return False
    notice, start, end = (_day(raw.get(k)) for k in
                          ("NOTICE_DATE_HS", "EXECUTE_START_DATEHS", "EXECUTE_END_DATE"))
    return bool(notice and start and end and notice <= start <= end
                and not raw.get("EXECUTE_START_DATESH") and not raw.get("EXECUTE_PRICE_SH")
                and not raw.get("RECORD_DATE_SH")
                and (not raw.get("NOTICE_DATE_SH") or _day(raw["NOTICE_DATE_SH"])))


def split_historical_events(events):
    """Correct the former mixed-date interpretation at read time, preserving raw rows."""
    result = []
    for record in events:
        event = dict(record)
        encoded = event.pop("raw_json", None)
        if event["source"] != "eastmoney_cb_list_sync" or event["event_type"] not in ("redeem", "resale"):
            result.append(event)
            continue
        try:
            raw = json.loads(encoded or "{}")
        except (ValueError, TypeError):
            raw = {}
        if not isinstance(raw, dict) or not sellback_window(raw):
            result.append(event)
            continue
        window = dict(event, event_type="resale", event_status="sellback_window",
                      announced_date=_day(raw["NOTICE_DATE_HS"]),
                      effective_date=_day(raw["EXECUTE_START_DATEHS"]),
                      sellback_end=_day(raw["EXECUTE_END_DATE"]),
                      last_trade_date=None, redemption_date=None)
        if event["event_type"] == "resale":
            result.append(window)
            continue
        # Never borrow a previous, superseded execution from this same source.
        result.append(dict(event, event_status="notice_unverified",
                           announced_date=_day(raw.get("NOTICE_DATE_SH")),
                           effective_date=None, last_trade_date=None, redemption_date=None))
        if any(e["event_type"] == "resale" and e.get("raw_json") == encoded
               and e.get("observed_at") == event.get("observed_at") for e in events):
            continue
        result.append(window)
    return result
