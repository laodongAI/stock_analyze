"""Import versioned strategy assets from reviewed JSON data files.

This is the supported write path for strategy-definition changes. Files are
validated against the built-in node registry before any database mutation.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any, Mapping

from backend.strategy_v2.application.errors import StrategyConflictError
from backend.strategy_v2.application.serialization import content_hash
from backend.strategy_v2.domain.builtin_nodes import BUILTIN_NODE_REGISTRY
from backend.strategy_v2.domain.type_checker import ExpressionTypeChecker


_ALLOWED_TYPES = {"selection", "buy", "sell", "risk"}
_VALIDATION_KEYS = (
    "node_dependencies", "feature_dependencies", "required_timeframes",
    "warmup_bars", "node_contracts", "feature_contracts",
    "feature_contract_manifest_hash", "node_contract_manifest_hash",
)


def _dependencies(validation: Mapping[str, Any], metadata: Mapping[str, Any],
                 *, include_native_contract: bool) -> dict[str, Any]:
    deps = {key: validation.get(key, []) for key in _VALIDATION_KEYS}
    contract = metadata.get("native_contract", {})
    if include_native_contract and isinstance(contract, Mapping):
        deps["contract_dependencies"] = {
            "required_features": list(contract.get("required_features", [])),
            "required_timeframes": list(contract.get("required_timeframes", [])),
            "required_state_fields": list(contract.get("required_state_fields", [])),
        }
    return deps


def load_strategy_document(path: str | Path) -> tuple[dict[str, Any], str]:
    source = Path(path).expanduser().resolve()
    raw = source.read_bytes()
    try:
        document = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"策略数据文件不是有效 UTF-8 JSON: {exc}") from exc
    if not isinstance(document, dict):
        raise ValueError("策略数据文件根节点必须是对象")
    if set(document) - {"schema_version", "namespace", "strategies"}:
        raise ValueError("策略数据文件包含未定义的顶层字段")
    schema_version = document.get("schema_version")
    if not isinstance(schema_version, int) or isinstance(schema_version, bool) or schema_version != 1:
        raise ValueError("schema_version 必须为整数 1")
    namespace = document.get("namespace")
    strategies = document.get("strategies")
    if not isinstance(namespace, str) or not namespace.strip():
        raise ValueError("namespace 必须是非空字符串")
    if not isinstance(strategies, list):
        raise ValueError("strategies 必须是数组")

    checker = ExpressionTypeChecker(BUILTIN_NODE_REGISTRY)
    seen: set[str] = set()
    normalized: list[dict[str, Any]] = []
    for index, item in enumerate(strategies):
        prefix = f"strategies[{index}]"
        if not isinstance(item, dict):
            raise ValueError(f"{prefix} 必须是对象")
        allowed = {"strategy_id", "name", "strategy_type", "description", "expression", "metadata"}
        if set(item) - allowed:
            raise ValueError(f"{prefix} 包含未定义字段: {sorted(set(item) - allowed)}")
        strategy_id, name, kind = item.get("strategy_id"), item.get("name"), item.get("strategy_type")
        if not isinstance(strategy_id, str) or not strategy_id.strip():
            raise ValueError(f"{prefix}.strategy_id 必须是非空字符串")
        strategy_id = strategy_id.strip()
        if strategy_id in seen:
            raise ValueError(f"策略标识重复: {strategy_id}")
        seen.add(strategy_id)
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"{prefix}.name 必须是非空字符串")
        if not isinstance(kind, str) or kind not in _ALLOWED_TYPES:
            raise ValueError(f"{prefix}.strategy_type 必须是 selection/buy/sell/risk")
        expression = item.get("expression")
        if not isinstance(expression, Mapping):
            raise ValueError(f"{prefix}.expression 必须是对象")
        metadata = item.get("metadata", {})
        if not isinstance(metadata, Mapping):
            raise ValueError(f"{prefix}.metadata 必须是对象")
        if "import_identity" in metadata or "import_display" in metadata:
            raise ValueError(f"{prefix}.metadata.import_identity/import_display 是导入器保留字段")
        description = item.get("description", "")
        if not isinstance(description, str):
            raise ValueError(f"{prefix}.description 必须是字符串")
        validation = checker.validate(expression).as_dict()
        if not validation["valid"]:
            issues = validation["issues"]
            raise ValueError(f"{prefix} 表达式静态校验失败: {json.dumps(issues, ensure_ascii=False)}")
        normalized.append({
            "strategy_id": strategy_id,
            "name": name.strip(),
            "strategy_type": kind,
            "description": description,
            "expression": dict(expression),
            "metadata": {
                **dict(metadata),
                "import_identity": {
                    "namespace": namespace.strip(), "strategy_id": strategy_id,
                },
                "import_display": {
                    "name": name.strip(),
                    "description": description,
                },
            },
            "validation": validation,
        })
    document["namespace"] = namespace.strip()
    document["strategies"] = normalized
    return document, hashlib.sha256(raw).hexdigest()


def plan_strategy_import(repository: Any, document: Mapping[str, Any]) -> list[dict[str, Any]]:
    plan: list[dict[str, Any]] = []
    for item in document["strategies"]:
        existing = repository.find_asset_by_import_identity(
            str(document["namespace"]), item["strategy_id"],
        )
        if existing is None:
            plan.append({"strategy_id": item["strategy_id"], "action": "create_asset"})
            continue
        if existing["strategy_type"] != item["strategy_type"]:
            raise ValueError(
                f"导入身份 {item['strategy_id']} 的策略类型不可变: "
                f"{existing['strategy_type']} -> {item['strategy_type']}"
            )
        versions = repository.list_versions(existing["asset_id"])
        expected = content_hash({
            "expression": item["expression"],
            "metadata": item["metadata"],
            "dependencies": _dependencies(
                item["validation"], item["metadata"], include_native_contract=True,
            ),
        })
        if any(version["content_hash"] == expected for version in versions):
            action = "already_present"
        else:
            action = "append_version"
        plan.append({
            "strategy_id": item["strategy_id"], "asset_id": existing["asset_id"],
            "current_version": existing["latest_version"], "action": action,
        })
    return plan


def import_strategy_document(repository: Any, path: str | Path, *, dry_run: bool = False) -> dict[str, Any]:
    document, file_sha256 = load_strategy_document(path)
    previous = repository.get_strategy_data_import(file_sha256)
    if previous is not None:
        return {
            "status": "already_imported", "file_sha256": file_sha256,
            "import_id": previous["import_id"], "plan": [],
            "message": "该文件摘要已有成功导入回执，未重复写入。",
        }
    plan = plan_strategy_import(repository, document)
    before_snapshot = repository.strategy_import_snapshot(document["namespace"])
    report: dict[str, Any] = {
        "status": "dry_run" if dry_run else "applied",
        "namespace": document["namespace"],
        "file_sha256": file_sha256,
        "strategy_count": len(document["strategies"]),
        "plan": plan,
        "database_before": before_snapshot,
        "created": 0, "versions_appended": 0, "unchanged": 0,
        "recovered_conflicts": 0,
    }
    if dry_run:
        return report

    # Each strategy is an idempotent unit. If another importer wins the race,
    # refresh the plan and continue from the committed database state.
    for item in document["strategies"]:
        for attempt in range(3):
            action = plan_strategy_import(
                repository,
                {"namespace": document["namespace"], "strategies": [item]},
            )[0]
            if action["action"] == "already_present":
                report["unchanged"] += 1
                break
            try:
                if action["action"] == "create_asset":
                    repository.create_asset(
                        name=item["name"], strategy_type=item["strategy_type"],
                        description=item["description"], expression=item["expression"],
                        validation=item["validation"], metadata=item["metadata"],
                    )
                    report["created"] += 1
                else:
                    repository.create_version(
                        action["asset_id"], expression=item["expression"],
                        validation=item["validation"], metadata=item["metadata"],
                        name=item["name"], description=item["description"],
                    )
                    report["versions_appended"] += 1
                break
            except (sqlite3.IntegrityError, StrategyConflictError):
                if attempt == 2:
                    raise
                report["recovered_conflicts"] += 1
        else:
            raise RuntimeError(f"策略 {item['strategy_id']} 并发冲突后无法恢复")

    after_snapshot = repository.strategy_import_snapshot(document["namespace"])
    verified: list[dict[str, Any]] = []
    for item in document["strategies"]:
        asset = repository.find_asset_by_import_identity(
            document["namespace"], item["strategy_id"],
        )
        if asset is None:
            raise RuntimeError(f"导入后核对失败：策略资产不存在 {item['strategy_id']}")
        expected = content_hash({
            "expression": item["expression"],
            "metadata": item["metadata"],
            "dependencies": _dependencies(
                item["validation"], item["metadata"], include_native_contract=True,
            ),
        })
        versions = repository.list_versions(asset["asset_id"])
        if not any(version["content_hash"] == expected for version in versions):
            raise RuntimeError(f"导入后核对失败：策略版本摘要不存在 {item['strategy_id']}")
        verified.append({
            "strategy_id": item["strategy_id"], "asset_id": asset["asset_id"],
            "content_hash": expected, "version_count": len(versions),
        })
    report["database_after"] = after_snapshot
    report["verified_strategies"] = verified
    report["database_delta"] = {
        "assets": after_snapshot["asset_count"] - before_snapshot["asset_count"],
        "versions": after_snapshot["version_count"] - before_snapshot["version_count"],
    }
    report["verification"] = {
        "all_strategy_versions_present": len(verified) == len(document["strategies"]),
        "snapshot_digest_changed_or_empty_import": (
            after_snapshot["content_sha256"] != before_snapshot["content_sha256"]
            or not document["strategies"]
        ),
    }
    if not report["verification"]["all_strategy_versions_present"]:
        raise RuntimeError("导入后数据库核对未通过，未写入成功回执")

    repository.record_strategy_data_import(
        file_sha256=file_sha256, source_path=str(Path(path).expanduser().resolve()),
        report=report,
    )
    return report


def scan_strategy_data_files(directory: str | Path, repository: Any | None = None) -> list[dict[str, Any]]:
    """Return a read-only validation and database-diff report for importable JSON files."""
    root = Path(directory).expanduser().resolve()
    if not root.is_dir():
        raise ValueError(f"策略数据目录不存在: {root}")
    results: list[dict[str, Any]] = []
    excluded = {"catalog.json", "strategy-data.schema.json"}
    for source in sorted(root.glob("*.json"), key=lambda item: item.name.casefold()):
        if source.name in excluded:
            continue
        base = {
            "file_name": source.name,
            "file_sha256": None,
            "namespace": None,
            "strategy_count": 0,
            "plan": [],
            "counts": {"create_asset": 0, "append_version": 0, "already_present": 0},
            "error": None,
        }
        try:
            document, digest = load_strategy_document(source)
        except Exception as exc:
            results.append({
                **base, "status": "invalid",
                "error": f"{type(exc).__name__}: {exc}",
            })
            continue
        base.update({
            "file_sha256": digest,
            "namespace": document["namespace"],
            "strategy_count": len(document["strategies"]),
        })
        if repository is None:
            results.append({**base, "status": "database_unavailable"})
            continue
        try:
            plan = plan_strategy_import(repository, document)
        except ValueError as exc:
            # A valid file that conflicts with an immutable DB identity is not
            # a malformed file and must never be offered for one-click import.
            results.append({
                **base, "status": "conflict",
                "error": str(exc),
            })
            continue
        except sqlite3.Error as exc:
            results.append({
                **base, "status": "database_error",
                "error": f"{type(exc).__name__}: 数据库差异读取失败",
            })
            continue
        except Exception as exc:
            results.append({
                **base, "status": "database_error",
                "error": f"{type(exc).__name__}: 数据库差异读取失败",
            })
            continue
        counts = dict(base["counts"])
        for item in plan:
            action = str(item.get("action", ""))
            if action in counts:
                counts[action] += 1
        results.append({
            **base, "plan": plan, "counts": counts,
            "status": "ready", "error": None,
        })
    return results
