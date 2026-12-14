from __future__ import annotations

import sqlite3

from infrastructure.persistence.repositories.v1_sync_state import (
    SQLiteV1SyncStateRepository,
)


def test_sync_state_repository_round_trips_json_and_handles_corruption():
    connection = sqlite3.connect(":memory:")
    connection.execute(
        "CREATE TABLE sync_state(name TEXT PRIMARY KEY, state TEXT NOT NULL, updated_at TEXT NOT NULL)"
    )
    repository = SQLiteV1SyncStateRepository(lambda: connection)
    try:
        repository.save_sync_state("market_tick", {"last_rows": 318, "healthy": True})
        assert repository.load_sync_state("market_tick") == {
            "last_rows": 318, "healthy": True,
        }
        connection.execute(
            "INSERT OR REPLACE INTO sync_state VALUES(?,?,?)",
            ("broken", "{invalid", "2026-12-14T10:00:00"),
        )
        connection.commit()
        assert repository.load_sync_state("broken") is None
        assert repository.load_sync_state("missing") is None
    finally:
        connection.close()
