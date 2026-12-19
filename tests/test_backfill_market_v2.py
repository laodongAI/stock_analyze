from datetime import date
import sqlite3

import pytest

from scripts.backfill_market_v2 import audit, insert_missing, slots, valid_group, verified


DAY = date(2026, 12, 18)
CODE = "110084"
BAR = [100, 110, 90, 105, 10]


def test_volume_units_and_invalid_prices():
    assert verified(CODE, BAR, [*BAR[:4], 100])
    assert verified("123456", BAR, BAR)
    assert not verified("123456", BAR, [*BAR[:4], 10.1])
    assert not verified(CODE, BAR, BAR)
    assert not verified(CODE, None, None)
    assert not verified("123456", [100, 90, 90, 100, 1], [100, 90, 90, 100, 1])
    assert not valid_group([BAR] * 3, BAR)
    assert not valid_group([BAR, None, BAR], BAR)
    assert not valid_group([BAR, [100, 110, 90, 105, float("nan")], BAR], BAR)


def test_sessions_exclude_lunch_and_align():
    times = slots(DAY, 5)
    assert len(times) == 48
    assert times[23:25] == ["2026-12-18 11:30:00", "2026-12-18 13:05:00"]
    assert times[2::3] == slots(DAY, 15)


@pytest.fixture
def db():
    connection = sqlite3.connect(":memory:")
    connection.executescript("""
        CREATE TABLE bond_profile(code,stock_code,industry,status,listing_date,delist_date,expire_date);
        INSERT INTO bond_profile VALUES
          ('110084','600903','','active','2021-01-01',NULL,'2027-01-01'),
          ('110085','600904','','delisted','2021-01-01',NULL,NULL),
          ('110086','600905','','active','2026-12-21',NULL,NULL),
          ('110087','600906','','active',NULL,NULL,NULL);
        CREATE TABLE daily_bar(asset,code,date,open,high,low,close,volume,PRIMARY KEY(asset,code,date));
        CREATE TABLE minute_bar(asset,code,period,dt,open,high,low,close,volume,
          volume_source,volume_unit,volume_mode,volume_period,PRIMARY KEY(asset,code,period,dt));
        INSERT INTO minute_bar VALUES ('bond','110084','15','2026-12-18 09:45:00',
          100,110,90,105,30,'sina_kline','手','per_bar','15');
    """)
    yield connection
    connection.close()


def test_gap_fill_eligibility_reference_and_replay(db):
    pair = {"tencent": {str(DAY): BAR}, "sina": {str(DAY): [*BAR[:4], 100]}}
    pairs = {code: pair for code in [CODE, "110085", "110086", "110087"]}
    minutes = {CODE: {"minutes": dict.fromkeys(slots(DAY, 5), BAR)}}
    daily, minute, report = audit(db, [DAY], pairs, minutes)
    assert report[str(DAY)]["active"] == 2
    assert daily == [(CODE, str(DAY), *BAR)]
    assert len(minute) == 3
    with db:
        insert_missing(db, daily, minute)
    assert audit(db, [DAY], pairs, minutes)[:2] == ([], [])
    with pytest.raises(sqlite3.IntegrityError), db:
        insert_missing(db, [(CODE, str(DAY), 101, 110, 90, 105, 10)], [])
    assert db.execute("SELECT open FROM daily_bar").fetchone() == (100,)
    db.execute("UPDATE daily_bar SET open=102")
    assert audit(db, [DAY], pairs, minutes)[2][str(DAY)]["existing_conflicts"] == [CODE]
