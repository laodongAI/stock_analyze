"""Export a versioned, read-only V1 strategy migration manifest.

The resulting JSON is the reviewed migration input. It includes all enumerated
strategy families, per-version source digests, semantic classification and the
historical-record digest inventory. No database is modified.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
for candidate in (ROOT, ROOT / "backend"):
    if str(candidate) not in sys.path:
        sys.path.insert(0, str(candidate))

from backend.strategy_v2.application.serialization import content_hash
from backend.strategy_v2.application.v1_migration_audit import audit_v1_strategy_inventory
from backend.strategy_v2.application.v1_fusion_migration import _contracts
from stock_analysis import store


def _classify_sources(source: dict) -> dict:
    """Attach conservative, explicit equivalence labels to every source version."""
    families = {}
    fusion = source.get("fusion_strategy_version", {}).get("records", [])
    fusion_rows = []
    for item in fusion:
        status = "unsupported" if item.get("parse_status") != "valid" else "different"
        mappings = []
        if status == "different":
            raw = {
                "strategy_id": item["strategy_id"], "version": item["version"],
                "name": item.get("name", ""), "description": item.get("description", ""),
                "config": item.get("config") or {}, "execution": item.get("execution") or {},
            }
            contracts = _contracts(raw, item["source_digest"])
            mappings = [
                {"strategy_type": kind, **rule}
                for kind, contract in contracts.items()
                for rule in contract.get("rule_mappings", [])
            ]
        fusion_rows.append({
            **item, "equivalence_status": status,
            "equivalence_label": "暂不支持" if status == "unsupported" else "存在差异",
            "rule_mappings": mappings,
            "execution_enabled": False,
        })
    families["fusion_strategy_version"] = fusion_rows

    for family in ("paper_strategy_presets",):
        families[family] = [{
            **item, "equivalence_status": "different",
            "equivalence_label": "存在差异",
            "reason": "预设原始配置完整保留；与融合历史的语义去重及 V2 行为等价仍需迁移账本和回归证明。",
            "execution_enabled": False,
        } for item in source.get(family, {}).get("records", [])]

    lab = source.get("strategy_lab", {}).get("records", [])
    families["strategy_lab"] = [{
        **item, "equivalence_status": "unsupported",
        "equivalence_label": "暂不支持",
        "research_kind": item.get("kind"),
        "reason": "trade/event 均作为研究定义保留，不映射为原生交易执行策略。",
        "execution_enabled": False,
    } for item in lab]

    set_info = source.get("strategy_set_store", {})
    families["strategy_set_store"] = [{
        **item, "equivalence_status": "different",
        "equivalence_label": "存在差异",
        "reason": "保留完整定义与规则摘要；V1/V2 执行行为尚未完成同输入证明。",
        "execution_enabled": False,
    } for item in set_info.get("records", [])]
    families["strategy_set_presets"] = [{
        **item, "equivalence_status": "different",
        "equivalence_label": "存在差异",
        "reason": "内置预设定义已保留；原生节点和执行语义需逐条回归。",
        "execution_enabled": False,
    } for item in set_info.get("builtin_presets", [])]

    typed = source.get("legacy_typed_strategy", {})
    grouped = {}
    for item in typed.get("records", []):
        grouped.setdefault(str(item["strategy_id"]), []).append(item)
    typed_rows = []
    for strategy_id, rows in sorted(grouped.items()):
        versions = sorted(int(row["version"]) for row in rows)
        kind = {str(row.get("kind") or "unknown") for row in rows}
        supported_shape = (
            len(kind) == 1 and next(iter(kind)) in {"selection", "buy", "sell", "risk"}
            and all(row.get("parse_status") == "valid" for row in rows)
            and versions == list(range(1, len(versions) + 1))
        )
        for item in rows:
            status = "different" if supported_shape else "unsupported"
            typed_rows.append({
                **item, "equivalence_status": status,
                "equivalence_label": "存在差异" if status == "different" else "暂不支持",
                "reason": (
                    "保留精确历史快照、生命周期及验证证据；原生执行器等价尚未证明。"
                    if status == "different" else
                    "类型不受支持、JSON 无效或版本序列不连续，保留原始历史，不自动伪造映射。"
                ),
                "execution_enabled": False,
            })
    families["legacy_typed_strategy"] = typed_rows
    families["legacy_typed_orphan_definitions"] = [{
        **item, "equivalence_status": "unsupported",
        "equivalence_label": "暂不支持",
        "preservation_status": "definition_without_version_history",
        "reason": "存在定义记录但没有对应版本快照；原始定义保留，不能推断或伪造历史版本。",
        "execution_enabled": False,
    } for item in typed.get("orphan_definitions", [])]
    return families


def main() -> int:
    parser = argparse.ArgumentParser(description="Export a read-only V1 migration manifest JSON.")
    parser.add_argument("--v1-db", required=True, help="Existing V1 store.db")
    parser.add_argument("--v2-db", required=True, help="Existing V2 strategy_v2.db; read-only inventory only")
    parser.add_argument("--output", required=True, help="Versioned JSON manifest output path")
    args = parser.parse_args()

    v1 = Path(args.v1_db).expanduser().resolve()
    v2 = Path(args.v2_db).expanduser().resolve()
    output = Path(args.output).expanduser().resolve()
    if not v1.is_file() or not v2.is_file():
        parser.error("V1 and V2 database files must both already exist")
    if v1 == v2 or output in {v1, v2}:
        parser.error("V1/V2 must remain separate and output must not overwrite either database")

    store.DB_PATH = str(v1)
    inventory = audit_v1_strategy_inventory(target_database_path=str(v2))
    source_inventory = inventory["source_inventory"]
    classified = _classify_sources(source_inventory)
    package = {
        "manifest_schema_version": 1,
        "manifest_kind": "v1_strategy_migration_inventory",
        "source_database": {"path": str(v1), "read_only": True},
        "target_database": {"path": str(v2), "read_only_inventory": True, "must_remain_separate": True},
        "source_inventory_sha256": content_hash(source_inventory),
        "source_summary": {
            "source_record_total": source_inventory["source_record_total"],
            "fusion_versions": len(classified["fusion_strategy_version"]),
            "paper_presets": len(classified["paper_strategy_presets"]),
            "strategy_lab_trade": sum(x.get("kind") == "trade" for x in classified["strategy_lab"]),
            "strategy_lab_event": sum(x.get("kind") == "event" for x in classified["strategy_lab"]),
            "strategy_set_versions": len(classified["strategy_set_store"]),
            "strategy_set_builtin_presets": len(classified["strategy_set_presets"]),
            "legacy_typed_versions": len(classified["legacy_typed_strategy"]),
            "legacy_typed_orphan_definitions": len(classified["legacy_typed_orphan_definitions"]),
            "historical_tables": source_inventory.get("history_and_references", {}).get("table_counts", {}),
        },
        "strategy_families": classified,
        "historical_records": source_inventory.get("history_and_references", {}),
        "rule_engines": source_inventory.get("rule_engines", {}),
        "source_inventory": source_inventory,
        "acceptance": {
            "source_inventory_exported": True,
            "semantic_equivalence_proven": False,
            "v1_v2_parity_proven": False,
            "execution_enabled": False,
        },
    }
    rendered = json.dumps(package, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_name(output.name + ".tmp")
    temporary.write_text(rendered, encoding="utf-8")
    temporary.replace(output)
    print(json.dumps({
        "status": "exported_read_only",
        "output": str(output),
        "source_inventory_sha256": package["source_inventory_sha256"],
        "source_summary": package["source_summary"],
        "acceptance": package["acceptance"],
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
