from __future__ import annotations

from backend.strategy_v2.application.v1_fusion_migration import MigrationManifest
from backend.strategy_v2.application.v1_strategy_lab_migration import (
    ResearchDefinitionRepository, import_strategy_lab_research_native,
)
from backend.strategy_v2.infrastructure.strategy_repository import SQLiteStrategyRepository
from backend.strategy_v2.application.v1_migration_audit import _research_catalog


def test_strategy_lab_trade_and_event_definitions_remain_research_only(tmp_path):
    database = str(tmp_path / "strategy-v2.db")
    strategies = SQLiteStrategyRepository(database)
    manifest = MigrationManifest(database)

    first = import_strategy_lab_research_native(database, manifest=manifest)
    assert first["source_count"] == len(_research_catalog())
    assert first["imported_count"] == first["trade_count"] + first["event_count"]
    assert first["trade_count"] > 0
    assert first["event_count"] > 0
    assert first["execution_enabled"] is False
    assert first["acceptance"] is False

    repository = ResearchDefinitionRepository(database)
    for result in first["results"]:
        saved = repository.get(result["strategy_id"], result["version"])
        assert saved is not None
        assert saved["research_kind"] == result["research_kind"]
        assert saved["execution_status"] == "research_only"
        assert result["equivalence_status"] == "unsupported"
        assert result["equivalence_label"] == "暂不支持"
        assert result["preservation_status"] == "research_definition_preserved"
        assert saved["definition"]["equivalence"]["status"] == "unsupported"
        assert saved["builder_id"] == result["builder_id"]
        assert saved["builder_sha256"] == result["builder_sha256"]
        assert "params" in saved["definition"]
        ledger = manifest.get("strategy_lab", result["strategy_id"], result["version"])
        assert ledger["status"] == "imported_blocked"
        assert ledger["targets"]["research_id"] == saved["research_id"]
        assert ledger["detail"]["equivalence_status"] == "unsupported"
        assert ledger["detail"]["equivalence_label"] == "暂不支持"
        assert ledger["detail"]["execution_gate"] == "research_only_no_strategy_asset_or_order_permission"

    before = [repository.get(x["strategy_id"], x["version"])["research_id"] for x in first["results"]]
    second = import_strategy_lab_research_native(database, manifest=manifest)
    after = [repository.get(x["strategy_id"], x["version"])["research_id"] for x in second["results"]]
    assert before == after
    assert len(strategies.list_assets(limit=100)) == 0
