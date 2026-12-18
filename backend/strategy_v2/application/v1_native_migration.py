"""Conservative import of V1 presets into immutable V2-native contracts.

The current generic expression runtime cannot execute the V1 stateful rules
without semantic loss. Imported ASTs therefore depend on a reserved unavailable
feature and remain blocked until a dedicated evaluator and parity proof exist.
"""
from __future__ import annotations

from typing import Any, Mapping

from backend.strategy_v2.domain.builtin_nodes import BUILTIN_NODE_REGISTRY
from backend.strategy_v2.domain.type_checker import ExpressionTypeChecker
from backend.strategy_v2.domain.strategy_contracts import validate_native_contract
from backend.strategy_v2.infrastructure.strategy_repository import SQLiteStrategyRepository, content_hash
from backend.strategy_v2.infrastructure.suite_repository import SQLiteSuiteRepository
from stock_analysis.strategy_set_presets import PRESETS, StrategySet
from backend.strategy_v2.infrastructure.v1_source_database import open_v1_source_readonly
from infrastructure.persistence.repositories import v1_strategy_set_store
from backend.strategy_v2.application.v1_fusion_migration import MigrationManifest

MIGRATION_FEATURE = "__v1_migration_contract_not_executable__"
KINDS = ("selection", "buy", "sell", "risk")
UNSUPPORTED = {
    "entry_style", "entry_phases", "habit_window_minutes", "habit_afternoon_buy",
    "habit_morning_high", "habit_late_exit", "panic_drop_pct", "panic_vol_ratio",
    "panic_confirm_vol_ratio", "require_stock_entry", "max_rounds_per_day",
    "reentry_cooldown_bars", "tranches",
}


