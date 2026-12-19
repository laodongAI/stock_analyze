from datetime import date, datetime, timedelta, timezone
import json
import sqlite3

import pytest

from scripts import fill_linked_market as linked
from scripts.check_rs_replay import compare_history
from backend.strategy_v2.application.serialization import canonical_json, content_hash
from backend.strategy_v2.infrastructure.v1_market_data_adapter import V1SQLiteMarketDataAdapter


@pytest.mark.parametrize("precise,whole,expected", [
    (12.4, 12, True), (12.5, 13, True), (12.5, 12, False),
    (12.6, 12, False), (12.54, 13, False), (0, 0, False),
])
def test_lot_rounding(precise, whole, expected):
    bar = [100, 101, 99, 100]
    assert linked.rounded_pair("123104", bar+[whole], bar+[precise]) is expected
    assert not linked.rounded_pair("110084", bar+[whole], bar+[precise])
    assert not linked.rounded_pair("123104", bar+[whole], [100, 102, 99, 100, precise])


def test_closed_session_idempotent_and_as_of(tmp_path, monkeypatch):
    path = tmp_path / "collector.db"
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE bond_profile(code,listing_date);
        CREATE TABLE daily_bar(asset,code,date,open,high,low,close,volume,PRIMARY KEY(asset,code,date));
        CREATE TABLE minute_bar(asset,code,period,dt,open,high,low,close,volume,
          volume_source,volume_unit,volume_mode,volume_period,PRIMARY KEY(asset,code,period,dt));
    """)
    day = date(2026, 12, 18)
    key = ("stock", "601717", "1.601717")
    monkeypatch.setattr(linked, "targets", lambda *_: [(*key, "101")])
    times = linked.slots(day, 5)
    bar = [100, 102, 99, 101, 50]
    data = {(*key, "101"): {str(day): bar}, (*key, "5"): dict.fromkeys(times, bar)}
    daily, minutes, _ = linked.plan(db, [day], {}, data, {})
    assert len(minutes) == 48 and len(daily) == 1
    with db:
        linked.write(db, daily, minutes)
    assert linked.plan(db, [day], {}, data, {})[:2] == ([], [])
    db.close()
    kwargs = dict(asset="stock", code=key[1], timeframe="5m",
                  as_of=datetime(2026, 12, 18, 9, 35, tzinfo=timezone(timedelta(hours=8))))
    assert not V1SQLiteMarketDataAdapter(path).load(**kwargs).bars
    assert len(V1SQLiteMarketDataAdapter(path, minute_label="close").load(**kwargs).bars) == 1
    with pytest.raises(ValueError):
        V1SQLiteMarketDataAdapter(path, minute_label="unknown")


def test_rs_history_checks_payload_even_if_stored_digest_matches():
    source, archive, target = [sqlite3.connect(":memory:") for _ in range(3)]
    for db in (source, archive):
        db.executescript("CREATE TABLE rs_fill(id INTEGER PRIMARY KEY,price); INSERT INTO rs_fill VALUES(1,2);")
    target.execute("CREATE TABLE v1_history_records(source_table,source_key,source_digest,payload_json)")
    record = {"id": 1, "price": 2}
    target.execute("INSERT INTO v1_history_records VALUES('rs_fill',?,?,?)",
                   (canonical_json({"id": 1}), content_hash(record), json.dumps(record)))
    def audit():
        return compare_history(source, archive, target, ["rs_fill"])["rs_fill"]
    assert audit()["payload_equal"] and audit()["archive_equal"]
    target.execute("UPDATE v1_history_records SET payload_json='{}'")
    archive.execute("DELETE FROM rs_fill")
    assert not audit()["payload_equal"] and not audit()["archive_equal"]
    for db in (source, archive, target):
        db.close()


def test_fill_conflict_preserved_and_rounding_requires_listing(monkeypatch):
    db = sqlite3.connect(":memory:")
    db.executescript("""
        CREATE TABLE bond_profile(code,listing_date);
        CREATE TABLE daily_bar(asset,code,date,open,high,low,close,volume);
        INSERT INTO bond_profile VALUES ('123104','2020-01-01'),('123105',NULL);
        INSERT INTO daily_bar VALUES ('bond','123104','2026-12-18',100,102,99,101,120);
    """)
    day = date(2026, 12, 18)
    monkeypatch.setattr(linked, "targets", lambda *_: [
        ("bond", c, "0."+c, "101") for c in ("123104", "123105")])
    pairs = {c: {"tencent": {str(day): [100, 102, 99, 101, 12]},
                 "sina": {str(day): [100, 102, 99, 101, 12.2]}} for c in ("123104", "123105")}
    daily, minutes, report = linked.plan(db, [day], {}, {}, pairs)
    assert not daily and not minutes
    assert report[str(day)]["bond"]["conflict"] == [{"code": "123104", "field": "volume"}]
    assert report[str(day)]["bond"]["missing_daily"] == ["123105"]
    db.close()


def test_live_drill_refuses_source_alias_and_restores_environment(monkeypatch, tmp_path):
    from scripts.live_market_drill import run
    import os
    source = tmp_path / "store.db"
    source.touch()
    monkeypatch.setenv("V2_MARKET_DB_PATH", "old")
    with pytest.raises(ValueError, match="distinct"):
        run(tmp_path, "601717", None, None, replica=source, enable_wal=True)
    assert os.environ["V2_MARKET_DB_PATH"] == "old"
    assert source.stat().st_size == 0
