from contextlib import closing
from datetime import timedelta
import sqlite3
import sys

import pytest

from scripts import migrate_market_v2 as migration, sync_market_v2 as worker


@pytest.fixture
def replica(tmp_path, monkeypatch):
    source, target = tmp_path / "old.db", tmp_path / "new.db"
    monkeypatch.setattr(migration, "TABLES", ["daily_bar", "minute_bar", "market_tick"])
    stamp = worker.now()
    monkeypatch.setattr(worker, "now", lambda: stamp)
    with closing(sqlite3.connect(source)) as db:
        db.executescript("""
            CREATE TABLE daily_bar(asset TEXT, date TEXT, code TEXT DEFAULT 'A', PRIMARY KEY(asset,code,date));
            CREATE TABLE minute_bar(asset TEXT, dt TEXT, code TEXT DEFAULT 'A', period TEXT DEFAULT '5', PRIMARY KEY(asset,code,period,dt));
            CREATE TABLE market_tick(ts TEXT PRIMARY KEY);
        """)
        for asset in ("stock", "bond"):
            db.execute("INSERT INTO daily_bar(asset,date) VALUES (?,?)", (asset, stamp.date().isoformat()))
            db.execute("INSERT INTO minute_bar(asset,dt) VALUES (?,?)", (asset, stamp.isoformat()))
        db.execute("INSERT INTO market_tick VALUES (?)", (stamp.isoformat(),))
        db.commit()
    return source, target


def test_cold_start_check_and_expiry(replica, monkeypatch):
    source, target = replica
    assert worker.cycle(*replica, check=True)[1] == 2
    assert not target.exists()
    report, code = worker.cycle(*replica)
    assert code == 0 and report["created"]["minute_bar"] == 2
    assert worker.cycle(*replica, check=True) == (report, 0)
    later = worker.now() + timedelta(seconds=901)
    monkeypatch.setattr(worker, "now", lambda: later)
    assert worker.cycle(*replica, check=True)[1] == 2
    report, code = worker.cycle(*replica, data_age=900)
    assert code == 4 and "tick" in report["data_alerts"] and report["changes"] == {}
    target.unlink()
    assert worker.cycle(*replica, check=True)[1] == 2


def test_row_move_reuse_rollback_and_recovery(replica):
    source, target = replica
    worker.cycle(*replica)
    with closing(sqlite3.connect(source)) as db:
        db.executescript("UPDATE minute_bar SET rowid=99 WHERE asset='stock';")
        report, code = worker.cycle(*replica)
        assert code == 0 and report["changes"]["minute_bar"]["inserted"] == 1
        db.executescript("""
            INSERT INTO daily_bar(asset,date) VALUES ('index','2020-01-01');
            UPDATE minute_bar SET asset='other' WHERE rowid=99;
        """)
        failed, code = worker.cycle(*replica)
        assert code == 2 and "deletion" in failed["error"]
        assert failed["watermarks"] == report["watermarks"]
        assert worker.cycle(*replica, check=True)[1] == 2
        with closing(sqlite3.connect(target)) as dest:
            assert dest.execute("SELECT count(*) FROM daily_bar").fetchone() == (2,)
        db.executescript("UPDATE minute_bar SET asset='stock' WHERE rowid=99;")
        recovered, code = worker.cycle(*replica)
        assert code == 4 and recovered["failures"] == 0
        assert recovered["data_alerts"] == ["daily/index"]


def test_lock_and_source_binding(replica):
    source, target = replica
    worker.cycle(*replica)
    with closing(sqlite3.connect(str(target) + ".sync.sqlite")) as lock:
        lock.execute("BEGIN IMMEDIATE")
        assert worker.cycle(*replica)[1] == 3
        assert worker.cycle(*replica, check=True)[1] == 0
    assert worker.cycle(source.with_name("other.db"), target)[1] == 2
    with pytest.raises(ValueError):
        worker.cycle(source, source)


def test_watch_backoff_resets_after_success(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["worker", "old", "new", "--watch", "--interval", "10"])
    codes = iter([2, 2, 0, 4, 3])
    monkeypatch.setattr(worker, "cycle", lambda *args, **kw: ({}, next(codes)))
    delays = []
    monkeypatch.setattr(worker.time, "sleep", delays.append)
    assert worker.main() == 3
    assert delays == [20, 40, 10, 10]


def test_rehearsal_restores_original_environment(replica, monkeypatch):
    import os
    from scripts.verify_v2_snapshot import rehearsal_readers

    source, target = replica
    monkeypatch.setenv("V1_MARKET_DB_PATH", "original")
    monkeypatch.setenv("V2_MARKET_DB_PATH", "previous")
    readers = rehearsal_readers(source, target)
    assert [reader.database_path for reader in readers] == [str(source), str(target), str(source)]
    assert os.environ["V1_MARKET_DB_PATH"] == "original"
    assert os.environ["V2_MARKET_DB_PATH"] == "previous"


