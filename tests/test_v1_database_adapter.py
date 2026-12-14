from __future__ import annotations

import threading

from infrastructure.persistence.sqlite import v1_database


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

    # A second cold bootstrap must be idempotent after the first connection closes.
    reopened = v1_database.get_connection(str(database))
    assert reopened.execute("SELECT COUNT(*) FROM universe").fetchone()[0] == 0
    reopened.close()
    local.conn = None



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
