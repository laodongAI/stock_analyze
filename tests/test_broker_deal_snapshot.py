import sqlite3
from contextlib import closing

import pytest

from app import strategy_v2_composition
from backend.strategy_v2.application.errors import V1EastMoneyDealReadError
from backend.strategy_v2.infrastructure import broker_deal_snapshot as broker


@pytest.fixture
def pair(tmp_path):
    src, target = tmp_path / "source.db", tmp_path / "projection.db"
    with closing(sqlite3.connect(src)) as db:
        db.executescript("""
        CREATE TABLE em_deal(id INTEGER PRIMARY KEY,trade_date,ts,code,side,price,num,amount,deal_no,order_no,raw);
        INSERT INTO em_deal VALUES(1,'2026-12-18','10:00','123001','BUY',100,10,1000,'d1','o1',
            '{"fee":0.5,"unrelated":1}');
        INSERT INTO em_deal VALUES(2,'2026-12-18','10:01','123001','SELL',101,10,1010,NULL,'o2','{}');
        """)
    return src, target


def test_switch_and_rollback_never_falls_back_from_stale_projection(pair, monkeypatch):
    src, target = pair
    monkeypatch.setenv("V1_MARKET_DB_PATH", str(src))
    monkeypatch.delenv("V2_BROKER_EVIDENCE_DB_PATH", raising=False)
    reader = strategy_v2_composition.v1_eastmoney_deal_reader
    before = reader().load_deals()
    assert broker.refresh(src, target)["inserted"] == 2
    assert broker.refresh(src, target)["inserted"] == 0
    monkeypatch.setenv("V2_BROKER_EVIDENCE_DB_PATH", str(target))
    after = reader().load_deals()
    assert before["rows"] == after["rows"] and after["rows"][0]["fee"] == 0.5
    assert after["missing_deal_id_count"] == 1
    assert b"unrelated" not in target.read_bytes()
    monkeypatch.setattr(broker.time, "time", lambda: 0)
    with pytest.raises(V1EastMoneyDealReadError, match="stale"):
        reader().load_deals()
    monkeypatch.delenv("V2_BROKER_EVIDENCE_DB_PATH")
    assert reader().load_deals() == before


def test_append_only_no_deletion_or_drift(pair):
    src, target = pair
    broker.refresh(src, target)
    with closing(sqlite3.connect(src)) as db:
        db.executescript("INSERT INTO em_deal(id,raw) VALUES(3,'{}')")
        assert broker.refresh(src, target)["inserted"] == 1
        db.executescript("DELETE FROM em_deal WHERE id=1")
        with pytest.raises(ValueError, match="review"):
            broker.refresh(src, target)
    assert broker.BrokerSnapshotReader(target).load_deals()["row_count"] == 1
    with closing(sqlite3.connect(target)) as db:
        db.executescript("UPDATE em_deal SET price=0")
    with pytest.raises(V1EastMoneyDealReadError, match="mismatch"):
        broker.BrokerSnapshotReader(target).load_deals()
    with pytest.raises(ValueError, match="distinct"):
        broker.refresh(src, src)
