from __future__ import annotations

import sqlite3

from backend.strategy_v2.application.v1_migration_audit import _fusion_versions


def test_fusion_version_inventory_uses_keyset_pages_and_has_no_fixed_row_cap(tmp_path):
    database = tmp_path / "legacy.db"
    with sqlite3.connect(database) as connection:
        connection.execute("""
            CREATE TABLE fusion_strategy_version(
                strategy_id TEXT NOT NULL,
                version INTEGER NOT NULL,
                name TEXT,
                description TEXT,
                config_json TEXT,
                execution_json TEXT,
                created_at TEXT,
                PRIMARY KEY(strategy_id, version)
            )
        """)
        rows = []
        for strategy_index in range(13):
            strategy_id = f"strategy-{strategy_index:02d}"
            for version in range(1, 101):
                rows.append((
                    strategy_id, version, strategy_id, "",
                    '{"score":1}', '{"cash":1000}', f"2026-12-{version % 28 + 1:02d}",
                ))
        rows.append((
            "zz-invalid", 1, "invalid", "", "{bad-json", "{}", "2026-12-15",
        ))
        connection.executemany(
            "INSERT INTO fusion_strategy_version VALUES(?,?,?,?,?,?,?)", rows,
        )
        records, total = _fusion_versions(
            connection, {"fusion_strategy_version"}, page_size=127,
        )

    assert total == 1301
    assert len(records) == 1301
    keys = [(item["strategy_id"], item["version"]) for item in records]
    assert keys == sorted(keys)
    assert len(set(keys)) == 1301
    assert records[-1]["strategy_id"] == "zz-invalid"
    assert records[-1]["parse_status"] == "invalid_json"


def test_native_audit_matches_asset_versions_to_manifest_refs_and_reports_history_gaps(tmp_path):
    from backend.strategy_v2.infrastructure.v1_migration_repository import (
        audit_native_migration_database,
    )

    database = tmp_path / "native-audit.db"
    with sqlite3.connect(database) as connection:
        connection.executescript("""
            CREATE TABLE strategy_assets(
                asset_id TEXT PRIMARY KEY, strategy_type TEXT NOT NULL
            );
            CREATE TABLE strategy_versions(
                asset_id TEXT NOT NULL, version INTEGER NOT NULL,
                metadata_json TEXT NOT NULL, PRIMARY KEY(asset_id,version)
            );
            CREATE TABLE v1_migration_manifest(
                source_family TEXT NOT NULL, source_id TEXT NOT NULL,
                source_version INTEGER NOT NULL, source_digest TEXT NOT NULL,
                target_json TEXT NOT NULL, status TEXT NOT NULL,
                detail_json TEXT NOT NULL, created_at TEXT, updated_at TEXT,
                PRIMARY KEY(source_family,source_id,source_version)
            );
            CREATE TABLE v1_history_records(
                source_table TEXT NOT NULL, source_key TEXT NOT NULL,
                source_digest TEXT NOT NULL, payload_json TEXT NOT NULL,
                PRIMARY KEY(source_table,source_key)
            );
            CREATE TABLE v1_history_links(
                source_table TEXT NOT NULL, source_key TEXT NOT NULL,
                link_role TEXT NOT NULL, source_strategy_id TEXT,
                source_version INTEGER, source_family TEXT, source_digest TEXT,
                status TEXT NOT NULL, reason TEXT NOT NULL DEFAULT '',
                PRIMARY KEY(source_table,source_key,link_role)
            );
            CREATE TABLE v1_history_edges(
                source_table TEXT NOT NULL, source_key TEXT NOT NULL,
                target_table TEXT NOT NULL, target_key TEXT NOT NULL,
                relation_type TEXT NOT NULL,
                PRIMARY KEY(source_table,source_key,target_table,target_key,relation_type)
            );
        """)
        connection.executemany(
            "INSERT INTO strategy_assets VALUES(?,?)",
            [("asset-linked", "buy"), ("asset-wrong-target", "buy")],
        )
        connection.executemany(
            "INSERT INTO strategy_versions VALUES(?,?,?)",
            [
                ("asset-linked", 1, '{"migration_key":"family:source@v1:buy"}'),
                ("asset-orphan", 1, '{"migration_key":"family:orphan@v1:buy"}'),
                ("asset-wrong-target", 1, '{"migration_key":"family:other@v1:buy"}'),
                ("asset-bad-metadata", 1, '{bad-json'),
            ],
        )
        connection.execute(
            """INSERT INTO v1_migration_manifest VALUES(
                ?,?,?,?,?,?,?,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP
            )""",
            (
                "family", "source", 1, "digest",
                '{"assets":{"buy":{"asset_id":"asset-linked","version":1},'
                '"sell":{"asset_id":"asset-missing","version":2}}}',
                "imported_blocked", "{}",
            ),
        )
        connection.execute(
            """INSERT INTO v1_migration_manifest VALUES(
                'family','wrong',1,'digest',
                '{"assets":{"buy":{"asset_id":"asset-wrong-target","version":1}}}',
                'imported_blocked','{}',CURRENT_TIMESTAMP,CURRENT_TIMESTAMP
            )"""
        )
        connection.execute(
            """INSERT INTO v1_migration_manifest VALUES(
                'family','malformed',1,'digest','{bad-target-json',
                'imported_blocked','{bad-detail-json',CURRENT_TIMESTAMP,CURRENT_TIMESTAMP
            )"""
        )
        connection.execute(
            "INSERT INTO v1_history_records VALUES(?,?,?,?)",
            ("rs_backtest", "run-1", "digest", '{"results_json":"{bad-json"}'),
        )
        connection.execute(
            """INSERT INTO v1_history_links VALUES(
                'rs_backtest','run-1','payload:results_json',
                'missing-source',7,'strategy_set_store',NULL,
                'unresolved_source_version','source version absent'
            )"""
        )
        connection.execute(
            """INSERT INTO v1_history_edges VALUES(
                'rs_fill','fill-1','rs_trade','trade-1','references_trade_id'
            )"""
        )

    result = audit_native_migration_database(str(database))
    assert result["native_migration_version_count"] == 3
    assert result["manifest_target_metadata_mismatch_count"] == 1
    assert result["manifest_target_metadata_mismatches"][0]["reason"] == "manifest_target_migration_key_mismatch"
    assert result["duplicate_migration_key_count"] == 0
    assert result["invalid_manifest_json_count"] == 2
    assert {item["field"] for item in result["invalid_manifest_json"]} == {
        "target_json", "detail_json",
    }
    assert result["invalid_strategy_metadata_json_count"] == 1
    assert result["invalid_strategy_metadata_json"][0]["asset_id"] == "asset-bad-metadata"
    assert result["orphan_native_migration_version_count"] == 1
    assert result["orphan_native_migration_versions"][0]["asset_id"] == "asset-orphan"
    assert result["missing_manifest_target_version_count"] == 1
    assert result["missing_manifest_target_versions"] == [
        {"asset_id": "asset-missing", "version": 2},
    ]
    assert result["history_link_count"] == 1
    assert result["unresolved_history_link_count"] == 1
    assert result["unresolved_history_links"][0]["strategy_id"] == "missing-source"
    assert result["history_edge_count"] == 1
    assert result["history_edge_details"][0]["relation_type"] == "references_trade_id"
    assert result["invalid_history_json_field_count"] == 1
    assert result["invalid_history_json_fields"][0]["field"] == "results_json"


