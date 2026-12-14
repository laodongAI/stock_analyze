"""Inventory all known V1 strategy source systems before migration acceptance."""
from __future__ import annotations

from collections import Counter
from typing import Any

from stock_analysis import strategy_repository, strategy_set_store
from stock_analysis.strategy_set_presets import PRESETS


def audit_v1_strategy_inventory(*, limit: int = 20000) -> dict[str, Any]:
    """Return source counts and explicit migration gaps; never infer parity from import count."""
    set_versions = strategy_set_store.list_versions()
    typed_versions = strategy_repository.list_all_versions(limit=limit)
    typed_kinds = Counter(str(row.get("kind") or "unknown") for row in typed_versions)
    preset_ids = sorted(item.strategy_id for item in PRESETS)
    saved_preset_ids = {str(row.get("strategy_id")) for row in set_versions}
    typed_status = {
        "total_versions": len(typed_versions),
        "by_kind": dict(sorted(typed_kinds.items())),
        "all_versions_available": len(typed_versions) < limit,
        "migration_status": "not_imported_by_preset_migration",
    }
    set_status = {
        "builtin_presets": len(preset_ids),
        "builtin_ids": preset_ids,
        "saved_versions": len(set_versions),
        "saved_strategy_ids": sorted(saved_preset_ids),
        "migration_status": "all_saved_versions_scheduled_by_native_importer",
    }
    # The fusion compiler and historical selection engines are executable V1
    # source systems, but their arbitrary user-authored configs are not enumerable
    # from the two immutable-version stores above.
    return {
        "sources": {
            "strategy_set_store": set_status,
            "typed_strategy_repository": typed_status,
            "strategy_set_rules": {
                "entry_styles": ["kdj_node", "panic_rebound", "ma_breakout",
                                 "relative_strength", "intraday_habit", "growth_sync"],
                "migration_status": "logic_parity_not_proven",
            },
            "strategy_fusion": {
                "migration_status": "user_authored_fusion_configs_not_inventoried",
            },
            "strategy_selection": {
                "migration_status": "combination_selection_history_not_imported",
            },
        },
        "acceptance": {
            "all_v1_sources_migrated": False,
            "all_rule_semantics_equivalent": False,
            "all_versions_imported": False,
            "reason": "Typed strategy repository, fusion configurations and selection history remain outside preset import.",
        },
    }
