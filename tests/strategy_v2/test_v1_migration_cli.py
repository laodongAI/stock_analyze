from __future__ import annotations

import sqlite3

import pytest

from scripts.migrate_v1_to_v2 import (
    _backup_database,
    _migration_data_acceptance,
    _resolved_distinct_paths,
    _validate_backup_path,
    _validate_report_path,
)


def test_v2_backup_is_consistent_and_integrity_checked(tmp_path):
    source = tmp_path / "strategy_v2.db"
    backup = tmp_path / "strategy_v2.db.bak"
    with sqlite3.connect(source) as db:
        db.execute("CREATE TABLE sample(id INTEGER PRIMARY KEY, value TEXT)")
        db.execute("INSERT INTO sample(value) VALUES ('before-migration')")

    result = _backup_database(source, backup)

    assert result["verified"] is True
    assert result["integrity_check"] == ["ok"]
    assert result["foreign_key_violations"] == []
    with sqlite3.connect(backup) as db:
        assert db.execute("SELECT value FROM sample").fetchone()[0] == "before-migration"


def test_v2_backup_refuses_to_overwrite_existing_backup(tmp_path):
    source = tmp_path / "strategy_v2.db"
    backup = tmp_path / "strategy_v2.db.bak"
    sqlite3.connect(source).close()
    backup.write_text("keep-me", encoding="utf-8")

    with pytest.raises(FileExistsError, match="refusing to overwrite"):
        _backup_database(source, backup)

    assert backup.read_text(encoding="utf-8") == "keep-me"


def test_migration_requires_two_existing_distinct_database_files(tmp_path):
    v1 = tmp_path / "v1.db"
    v2 = tmp_path / "v2.db"
    sqlite3.connect(v1).close()
    sqlite3.connect(v2).close()

    assert _resolved_distinct_paths(v1, v2) == (v1.resolve(), v2.resolve())
    with pytest.raises(ValueError, match="remain separate"):
        _resolved_distinct_paths(v1, v1)
    with pytest.raises(FileNotFoundError, match="V2 database does not exist"):
        _resolved_distinct_paths(v1, tmp_path / "missing.db")


def test_report_path_cannot_overwrite_either_database(tmp_path):
    v1 = tmp_path / "v1.db"
    v2 = tmp_path / "v2.db"
    report = tmp_path / "report.json"

    assert _validate_report_path(report, v1, v2) == report.resolve()
    with pytest.raises(ValueError, match="must not overwrite"):
        _validate_report_path(v1, v1, v2)
    with pytest.raises(ValueError, match="must not overwrite"):
        _validate_report_path(v2, v1, v2)

def test_backup_path_cannot_overwrite_database_or_report(tmp_path):
    v1 = tmp_path / "v1.db"
    v2 = tmp_path / "v2.db"
    report = tmp_path / "report.json"
    backup = tmp_path / "v2.bak"

    assert _validate_backup_path(backup, v1, v2, report) == backup.resolve()
    for protected in (v1, v2, report):
        with pytest.raises(ValueError, match="must differ"):
            _validate_backup_path(protected, v1, v2, report)



def test_migration_data_acceptance_requires_every_historical_link_to_resolve():
    reconciliation = {
        "all_sources_accounted": True,
        "history_count_reconciled": True,
        "history_archive_verified": True,
        "all_historical_links_resolved": True,
    }
    assert _migration_data_acceptance(reconciliation, integrity_ok=True) is True

    unresolved = {**reconciliation, "all_historical_links_resolved": False}
    assert _migration_data_acceptance(unresolved, integrity_ok=True) is False

    corrupt_archive = {**reconciliation, "history_archive_verified": False}
    assert _migration_data_acceptance(corrupt_archive, integrity_ok=True) is False

    missing_history = {**reconciliation, "history_count_reconciled": False}
    assert _migration_data_acceptance(missing_history, integrity_ok=True) is False

    assert _migration_data_acceptance(reconciliation, integrity_ok=False) is False