def test_incremental_tracks_late_replacement_and_periodic_full_scan(replica, monkeypatch):
    source, target = replica
    with closing(sqlite3.connect(source)) as db:
        db.execute("ALTER TABLE minute_bar ADD COLUMN price REAL")
        initial, _ = worker.cycle(*replica, incremental=True)
        assert "created" in initial
        db.executescript("""
            INSERT OR REPLACE INTO minute_bar SELECT asset,dt,code,period,11 FROM minute_bar WHERE asset='stock';
            INSERT INTO market_tick VALUES ('2020-01-01');
        """)
        report, code = worker.cycle(*replica, incremental=True)
        assert code == 0 and report["quotes"]["minute_bar"]["written"] == 1
        assert report["quotes"]["market_tick"]["written"] == 1
        with closing(sqlite3.connect(target)) as dest:
            assert dest.execute("SELECT price FROM minute_bar WHERE asset='stock'").fetchone() == (11,)
            db.executescript("UPDATE minute_bar SET price=20 WHERE asset='stock';")
            repeated, _ = worker.cycle(*replica, incremental=True)
            assert all(not v["written"] for v in repeated["quotes"].values())
            later = worker.now() + timedelta(seconds=900)
            monkeypatch.setattr(worker, "now", lambda: later)
            full, _ = worker.cycle(*replica, incremental=True)
            assert full["changes"]["minute_bar"]["updated"] == 1
            assert dest.execute("SELECT price FROM minute_bar WHERE asset='stock'").fetchone() == (20,)


def test_incremental_deletion_rolls_back_all_tables(replica):
    source, target = replica
    worker.cycle(*replica)
    with closing(sqlite3.connect(source)) as db:
        db.executescript("""
            INSERT INTO market_tick VALUES ('2020-01-01');
            DELETE FROM minute_bar WHERE asset='bond';
        """)
    report, code = worker.cycle(*replica, incremental=True)
    assert code == 2 and "deletion" in report["error"]
    with closing(sqlite3.connect(target)) as db:
        assert db.execute("SELECT count(*) FROM market_tick").fetchone() == (1,)
        assert db.execute("SELECT count(*) FROM minute_bar").fetchone() == (2,)


def test_period_and_code_coverage_exposes_stale_siblings(replica):
    source, target = replica
    with closing(sqlite3.connect(source)) as db:
        db.executescript("""
            INSERT INTO minute_bar VALUES ('stock','2020-01-01','B','5');
            INSERT INTO minute_bar VALUES ('stock','2020-01-01','A','15');
        """)
    report, code = worker.cycle(*replica)
    assert code == 4 and "minute/stock" not in report["data_alerts"]
    assert report["coverage"]["minute/stock/5m"] == {"total": 2, "stale": 1, "examples": ["B"]}
    assert report["coverage"]["minute/stock/15m"]["stale"] == 1
    assert worker.cycle(*replica, check=True) == (report, code)


def test_execution_diagnostic_does_not_treat_sync_health_as_trading_evidence(replica):
    from scripts.check_market_execution import check

    assert check(*replica)[1] == 2
    assert not replica[1].exists()
    assert worker.cycle(*replica)[1] == 0
    report, code = check(*replica)
    assert code == 5 and not report["data_alerts"]
    assert report["execution_evidence"]["blockers"] == ["TICK_SCHEMA_INCOMPLETE"]
    assert worker.cycle(*replica, check=True)[1] == 0


@pytest.mark.parametrize("failure", ["", "recent", "other_period", "changed_backup", "other_table", "reuse"])
def test_review_only_retired_minutes(replica, failure):
    source, target = replica
    backup = source.with_name("history.db")
    with closing(sqlite3.connect(source)) as db:
        db.executemany("INSERT INTO minute_bar(asset,period,dt) VALUES('bond','1',?)",
                       [(f"2026-12-{day:02d} 09:31:00",) for day in (9, 10, 11, 14, 15, 16, 17)])
        db.commit()
        worker.cycle(*replica)
        with closing(sqlite3.connect(backup)) as history:
            db.backup(history)
            if failure == "changed_backup":
                history.executescript("UPDATE minute_bar SET code='changed' WHERE period='1';")
        db.execute("DELETE FROM minute_bar WHERE period='1' AND dt LIKE '2026-12-09%'")
        if failure == "recent":
            db.execute("DELETE FROM minute_bar WHERE dt LIKE '2026-12-16%'")
        if failure == "other_period":
            db.execute("DELETE FROM minute_bar WHERE period='5'")
        if failure == "other_table":
            db.execute("DELETE FROM market_tick")
        if failure == "reuse":
            db.execute("UPDATE minute_bar SET code='moved' WHERE dt LIKE '2026-12-16%'")
        db.commit()
    assert worker.cycle(*replica)[1] == 2
    result, code = worker.cycle(*replica, minute_backup=backup)
    if failure:
        assert code == 2 and "deletion" in result["error"]
    else:
        assert code in (0, 4) and result["changes"]["minute_bar"]["deleted"] == 1
        assert worker.cycle(*replica)[0]["changes"] == {}
    with closing(sqlite3.connect(target)) as db:
        assert db.execute("SELECT count(*) FROM minute_bar").fetchone()[0] == (9 if failure else 8)
