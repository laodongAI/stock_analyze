from __future__ import annotations

import pytest

from backend.strategy_v2.infrastructure.backtest_job_repository import BacktestJobRepository
from backend.strategy_v2.infrastructure.external_broker_evidence_repository import (
    ExternalBrokerEvidenceRepository,
)
from backend.strategy_v2.infrastructure.strategy_repository import SQLiteStrategyRepository
from backend.strategy_v2.infrastructure.v1_migration_repository import (
    HistoricalArchiveRepository,
    MigrationManifest,
    ResearchDefinitionRepository,
)


def _assert_initialized(repository):
    connector = getattr(repository, "_connect", None)
    if connector is None:
        connector = repository._database_target.connect
    connection = connector()
    try:
        assert connection.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='table'"
        ).fetchone()[0] > 0
    finally:
        connection.close()


def test_external_broker_repository_retains_memory_schema():
    repository = ExternalBrokerEvidenceRepository(":memory:")
    _assert_initialized(repository)


def test_migration_evidence_repositories_retain_memory_schema_and_uow_writes():
    manifest = MigrationManifest(":memory:")
    _assert_initialized(manifest)
    manifest.put(
        "fusion", "legacy-a", 1, "source-digest",
        {"suite_id": "suite-a"}, "verified", {"parity": "equal"},
    )
    assert manifest.get("fusion", "legacy-a", 1)["status"] == "verified"

    archive = HistoricalArchiveRepository(":memory:")
    _assert_initialized(archive)
    archive.put_record("legacy_table", "row-1", {"value": 7}, "digest-1")
    archive.put_link(
        "legacy_table", "row-1", "strategy", "legacy-a", 1,
        {"suite_id": "suite-a"}, "mapped",
    )
    archive.put_edge("legacy_table", "row-1", "suite", "suite-a", "migrated_to")

    research = ResearchDefinitionRepository(":memory:")
    _assert_initialized(research)
    record = {
        "source_id": "legacy-research-a",
        "source_version": 1,
        "source_digest": "research-digest",
        "research_kind": "trade",
        "definition": {"entry": "MACD_RED", "exit": "KDJ_TOP"},
        "builder_id": "legacy-builder",
        "builder_sha256": "builder-sha256",
    }
    saved = research.put(record)
    assert saved["definition"] == record["definition"]
    assert research.get("legacy-research-a", 1)["source_digest"] == "research-digest"



def test_persistent_backtest_job_queue_rejects_memory_database():
    with pytest.raises(ValueError, match="必须使用文件型 SQLite"):
        BacktestJobRepository(":memory:")



def test_strategy_asset_repository_can_write_and_read_after_memory_bootstrap():
    repository = SQLiteStrategyRepository(":memory:")
    created = repository.create_asset(
        name="内存测试策略",
        strategy_type="buy",
        expression={"signal": "MACD_RED"},
        validation={},
    )
    loaded = repository.get_version(created["asset_id"], 1)
    assert loaded["expression"] == {"signal": "MACD_RED"}
    assert loaded["content_hash"] == created["content_hash"]
