from __future__ import annotations

import sqlite3

from scripts.verify_strategy_v2_db_migrations import _backup, _integrity, _table_state


def test_migration_verifier_uses_backup_api_and_keeps_source_read_only(tmp_path):
    source = tmp_path / "strategy_v2.db"
    target = tmp_path / "copy" / "strategy_v2-copy.db"
    with sqlite3.connect(source) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("CREATE TABLE legacy_rows(id INTEGER PRIMARY KEY, payload TEXT NOT NULL)")
        db.executemany(
            "INSERT INTO legacy_rows(payload) VALUES(?)",
            [("one",), ("two",), ("three",)],
        )
    source_before = _table_state(source)
    _backup(source, target)
    copy_before = _table_state(target)
    assert _integrity(target)["integrity_check"] == "ok"
    assert copy_before["row_counts"] == source_before["row_counts"]
    assert copy_before["schema_sha256"] == source_before["schema_sha256"]
    with sqlite3.connect(target) as db:
        db.execute("INSERT INTO legacy_rows(payload) VALUES('copy-only')")
    with sqlite3.connect(source) as db:
        assert db.execute("SELECT COUNT(*) FROM legacy_rows").fetchone()[0] == 3
    assert _table_state(source)["row_counts"] == source_before["row_counts"]


def test_migration_verifier_reports_integrity_and_foreign_key_violations(tmp_path):
    database = tmp_path / "foreign-key.db"
    with sqlite3.connect(database) as db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("CREATE TABLE parent(id INTEGER PRIMARY KEY)")
        db.execute("CREATE TABLE child(parent_id INTEGER REFERENCES parent(id))")
        db.execute("INSERT INTO child(parent_id) VALUES(99)")
    integrity = _integrity(database)
    assert integrity["integrity_check"] == "ok"
    assert integrity["foreign_key_violation_count"] == 1
