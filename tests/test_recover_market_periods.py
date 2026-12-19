import json
import sqlite3

import pytest

from scripts.recover_market_periods import load, run, slots

DAY = "2026-12-18"


@pytest.fixture
def db():
    db = sqlite3.connect(":memory:")
    db.executescript("""
        CREATE TABLE daily_bar(asset,code,date,high,low);
        CREATE TABLE minute_bar(asset,code,period,dt,open,high,low,close,volume,
        volume_source,volume_unit,volume_mode,volume_period, PRIMARY KEY(asset,code,period,dt));
    """)
    for t in slots(DAY, 5)[:3]:
        db.execute("INSERT INTO minute_bar VALUES('bond','111012','5',?,100,101,99,100,50,"
                   "'sina_kline','手','per_bar','5')", (t,))
    db.commit()
    yield db
    db.close()


def sample():
    return {("bond", "111012", 1): {t: (100, 101, 99, 100, 10) for t in slots(DAY, 1)[:5]},
            ("bond", "111012", 15): {slots(DAY, 15)[0]: (100, 101, 99, 100, 150)}}


def test_verified_periods_are_insert_only_and_repeatable(db):
    assert run(db, DAY, sample())["rows"] == 6
    assert db.execute("SELECT count(*) FROM minute_bar").fetchone()[0] == 3
    assert run(db, DAY, sample(), apply=True)["rows"] == 6
    assert run(db, DAY, sample(), apply=True)["rows"] == 0
    assert db.execute("SELECT count(*) FROM minute_bar WHERE period=volume_period").fetchone()[0] == 9


@pytest.mark.parametrize("change", ["volume_unit='张'", "volume=40", "volume_source='unknown'"])
def test_no_resample_when_reference_untrusted_or_mismatched(db, change):
    db.execute(f"UPDATE minute_bar SET {change}")
    db.commit()
    assert not run(db, DAY, sample(), apply=True)["rows"]


def test_missing_5m_requires_real_provider_bar_daily_reference_and_full_minutes(db):
    data = sample()
    data["bond", "111012", 5] = {slots(DAY, 5)[0]: (100, 101, 99, 100, 50)}
    db.execute("DELETE FROM minute_bar")
    db.commit()
    assert not run(db, DAY, data)["rows"]
    db.execute("INSERT INTO daily_bar VALUES('bond','111012',?,101,99)", (DAY,))
    db.commit()
    assert run(db, DAY, data)["rows"] == 6
    data["bond", "111012", 1].pop(slots(DAY, 1)[0])
    assert not run(db, DAY, data)["rows"]


def test_invalid_collection_is_rejected(tmp_path):
    row = dict(datetime=slots(DAY, 1)[0], open=1, high=1, low=1, close=1, volume=0)
    path = tmp_path / "bond-111012-1.json"
    for rows in ([row, row], [{**row, "open": True}], [{**row, "datetime": "2026-12-17 10:00:00"}]):
        path.write_text(json.dumps(rows))
        with pytest.raises(ValueError):
            load(tmp_path, DAY)


def test_audit_reports_absent_and_partial_series_without_inferring_status(db, monkeypatch):
    from scripts import recover_market_periods as recovery

    monkeypatch.setattr(recovery, "effective_bond_stock_scope", lambda *args, **kwargs:
                        dict(bond_codes=["111012", "111013"], stock_codes=["600001"],
                             stock_industries={"600001": "industry"}))
    db.execute("INSERT INTO daily_bar VALUES('stock','600001',?,110,80)", (str(DAY),))
    db.execute("INSERT INTO minute_bar(asset,code,period,dt) VALUES('bond','111012','5',?)",
               (f"{DAY} 12:00:00",))
    audit = recovery.audit_session(db, DAY)
    assert audit["execution_enabled"] is False
    assert audit["bond"]["partial_5m_counts"] == {"111012": 3}
    assert audit["bond"]["missing_5m"] == ["111013"]
    assert audit["stock"]["daily_missing"] == []
    assert audit["stock"]["missing_5m"] == ["600001"]
    assert audit["sector"]["missing_5m"] == ["industry"]
