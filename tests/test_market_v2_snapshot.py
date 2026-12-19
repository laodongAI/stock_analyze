import json
import sqlite3

import pytest

from scripts import migrate_market_v2
from backend.strategy_v2.application.v1_historical_reference_migration import _invalid_strategy_reference_fields


def test_snapshot_preserves_values_and_excludes_accounts(tmp_path, monkeypatch):
    source, target = tmp_path / "source.db", tmp_path / "market.db"
    monkeypatch.setattr(migrate_market_v2, "TABLES", ["daily_bar"])
    db = sqlite3.connect(source)
    db.executescript("""
        CREATE TABLE daily_bar(code TEXT PRIMARY KEY, price REAL, volume INTEGER);
        CREATE INDEX prices ON daily_bar(price);
        INSERT INTO daily_bar VALUES('000001',1.2,NULL);
        CREATE TABLE em_account(id TEXT);
    """)
    db.close()
    assert migrate_market_v2.build(source, target) == {"daily_bar": 1}
    with pytest.raises(FileExistsError):
        migrate_market_v2.build(source, target)
    db = sqlite3.connect(target)
    assert db.execute("SELECT * FROM daily_bar").fetchall() == [("000001", 1.2, None)]
    assert db.execute("SELECT name FROM sqlite_master WHERE name IN ('prices','em_account')").fetchall() == [("prices",)]
    db.close()
    monkeypatch.setattr(migrate_market_v2, "TABLES", ["absent"])
    with pytest.raises(ValueError, match="missing"):
        migrate_market_v2.build(source, tmp_path / "invalid.db")
    assert not (tmp_path / "invalid.db").exists()


def test_backtest_market_path_does_not_redirect_broker(monkeypatch, tmp_path):
    from app import strategy_v2_composition as composition
    monkeypatch.setenv("V1_MARKET_DB_PATH", str(tmp_path / "broker.db"))
    monkeypatch.setenv("V2_MARKET_DB_PATH", str(tmp_path / "market.db"))
    assert composition.market_database_path() == str(tmp_path / "market.db")
    assert composition.v1_eastmoney_deal_reader().database_path == str(tmp_path / "broker.db")


def test_definition_version_belongs_only_to_owner():
    def invalid(**changes):
        value = {"strategy_id": "rs", "definition_version": 1, **changes}
        return _invalid_strategy_reference_fields("rs_strategy_version", {
            "strategy_id": "rs", "version": 3, "definition_json": json.dumps(value),
        })
    assert not invalid()
    assert invalid(strategy_id="different")
    assert invalid(version=0)
    assert invalid(child={"strategy_id": "rs"})


def test_archive_separates_legacy_ledger_and_preserves_ids(tmp_path, monkeypatch):
    source, target = tmp_path / "source.db", tmp_path / "history.db"
    monkeypatch.setattr(migrate_market_v2, "TABLES", ["daily_bar"])
    db = sqlite3.connect(source)
    db.executescript("""
        CREATE TABLE daily_bar(code TEXT);
        CREATE TABLE legacy_fill(id INTEGER PRIMARY KEY AUTOINCREMENT, raw BLOB);
        INSERT INTO legacy_fill VALUES(77, X'0001');
    """)
    db.close()
    assert migrate_market_v2.build(source, target, archive=True) == {"legacy_fill": 1}
    db = sqlite3.connect(target)
    assert db.execute("SELECT * FROM legacy_fill").fetchall() == [(77, bytes([0, 1]))]
    assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='daily_bar'").fetchone()
    db.close()


def test_refresh_exact_changes_and_retry(monkeypatch, tmp_path):
    source, target = tmp_path / "v1.db", tmp_path / "v2.db"
    monkeypatch.setattr(migrate_market_v2, "TABLES", ["daily_bar", "snapshot"])
    db = sqlite3.connect(source)
    db.executescript("""
        CREATE TABLE daily_bar(code TEXT PRIMARY KEY, close REAL);
        CREATE TABLE snapshot(raw BLOB);
        INSERT INTO daily_bar VALUES ('A',1), ('B',2), ('C',3);
        INSERT INTO snapshot VALUES (NULL);
    """)
    migrate_market_v2.build(source, target)
    db.executescript("""
        UPDATE daily_bar SET close=5 WHERE code='A';
        DELETE FROM daily_bar WHERE code='B';
        INSERT INTO daily_bar VALUES ('D',4);
        UPDATE snapshot SET raw=X'00';
    """)
    with pytest.raises(ValueError, match="deletion"):
        migrate_market_v2.refresh(source, target)
    dest = sqlite3.connect(target)
    assert dest.execute("SELECT close FROM daily_bar WHERE code='A'").fetchone() == (1,)
    assert migrate_market_v2.refresh(source, target, allow_delete=True) == {
        "daily_bar": {"inserted": 1, "updated": 1, "deleted": 1},
        "snapshot": {"inserted": 0, "updated": 1, "deleted": 0},
    }
    assert not migrate_market_v2.refresh(source, target)
    for table in ("daily_bar", "snapshot"):
        sql = f"SELECT rowid,* FROM {table} ORDER BY rowid"
        assert db.execute(sql).fetchall() == dest.execute(sql).fetchall()
    db.executescript("UPDATE daily_bar SET close=9; ALTER TABLE snapshot ADD COLUMN t INTEGER;")
    with pytest.raises(ValueError, match="schema"):
        migrate_market_v2.refresh(source, target)
    assert dest.execute("SELECT close FROM daily_bar WHERE code='A'").fetchone() == (5,)
    dest.close()
    db.close()
