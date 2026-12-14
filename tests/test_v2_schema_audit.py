from __future__ import annotations

from infrastructure.persistence.sqlite.schema_audit import (
    capture_database_snapshot,
)
from backend.strategy_v2.infrastructure.paper_account_repository import (
    SQLitePaperAccountRepository,
)
from backend.strategy_v2.infrastructure.strategy_repository import (
    SQLiteStrategyRepository,
)
from backend.strategy_v2.infrastructure.suite_repository import (
    SQLiteSuiteRepository,
)


def test_strategy_v2_repository_schema_is_idempotent_on_reopen(tmp_path):
    database = str(tmp_path / "strategy-v2.db")
    SQLiteStrategyRepository(database)
    SQLiteSuiteRepository(database)
    SQLitePaperAccountRepository(database)
    first = capture_database_snapshot(database, include_row_counts=True)

    SQLiteStrategyRepository(database)
    SQLiteSuiteRepository(database)
    SQLitePaperAccountRepository(database)
    second = capture_database_snapshot(database, include_row_counts=True)

    assert first["schema_fingerprint"] == second["schema_fingerprint"]
    assert first["row_counts"] == second["row_counts"]
    assert first["journal_mode"].lower() == "wal"
