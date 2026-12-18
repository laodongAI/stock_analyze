from __future__ import annotations

import json
import sqlite3

import pytest

from backend.strategy_v2.application.migration_reconciliation import audit_strategy_migration_databases


def _create_databases(tmp_path, *, duplicate_target=False, include_ledger=True):
    v1_path = tmp_path / "v1.db"
    v2_path = tmp_path / "v2.db"
    with sqlite3.connect(v1_path) as db:
        db.executescript("""
            CREATE TABLE fusion_strategy_version (
                strategy_id TEXT NOT NULL, version INTEGER NOT NULL,
                PRIMARY KEY(strategy_id,version)
            );
            CREATE TABLE selection_snapshot (snapshot_id TEXT PRIMARY KEY);
            CREATE TABLE strategy_ledger (entry_id TEXT PRIMARY KEY);
        """)
        db.executemany(
            "INSERT INTO fusion_strategy_version VALUES (?,?)",
            [("legacy-a", 1), ("legacy-b", 2)],
        )
        db.execute("INSERT INTO selection_snapshot VALUES ('snap-v1')")
        db.execute("INSERT INTO strategy_ledger VALUES ('ledger-v1')")
    with sqlite3.connect(v2_path) as db:
        db.executescript("""
            CREATE TABLE strategy_assets (
                asset_id TEXT PRIMARY KEY,name TEXT NOT NULL
            );
            CREATE TABLE strategy_versions (
                asset_id TEXT NOT NULL REFERENCES strategy_assets(asset_id),
                version INTEGER NOT NULL,metadata_json TEXT NOT NULL,
                PRIMARY KEY(asset_id,version)
            );
            CREATE TABLE strategy_migration_ledger (
                source_id TEXT NOT NULL,source_version INTEGER NOT NULL,target_asset_id TEXT NOT NULL,
                PRIMARY KEY(source_id,source_version)
            );
        """)
        db.executemany(
            "INSERT INTO strategy_assets VALUES (?,?)",
            [("asset-a", "A"), ("asset-b", "B")],
        )
        db.execute(
            "INSERT INTO strategy_versions VALUES (?,?,?)",
            ("asset-a", 1, json.dumps({"legacy_source_id": "legacy-a", "legacy_version": 1})),
        )
        second_source = "legacy-a" if duplicate_target else "legacy-b"
        db.execute(
            "INSERT INTO strategy_versions VALUES (?,?,?)",
            ("asset-b", 1, json.dumps({"legacy_source_id": second_source,
                                       "legacy_version": 1 if duplicate_target else 2})),
        )
        if include_ledger:
            db.executemany(
                "INSERT INTO strategy_migration_ledger VALUES (?,?,?)",
                [
                    ("legacy-a", 1, "asset-a"),
                    (second_source, 1 if duplicate_target else 2, "asset-b"),
                ],
            )
    return v1_path, v2_path


def test_read_only_reconciliation_proves_exact_source_mapping_when_complete(tmp_path):
    v1_path, v2_path = _create_databases(tmp_path)
    report = audit_strategy_migration_databases(v1_path, v2_path)

    assert report["read_only"] is True
    assert report["acceptance"]["separate_database_files"] is True
    assert report["acceptance"]["v1_integrity_ok"] is True
    assert report["acceptance"]["v2_integrity_ok"] is True
    assert report["acceptance"]["foreign_keys_clean"] is True
    assert report["acceptance"]["source_to_target_mapping_proven"] is True
    assert report["source_history_counts"]["fusion_strategy_version"] == 2
    assert report["source_reference_audit"]["duplicate_source_references"] == []
    static_inventory = report["static_legacy_strategy_inventory"]
    assert static_inventory["available"] is True
    assert static_inventory["strategy_set_presets"]
    assert static_inventory["strategy_lab"]


def test_read_only_reconciliation_detects_duplicate_source_imports(tmp_path):
    v1_path, v2_path = _create_databases(tmp_path, duplicate_target=True)
    report = audit_strategy_migration_databases(v1_path, v2_path)

    assert report["acceptance"]["duplicate_source_references_absent"] is False
    assert report["acceptance"]["source_to_target_mapping_proven"] is False
    assert report["source_reference_audit"]["duplicate_source_references"][0]["source_id"] == "legacy-a"


def test_read_only_reconciliation_does_not_accept_mapping_without_migration_ledger(tmp_path):
    v1_path, v2_path = _create_databases(tmp_path, include_ledger=False)
    report = audit_strategy_migration_databases(v1_path, v2_path)

    assert report["acceptance"]["migration_ledger_present"] is False
    assert report["acceptance"]["source_to_target_mapping_proven"] is False


def test_reconciliation_refuses_to_merge_or_reuse_one_database_file(tmp_path):
    v1_path, v2_path = _create_databases(tmp_path)
    with pytest.raises(ValueError, match="remain separate"):
        audit_strategy_migration_databases(v1_path, v1_path)
