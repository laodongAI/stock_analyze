from __future__ import annotations

import multiprocessing
import sqlite3
import threading

from infrastructure.persistence.sqlite import v1_database
from infrastructure.persistence.sqlite.schema_audit import capture_database_snapshot


def test_v1_database_adapter_initializes_existing_schema_and_additive_columns(
    tmp_path, monkeypatch
):
    local = threading.local()
    monkeypatch.setattr(v1_database, "_local", local)
    database = tmp_path / "store.db"

    connection = v1_database.get_connection(str(database))
    assert connection.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"

    tables = {
        row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )
    }
    assert {"universe", "daily_bar", "minute_bar", "market_tick",
            "backtest_universe_pool_snapshot"} <= tables

    minute_columns = {
        row[1] for row in connection.execute("PRAGMA table_info(minute_bar)")
    }
    assert {"volume_source", "volume_unit", "volume_mode", "volume_period"} <= minute_columns

    tick_columns = {
        row[1] for row in connection.execute("PRAGMA table_info(market_tick)")
    }
    assert {"trading_status", "market_phase", "best_bid", "best_ask"} <= tick_columns

    connection.close()
    local.conn = None
    first_snapshot = capture_database_snapshot(database, include_row_counts=True)

    # A second cold bootstrap must be idempotent after the first connection closes.
    reopened = v1_database.get_connection(str(database))
    assert reopened.execute("SELECT COUNT(*) FROM universe").fetchone()[0] == 0
    reopened.close()
    local.conn = None
    second_snapshot = capture_database_snapshot(database, include_row_counts=True)
    assert first_snapshot["schema_fingerprint"] == second_snapshot["schema_fingerprint"]
    assert first_snapshot["row_counts"] == second_snapshot["row_counts"]



def test_v1_database_concurrent_cold_initialization_is_serialized(tmp_path, monkeypatch):
    monkeypatch.setattr(v1_database, "_local", threading.local())
    database = str(tmp_path / "concurrent-store.db")
    workers = 8
    barrier = threading.Barrier(workers)
    errors = []
    observed = []

    def initialize():
        connection = None
        try:
            barrier.wait(timeout=5)
            connection = v1_database.get_connection(database)
            observed.append(
                connection.execute(
                    "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='daily_bar'"
                ).fetchone()[0]
            )
        except Exception as exc:
            errors.append(exc)
        finally:
            if connection is not None:
                connection.close()
                if hasattr(v1_database._local, "conn"):
                    del v1_database._local.conn

    threads = [threading.Thread(target=initialize) for _ in range(workers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=15)

    assert all(not thread.is_alive() for thread in threads)
    assert errors == []
    assert observed == [1] * workers



def test_v1_database_closes_connection_when_base_schema_initialization_fails(
    tmp_path, monkeypatch,
):
    local = threading.local()
    monkeypatch.setattr(v1_database, "_local", local)
    captured = []

    def fail_schema(connection, script, *, migration=None):
        captured.append(connection)
        raise RuntimeError("injected base DDL failure")

    monkeypatch.setattr(v1_database, "execute_schema_transaction", fail_schema)
    try:
        v1_database.get_connection(str(tmp_path / "broken.db"))
    except RuntimeError as exc:
        assert "injected base DDL failure" in str(exc)
    else:
        raise AssertionError("schema initialization failure must propagate")

    assert len(captured) == 1
    try:
        captured[0].execute("SELECT 1")
    except Exception as exc:
        assert "closed" in str(exc).lower()
    else:
        raise AssertionError("failed bootstrap connection must be closed")
    assert not hasattr(local, "conn")



def _v1_bootstrap_process(database_path, barrier, result_queue):
    connection = None
    child_database = None
    try:
        from infrastructure.persistence.sqlite import v1_database as child_database
        barrier.wait(timeout=15)
        connection = child_database.get_connection(database_path)
        result_queue.put(
            connection.execute(
                "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='daily_bar'"
            ).fetchone()[0]
        )
    except Exception as exc:
        result_queue.put(f"ERROR:{type(exc).__name__}:{exc}")
    finally:
        if connection is not None:
            connection.close()
            if child_database is not None and hasattr(child_database._local, "conn"):
                del child_database._local.conn


def test_v1_database_multiprocess_cold_initialization_serializes_schema(tmp_path):
    context = multiprocessing.get_context("spawn")
    database = str(tmp_path / "multiprocess-store.db")
    workers = 4
    barrier = context.Barrier(workers)
    results = context.Queue()
    processes = [
        context.Process(
            target=_v1_bootstrap_process,
            args=(database, barrier, results),
        )
        for _ in range(workers)
    ]
    for process in processes:
        process.start()
    observed = [results.get(timeout=45) for _ in processes]
    for process in processes:
        process.join(timeout=15)

    assert all(not process.is_alive() for process in processes)
    assert all(process.exitcode == 0 for process in processes)
    assert observed == [1] * workers

    connection = sqlite3.connect(database)
    try:
        assert connection.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='daily_bar'"
        ).fetchone()[0] == 1
        columns = {
            row[1] for row in connection.execute("PRAGMA table_info(minute_bar)")
        }
        assert {"volume_source", "volume_unit", "volume_mode", "volume_period"} <= columns
    finally:
        connection.close()



def test_v1_database_checkpoint_is_owned_by_infrastructure_adapter(tmp_path, monkeypatch):
    local = threading.local()
    monkeypatch.setattr(v1_database, "_local", local)
    database = str(tmp_path / "checkpoint.db")
    connection = v1_database.get_connection(database)
    connection.execute(
        "INSERT INTO universe(code,name) VALUES(?,?)",
        ("123001", "甲转债"),
    )
    connection.commit()
    result = v1_database.checkpoint(database)
    assert result is not None
    connection.close()
    local.conn = None