def test_source_manifest_reconciliation_reports_per_family_status_counts():
    from backend.strategy_v2.application.v1_migration_audit import (
        _source_manifest_reconciliation,
    )

    families = {
        "strategy_set_store": [
            {"strategy_id": "saved", "version": 1, "source_digest": "a"},
            {"strategy_id": "missing", "version": 2, "source_digest": "b"},
        ],
        "paper_strategy_presets": [
            {"strategy_id": "alias", "version": 1, "source_digest": "c"},
            {"strategy_id": "bad-digest", "version": 1, "source_digest": "d"},
            {"strategy_id": "excluded", "version": 1, "source_digest": "e"},
        ],
    }
    canonical_targets = {
        "assets": {"buy": {"asset_id": "asset-1", "version": 1}},
        "suite_id": "suite-1", "suite_version": 1,
    }
    manifest = [
        {"source_family": "strategy_set_store", "source_id": "saved",
         "source_version": 1, "source_digest": "a", "status": "imported_blocked",
         "targets": canonical_targets},
        {"source_family": "paper_strategy_presets", "source_id": "alias",
         "source_version": 1, "source_digest": "c", "status": "deduplicated_alias",
         "targets": {
             **canonical_targets,
             "alias_of": {"source_family": "strategy_set_store", "source_id": "saved",
                          "source_version": 1},
         }},
        {"source_family": "paper_strategy_presets", "source_id": "bad-digest",
         "source_version": 1, "source_digest": "old-digest", "status": "imported_blocked"},
        {"source_family": "paper_strategy_presets", "source_id": "excluded",
         "source_version": 1, "source_digest": "e", "status": "excluded_invalid_source"},
    ]

    report = _source_manifest_reconciliation(families, manifest)
    assert report["strategy_set_store"]["source_total"] == 2
    assert report["strategy_set_store"]["imported_count"] == 1
    assert report["strategy_set_store"]["missing_count"] == 1
    assert report["strategy_set_store"]["unaccounted_count"] == 1
    assert report["strategy_set_store"]["records"] == [
        {"source_id": "saved", "source_version": 1,
         "expected_digest": "a", "status": "imported_blocked",
         "manifest_status": "imported_blocked", "alias_validated": False},
        {"source_id": "missing", "source_version": 2,
         "expected_digest": "b", "status": "missing", "manifest_status": None,
         "alias_validated": False},
    ]
    assert report["paper_strategy_presets"]["alias_count"] == 1
    assert report["paper_strategy_presets"]["invalid_alias_count"] == 0
    assert report["paper_strategy_presets"]["excluded_count"] == 1
    assert report["paper_strategy_presets"]["digest_mismatch_count"] == 1
    assert report["paper_strategy_presets"]["missing_count"] == 0
    assert report["paper_strategy_presets"]["unaccounted_count"] == 1
    assert report["__manifest_audit__"]["unexpected_manifest_record_count"] == 0

    with_extra = _source_manifest_reconciliation(
        families,
        manifest + [{
            "source_family": "paper_strategy_presets", "source_id": "stale",
            "source_version": 9, "source_digest": "old", "status": "imported_blocked",
        }],
    )
    assert with_extra["__manifest_audit__"]["unexpected_manifest_record_count"] == 1
    assert with_extra["__manifest_audit__"]["unexpected_manifest_records"][0]["source_id"] == "stale"

    broken_alias = [dict(item) for item in manifest]
    broken_alias[1] = {
        **broken_alias[1],
        "targets": {"alias_of": {"source_family": "strategy_set_store",
                                 "source_id": "missing", "source_version": 1}},
    }
    broken = _source_manifest_reconciliation(families, broken_alias)
    assert broken["paper_strategy_presets"]["invalid_alias_count"] == 1
    assert broken["paper_strategy_presets"]["alias_count"] == 0

    alias_chain_families = {
        **families,
        "paper_strategy_presets": families["paper_strategy_presets"] + [
            {"strategy_id": "alias-chain", "version": 1, "source_digest": "f"},
        ],
    }
    alias_chain_manifest = manifest + [{
        "source_family": "paper_strategy_presets", "source_id": "alias-chain",
        "source_version": 1, "source_digest": "f", "status": "deduplicated_alias",
        "targets": {
            **canonical_targets,
            "alias_of": {"source_family": "paper_strategy_presets",
                         "source_id": "alias", "source_version": 1},
        },
    }]
    chained = _source_manifest_reconciliation(alias_chain_families, alias_chain_manifest)
    assert chained["paper_strategy_presets"]["invalid_alias_count"] == 1
    assert chained["paper_strategy_presets"]["alias_count"] == 1


