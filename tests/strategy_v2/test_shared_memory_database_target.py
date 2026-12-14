from __future__ import annotations

import pytest

from infrastructure.persistence.sqlite import SQLiteDatabaseTarget, SQLiteUnitOfWork
from backend.strategy_v2.infrastructure.backtest_report_repository import BacktestReportRepository
from backend.strategy_v2.infrastructure.backtest_run_repository import BacktestRunRepository
from backend.strategy_v2.infrastructure.monitor_pool_repository import MonitorPoolRepository
from backend.strategy_v2.infrastructure.paper_account_repository import SQLitePaperAccountRepository
from backend.strategy_v2.infrastructure.review_parity_repository import ReviewParityRepository
from backend.strategy_v2.infrastructure.review_report_repository import ReviewReportRepository
from backend.strategy_v2.infrastructure.strategy_repository import SQLiteStrategyRepository
from backend.strategy_v2.infrastructure.suite_repository import SQLiteSuiteRepository


def test_database_targets_keep_memory_schema_alive_across_short_lived_connections():
    target = SQLiteDatabaseTarget(":memory:")
    first = target.connect(isolation_level=None, row_factory=None)
    try:
        first.execute("CREATE TABLE retained(value TEXT NOT NULL)")
        first.execute("INSERT INTO retained VALUES('visible')")
        first.commit()
    finally:
        first.close()

    second = target.connect(isolation_level=None, row_factory=None)
    try:
        assert second.execute("SELECT value FROM retained").fetchone() == ("visible",)
    finally:
        second.close()

    isolated = SQLiteDatabaseTarget(":memory:")
    connection = isolated.connect(isolation_level=None, row_factory=None)
    try:
        assert connection.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='table'"
        ).fetchone()[0] == 0
    finally:
        connection.close()
        isolated.close()
        target.close()


def test_v2_repositories_keep_their_initialized_schema_when_using_memory_database():
    repositories = [
        SQLiteStrategyRepository(":memory:"),
        BacktestReportRepository(":memory:"),
        BacktestRunRepository(":memory:"),
        MonitorPoolRepository(":memory:"),
        SQLitePaperAccountRepository(":memory:"),
        ReviewParityRepository(":memory:"),
        ReviewReportRepository(":memory:"),
        SQLiteSuiteRepository(":memory:"),
    ]
    for repository in repositories:
        connection = repository._connect()
        try:
            tables = connection.execute(
                "SELECT COUNT(*) FROM sqlite_master WHERE type='table'"
            ).fetchone()[0]
            assert tables > 0, type(repository).__name__
        finally:
            connection.close()


def test_unit_of_work_accepts_database_target_shared_memory_uri():
    target = SQLiteDatabaseTarget(":memory:")
    try:
        with SQLiteUnitOfWork(target.database) as unit_of_work:
            unit_of_work.connection.execute(
                "CREATE TABLE uow_rows(value TEXT NOT NULL)"
            )
            unit_of_work.connection.execute(
                "INSERT INTO uow_rows VALUES('committed')"
            )

        connection = target.connect(isolation_level=None, row_factory=None)
        try:
            assert connection.execute(
                "SELECT value FROM uow_rows"
            ).fetchone() == ("committed",)
        finally:
            connection.close()

        with pytest.raises(RuntimeError, match="rollback shared memory"):
            with SQLiteUnitOfWork(target.database) as unit_of_work:
                unit_of_work.connection.execute(
                    "INSERT INTO uow_rows VALUES('rolled-back')"
                )
                raise RuntimeError("rollback shared memory")

        connection = target.connect(isolation_level=None, row_factory=None)
        try:
            assert connection.execute(
                "SELECT value FROM uow_rows"
            ).fetchall() == [("committed",)]
        finally:
            connection.close()
    finally:
        target.close()
