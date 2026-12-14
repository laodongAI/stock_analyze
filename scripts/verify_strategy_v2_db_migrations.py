"""Copy-first migration acceptance for a real Strategy V2 SQLite database.

The source database is opened for backup only. All schema initialization and
concurrency checks run against a SQLite Backup-API copy, never the source file.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
import multiprocessing
from pathlib import Path
import sqlite3
import sys
from typing import Any


def _project_root() -> Path:
    return Path(__file__).resolve().parents[1]


def _repositories(database_path: str) -> dict[str, Any]:
    sys.path.insert(0, str(_project_root()))
    sys.path.insert(0, str(_project_root() / "backend"))
    from backend.strategy_v2.infrastructure.strategy_repository import SQLiteStrategyRepository
    from backend.strategy_v2.infrastructure.suite_repository import SQLiteSuiteRepository
    from backend.strategy_v2.infrastructure.backtest_job_repository import BacktestJobRepository
    from backend.strategy_v2.infrastructure.backtest_run_repository import BacktestRunRepository
    from backend.strategy_v2.infrastructure.backtest_report_repository import BacktestReportRepository
    from backend.strategy_v2.infrastructure.paper_account_repository import SQLitePaperAccountRepository
    from backend.strategy_v2.infrastructure.review_report_repository import ReviewReportRepository
    from backend.strategy_v2.infrastructure.review_parity_repository import ReviewParityRepository
    from backend.strategy_v2.infrastructure.monitor_pool_repository import MonitorPoolRepository
    from backend.strategy_v2.infrastructure.external_broker_evidence_repository import ExternalBrokerEvidenceRepository

    return {
        "strategy": SQLiteStrategyRepository(database_path),
        "suite": SQLiteSuiteRepository(database_path),
        "backtest_jobs": BacktestJobRepository(database_path),
        "backtest_runs": BacktestRunRepository(database_path),
        "backtest_reports": BacktestReportRepository(database_path),
        "paper_accounts": SQLitePaperAccountRepository(database_path),
        "review_reports": ReviewReportRepository(database_path),
        "review_parity": ReviewParityRepository(database_path),
        "monitor_pools": MonitorPoolRepository(database_path),
        "external_broker_evidence": ExternalBrokerEvidenceRepository(database_path),
    }


def _migration_worker(args: tuple[str, int]) -> dict[str, Any]:
    database_path, worker_id = args
    try:
        repos = _repositories(database_path)
        return {"worker_id": worker_id, "status": "ok", "repositories": sorted(repos)}
    except Exception as exc:
        return {
            "worker_id": worker_id, "status": "error",
            "error_type": type(exc).__name__, "error": str(exc)[:1000],
        }


def _integrity(database_path: Path) -> dict[str, Any]:
    with sqlite3.connect(str(database_path), timeout=30) as db:
        integrity = db.execute("PRAGMA integrity_check").fetchone()[0]
        foreign_keys = db.execute("PRAGMA foreign_key_check").fetchall()
    return {
        "integrity_check": integrity,
        "foreign_key_violation_count": len(foreign_keys),
        "foreign_key_violations": [list(row) for row in foreign_keys[:100]],
    }


def _table_state(database_path: Path) -> dict[str, Any]:
    with sqlite3.connect(str(database_path), timeout=30) as db:
        tables = [
            row[0] for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            )
        ]
        counts = {
            table: db.execute('SELECT COUNT(*) FROM "' + table.replace('"', '""') + '"').fetchone()[0]
            for table in tables
        }
        schema = db.execute(
            """SELECT type,name,tbl_name,sql FROM sqlite_master
               WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name"""
        ).fetchall()
        columns = {}
        for table in tables:
            columns[table] = [
                list(row) for row in db.execute(
                    'PRAGMA table_info("' + table.replace('"', '""') + '")'
                )
            ]
    canonical = json.dumps(
        {"schema": [list(row) for row in schema], "columns": columns},
        sort_keys=True, ensure_ascii=False, separators=(",", ":"),
    )
    return {
        "tables": tables,
        "row_counts": counts,
        "schema_sha256": hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
    }


def _backup(source: Path, destination: Path) -> None:
    if not source.is_file():
        raise FileNotFoundError(f"database not found: {source}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        destination.unlink()
    with sqlite3.connect(str(source), timeout=60) as src:
        with sqlite3.connect(str(destination), timeout=60) as dst:
            src.backup(dst, pages=1000, sleep=0.05)
            dst.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            dst.commit()


def verify(source: Path, output_dir: Path, workers: int) -> dict[str, Any]:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    copy_path = output_dir / f"{source.stem}.migration-copy-{stamp}.db"
    _backup(source, copy_path)
    source_integrity = _integrity(source)
    before_integrity = _integrity(copy_path)
    before = _table_state(copy_path)
    if before_integrity["integrity_check"] != "ok":
        raise RuntimeError("SQLite backup copy failed integrity_check")

    context = multiprocessing.get_context("spawn")
    with ProcessPoolExecutor(max_workers=workers, mp_context=context) as pool:
        worker_results = list(pool.map(
            _migration_worker, [(str(copy_path), index + 1) for index in range(workers)]
        ))
    failed_workers = [item for item in worker_results if item["status"] != "ok"]
    if failed_workers:
        raise RuntimeError("concurrent repository initialization failed: " + json.dumps(failed_workers, ensure_ascii=False))

    after_concurrent = _table_state(copy_path)
    # Repeat initialization serially to prove the post-migration schema is stable.
    repositories = _repositories(str(copy_path))
    after_integrity = _integrity(copy_path)
    after = _table_state(copy_path)
    repeat_schema_stable = (
        after_concurrent["schema_sha256"] == after["schema_sha256"]
        and after_concurrent["row_counts"] == after["row_counts"]
    )
    missing_tables = sorted(set(before["tables"]) - set(after["tables"]))
    changed_counts = {
        table: {"before": before["row_counts"][table], "after": after["row_counts"].get(table)}
        for table in before["tables"]
        if before["row_counts"][table] != after["row_counts"].get(table)
    }
    report = {
        "status": "passed" if (
            source_integrity["integrity_check"] == "ok"
            and source_integrity["foreign_key_violation_count"] == 0
            and after_integrity["integrity_check"] == "ok"
            and after_integrity["foreign_key_violation_count"] == 0
            and repeat_schema_stable
            and not missing_tables and not changed_counts
        ) else "failed",
        "source_database": source.name,
        "source_integrity": source_integrity,
        "migration_copy": str(copy_path),
        "before": before,
        "after_concurrent_initialization": after_concurrent,
        "after_repeat_initialization": after,
        "repeat_schema_stable": repeat_schema_stable,
        "after_integrity": after_integrity,
        "missing_original_tables": missing_tables,
        "changed_original_table_row_counts": changed_counts,
        "concurrent_workers": worker_results,
        "repeat_initialization_repository_count": len(repositories),
        "source_database_modified": False,
        "acceptance_notes": [
            "All repository initialization ran against a SQLite Backup-API copy.",
            "The original database was not passed to any repository constructor.",
            "Existing table row counts must be preserved; new schema objects are permitted.",
            "The post-migration schema fingerprint was captured after concurrent and repeat initialization.",
            "A successful copy test is not a substitute for application-level historical-data parity checks.",
        ],
    }
    output_dir.mkdir(parents=True, exist_ok=True)
    report_path = output_dir / f"{source.stem}.migration-report-{stamp}.json"
    report["report_path"] = str(report_path)
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", required=True, help="Path to the real Strategy V2 SQLite database")
    parser.add_argument("--output-dir", default="data_cache/migration_acceptance")
    parser.add_argument("--workers", type=int, default=3)
    args = parser.parse_args()
    if args.workers < 1 or args.workers > 8:
        parser.error("--workers must be between 1 and 8")
    report = verify(Path(args.database).expanduser().resolve(),
                    Path(args.output_dir).expanduser().resolve(), args.workers)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["status"] == "passed" else 2


if __name__ == "__main__":
    raise SystemExit(main())
