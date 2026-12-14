from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import multiprocessing
import sqlite3

import pytest

from backend.strategy_v2.infrastructure.external_broker_evidence_repository import (
    ExternalBrokerEvidenceRepository,
)
from backend.strategy_v2.infrastructure.review_parity_repository import (
    ReviewParityRepository,
)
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


def _seed_legacy_repository_row(repository_key: str, database_path: str) -> str:
    statements = {
        "suite": (
            "strategy_suites",
            "INSERT INTO strategy_suites("
            "suite_id,name,created_at,updated_at"
            ") VALUES('legacy-suite','legacy','t0','t0')",
        ),
        "run": (
            "strategy_backtest_runs",
            "INSERT INTO strategy_backtest_runs("
            "run_id,snapshot_id,suite_hash,request_json,request_hash,status,created_at"
            ") VALUES('legacy-run','legacy-snapshot','legacy-hash','{}','legacy-request-hash','queued','t0')",
        ),
        "job": (
            "strategy_backtest_jobs",
            "INSERT INTO strategy_backtest_jobs("
            "job_id,run_id,idempotency_key,request_hash,payload_json,status,created_at,updated_at"
            ") VALUES('legacy-job','legacy-run','legacy-idem','legacy-hash','{}','queued','t0','t0')",
        ),
        "monitor": (
            "strategy_monitor_pool_snapshots",
            "INSERT INTO strategy_monitor_pool_snapshots("
            "pool_snapshot_id,pool_id,as_of,source,universe_revision,member_count,snapshot_hash,created_at"
            ") VALUES('legacy-pool-snapshot','legacy-pool','2026-01-01T00:00:00Z',"
            "'legacy','legacy-universe',0,'legacy-hash','t0')",
        ),
        "backtest_report": (
            "strategy_backtest_reports",
            "INSERT INTO strategy_backtest_reports("
            "report_id,run_id,snapshot_id,suite_hash,status,out_of_sample,sample_count,"
            "metrics_json,report_json,report_hash,created_at"
            ") VALUES('legacy-report','legacy-run','legacy-snapshot','legacy-suite-hash',"
            "'completed',1,100,'{}','{}','legacy-report-hash','t0')",
        ),
        "review_report": (
            "strategy_v2_review_reports",
            "INSERT INTO strategy_v2_review_reports("
            "report_id,run_id,snapshot_id,source,report_json,report_hash,created_at"
            ") VALUES('legacy-review','legacy-run','legacy-snapshot','automatic',"
            "'{}','legacy-review-hash','t0')",
        ),
    }
    table, statement = statements[repository_key]
    with sqlite3.connect(database_path) as db:
        db.execute(statement)
    return table


@pytest.mark.parametrize(
    "repository_key",
    ["suite", "run", "job", "monitor", "backtest_report", "review_report"],
)
def test_repository_schema_initialization_is_repeatable_and_multiworker_safe(
    tmp_path, repository_key,
):
    database_path = str(tmp_path / f"{repository_key}.sqlite")
    # Seed an existing populated database before concurrent initialization.
    # This preservation fixture does not replace the historical production DB.
    _initialize_repository_worker(repository_key, database_path)
    table = _seed_legacy_repository_row(repository_key, database_path)
    with sqlite3.connect(database_path) as db:
        schema_before = db.execute(
            "SELECT type,name,sql FROM sqlite_master "
            "WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name"
        ).fetchall()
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
        assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 1
        schema_after = db.execute(
            "SELECT type,name,sql FROM sqlite_master "
            "WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name"
        ).fetchall()
    assert schema_after == schema_before
    assert tables


def _repository_module_and_class(repository_key: str):
    import importlib
    entries = {
        "suite": ("backend.strategy_v2.infrastructure.suite_repository", "SQLiteSuiteRepository"),
        "run": ("backend.strategy_v2.infrastructure.backtest_run_repository", "BacktestRunRepository"),
        "job": ("backend.strategy_v2.infrastructure.backtest_job_repository", "BacktestJobRepository"),
        "monitor": ("backend.strategy_v2.infrastructure.monitor_pool_repository", "MonitorPoolRepository"),
        "backtest_report": (
            "backend.strategy_v2.infrastructure.backtest_report_repository",
            "BacktestReportRepository",
        ),
        "review_report": ("backend.strategy_v2.infrastructure.review_report_repository", "ReviewReportRepository"),
    }
    module_name, class_name = entries[repository_key]
    module = importlib.import_module(module_name)
    return module, getattr(module, class_name)


@pytest.mark.parametrize(
    "repository_key",
    ["suite", "run", "job", "monitor", "backtest_report", "review_report"],
)
def test_repository_initializer_rolls_back_its_own_schema_on_late_ddl_failure(
    tmp_path, monkeypatch, repository_key,
):
    from backend.strategy_v2.infrastructure.sqlite_schema import execute_schema_transaction

    module, repository_class = _repository_module_and_class(repository_key)
    database_path = str(tmp_path / f"{repository_key}-rollback.sqlite")
    if repository_key == "suite":
        from backend.strategy_v2.infrastructure.strategy_repository import SQLiteStrategyRepository
        SQLiteStrategyRepository(database_path)
    with sqlite3.connect(database_path) as db:
        baseline_tables = {
            row[0] for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }

    def fail_after_repository_ddl(db, script):
        execute_schema_transaction(db, script + """
            CREATE TABLE schema_rollback_probe(id INTEGER, marker TEXT);
            INSERT INTO schema_rollback_probe VALUES(1,'duplicate'),(2,'duplicate');
            CREATE UNIQUE INDEX idx_schema_rollback_probe ON schema_rollback_probe(marker);
        """)

    monkeypatch.setattr(module, "execute_schema_transaction", fail_after_repository_ddl)
    with pytest.raises(sqlite3.IntegrityError):
        repository_class(database_path)
    with sqlite3.connect(database_path) as db:
        tables = db.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
    assert {row[0] for row in tables} == baseline_tables


@pytest.mark.parametrize(
    "repository,view_name,rollback_table",
    [
        (
            ReviewParityRepository,
            "strategy_review_parity_reports",
            "strategy_review_parity_assessments",
        ),
        (
            ExternalBrokerEvidenceRepository,
            "external_broker_order_mappings",
            "external_broker_fills",
        ),
    ],
)
def test_additional_schema_ddl_rolls_back_on_immutable_trigger_failure(
    tmp_path, repository, view_name, rollback_table
):
    database = tmp_path / f"{repository.__name__}.db"
    with sqlite3.connect(database) as connection:
        connection.execute(f"CREATE VIEW {view_name} AS SELECT 1 AS value")
        connection.commit()

    with pytest.raises(sqlite3.OperationalError):
        repository(str(database))

    with sqlite3.connect(database) as connection:
        remaining = connection.execute(
            "SELECT type FROM sqlite_master WHERE name=?", (rollback_table,)
        ).fetchone()
    assert remaining is None


@pytest.mark.parametrize(
    "repository",
    [ReviewParityRepository, ExternalBrokerEvidenceRepository],
)
def test_additional_schema_initialization_is_safe_under_concurrent_startup(
    tmp_path, repository
):
    database = str(tmp_path / f"{repository.__name__}-concurrent.db")
    with ThreadPoolExecutor(max_workers=6) as executor:
        list(executor.map(lambda _: repository(database), range(6)))

    with sqlite3.connect(database) as connection:
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
    if repository is ReviewParityRepository:
        assert {
            "strategy_review_parity_reports",
            "strategy_review_parity_assessments",
        } <= tables
    else:
        assert {
            "external_broker_order_mappings",
            "external_broker_fills",
        } <= tables