def test_v1_database_connection_cache_is_scoped_to_requested_database_path(
    tmp_path, monkeypatch,
):
    local = threading.local()
    monkeypatch.setattr(v1_database, "_local", local)
    first_path = str(tmp_path / "first.db")
    second_path = str(tmp_path / "second.db")

    first = v1_database.get_connection(first_path)
    first.execute("INSERT INTO universe(code,name) VALUES(?,?)", ("123001", "甲"))
    first.commit()

    second = v1_database.get_connection(second_path)
    assert second is not first
    assert second.execute("SELECT COUNT(*) FROM universe").fetchone()[0] == 0
    second.execute("INSERT INTO universe(code,name) VALUES(?,?)", ("123002", "乙"))
    second.commit()

    first_again = v1_database.get_connection(first_path)
    assert first_again is not second
    assert first_again.execute(
        "SELECT code FROM universe"
    ).fetchall() == [("123001",)]
    assert getattr(local, "database_path") == first_path


def test_v1_database_reopens_a_closed_thread_local_connection(tmp_path, monkeypatch):
    local = threading.local()
    monkeypatch.setattr(v1_database, "_local", local)
    database = str(tmp_path / "closed-cache.db")
    first = v1_database.get_connection(database)
    first.close()

    reopened = v1_database.get_connection(database)
    assert reopened is not first
    assert reopened.execute("SELECT COUNT(*) FROM universe").fetchone()[0] == 0
    reopened.close()



def test_v1_additive_migration_rolls_back_and_recovers_on_next_bootstrap(
    tmp_path, monkeypatch,
):
    local = threading.local()
    monkeypatch.setattr(v1_database, "_local", local)
    database = str(tmp_path / "additive-recovery.db")
    with sqlite3.connect(database) as legacy:
        legacy.executescript("""
            CREATE TABLE market_tick(ts TEXT NOT NULL,code TEXT NOT NULL,
                PRIMARY KEY(ts,code));
            CREATE TABLE minute_bar(asset TEXT,code TEXT,period TEXT,dt TEXT,
                open REAL,high REAL,low REAL,close REAL,volume REAL,
                PRIMARY KEY(asset,code,period,dt));
            CREATE TABLE backtest_universe_pool_snapshot(
                pool_id TEXT NOT NULL,snapshot_date TEXT NOT NULL,
                captured_at TEXT NOT NULL,codes_json TEXT NOT NULL,source TEXT NOT NULL,
                PRIMARY KEY(pool_id,snapshot_date));
        """)

    original = v1_database._apply_additive_migrations

    def fail_after_first_alter(connection):
        connection.execute(
            "ALTER TABLE market_tick ADD COLUMN trading_status TEXT"
        )
        raise RuntimeError("injected additive migration interruption")

    monkeypatch.setattr(v1_database, "_apply_additive_migrations", fail_after_first_alter)
    try:
        v1_database.get_connection(database)
    except RuntimeError as exc:
        assert "injected additive migration interruption" in str(exc)
    else:
        raise AssertionError("injected migration interruption must propagate")

    with sqlite3.connect(database) as legacy:
        tick_columns = {
            row[1] for row in legacy.execute("PRAGMA table_info(market_tick)")
        }
        minute_columns = {
            row[1] for row in legacy.execute("PRAGMA table_info(minute_bar)")
        }
        snapshot_columns = {
            row[1] for row in legacy.execute(
                "PRAGMA table_info(backtest_universe_pool_snapshot)"
            )
        }
    assert "trading_status" not in tick_columns
    assert "volume_source" not in minute_columns
    assert "filters_json" not in snapshot_columns
    # Base DDL created during this same bootstrap must roll back with the
    # interrupted additive migration, rather than leaving a half-initialized DB.
    with sqlite3.connect(database) as legacy:
        assert legacy.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='universe'"
        ).fetchone() is None
    assert not hasattr(local, "conn")

    monkeypatch.setattr(v1_database, "_apply_additive_migrations", original)
    recovered = v1_database.get_connection(database)
    try:
        assert {
            "trading_status", "market_phase", "best_bid", "best_ask",
        } <= {
            row[1] for row in recovered.execute("PRAGMA table_info(market_tick)")
        }
        assert {
            "volume_source", "volume_unit", "volume_mode", "volume_period",
        } <= {
            row[1] for row in recovered.execute("PRAGMA table_info(minute_bar)")
        }
        assert {"filters_json", "metrics_json"} <= {
            row[1] for row in recovered.execute(
                "PRAGMA table_info(backtest_universe_pool_snapshot)"
            )
        }
    finally:
        recovered.close()


def test_v1_database_retries_transient_wal_lock(monkeypatch):
    class BusyOnceConnection:
        def __init__(self):
            self.calls = 0

        def execute(self, statement):
            assert statement == "PRAGMA journal_mode=WAL"
            self.calls += 1
            if self.calls < 3:
                raise sqlite3.OperationalError("database is locked")
            return None

    connection = BusyOnceConnection()
    monkeypatch.setattr(v1_database.time, "sleep", lambda _delay: None)
    v1_database._enable_wal_mode(connection)
    assert connection.calls == 3


def test_v1_database_does_not_retry_non_lock_wal_errors():
    class InvalidPragmaConnection:
        def execute(self, _statement):
            raise sqlite3.OperationalError("no such pragma")

    try:
        v1_database._enable_wal_mode(InvalidPragmaConnection())
    except sqlite3.OperationalError as exc:
        assert "no such pragma" in str(exc)
    else:
        raise AssertionError("non-lock WAL errors must propagate immediately")
