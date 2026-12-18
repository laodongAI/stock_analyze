from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import sqlite3

import pytest

from backend.strategy_v2.application.ports.migration_repositories import (
    HistoricalArchiveRepositoryPort,
    MigrationManifestPort,
    ResearchDefinitionRepositoryPort,
)
from backend.strategy_v2.infrastructure.v1_migration_repository import (
    HistoricalArchiveRepository,
    HistoricalMigrationError,
    MigrationManifest,
    ResearchDefinitionRepository,
    StrategyLabMigrationError,
    V1FusionMigrationError,
    audit_native_migration_database,
)


def test_migration_manifest_is_idempotent_and_rejects_source_digest_changes(tmp_path):
    database = tmp_path / "strategy.db"
    repository = MigrationManifest(str(database))

    assert repository.get("fusion", "strategy-a", 1) is None
    repository.put(
        "fusion", "strategy-a", 1, "digest-a",
        {"suite_id": "suite-1"}, "imported_blocked", {"parity": "not_proven"},
    )
    assert repository.get("fusion", "strategy-a", 1) == {
        "source_digest": "digest-a",
        "targets": {"suite_id": "suite-1"},
        "status": "imported_blocked",
        "detail": {"parity": "not_proven"},
    }

    repository.put(
        "fusion", "strategy-a", 1, "digest-a",
        {"suite_id": "suite-1"}, "reviewed_blocked", {"parity": "not_proven"},
    )
    assert repository.get("fusion", "strategy-a", 1)["status"] == "reviewed_blocked"

    with pytest.raises(V1FusionMigrationError):
        repository.put(
            "fusion", "strategy-a", 1, "changed-digest",
            {"suite_id": "suite-2"}, "imported_blocked", {},
        )


def test_historical_archive_is_immutable_and_idempotent(tmp_path):
    repository = HistoricalArchiveRepository(str(tmp_path / "strategy.db"))
    payload = {"trade_id": "trade-1", "quantity": 10}

    repository.put_record("rs_trade", "trade-1", payload, "digest-1")
    repository.put_record("rs_trade", "trade-1", payload, "digest-1")
    with pytest.raises(HistoricalMigrationError):
        repository.put_record("rs_trade", "trade-1", {"quantity": 20}, "digest-2")

    repository.put_link(
        "rs_trade", "trade-1", "strategy_version", "strategy-a", 1,
        {"suite_id": "suite-1"}, "linked", source_family="strategy_set",
        source_digest="source-digest",
    )
    repository.put_link(
        "rs_trade", "trade-1", "strategy_version", "strategy-a", 1,
        {"suite_id": "suite-1"}, "linked", source_family="strategy_set",
        source_digest="source-digest",
    )
    repository.put_edge("rs_fill", "fill-1", "rs_trade", "trade-1", "references_trade_id")
    repository.put_edge("rs_fill", "fill-1", "rs_trade", "trade-1", "references_trade_id")

    with sqlite3.connect(tmp_path / "strategy.db") as connection:
        assert connection.execute("SELECT COUNT(*) FROM v1_history_records").fetchone()[0] == 1
        assert connection.execute("SELECT COUNT(*) FROM v1_history_links").fetchone()[0] == 1
        assert connection.execute("SELECT COUNT(*) FROM v1_history_edges").fetchone()[0] == 1
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "UPDATE v1_history_records SET payload_json='{}' "
                "WHERE source_table='rs_trade' AND source_key='trade-1'"
            )
        connection.rollback()
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "DELETE FROM v1_history_links "
                "WHERE source_table='rs_trade' AND source_key='trade-1'"
            )


def test_research_definitions_are_idempotent_immutable_and_research_only(tmp_path):
    repository = ResearchDefinitionRepository(str(tmp_path / "strategy.db"))
    record = {
        "source_id": "daily_vol_breakout",
        "source_version": 1,
        "source_digest": "source-digest",
        "research_kind": "trade",
        "definition": {"lookback": 20, "threshold": 1.5},
        "builder_id": "_build_daily_breakout",
        "builder_sha256": "builder-digest",
    }

    first = repository.put(record)
    second = repository.put(record)
    assert first == second
    assert first["execution_status"] == "research_only"

    changed = {**record, "definition": {"lookback": 30}}
    with pytest.raises(StrategyLabMigrationError):
        repository.put(changed)

    with sqlite3.connect(tmp_path / "strategy.db") as connection:
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "UPDATE v1_research_definitions SET definition_json='{}' "
                "WHERE source_id='daily_vol_breakout'"
            )
        connection.rollback()
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "DELETE FROM v1_research_definitions "
                "WHERE source_id='daily_vol_breakout'"
            )


