"""Idempotent, blocked migration of immutable V1 fusion strategy versions.

Fusion strategies express entry scoring, exit conditions and execution settings.
They do not define a V1 bond-universe selector. The selection asset is therefore
an explicit unsupported placeholder, never a fabricated equivalent.
"""
from __future__ import annotations

from infrastructure.persistence.sqlite import connect_sqlite

import json
from contextlib import closing
from typing import Any, Mapping

from backend.strategy_v2.domain.builtin_nodes import BUILTIN_NODE_REGISTRY
from backend.strategy_v2.domain.strategy_contracts import validate_native_contract
from backend.strategy_v2.domain.type_checker import ExpressionTypeChecker
from backend.strategy_v2.infrastructure.strategy_repository import (
    SQLiteStrategyRepository, content_hash,
)
from backend.strategy_v2.infrastructure.suite_repository import SQLiteSuiteRepository
from stock_analysis import store

MIGRATION_FEATURE = "__v1_migration_contract_not_executable__"
KINDS = ("selection", "buy", "sell", "risk")
TIMEFRAMES = ["5m", "15m", "30m"]


class V1FusionMigrationError(RuntimeError):
    pass


class MigrationManifest:
    """Append/update status ledger stored in the V2 strategy database."""

    def __init__(self, database_path: str):
        self.database_path = database_path
        with closing(connect_sqlite(database_path, row_factory=None)) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS v1_migration_manifest(
                source_family TEXT NOT NULL,
                source_id TEXT NOT NULL,
                source_version INTEGER NOT NULL CHECK(source_version>0),
                source_digest TEXT NOT NULL,
                target_json TEXT NOT NULL,
                status TEXT NOT NULL,
                detail_json TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY(source_family,source_id,source_version)
            )""")
            db.commit()

    def get(self, family: str, source_id: str, version: int) -> dict[str, Any] | None:
        with closing(connect_sqlite(self.database_path, row_factory=None)) as db:
            row = db.execute("""SELECT source_digest,target_json,status,detail_json
                FROM v1_migration_manifest
                WHERE source_family=? AND source_id=? AND source_version=?""",
                (family, source_id, version)).fetchone()
        if row is None:
            return None
        return {"source_digest": row[0], "targets": json.loads(row[1]),
                "status": row[2], "detail": json.loads(row[3])}

    def put(self, family: str, source_id: str, version: int, digest: str,
            targets: Mapping[str, Any], status: str, detail: Mapping[str, Any]) -> None:
        with closing(connect_sqlite(self.database_path, row_factory=None)) as db:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute("""SELECT source_digest,target_json FROM v1_migration_manifest
                WHERE source_family=? AND source_id=? AND source_version=?""",
                (family, source_id, version)).fetchone()
            if current and current[0] != digest:
                raise V1FusionMigrationError(
                    f"source digest changed for {family}:{source_id}@v{version}; "
                    "immutable migration mapping requires manual reconciliation"
                )
            db.execute("""INSERT INTO v1_migration_manifest
                (source_family,source_id,source_version,source_digest,target_json,status,detail_json)
                VALUES(?,?,?,?,?,?,?)
                ON CONFLICT(source_family,source_id,source_version) DO UPDATE SET
                  target_json=excluded.target_json,status=excluded.status,
                  detail_json=excluded.detail_json,updated_at=CURRENT_TIMESTAMP""",
                (family, source_id, version, digest,
                 json.dumps(dict(targets), ensure_ascii=False, sort_keys=True),
                 status, json.dumps(dict(detail), ensure_ascii=False, sort_keys=True)))
            db.commit()


def _flatten(value: Any, prefix: str = "") -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    if isinstance(value, Mapping):
        if not value:
            result.append({"source_path": prefix or "$", "source_value": {},
                           "status": "different", "target": "legacy_snapshot",
                           "rationale": "空对象原样保留；尚无已验证的V2行为映射。"})
        for key in sorted(value, key=str):
            path = f"{prefix}.{key}" if prefix else str(key)
            result.extend(_flatten(value[key], path))
    elif isinstance(value, list):
        if not value:
            result.append({"source_path": prefix, "source_value": [],
                           "status": "different", "target": "legacy_snapshot",
                           "rationale": "空数组原样保留；执行语义尚未验证。"})
        for index, item in enumerate(value):
            result.extend(_flatten(item, f"{prefix}[{index}]"))
    else:
        result.append({"source_path": prefix, "source_value": value,
                       "status": "different", "target": "legacy_snapshot",
                       "rationale": "原始值已保留，但尚未完成相同历史行情下的行为等价证明。"})
    return result


def _common(source: Mapping[str, Any], digest: str, mappings: list[dict[str, Any]],
            source_family: str = "fusion_strategy_version") -> dict[str, Any]:
    return {
        "schema_version": 1,
        "source": {"system": f"stock_analysis.{source_family}",
                   "strategy_id": source["strategy_id"], "version": int(source["version"]),
                   "source_digest": digest},
        "rule_mappings": mappings,
        "parity": {"exact": 0,
                   "different": sum(x["status"] == "different" for x in mappings),
                   "unsupported": sum(x["status"] == "unsupported" for x in mappings),
                   "status": "not_proven"},
        "execution_gate": {"status": "blocked_until_native_evaluator",
                           "reason": "融合策略迁移仅保留源语义；尚未完成V1/V2逐笔对照。"},
    }


def _contracts(source: Mapping[str, Any], digest: str,
               source_family: str = "fusion_strategy_version") -> dict[str, dict[str, Any]]:
    config = source.get("config") if isinstance(source.get("config"), Mapping) else {}
    execution = source.get("execution") if isinstance(source.get("execution"), Mapping) else {}
    snapshot = {"name": source.get("name"), "description": source.get("description"),
                "config": config, "execution": execution}
    all_rules = _flatten(snapshot)
    result: dict[str, dict[str, Any]] = {}

    selection_map = [{
        "source_path": "fusion_strategy_version.config",
        "source_value": config,
        "status": "unsupported",
        "target": None,
        "rationale": "V1融合策略只定义单债信号维度与评分，不定义候选债券池及选债规则；禁止伪造选债语义。",
    }]
    result["selection"] = {
        **_common(source, digest, selection_map, source_family),
        "contract_type": "selection_scoring", "target_count": 10,
        "legacy_pool_size": 0, "filters": {},
        "score_factors": [{"factor": "unsupported_no_legacy_selector", "weight": 1.0}],
        "ranking": {"method": "unsupported", "order": "score_desc", "tie_breakers": []},
        "required_features": [], "required_timeframes": [],
        "required_evidence": ["candidate_universe", "factor_values", "factor_scores", "exclusion_reasons", "selected_top_10", "market_snapshot_id", "legacy_source_snapshot"],
        "legacy_snapshot": snapshot,
        "migration_class": "unsupported_placeholder",
    }

    buy_map = _flatten({"dimensions": config.get("dimensions", {}),
                        "required_dimensions": config.get("required_dimensions", []),
                        "weights": config.get("weights", {}),
                        "min_score": config.get("min_score")})
    if not buy_map:
        buy_map = [{"source_path": "config", "source_value": config,
                    "status": "unsupported", "target": None,
                    "rationale": "未提供可识别的融合入场配置。"}]
    result["buy"] = {
        **_common(source, digest, buy_map, source_family),
        "contract_type": "entry_state_machine", "timeframes": ["5m", "15m"],
        "phases": ["PRE", "AT", "POST"], "parameters": dict(config),
        "tranches": [[1.0, "legacy_execution_sizing_unverified"]],
        "states": ["WAIT_WINDOW", "CONFIRM", "BLOCKED"],
        "required_features": sorted({
            str(condition)
            for spec in (config.get("dimensions") or {}).values()
            for condition in (spec if isinstance(spec, list) else
                              spec.get("conditions", []) if isinstance(spec, Mapping) else [])
        }),
        "required_timeframes": ["5m", "15m"],
        "signal_bar_policy": "completed_bar_only",
        "fill_policy": "next_executable_bar_only",
        "legacy_snapshot": snapshot,
        "migration_class": "partial_semantics_blocked",
    }

    exit_config = config.get("exit")
    sell_map = _flatten({"exit": exit_config}) if exit_config else [{
        "source_path": "config.exit", "source_value": None, "status": "unsupported",
        "target": None, "rationale": "该版本未定义独立退出条件。"
    }]
    result["sell"] = {
        **_common(source, digest, sell_map, source_family),
        "contract_type": "exit_state_machine", "timeframes": TIMEFRAMES,
        "parameters": {"exit": exit_config, "legacy_execution": execution},
        "priority": ["legacy_exit_conditions", "risk_reduction"],
        "states": ["HOLD", "EXIT", "BLOCKED"],
        "required_features": sorted({
            str(x) for x in (exit_config or {}).get("conditions", [])
        }) if isinstance(exit_config, Mapping) else [],
        "required_timeframes": TIMEFRAMES,
        "legacy_snapshot": snapshot,
        "migration_class": "partial_semantics_blocked" if exit_config else "unsupported_placeholder",
    }

    raw_stop = execution.get("stop_loss_pct", execution.get("stop_loss", 0.02))
    try:
        stop_pct = float(raw_stop) * (100.0 if abs(float(raw_stop)) <= 1 else 1.0)
    except (TypeError, ValueError):
        stop_pct = 2.0
    risk_map = []
    stop_keys = [key for key in ("stop_loss_pct", "stop_loss") if key in execution]
    for key, value in sorted(execution.items()):
        status = "different" if key in {"stop_loss", "stop_loss_pct"} else "unsupported"
        rationale = "原始止损参数保留；当前只做百分比单位换算，尚未证明触发价、成交价和风险预算语义等价。"
        if key in stop_keys:
            raw_value = execution.get(key)
            if stop_pct < 0.01 or stop_pct > 2.0:
                rationale += (
                    f" 源值换算结果为 {stop_pct:g}%，V2 合约边界为 0.01%–2.00%，"
                    f"实际写入值被钳制为 {min(2.0, max(0.01, stop_pct)):g}%；"
                    "该钳制属于明确语义差异，原始值仍保存在 legacy_snapshot。"
                )
            else:
                rationale += f" 源值 {raw_value!r} 换算为 {stop_pct:g}%，未触发边界钳制。"
        else:
            rationale = "该执行参数仅保留在源快照，尚未映射到经验证的风控行为。"
        risk_map.append({"source_path": f"execution.{key}", "source_value": value,
                         "status": status, "target": "risk_policy.legacy_snapshot",
                         "rationale": rationale})
    if not risk_map:
        risk_map = [{"source_path": "execution", "source_value": {},
                     "status": "unsupported", "target": None,
                     "rationale": "缺少执行参数。"}]
    result["risk"] = {
        **_common(source, digest, risk_map, source_family),
        "contract_type": "risk_policy",
        "limits": {"max_trade_loss_pct": min(2.0, max(0.01, stop_pct)),
                   "max_single_position_pct": 100.0, "max_total_exposure_pct": 100.0,
                   "max_participation": 0.1, "order_valid_minutes": 10, "lot_size": 10},
        "required_state_fields": ["estimated_loss_pct", "single_bond_position_pct",
                                  "total_position_pct", "participation_rate"],
        "missing_data_policy": "block_new_entry_allow_risk_reduction",
        "legacy_snapshot": snapshot,
        "migration_class": "partial_semantics_blocked",
    }
    return result


def _find_asset(repo: SQLiteStrategyRepository, migration_key: str) -> dict[str, Any] | None:
    offset = 0
    while True:
        page = repo.list_assets(limit=500, offset=offset)
        for asset in page:
            if not asset.get("latest_version"):
                continue
            version = repo.get_version(asset["asset_id"], int(asset["latest_version"]))
            if version["metadata"].get("migration_key") == migration_key:
                return version
        if len(page) < 500:
            return None
        offset += 500


def import_v1_fusion_versions_native(
    strategy_repository: SQLiteStrategyRepository | None = None,
    suite_repository: SQLiteSuiteRepository | None = None,
    *, manifest: MigrationManifest | None = None,
) -> dict[str, Any]:
    strategies = strategy_repository or SQLiteStrategyRepository()
    suites = suite_repository or SQLiteSuiteRepository(strategies.database_path)
    ledger = manifest or MigrationManifest(strategies.database_path)
    validation = ExpressionTypeChecker(BUILTIN_NODE_REGISTRY).validate(
        {"type": "feature", "key": MIGRATION_FEATURE}
    )
    if not validation.valid:
        raise V1FusionMigrationError("reserved migration feature is unavailable")

    conn = store.connect()
    exists = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='fusion_strategy_version'").fetchone()
    if not exists:
        return {"source_count": 0, "migrated_count": 0, "status": "source_table_absent",
                "execution_enabled": False}
    rows = conn.execute("""SELECT strategy_id,version,name,description,config_json,execution_json,created_at
        FROM fusion_strategy_version ORDER BY strategy_id,version""").fetchall()
    results = []
    for row in rows:
        raw = {"strategy_id": str(row[0]), "version": int(row[1]),
               "name": str(row[2] or ""), "description": str(row[3] or ""),
               "config_json": str(row[4] or "{}"), "execution_json": str(row[5] or "{}"),
               "created_at": str(row[6] or "")}
        try:
            config, execution = json.loads(raw["config_json"]), json.loads(raw["execution_json"])
        except (TypeError, ValueError) as exc:
            ledger.put("fusion_strategy_version", raw["strategy_id"], raw["version"],
                       content_hash(raw), {}, "excluded_invalid_source",
                       {"reason": "invalid_json", "error": str(exc)})
            results.append({"strategy_id": raw["strategy_id"], "version": raw["version"],
                            "status": "excluded_invalid_source"})
            continue
        source = {**raw, "config": config, "execution": execution}
        digest = content_hash(source)
        prior = ledger.get("fusion_strategy_version", raw["strategy_id"], raw["version"])
        if prior and prior["source_digest"] != digest:
            raise V1FusionMigrationError(f"manifest digest conflict: {raw['strategy_id']}@v{raw['version']}")
        contracts = _contracts(source, digest)
        refs = {}
        created_assets = 0
        for kind in KINDS:
            migration_key = f"fusion_strategy_version:{raw['strategy_id']}@v{raw['version']}:{kind}"
            contract = contracts[kind]
            validate_native_contract(kind, contract)
            metadata = {"migration_key": migration_key,
                        "migration_status": "blocked_until_native_evaluator",
                        "native_contract": contract, "source_exact_snapshot": source,
                        "source_digest": digest}
            expression = {"type": "feature", "key": MIGRATION_FEATURE}
            existing = _find_asset(strategies, migration_key)
            if existing:
                if existing["metadata"] != metadata or existing["expression"] != expression:
                    raise V1FusionMigrationError(f"target asset conflict: {migration_key}")
                version_record, created = existing, False
            else:
                version_record = strategies.create_asset(
                    name=f"{source['name']} · V2 {kind}",
                    strategy_type=kind, expression=expression,
                    validation=validation.as_dict(),
                    description=f"V1融合策略 {raw['strategy_id']}@v{raw['version']} 迁移；仅供研究。",
                    metadata=metadata,
                )
                created, created_assets = True, created_assets + 1
            refs[kind] = {"asset_id": version_record["asset_id"],
                          "version": version_record["version"],
                          "content_hash": version_record["content_hash"]}
        suite_name = f"V1融合迁移 · {raw['strategy_id']} · v{raw['version']}"
        suite_version = None
        suite_created = False
        # Prefer the durable manifest reference. list_suites is intentionally capped
        # at 500 and therefore cannot be the sole idempotency lookup for large imports.
        prior_suite_id = (prior or {}).get("targets", {}).get("suite_id")
        prior_suite_version = (prior or {}).get("targets", {}).get("suite_version")
        if prior_suite_id and prior_suite_version:
            try:
                suite_version = suites.get_version(prior_suite_id, int(prior_suite_version))
            except Exception:
                suite_version = None
        if suite_version is not None:
            if suite_version["bindings"] != refs:
                raise V1FusionMigrationError(f"suite binding conflict: {suite_name}")
        else:
            suite = suites.find_suite_by_name(suite_name)
            if suite is None:
                suite = next((x for x in suites.list_suites(limit=500)
                              if x["name"] == suite_name), None)
            if suite:
                suite_version = suites.get_version(suite["suite_id"], int(suite["latest_version"]))
                if suite_version["bindings"] != refs:
                    raise V1FusionMigrationError(f"suite binding conflict: {suite_name}")
            else:
                suite_version = suites.create_suite(suite_name, refs)
                suite_created = True
        research_snapshot = suites.create_research_snapshot(
            suite_version["suite_id"], int(suite_version["version"])
        )
        targets = {"assets": refs, "suite_id": suite_version["suite_id"],
                   "suite_version": suite_version["version"],
                   "suite_hash": suite_version["content_hash"],
                   "research_snapshot_id": research_snapshot["snapshot_id"]}
        statuses = {kind: contracts[kind]["migration_class"] for kind in KINDS}
        ledger.put("fusion_strategy_version", raw["strategy_id"], raw["version"], digest,
                   targets, "imported_blocked",
                   {"kind_status": statuses, "suite_created": suite_created,
                    "created_asset_count": created_assets, "parity": "not_proven"})
        results.append({"strategy_id": raw["strategy_id"], "version": raw["version"],
                        "source_digest": digest, "targets": targets,
                        "kind_status": statuses, "created_asset_count": created_assets,
                        "execution_enabled": False, "status": "imported_blocked"})
    return {"source_count": len(rows), "migrated_count": sum(x["status"] == "imported_blocked" for x in results),
            "excluded_count": sum(x["status"] == "excluded_invalid_source" for x in results),
            "results": results, "execution_enabled": False,
            "parity_status": "not_proven", "acceptance": False}