def test_legacy_history_inventory_reports_invalid_json_fields():
    from backend.strategy_v2.application.v1_migration_audit import _history_inventory

    connection = sqlite3.connect(":memory:")
    connection.execute("""
        CREATE TABLE rs_run_config(
            run_id TEXT PRIMARY KEY,
            config_json TEXT NOT NULL,
            created_at TEXT
        )
    """)
    connection.execute(
        "INSERT INTO rs_run_config VALUES(?,?,?)",
        ("run-1", "{broken-json", "2026-12-15T10:00:00+08:00"),
    )
    tables = {"rs_run_config"}
    report = _history_inventory(connection, tables)
    assert report["invalid_json_field_count"] == 1
    assert report["invalid_json_fields"] == [{
        "source_table": "rs_run_config",
        "primary_key": {"run_id": "run-1"},
        "field": "config_json",
        "reason": "invalid_source_json",
    }]
    connection.close()



def test_archived_only_blocked_source_is_accounted_without_becoming_native_import():
    from backend.strategy_v2.application.v1_migration_audit import (
        _source_manifest_reconciliation,
    )

    families = {
        "legacy_typed_strategy": [
            {"strategy_id": "legacy_combo", "version": 1, "source_digest": "combo-digest"},
        ],
    }
    manifest = [{
        "source_family": "legacy_typed_strategy",
        "source_id": "legacy_combo",
        "source_version": 1,
        "source_digest": "combo-digest",
        "status": "archived_only_blocked",
        "targets": {},
    }]

    report = _source_manifest_reconciliation(families, manifest)
    family = report["legacy_typed_strategy"]
    assert family["source_total"] == 1
    assert family["imported_count"] == 0
    assert family["archived_only_blocked_count"] == 1
    assert family["accounted_count"] == 1
    assert family["unaccounted_count"] == 0
    assert family["unknown_status_count"] == 0
