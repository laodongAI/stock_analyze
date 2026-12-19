"""Preserve V1 Strategy Lab trade/event research definitions without inventing trade assets."""
from __future__ import annotations

import hashlib
import inspect
from typing import Any

from stock_analysis import strategy_lab
from backend.strategy_v2.application.v1_migration_audit import _research_catalog
from backend.strategy_v2.application.ports.migration_repositories import (
    MigrationManifestPort,
    ResearchDefinitionRepositoryPort,
)
from backend.strategy_v2.infrastructure.v1_migration_repository import (
    ResearchDefinitionRepository,
    StrategyLabMigrationError,
)


BUILDER_IDS = {
    "daily_vol_breakout": "_build_daily_breakout",
    "macro_regime_hold": "_build_macro_hold",
    "swing_low": "_build_swing_low",
    "t0_turn": "_build_t0_turn",
    "micro_vwap_reversion": "_build_vwap_reversion",
    "shadow_shrink": "_event_shadow",
    "market_regime": "_event_regime",
}

def _builder_hash(strategy_id: str, expected_builder_id: str | None) -> str | None:
    if not expected_builder_id:
        return None
    builder = getattr(strategy_lab, expected_builder_id, None)
    if builder is None or not callable(builder):
        raise StrategyLabMigrationError(
            f"builder registry mismatch: {strategy_id} -> {expected_builder_id}"
        )
    source = inspect.getsource(builder)
    return hashlib.sha256(source.encode("utf-8")).hexdigest()


def import_strategy_lab_research_native(
    database_path: str | None = None, *,
    manifest: MigrationManifestPort | None = None,
    repository: ResearchDefinitionRepositoryPort | None = None,
) -> dict[str, Any]:
    from backend.strategy_v2.infrastructure.strategy_repository import SQLiteStrategyRepository

    target_path = database_path or SQLiteStrategyRepository().database_path
    ledger = manifest or MigrationManifest(target_path)
    repository = repository or ResearchDefinitionRepository(target_path)
    catalog = _research_catalog()
    results = []
    for item in catalog:
        source_id = str(item["strategy_id"])
        source_version = int(item["version"])
        digest = str(item["source_digest"])
        kind = str(item["kind"])
        if kind not in {"trade", "event"}:
            raise StrategyLabMigrationError(f"unsupported strategy_lab kind: {kind}")
        builder_id = item.get("builder_id")
        builder_hash = _builder_hash(source_id, builder_id)
        definition = {
            key: value for key, value in item.items()
            if key not in {"source_digest", "source"}
        }
        definition["equivalence"] = {
            "scope": "native_trade_execution",
            "status": "unsupported",
            "label": "暂不支持",
            "preservation_status": "research_definition_preserved",
        }
        record = {
            "source_id": source_id, "source_version": source_version,
            "source_digest": digest, "research_kind": kind,
            "definition": definition, "builder_id": builder_id,
            "builder_sha256": builder_hash,
            "equivalence_scope": "native_trade_execution",
            "equivalence_status": "unsupported",
            "equivalence_label": "暂不支持",
            "preservation_status": "research_definition_preserved",
        }
        prior = ledger.get("strategy_lab", source_id, source_version)
        if prior and prior["source_digest"] != digest:
            raise StrategyLabMigrationError(f"manifest digest conflict: {source_id}@v{source_version}")
        saved = repository.put(record)
        targets = {
            "research_id": saved["research_id"],
            "research_kind": kind,
            "builder_id": builder_id,
            "builder_sha256": builder_hash,
        }
        ledger.put("strategy_lab", source_id, source_version, digest, targets,
                   "imported_blocked", {
                       "classification": "event_research_only" if kind == "event" else "trade_research_only",
                       "equivalence_scope": "native_trade_execution",
                       "equivalence_status": "unsupported",
                       "equivalence_label": "暂不支持",
                       "preservation_status": "research_definition_preserved",
                       "execution_gate": "research_only_no_strategy_asset_or_order_permission",
                       "parity": "not_proven",
                   })
        results.append({
            "strategy_id": source_id, "version": source_version,
            "research_id": saved["research_id"], "research_kind": kind,
            "builder_id": builder_id, "builder_sha256": builder_hash,
            "equivalence_status": "unsupported", "equivalence_label": "暂不支持",
            "preservation_status": "research_definition_preserved",
            "status": "imported_blocked", "execution_status": "research_only",
        })
    return {
        "source_count": len(catalog),
        "imported_count": len(results),
        "trade_count": sum(x["research_kind"] == "trade" for x in results),
        "event_count": sum(x["research_kind"] == "event" for x in results),
        "results": results, "execution_enabled": False,
        "parity_status": "not_proven", "acceptance": False,
    }
