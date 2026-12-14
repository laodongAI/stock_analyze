"""Inventory V1 strategy sources separately from the V2 target repository.

This audit is read-only with respect to strategy records. It does not infer that
an importer is complete merely because a source family has an importer.
"""
from __future__ import annotations

from collections import Counter
from typing import Any

from stock_analysis import store, strategy_lab, strategy_set_store
from stock_analysis.strategy_set_presets import PRESETS


def _table_inventory(conn) -> dict[str, int]:
    tables = {
        str(row[0]) for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
    }
    counts: dict[str, int] = {}
    for name in (
        "fusion_strategy_version",
        "selection_snapshot",
        "strategy_combo_selection_run",
        "strategy_combo_selection_item",
        "strategy_combo_selection_change",
        "rs_strategy_version",
        "rs_event", "rs_trade", "rs_fill", "rs_iteration",
    ):
        if name in tables:
            counts[name] = int(conn.execute(
                f'SELECT COUNT(*) FROM "{name}"'
            ).fetchone()[0])
        else:
            counts[name] = 0
    return counts


def audit_v1_strategy_inventory(*, limit: int = 20000) -> dict[str, Any]:
    """Return exact V1 source inventory and V2 target counts; never claim parity."""
    conn = store.connect()
    tables = _table_inventory(conn)

    # StrategySet is a real V1 immutable-version store, unlike strategy_repository,
    # which is the V2 typed target repository.
    set_versions = strategy_set_store.list_versions()
    set_ids = sorted({str(row.get("strategy_id")) for row in set_versions})

    fusion_total = tables["fusion_strategy_version"]
    fusion_versions = store.list_fusion_strategy_versions(limit=2000)
    fusion_truncated = fusion_total > len(fusion_versions)
    fusion_ids = sorted({str(row.get("strategy_id")) for row in fusion_versions})

    # strategy_lab is an in-code research catalog: it has no immutable DB versions.
    research_specs = list(strategy_lab.STRATEGIES.values())
    research_inventory = [
        {
            "strategy_id": str(spec.key),
            "name": str(spec.name),
            "kind": str(spec.kind),
            "timeframe": str(spec.timeframe),
            "source": "stock_analysis.strategy_lab.STRATEGIES",
            "version": 1,
        }
        for spec in research_specs
    ]

    # This repository is the V2 destination. Do not mislabel it as a V1 source.
    from stock_analysis import strategy_repository as v2_repository
    target_versions = v2_repository.list_all_versions(limit=limit)
    target_kinds = Counter(str(row.get("kind") or "unknown") for row in target_versions)
    target_count = len(target_versions)

    preset_ids = sorted(item.strategy_id for item in PRESETS)
    rule_engines = {
        "strategy_set_rules": "V1 StrategySet entry/exit rule engine",
        "paper_intraday_rules": "V1 intraday rule engine and day-habit logic",
        "strategy_sell_policy": "V1 MACD sell policy and state machine",
        "strategy_fusion": "V1 fusion condition compiler and feature semantics",
        "strategy_selection": "V1 combination selection and ranking implementation",
        "paper_strategy_runtime": "V1 shared paper/replay strategy runtime",
        "strategy_set_engine": "V1 StrategySet paper/backtest runtime",
        "strategy_set_backtest": "V1 StrategySet historical execution adapter",
    }
    return {
        "source_inventory": {
            "strategy_set_store": {
                "version_count": len(set_versions),
                "strategy_count": len(set_ids),
                "strategy_ids": set_ids,
                "builtin_preset_count": len(preset_ids),
                "builtin_preset_ids": preset_ids,
                "source_tables": ["rs_strategy_version"],
                "historical_execution_records": {
                    key: tables[key] for key in (
                        "rs_event", "rs_trade", "rs_fill", "rs_iteration"
                    )
                },
                "migration_status": "preset_importer_covers_saved_versions; verify_v2_manifest_and_hashes",
            },
            "fusion_strategy_version": {
                "version_count": fusion_total,
                "strategy_count": len(fusion_ids),
                "strategy_ids": fusion_ids,
                "enumerated_version_count": len(fusion_versions),
                "enumeration_truncated": fusion_truncated,
                "source_table": "fusion_strategy_version",
                "migration_status": "not_imported_to_native_four_part_contracts",
            },
            "strategy_lab": {
                "strategy_count": len(research_inventory),
                "strategies": research_inventory,
                "migration_status": "static_research_catalog_not_imported",
            },
            "selection_history": {
                "tables": {
                    key: tables[key] for key in (
                        "selection_snapshot", "strategy_combo_selection_run",
                        "strategy_combo_selection_item", "strategy_combo_selection_change"
                    )
                },
                "migration_status": "history_and_exact_combination_binding_not_verified",
            },
            "rule_engines": rule_engines,
        },
        "v2_target_inventory": {
            "strategy_definition_version_count": target_count,
            "by_kind": dict(sorted(target_kinds.items())),
            "inventory_truncated": target_count >= limit,
            "note": "strategy_repository is the V2 target, not a V1 source inventory",
        },
        "acceptance": {
            "all_v1_sources_migrated": False,
            "all_rule_semantics_equivalent": False,
            "all_source_versions_imported": False,
            "all_historical_bindings_preserved": False,
            "reason": (
                "V1 StrategySet, fusion_strategy_version and strategy_lab sources must all be "
                "imported with exact source identity/version/hash; historical selection/run "
                "references and rule parity are not yet verified."
            ),
        },
    }
