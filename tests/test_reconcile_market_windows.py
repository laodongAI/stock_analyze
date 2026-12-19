from datetime import date
import json
import sqlite3

import pytest

from scripts.reconcile_market_windows import run, slots

DAY = date(2026, 12, 18)


@pytest.fixture
def db():
    conn = sqlite3.connect(":memory:")
    conn.executescript("""
        CREATE TABLE minute_bar(asset,code,period,dt,open,high,low,close,volume,
            volume_source,volume_unit,volume_mode,volume_period,PRIMARY KEY(asset,code,period,dt));
        CREATE TABLE daily_bar(asset,code,date,open,high,low,close,volume);
        INSERT INTO daily_bar VALUES('bond','111024','2026-12-18',100,101,99,100,241);
        INSERT INTO daily_bar VALUES('stock','688533','2026-12-18',100,101,99,100,48);
        INSERT INTO minute_bar VALUES('bond','111024','5','2026-12-18 09:35:00',100,101,99,100,5,
            'eastmoney_push2his','手','per_bar','5');
    """)
    yield conn
    conn.close()


def dump(path, times, volume):
    path.write_text(json.dumps([dict(datetime=t, open=100, high=101, low=99, close=100, volume=volume)
                                for t in times]))


def test_auction_never_written_and_existing_not_replaced(db, tmp_path):
    dump(tmp_path / "tencent-bond-111024-5.json", slots(DAY, 5), 5)
    dump(tmp_path / "tencent-bond-111024-1.json", slots(DAY, 1), 1)
    assert run(db, tmp_path, DAY)["rows"] == 0
    dump(tmp_path / "tencent-bond-111024-1.json", [f"{DAY} 09:30:00", *slots(DAY, 1)], 1)
    assert run(db, tmp_path, DAY)["rows"] == 5
    assert run(db, tmp_path, DAY, True)["rows"] == 5
    assert run(db, tmp_path, DAY, True)["rows"] == 0
    assert db.execute("SELECT min(dt),count(*) FROM minute_bar").fetchone() == (f"{DAY} 09:31:00", 6)


def test_stock_volume_requires_exact_daily_and_independent_bar(db, tmp_path):
    dump(tmp_path / "tencent-stock-688533-5.json", slots(DAY, 5), 100)
    assert not run(db, tmp_path, DAY)["rows"]
    dump(tmp_path / "sina-stock-688533-5.json", slots(DAY, 5)[:3], 1)
    assert run(db, tmp_path, DAY)["rows"] == 3
    db.executescript("UPDATE daily_bar SET volume=47;")
    assert not run(db, tmp_path, DAY, True)["rows"]
    dump(tmp_path / "sina-stock-688533-5.json", [slots(DAY, 5)[0]] * 2, 1)
    with pytest.raises(ValueError, match="duplicate"):
        run(db, tmp_path, DAY, True)
    assert not db.execute("SELECT 1 FROM minute_bar WHERE asset='stock'").fetchone()
