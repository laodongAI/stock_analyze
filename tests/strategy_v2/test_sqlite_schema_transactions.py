from __future__ import annotations

import multiprocessing
import sqlite3

import pytest

from backend.strategy_v2.infrastructure.sqlite_schema import execute_schema_transaction


def test_schema_transaction_rolls_back_base_ddl_and_indexes_together(tmp_path):
    path = tmp_path / "schema-rollback.sqlite"
    with sqlite3.connect(path, isolation_level=None) as db:
        db.execute("CREATE TABLE legacy_rows(id INTEGER PRIMARY KEY, signal_id TEXT)")
        db.executemany("INSERT INTO legacy_rows(signal_id) VALUES(?)", [("dup",), ("dup",)])
        with pytest.raises(sqlite3.IntegrityError):
            execute_schema_transaction(db, """
                CREATE TABLE new_schema_table(id INTEGER PRIMARY KEY);
                CREATE UNIQUE INDEX idx_legacy_signal_unique ON legacy_rows(signal_id);
            """)
        assert db.in_transaction is False
        assert db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='new_schema_table'"
        ).fetchone() is None
        assert db.execute("SELECT COUNT(*) FROM legacy_rows").fetchone()[0] == 2


def _initialize_repository_worker(repository_key: str, database_path: str) -> None:
    if repository_key == "suite":
        from backend.strategy_v2.infrastructure.suite_repository import SQLiteSuiteRepository
        SQLiteSuiteRepository(database_path)
    elif repository_key == "run":
        from backend.strategy_v2.infrastructure.backtest_run_repository import BacktestRunRepository
        BacktestRunRepository(database_path)
    elif repository_key == "job":
        from backend.strategy_v2.infrastructure.backtest_job_repository import BacktestJobRepository
        BacktestJobRepository(database_path)
    elif repository_key == "monitor":
        from backend.strategy_v2.infrastructure.monitor_pool_repository import MonitorPoolRepository
        MonitorPoolRepository(database_path)
    elif repository_key == "backtest_report":
        from backend.strategy_v2.infrastructure.backtest_report_repository import BacktestReportRepository
        BacktestReportRepository(database_path)
    elif repository_key == "review_report":
        from backend.strategy_v2.infrastructure.review_report_repository import ReviewReportRepository
        ReviewReportRepository(database_path)
    else:
        raise AssertionError(repository_key)


@pytest.mark.parametrize(
    "repository_key",
    ["suite", "run", "job", "monitor", "backtest_report", "review_report"],
)
def test_repository_schema_initialization_is_repeatable_and_multiworker_safe(
    tmp_path, repository_key,
):
    database_path = str(tmp_path / f"{repository_key}.sqlite")
    context = multiprocessing.get_context("spawn")
    workers = [
        context.Process(
            target=_initialize_repository_worker,
            args=(repository_key, database_path),
        )
        for _ in range(6)
    ]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(30)
        assert not worker.is_alive(), f"{repository_key} schema worker timed out"
        assert worker.exitcode == 0

    # A second sequential initialization must be a no-op and preserve all DDL.
    _initialize_repository_worker(repository_key, database_path)
    with sqlite3.connect(database_path) as db:
        tables = {
            row[0] for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
    assert tables
