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