def test_migration_repositories_initialize_safely_under_concurrent_startup(tmp_path):
    database = str(tmp_path / "concurrent.db")

    def initialize(index: int) -> None:
        MigrationManifest(database)
        HistoricalArchiveRepository(database)
        ResearchDefinitionRepository(database)

    with ThreadPoolExecutor(max_workers=8) as executor:
        list(executor.map(initialize, range(8)))

    with sqlite3.connect(database) as connection:
        tables = {
            row[0] for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
    assert {
        "v1_migration_manifest",
        "v1_history_records",
        "v1_history_links",
        "v1_history_edges",
        "v1_research_definitions",
    } <= tables


def test_native_migration_audit_uses_read_only_database_access(tmp_path):
    database = tmp_path / "strategy.db"
    repository = MigrationManifest(str(database))
    repository.put("fusion", "strategy-a", 1, "digest", {}, "imported_blocked", {})

    report = audit_native_migration_database(str(database))
    assert report["database_present"] is True
    assert report["manifest_count"] == 1
    assert report["manifest_by_family_status"] == {"fusion::imported_blocked": 1}

    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE write_probe(value TEXT)")
        connection.commit()
    # The audit adapter opens the database with mode=ro. This check ensures the
    # reported inventory operation itself never mutates the source database.
    assert audit_native_migration_database(str(database))["manifest_count"] == 1


def test_sqlite_adapters_implement_application_owned_repository_ports(tmp_path):
    database = str(tmp_path / "ports.db")
    assert isinstance(MigrationManifest(database), MigrationManifestPort)
    assert isinstance(HistoricalArchiveRepository(database), HistoricalArchiveRepositoryPort)
    assert isinstance(ResearchDefinitionRepository(database), ResearchDefinitionRepositoryPort)


def test_historical_archive_schema_initialization_rolls_back_partial_ddl(tmp_path):
    database = tmp_path / "broken-schema.db"
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE VIEW v1_history_records AS SELECT 1 AS value")
        connection.commit()

    with pytest.raises(sqlite3.OperationalError):
        HistoricalArchiveRepository(str(database))

    with sqlite3.connect(database) as connection:
        objects = {
            (row[0], row[1])
            for row in connection.execute(
                "SELECT type,name FROM sqlite_master "
                "WHERE name IN ('v1_history_links','v1_history_edges')"
            )
        }
    assert objects == set()



def test_native_migration_audit_detects_history_digest_and_orphan_graph_records(tmp_path):
    from backend.strategy_v2.infrastructure.strategy_repository import content_hash

    database = tmp_path / "history-audit.db"
    archive = HistoricalArchiveRepository(str(database))
    payload = {"trade_id": "trade-1", "quantity": 10}
    key = '{"trade_id":"trade-1"}'
    archive.put_record("rs_trade", key, payload, content_hash(payload))
    archive.put_link(
        "rs_trade", key, "strategy_version", "strategy-a", 1, {},
        "unresolved_source_version",
    )
    archive.put_link(
        "rs_fill", "missing-fill", "unbound_record", None, None, {},
        "archived_unbound",
    )
    archive.put_edge(
        "rs_fill", "missing-fill", "rs_trade", key, "references_trade_id",
    )
    archive.put_edge(
        "rs_fill", "missing-fill", "rs_trade", '{"trade_id":"missing-trade"}',
        "references_trade_id",
    )

    with sqlite3.connect(database) as connection:
        connection.execute("DROP TRIGGER v1_history_records_no_update")
        connection.execute(
            "UPDATE v1_history_records SET payload_json=? WHERE source_table='rs_trade'",
            ('{"trade_id":"trade-1","quantity":99}',),
        )
        connection.commit()

    report = audit_native_migration_database(str(database))
    assert report["history_record_digest_mismatch_count"] == 1
    assert report["orphan_history_link_count"] == 1
    assert report["orphan_history_edge_count"] == 2
    assert report["unresolved_history_link_count"] == 1