def build_contract_from_definition(
    definition: Mapping[str, Any], kind: str, *, source_version: int = 1,
) -> dict[str, Any]:
    """Build a native contract without normalizing the immutable V1 source JSON."""
    if kind not in KINDS:
        raise ValueError(f"unknown strategy kind: {kind}")
    if not isinstance(definition, Mapping):
        raise TypeError("V1 strategy definition must be a mapping")
    source = dict(definition)
    rules = dict(source.get("rules") or {})
    selection = dict(source.get("selection") or {})
    account = dict(source.get("account") or {})
    mappings = []
    source_rules = {
        **rules,
        **{f"account.{k}": v for k, v in account.items()},
        **{f"selection.{k}": v for k, v in selection.items() if k != "weights"},
        **{f"selection.weights.{k}": v for k, v in (selection.get("weights") or {}).items()},
    }
    for key, value in sorted(source_rules.items()):
        source_key = key.removeprefix("account.").removeprefix("selection.")
        status = "unsupported" if source_key in UNSUPPORTED else "different"
        mappings.append({
            "source_path": key, "source_value": value, "status": status,
            "target": f"contract.{source_key}",
            "rationale": (
                "需要跨Bar状态/日内时段记忆/分批状态机，当前通用表达式运行时不能等价执行。"
                if status == "unsupported" else
                "参数原样保留，但执行语义尚未通过同数据逐笔等价验证。"
            ),
        })
    common = {
        "schema_version": 1,
        "source": {
            "system": "stock_analysis.strategy_set_presets",
            "strategy_id": str(source.get("strategy_id") or ""), "version": int(source_version),
            "definition_version": source.get("definition_version"),
            "source_digest": content_hash(source), "regularities": str(source.get("regularities") or ""),
        },
        "rule_mappings": mappings,
        "parity": {
            "exact": 0,
            "different": sum(x["status"] == "different" for x in mappings),
            "unsupported": sum(x["status"] == "unsupported" for x in mappings),
            "status": "not_proven",
        },
        "execution_gate": {
            "status": "blocked_until_native_evaluator",
            "reason": "V1规则已保留，专用V2执行器和逐笔parity尚未完成。",
        },
    }
    if kind == "selection":
        return {
            **common, "contract_type": "selection_scoring", "target_count": 10,
            "legacy_pool_size": int(selection.get("pool_size", 8)),
            "filters": {"min_amount": selection.get("min_amount"),
                        "min_hist_days": selection.get("min_hist_days")},
            "score_factors": [
                {"factor": str(k), "weight": float(v)}
                for k, v in sorted((selection.get("weights") or {}).items())
            ],
            "ranking": {"method": "cross_sectional_percentile_rank_average", "missing_factor_rank": 0.0,
                        "order": "score_desc", "tie_breakers": ["liquidity_desc", "symbol_asc"]},
            "required_features": ["amount", "history_days",
                                  *[str(k) for k in sorted((selection.get("weights") or {}).keys())]],
            "required_timeframes": ["daily", "5m", "15m"],
            "required_evidence": [
                "candidate_universe", "factor_values", "factor_scores",
                "exclusion_reasons", "selected_top_10", "market_snapshot_id",
            ],
            "legacy_snapshot": {"selection": selection},
        }
    if kind == "buy":
        buy_required_features = [
            "phase", "mod", "idx_available", "idx_regime15", "idx_vr15",
            "idx_hist5", "idx_hist5_prev", "j15l", "j15l_prev", "k15l",
            "d15l", "k15l_prev", "d15l_prev", "c15_age", "c15_j",
            "c15_j_prev", "c15_k", "c15_k_prev", "c15_d", "c15_d_prev",
            "c15_close", "c15_open", "c15_close_prev", "c15_vr", "close",
            "open", "prev_close5", "vr5", "stk_day_ret", "stk_ret3",
            "stk_hist15", "c15_ma20", "c15_breakout_high", "c15_ma5", "low",
            "c15_ret", "c15_ret_prev", "c15_vr_prev", "c15_mid",
            "c15_mid_prev", "c15_low_prev", "day_ret", "idx_day_ret",
            "idx_enter_red_vol",
        ]
        if rules.get("entry_style", "kdj_node") == "intraday_habit":
            buy_required_features.extend([
                "pd_low_mod", "pd_pm_rebound_streak", "pd_high_mod", "pd_morning_high",
            ])
        return {
            **common, "contract_type": "entry_state_machine",
            "timeframes": ["5m", "15m"],
            "entry_style": rules.get("entry_style", "kdj_node"),
            "phases": list(rules.get("entry_phases", ("PRE", "AT", "POST"))),
            "parameters": rules,
            "tranches": rules.get("tranches", ((0.2, "试探"), (0.3, "加仓"), (0.5, "满仓"))),
            "states": ["WAIT_WINDOW", "PROBE", "CONFIRM", "ADD", "FULL", "COOLDOWN"],
            "required_features": buy_required_features,
            "required_timeframes": ["5m", "15m"],
            "signal_bar_policy": "completed_bar_only",
            "fill_policy": "next_executable_bar_only",
            "legacy_snapshot": {"rules": rules},
        }
    if kind == "sell":
        sell_required_features = [
            "mod", "idx_available", "idx_regime15", "j15l", "j15l_prev",
            "k15l", "d15l", "k15l_prev", "d15l_prev", "hist", "hist_prev5",
            "close", "prev_low5",
        ]
        if rules.get("entry_style") == "intraday_habit":
            sell_required_features.extend(["pd_late_selloff_streak", "pd_morning_high"])
        return {
            **common, "contract_type": "exit_state_machine",
            "timeframes": ["5m", "15m", "30m"], "parameters": rules,
            "priority": ["hard_stop", "force_exit", "index_regime_exit",
                         "kdj_top_turn", "macd_green_and_prev_low_break",
                         "max_hold", "take_profit"],
            "states": ["HOLD", "REDUCE", "EXIT", "COOLDOWN"],
            "required_features": sell_required_features,
            "required_timeframes": ["5m", "15m", "30m"],
            "legacy_snapshot": {"rules": rules},
        }
    return {
        **common, "contract_type": "risk_policy", "account": account,
        "limits": {
            "max_trade_loss_pct": min(2.0, float(account.get("max_trade_risk_ratio", 0.02)) * 100),
            "max_single_position_pct": float(account.get("max_single_position_ratio", 0.2)) * 100,
            "max_total_exposure_pct": float(account.get("max_total_exposure", 0.8)) * 100,
            **({"max_daily_loss_pct": float(account["max_daily_loss_ratio"]) * 100}
               if account.get("max_daily_loss_ratio") is not None else {}),
            "max_participation": float(account.get("max_participation", 0.1)),
            "order_valid_minutes": int(account.get("order_valid_minutes", 10)),
            "lot_size": int(account.get("lot_size", 10)),
        },
        "required_state_fields": [
            "estimated_loss_pct", "single_bond_position_pct",
            "total_position_pct", "participation_rate",
        ],
        "missing_data_policy": "block_new_entry_allow_risk_reduction",
        "legacy_snapshot": {"rules": rules, "account": account},
    }


