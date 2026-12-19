"""Offline XTP-Pro L1 status reconciliation. Never mutates ticks or enables fills.

Inputs are a dated export of normalized JSON lines plus its independently
recorded SHA-256. See docs/OFFLINE_MARKET_EVIDENCE.md for the field contract.
"""
from bisect import bisect_right
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timedelta, time
from hashlib import sha256
import argparse
import json
from pathlib import Path
import sqlite3
from zoneinfo import ZoneInfo

ZONE = ZoneInfo("Asia/Shanghai")
MAX_AGE = timedelta(seconds=120)


def timestamp(raw):
    value = datetime.fromisoformat(raw)
    if value.tzinfo is None or value.utcoffset() != timedelta(hours=8):
        raise ValueError("explicit exchange offset +08:00 required")
    return value.astimezone(ZONE)


def classify(exchange, code, phase, at):
    """Conservative subset of the XTP-Pro ticker_status table, L1 only."""
    if not isinstance(code, str) or not code.isascii() or not code.isdigit() or len(code) != 6:
        raise ValueError("invalid ticker")
    if exchange == "SH" and code.startswith("11"):
        if len(phase) != 4 or any(c not in "01" for c in phase[1:]):
            raise ValueError("invalid SH status")
        if phase[0] == "P":
            return "SUSPENDED"
        if phase != "T111":
            return "NOT_CONFIRMED"
    elif exchange == "SZ" and code.startswith("12"):
        if len(phase) != 2 or phase[1] not in "01":
            raise ValueError("invalid SZ status")
        if phase[0] in ("H", "V") or phase[1] == "1":
            return "SUSPENDED"
        if phase != "T0":
            return "NOT_CONFIRMED"
    else:
        raise ValueError("exchange/ticker mismatch")
    # Time can disqualify a claim of continuous trading, never establish it.
    if at.weekday() >= 5 or not (time(9, 30) <= at.time() < time(11, 30)
                                or time(13) <= at.time() < time(14, 57)):
        return "TIME_CONFLICT"
    return "CONTINUOUS_CANDIDATE"


def unique_fields(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError("duplicate JSON field")
        result[key] = value
    return result


def read_export(path, digest):
    rows = defaultdict(dict)
    checksum = sha256()
    fields = {"source", "exchange", "ticker", "exchange_at", "received_at", "ticker_status"}
    with path.open("rb") as stream:
        for number, line in enumerate(stream, 1):
            checksum.update(line)
            try:
                item = json.loads(line.decode("utf8"), object_pairs_hook=unique_fields)
                if (not isinstance(item, dict) or set(item) != fields or item["source"] != "xtp_pro_l1"
                        or not all(isinstance(v, str) for v in item.values())):
                    raise ValueError("unexpected source or fields")
                code = item["ticker"]
                at, received = timestamp(item["exchange_at"]), timestamp(item["received_at"])
                if received < at or received.date() != at.date() or at in rows[code]:
                    raise ValueError("invalid receipt or duplicate event")
                state = classify(item["exchange"], code, item["ticker_status"], at)
                rows[code][at] = (received, state)
            except (ValueError, TypeError) as exc:
                raise ValueError(f"invalid XTP row {number}: {exc}") from exc
    if not rows or checksum.hexdigest() != digest:
        raise ValueError("empty export or digest mismatch")
    return {code: (sorted(group), group) for code, group in rows.items()}


def lookup(book, code, point):
    if code not in book:
        return "MISSING"
    times, data = book[code]
    i = bisect_right(times, point) - 1
    if i < 0 or times[i].date() != point.date():
        return "MISSING"
    at = times[i]
    received, state = data[at]
    if received > point:
        return "NOT_YET_RECEIVED"
    if point - at > MAX_AGE:
        return "STALE"
    if state == "CONTINUOUS_CANDIDATE" and (at.time() < time(11, 30) <= point.time()
                                            or at.time() < time(14, 57) <= point.time()):
        return "SESSION_BOUNDARY"
    return state


def local(raw):
    dt = datetime.fromisoformat(raw)
    return dt.astimezone(ZONE) if dt.tzinfo else dt.replace(tzinfo=ZONE)


def audit(folder, book, digest):
    report = {"execution_enabled": False, "export_sha256": digest,
              "export_rows": sum(len(times) for times, _ in book.values())}
    for name, table, query in (
        ("market_v2", "latest_batch", "SELECT code,ts FROM market_tick WHERE ts=(SELECT MAX(ts) FROM market_tick)"),
        ("history_v2", "rs_fill_end", "SELECT code,bar_end FROM rs_fill"),
    ):
        uri = (folder / (name + ".db")).resolve(strict=True).as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            points = [(code, local(t)) for code, t in db.execute(query)]
        report[table] = dict(Counter(lookup(book, c, t) for c, t in points))
        if name == "history_v2":
            report["rs_fill_start"] = dict(Counter(lookup(book, c, t - timedelta(minutes=1))
                                                   for c, t in points))
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--export", type=Path)
    parser.add_argument("--sha256")
    args = parser.parse_args()
    if bool(args.export) != bool(args.sha256):
        parser.error("export and sha256 must be supplied together")
    data = read_export(args.export, args.sha256) if args.export else {}
    print(json.dumps(audit(args.folder, data, args.sha256), sort_keys=True))
