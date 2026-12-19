from datetime import timedelta
from hashlib import sha256
import json
import sqlite3
from contextlib import closing

import pytest

from scripts.audit_xtp_status import audit, lookup, read_export, timestamp

ROW = dict(source="xtp_pro_l1", exchange="SH", ticker="111024", ticker_status="T111",
           exchange_at="2026-12-18T10:01:00+08:00", received_at="2026-12-18T10:01:00.100+08:00")
AT = timestamp(ROW["exchange_at"])


def load(tmp_path, *rows):
    data = "\n".join(json.dumps(row) for row in rows).encode()
    path = tmp_path / "sample.jsonl"
    path.write_bytes(data)
    return read_export(path, sha256(data).hexdigest())


@pytest.mark.parametrize("exchange,code,raw,expected", [
    ("SH", "111024", "T111", "CONTINUOUS_CANDIDATE"),
    ("SH", "111024", "T110", "NOT_CONFIRMED"),
    ("SH", "111024", "P000", "SUSPENDED"),
    ("SZ", "123267", "T0", "CONTINUOUS_CANDIDATE"),
    ("SZ", "123267", "T1", "SUSPENDED"),
    ("SZ", "123267", "H0", "SUSPENDED"),
    ("SZ", "123267", "C0", "NOT_CONFIRMED"),
])
def test_status_requires_received_fresh_exchange_record(tmp_path, exchange, code, raw, expected):
    book = load(tmp_path, dict(ROW, exchange=exchange, ticker=code, ticker_status=raw))
    assert lookup(book, code, AT - timedelta(seconds=1)) == "MISSING"
    assert lookup(book, code, AT) == "NOT_YET_RECEIVED"
    assert lookup(book, code, AT + timedelta(seconds=120)) == expected
    assert lookup(book, code, AT + timedelta(seconds=121)) == "STALE"


@pytest.mark.parametrize("change", [
    dict(ticker="123267"), dict(exchange="XX"), dict(source="xtp_pro_l2"),
    dict(received_at="2026-12-18T10:00:59+08:00"), dict(exchange_at="2026-12-18T10:01:00"),
    dict(ticker_status="T0"), dict(ticker_status="T11a"), dict(ticker_status=None),
])
def test_malformed_or_unsupported_input_fails(tmp_path, change):
    with pytest.raises(ValueError):
        load(tmp_path, dict(ROW, **change))


def test_no_lunch_carry_duplicate_or_changed_payload(tmp_path):
    end = AT.replace(hour=11, minute=29)
    row = dict(ROW, exchange_at=end.isoformat(), received_at=end.isoformat())
    book = load(tmp_path, row)
    assert lookup(book, ROW["ticker"], end + timedelta(seconds=60)) == "SESSION_BOUNDARY"
    with pytest.raises(ValueError, match="digest"):
        read_export(tmp_path / "sample.jsonl", "0" * 64)
    with pytest.raises(ValueError, match="duplicate"):
        load(tmp_path, row, dict(row, ticker_status="P000"))
    night = AT.replace(hour=23)
    book = load(tmp_path, dict(ROW, exchange_at=night.isoformat(), received_at=night.isoformat()))
    assert lookup(book, ROW["ticker"], night) == "TIME_CONFLICT"


def test_audit_matches_only_latest_batch_and_does_not_publish(tmp_path):
    with closing(sqlite3.connect(tmp_path / "market_v2.db")) as db:
        db.executescript("""
            CREATE TABLE market_tick(code,ts,trading_status);
            INSERT INTO market_tick VALUES ('111024','2026-12-18 09:58:00',NULL),
                ('111024','2026-12-18 10:01:01',NULL),('123001','2026-12-18 10:01:01',NULL);
        """)
    with closing(sqlite3.connect(tmp_path / "history_v2.db")) as db:
        db.executescript("""
            CREATE TABLE rs_fill(code,bar_end);
            INSERT INTO rs_fill VALUES('111024','2026-12-18 10:01:01');
        """)
    book = load(tmp_path, ROW)
    report = audit(tmp_path, book, sha256((tmp_path / "sample.jsonl").read_bytes()).hexdigest())
    assert report["execution_enabled"] is False
    assert report["latest_batch"] == {"MISSING": 1, "CONTINUOUS_CANDIDATE": 1}
    assert report["rs_fill_start"] == {"MISSING": 1}
    assert report["rs_fill_end"] == {"CONTINUOUS_CANDIDATE": 1}
    with closing(sqlite3.connect(tmp_path / "market_v2.db")) as db:
        assert db.execute("SELECT count(trading_status) FROM market_tick").fetchone() == (0,)