def build_contract(preset: Any, kind: str, *, source_version: int = 1) -> dict[str, Any]:
    """Compatibility wrapper for callers holding a V1 StrategySet object."""
    return build_contract_from_definition(
        preset.to_definition(), kind, source_version=source_version,
    )


def import_v1_presets_native(
    strategy_repository: SQLiteStrategyRepository | None = None,
    suite_repository: SQLiteSuiteRepository | None = None,
    *, include_saved_versions: bool = True, manifest: MigrationManifest | None = None,
) -> dict[str, Any]:
    strategies = strategy_repository or SQLiteStrategyRepository()
    suites = suite_repository or SQLiteSuiteRepository(strategies.database_path)
    expression = {"type": "feature", "key": MIGRATION_FEATURE}
    validation = ExpressionTypeChecker(BUILTIN_NODE_REGISTRY).validate(expression)
    if not validation.valid:
        raise RuntimeError(f"reserved migration feature missing: {validation.as_dict()}")

    ledger = manifest or MigrationManifest(strategies.database_path)
    imported, suite_results = [], []
    targets_by_source: dict[tuple[str, int], dict[str, Any]] = {}
    # Import every immutable V1 strategy-set version, not just the six built-in
    # v1 presets. Built-ins are included as a fallback if their first version
    # has not yet been materialized by ensure_presets().
    source_versions: dict[tuple[str, int], StrategySet] = {}
    source_snapshots: dict[tuple[str, int], dict[str, Any]] = {}
    if include_saved_versions:
        source_conn = open_v1_source_readonly()
        try:
            source_tables = {
                str(row[0]) for row in source_conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            if "rs_strategy_version" in source_tables:
                source_rows = source_conn.execute(
                    v1_strategy_set_store._SELECT_VERSION
                    + " ORDER BY strategy_id,version"
                ).fetchall()
                saved_records = [
                    item for item in (
                        v1_strategy_set_store._row_to_version(row)
                        for row in source_rows
                    ) if item
                ]
            else:
                saved_records = []
        finally:
            source_conn.close()
    else:
        saved_records = []
    for record in saved_records:
        definition = record.get("definition")
        if not isinstance(definition, Mapping):
            raise ValueError(f"invalid_v1_strategy_definition:{record.get('strategy_id')}")
        item = StrategySet.from_definition(dict(definition))
        key = (item.strategy_id, int(record["version"]))
        source_versions[key] = item
        source_snapshots[key] = dict(definition)
    saved_keys = set(source_versions)
    for item in PRESETS:
        key = (item.strategy_id, 1)
        source_versions.setdefault(key, item)
        source_snapshots.setdefault(key, item.to_definition())
    for (source_strategy_id, source_version), preset in sorted(source_versions.items()):
        refs: dict[str, dict[str, Any]] = {}
        for kind in KINDS:
            source_family = "strategy_set_store" if (source_strategy_id, source_version) in saved_keys else "strategy_set_presets"
            migration_key = f"{source_family}:{preset.strategy_id}@v{source_version}:{kind}"
            contract = build_contract(preset, kind, source_version=source_version)
            source_snapshot = source_snapshots[(source_strategy_id, source_version)]
            source_digest = content_hash(source_snapshot)
            contract["source"]["source_digest"] = source_digest
            validate_native_contract(kind, contract)
            metadata = {
                "migration_key": migration_key,
                "migration_status": "blocked_until_native_evaluator",
                "native_contract": contract,
                "source_exact_snapshot": source_snapshot,
                "source_digest": source_digest,
            }
            existing = None
            offset = 0
            while existing is None:
                page = strategies.list_assets(limit=500, offset=offset)
                for asset in page:
                    latest = int(asset.get("latest_version") or 0)
                    if latest:
                        candidate = strategies.get_version(asset["asset_id"], latest)
                        if candidate["metadata"].get("migration_key") == migration_key:
                            existing = candidate
                            break
                if len(page) < 500:
                    break
                offset += 500
            if existing:
                if existing["expression"] != expression or existing["metadata"] != metadata:
                    raise ValueError(f"native migration source conflict: {migration_key}")
                version, created = existing, False
            else:
                version = strategies.create_asset(
                    name=f"{preset.name} · V2原生{kind}", strategy_type=kind,
                    description=f"V1 {preset.strategy_id}@v{source_version} 导入；待专用执行器和逐笔对照。",
                    expression=expression, validation=validation.as_dict(), metadata=metadata,
                )
                created = True
            refs[kind] = {
                "asset_id": version["asset_id"], "version": version["version"],
                "content_hash": version["content_hash"],
            }
            imported.append({
                "migration_key": migration_key, "legacy_strategy_id": preset.strategy_id,
                "legacy_version": source_version, "asset_id": version["asset_id"],
                "version": version["version"], "content_hash": version["content_hash"],
                "created": created, "contract_type": contract["contract_type"],
                "parity": contract["parity"],
            })
        suite_name = f"V1迁移研究 · {preset.name} · v{source_version}"
        existing_suite = next((x for x in suites.list_suites(limit=500)
                               if x["name"] == suite_name), None)
        if existing_suite:
            suite = suites.get_version(existing_suite["suite_id"], int(existing_suite["latest_version"]))
            if suite["bindings"] != refs:
                raise ValueError(f"native suite binding conflict: {preset.strategy_id}")
            created_suite = False
        else:
            suite = suites.create_suite(suite_name, refs)
            created_suite = True
        research = suites.create_research_snapshot(suite["suite_id"], suite["version"])
        source_snapshot = source_snapshots[(source_strategy_id, source_version)]
        source_digest = content_hash(source_snapshot)
        source_family = "strategy_set_store" if (source_strategy_id, source_version) in saved_keys else "strategy_set_presets"
        targets = {
            "assets": refs, "suite_id": suite["suite_id"],
            "suite_version": suite["version"], "suite_hash": suite["content_hash"],
            "research_snapshot_id": research["snapshot_id"],
        }
        ledger.put(source_family, preset.strategy_id, source_version, source_digest,
                   targets, "imported_blocked", {
                       "classification": "strategy_set_native_contracts",
                       "execution_gate": "blocked_until_native_evaluator",
                       "parity": "not_proven",
                   })
        targets_by_source[(preset.strategy_id, source_version)] = targets
        suite_results.append({
            "legacy_strategy_id": preset.strategy_id, "legacy_version": source_version,
            "suite_id": suite["suite_id"],
            "suite_version": suite["version"], "suite_hash": suite["content_hash"],
            "bindings": refs, "research_snapshot_id": research["snapshot_id"],
            "created": created_suite, "execution_enabled": False,
        })

    # Built-in presets are a separate source family. If an identical immutable
    # first version already exists in the saved store, record an alias instead
    # of silently counting it as the same source or creating duplicate assets.
    for builtin in PRESETS:
        key = (builtin.strategy_id, 1)
        builtin_digest = content_hash(builtin.to_definition())
        saved = next((x for x in saved_records
                      if str(x.get("strategy_id")) == builtin.strategy_id
                      and int(x.get("version") or 0) == 1), None)
        if saved:
            saved_definition = saved.get("definition") or {}
            if saved_definition == builtin.to_definition() and key in targets_by_source:
                alias_targets = {
                    "alias_of": {"source_family": "strategy_set_store",
                                 "source_id": builtin.strategy_id, "source_version": 1},
                    **targets_by_source[key],
                }
                ledger.put("strategy_set_presets", builtin.strategy_id, 1,
                           builtin_digest, alias_targets, "deduplicated_alias", {
                               "matched": "canonical_strategy_set_definition",
                               "parity": "inherited_not_proven",
                           })
            else:
                ledger.put("strategy_set_presets", builtin.strategy_id, 1,
                           builtin_digest, {}, "excluded_semantic_conflict", {
                               "reason": "builtin preset differs from saved V1 version; requires explicit source reconciliation",
                           })
    return {
        "assets": imported, "asset_count": len(imported),
        "suites": suite_results, "suite_count": len(suite_results),
        "approval_granted": False, "paper_enabled": False, "engine_started": False,
        "execution_status": "blocked_until_native_evaluator", "parity_status": "not_proven",
        "source_version_count": len(source_versions), "saved_versions_included": include_saved_versions,
    }
