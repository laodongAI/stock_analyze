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
