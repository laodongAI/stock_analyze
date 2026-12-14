"""Strategy V2 catalog, static validation and immutable asset APIs."""
from __future__ import annotations
import json
import math
import os
from datetime import datetime
from typing import Annotated, Any, Mapping
from fastapi import APIRouter, Body, HTTPException, Query
from backend.strategy_v2.domain.builtin_nodes import BUILTIN_NODE_REGISTRY
from backend.strategy_v2.domain.type_checker import DEFAULT_FEATURE_TYPES, ExpressionTypeChecker
from backend.strategy_v2.infrastructure.strategy_repository import (
    SQLiteStrategyRepository, StrategyConflictError, StrategyNotFoundError,
)
from backend.strategy_v2.infrastructure.suite_repository import (
    SQLiteSuiteRepository, SuiteApprovalError, SuiteRepositoryError,
)
from backend.strategy_v2.application.risk_review import RiskReviewService
from backend.strategy_v2.application.v1_native_migration import import_v1_presets_native
from backend.strategy_v2.application.v1_migration_audit import audit_v1_strategy_inventory
from backend.strategy_v2.infrastructure.backtest_report_repository import BacktestReportRepository
from backend.strategy_v2.infrastructure.backtest_job_repository import (
    BacktestJobConflict, BacktestJobError, BacktestJobRepository,
)
from backend.strategy_v2.infrastructure.backtest_run_repository import (
    BacktestRunConflict, BacktestRunError, BacktestRunRepository,
)
from backend.strategy_v2.infrastructure.paper_account_repository import (
    AccountError, SQLitePaperAccountRepository,
)
from backend.strategy_v2.infrastructure.v1_backtest_preflight import V1BacktestDataPreflight
from backend.strategy_v2.application.backtest_run_service import BacktestRunService
from backend.strategy_v2.application.native_review import (
    NativeReviewUnavailable, V2NativeReviewCalculationService,
    V2NativeReviewContextBuilder,
)
from backend.strategy_v2.infrastructure.review_report_repository import ReviewReportRepository
from backend.strategy_v2.infrastructure.review_parity_repository import (
    ReviewParityError, ReviewParityRepository,
)
from backend.strategy_v2.application.review_parity_service import (
    ReviewParityService, ReviewParityUnavailable,
)
from backend.strategy_v2.application.trade_reconstructor import (
    TradeReconstructionError, rebuild_round_trips,
    compare_round_trip_reconstructions,
)
from backend.strategy_v2.infrastructure.monitor_pool_repository import (
    MonitorPoolError, MonitorPoolRepository,
)
from backend.strategy_v2.application.eastmoney_deal_adapter import (
    EastMoneyDealMappingError, normalize_eastmoney_deals,
)
from backend.strategy_v2.infrastructure.external_broker_evidence_repository import (
    ExternalBrokerEvidenceError, ExternalBrokerEvidenceRepository,
)
from backend.strategy_v2.infrastructure.v1_eastmoney_deal_reader import (
    V1EastMoneyDealReadError, V1EastMoneyDealReader,
)
import hashlib
from datetime import timezone

bp=APIRouter(prefix="/api/v2/strategy",tags=["strategy-v2"])
_OPERATORS=(
 {"value":"AND","label":"并且 AND","min_args":2,"max_args":16,"group":"logic"},
 {"value":"OR","label":"或者 OR","min_args":2,"max_args":16,"group":"logic"},
 {"value":"NOT","label":"取反 NOT","min_args":1,"max_args":1,"group":"logic"},
 {"value":"IN","label":"属于 IN","min_args":2,"max_args":2,"group":"set"},
 {"value":"NOT_IN","label":"不属于 NOT IN","min_args":2,"max_args":2,"group":"set"},
 {"value":"EQ","label":"等于","min_args":2,"max_args":2,"group":"compare"},
 {"value":"NE","label":"不等于","min_args":2,"max_args":2,"group":"compare"},
 {"value":"GT","label":"大于","min_args":2,"max_args":2,"group":"compare"},
 {"value":"GTE","label":"大于等于","min_args":2,"max_args":2,"group":"compare"},
 {"value":"LT","label":"小于","min_args":2,"max_args":2,"group":"compare"},
 {"value":"LTE","label":"小于等于","min_args":2,"max_args":2,"group":"compare"},
 {"value":"BETWEEN","label":"区间 BETWEEN","min_args":3,"max_args":3,"group":"compare"},
)
def _repository() -> SQLiteStrategyRepository:
    return SQLiteStrategyRepository(os.getenv("STRATEGY_V2_DB_PATH","data_cache/strategy_v2.db"))
def _suite_repository() -> SQLiteSuiteRepository:
    return SQLiteSuiteRepository(os.getenv("STRATEGY_V2_DB_PATH", "data_cache/strategy_v2.db"))
def _validate(expression: Mapping[str,Any]) -> dict[str,Any]:
    return ExpressionTypeChecker(BUILTIN_NODE_REGISTRY).validate(expression).as_dict()

@bp.get("/nodes")
def list_nodes(
    category: Annotated[str | None, Query(max_length=64)] = None,
    q: Annotated[str | None, Query(max_length=128)] = None,
    timeframe: Annotated[str | None, Query(max_length=16)] = None,
    output_type: Annotated[str | None, Query(max_length=16)] = None,
    status: Annotated[str | None, Query(max_length=16)] = "published",
) -> dict[str, Any]:
    if output_type is not None and output_type not in {"boolean", "number", "integer", "string", "array", "object"}:
        raise HTTPException(422, "output_type 无效")
    if status is not None and status not in {"draft", "published", "deprecated"}:
        raise HTTPException(422, "status 无效")
    nodes = BUILTIN_NODE_REGISTRY.list_definitions(category)
    if q:
        needle = q.casefold()
        nodes = tuple(n for n in nodes if needle in n.node_id.casefold()
                      or needle in n.title.casefold() or needle in n.description.casefold()
                      or any(needle in tag.casefold() for tag in n.tags))
    if timeframe:
        nodes = tuple(n for n in nodes if timeframe in n.required_timeframes)
    if output_type:
        nodes = tuple(n for n in nodes if n.output_type == output_type)
    if status:
        nodes = tuple(n for n in nodes if n.status == status)
    return {"ok": True, "nodes": [
        {"node_id": n.node_id, "version": n.version, "title": n.title, "category": n.category,
         "description": n.description, "formula": n.formula, "tags": list(n.tags),
         "examples": list(n.examples), "status": n.status, "test_status": n.test_status,
         "parameter_schema": n.parameter_schema, "output_type": n.output_type,
         "required_timeframes": list(n.required_timeframes), "required_features": list(n.required_features),
         "feature_input_types": dict(n.feature_input_types), "input_units": dict(n.input_units),
         "output_unit": n.output_unit, "output_minimum": n.output_minimum,
         "output_maximum": n.output_maximum, "missing_policy": n.missing_policy,
         "quality_requirements": list(n.quality_requirements), "pure": n.pure,
         "warmup_bars": n.warmup_bars}
        for n in nodes]}
@bp.get("/features")
def list_features()->dict[str,Any]:
    return {"ok":True,"features":[{"key":key,"value_type":value.kind} for key,value in sorted(DEFAULT_FEATURE_TYPES.items())]}

@bp.get("/operators")
def list_operators()->dict[str,Any]: return {"ok":True,"operators":list(_OPERATORS)}
@bp.post("/expressions/validate")
def validate_expression(payload:dict[str,Any]=Body(...))->dict[str,Any]:
    expression=payload.get("expression")
    if not isinstance(expression,Mapping): raise HTTPException(422,"expression 必须是对象")
    return {"ok":True,"validation":_validate(expression)}
@bp.post("/assets",status_code=201)
def create_strategy_asset(payload:dict[str,Any]=Body(...))->dict[str,Any]:
    expression=payload.get("expression")
    if not isinstance(expression,Mapping): raise HTTPException(422,"expression 必须是对象")
    validation=_validate(expression)
    if not validation["valid"]: raise HTTPException(422,detail={"code":"EXPRESSION_INVALID","validation":validation})
    metadata=payload.get("metadata") or {}
    if not isinstance(metadata,Mapping):
      raise HTTPException(422,"metadata 必须是对象")
    if not isinstance(payload.get("name"),str) or not isinstance(payload.get("strategy_type"),str):
      raise HTTPException(422,"name 和 strategy_type 必须是字符串")
    try:
      repo=_repository()
      version=repo.create_asset(name=payload["name"],strategy_type=payload["strategy_type"],
        description=str(payload.get("description","")),expression=expression,validation=validation,
        metadata=metadata)
      return {"ok":True,"asset":repo.get_asset(version["asset_id"]),"version":version}
    except ValueError as exc: raise HTTPException(422,str(exc)) from exc
@bp.post("/assets/{asset_id}/versions",status_code=201)
def create_strategy_version(asset_id:str,payload:dict[str,Any]=Body(...))->dict[str,Any]:
    expression=payload.get("expression")
    if not isinstance(expression,Mapping): raise HTTPException(422,"expression 必须是对象")
    validation=_validate(expression)
    if not validation["valid"]: raise HTTPException(422,detail={"code":"EXPRESSION_INVALID","validation":validation})
    metadata=payload.get("metadata") or {}
    if not isinstance(metadata,Mapping):
        raise HTTPException(422,"metadata 必须是对象")
    try: return {"ok":True,"version":_repository().create_version(asset_id,expression=expression,
        validation=validation,metadata=metadata)}
    except StrategyNotFoundError as exc: raise HTTPException(404,str(exc)) from exc
    except StrategyConflictError as exc: raise HTTPException(409,str(exc)) from exc
@bp.get("/assets")
def list_strategy_assets(strategy_type: Annotated[str | None, Query()] = None, limit: Annotated[int, Query(ge=1, le=500)] = 100, offset: Annotated[int, Query(ge=0)] = 0) -> dict[str, Any]:
    if strategy_type is not None and strategy_type not in {"selection","buy","sell","risk"}:
        raise HTTPException(422,"strategy_type 必须是 selection/buy/sell/risk")
    return {"ok":True,"assets":_repository().list_assets(strategy_type=strategy_type,limit=limit,offset=offset)}

@bp.get("/assets/{asset_id}")
def get_strategy_asset(asset_id:str)->dict[str,Any]:
    try: return {"ok":True,"asset":_repository().get_asset(asset_id)}
    except StrategyNotFoundError as exc: raise HTTPException(404,str(exc)) from exc
@bp.get("/assets/{asset_id}/versions")
def list_strategy_versions(asset_id:str)->dict[str,Any]:
    try: return {"ok":True,"versions":_repository().list_versions(asset_id)}
    except StrategyNotFoundError as exc: raise HTTPException(404,str(exc)) from exc
def _dependency_difference(before: list[Any], after: list[Any]) -> list[Any]:
    before_map = {json.dumps(item, sort_keys=True, ensure_ascii=False): item for item in before}
    after_map = {json.dumps(item, sort_keys=True, ensure_ascii=False): item for item in after}
    return [before_map[key] for key in sorted(set(before_map) - set(after_map))]


def _diff_values(before: Any, after: Any, path: str = "$") -> list[dict[str, Any]]:
    if isinstance(before, Mapping) and isinstance(after, Mapping):
        changes = []
        for key in sorted(set(before) | set(after)):
            child = f"{path}.{key}"
            if key not in before:
                changes.append({"path": child, "change": "added", "before": None, "after": after[key]})
            elif key not in after:
                changes.append({"path": child, "change": "removed", "before": before[key], "after": None})
            else:
                changes.extend(_diff_values(before[key], after[key], child))
        return changes
    if isinstance(before, list) and isinstance(after, list):
        return [] if before == after else [{"path": path, "change": "changed", "before": before, "after": after}]
    return [] if before == after else [{"path": path, "change": "changed", "before": before, "after": after}]


@bp.get("/assets/{asset_id}/versions/{version}/diff")
def diff_strategy_versions(asset_id: str, version: int,
                           compare_to: Annotated[int, Query(ge=1)]) -> dict[str, Any]:
    try:
        repo = _repository()
        newer = repo.get_version(asset_id, version)
        older = repo.get_version(asset_id, compare_to)
    except StrategyNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    if version <= compare_to:
        raise HTTPException(422, "version 必须大于 compare_to")
    return {
        "ok": True, "asset_id": asset_id, "from_version": compare_to, "to_version": version,
        "from_hash": older["content_hash"], "to_hash": newer["content_hash"],
        "changes": _diff_values(older["expression"], newer["expression"]),
        "metadata_changes": _diff_values(older["metadata"], newer["metadata"]),
        "dependencies": {
            "added": {key: _dependency_difference(newer["dependencies"].get(key, []),
                                                  older["dependencies"].get(key, []))
                      for key in ("node_dependencies", "feature_dependencies", "required_timeframes")},
            "removed": {key: _dependency_difference(older["dependencies"].get(key, []),
                                                    newer["dependencies"].get(key, []))
                        for key in ("node_dependencies", "feature_dependencies", "required_timeframes")},
        },
    }


@bp.get("/assets/{asset_id}/dependency-graph")
def get_strategy_dependency_graph(asset_id: str, version: Annotated[int, Query(ge=1)]) -> dict[str, Any]:
    try:
        record = _repository().get_version(asset_id, version)
    except StrategyNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    root = f"strategy:{asset_id}@v{version}"
    nodes = [{"id": root, "kind": "strategy", "label": f"{asset_id} v{version}"}]
    edges = []
    dependencies = record["dependencies"]
    for field, kind in (("node_dependencies", "node"), ("feature_dependencies", "feature"),
                        ("required_timeframes", "timeframe")):
        for dependency in dependencies.get(field, []):
            if kind == "node" and isinstance(dependency, Mapping):
                label = f"{dependency.get('node_id')}@v{dependency.get('version')}"
            else:
                label = str(dependency)
            node_id = f"{kind}:{label}"
            nodes.append({"id": node_id, "kind": kind, "label": label})
            edges.append({"from": root, "to": node_id, "relation": "requires"})
    return {"ok": True, "asset_id": asset_id, "version": version,
            "content_hash": record["content_hash"], "nodes": nodes, "edges": edges}


@bp.get("/assets/{asset_id}/versions/{version}")
def get_strategy_version(asset_id:str,version:int)->dict[str,Any]:
    try: return {"ok":True,"version":_repository().get_version(asset_id,version)}
    except StrategyNotFoundError as exc: raise HTTPException(404,str(exc)) from exc


def _expression_diff(left: Any, right: Any, path: str = "$") -> list[dict[str, Any]]:
    changes: list[dict[str, Any]] = []
    if isinstance(left, Mapping) and isinstance(right, Mapping):
        for key in sorted(set(left) | set(right)):
            child = f"{path}.{key}"
            if key not in left:
                changes.append({"path": child, "kind": "added", "after": right[key]})
            elif key not in right:
                changes.append({"path": child, "kind": "removed", "before": left[key]})
            else:
                changes.extend(_expression_diff(left[key], right[key], child))
        return changes
    if isinstance(left, list) and isinstance(right, list):
        for index in range(max(len(left), len(right))):
            child = f"{path}[{index}]"
            if index >= len(left):
                changes.append({"path": child, "kind": "added", "after": right[index]})
            elif index >= len(right):
                changes.append({"path": child, "kind": "removed", "before": left[index]})
            else:
                changes.extend(_expression_diff(left[index], right[index], child))
        return changes
    if left != right:
        changes.append({"path": path, "kind": "changed", "before": left, "after": right})
    return changes


@bp.get("/assets/{asset_id}/versions/{left_version}/diff/{right_version}")
def compare_strategy_versions(asset_id: str, left_version: int, right_version: int) -> dict[str, Any]:
    try:
        left = _repository().get_version(asset_id, left_version)
        right = _repository().get_version(asset_id, right_version)
    except StrategyNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    return {
        "ok": True,
        "asset_id": asset_id,
        "left_version": left_version,
        "right_version": right_version,
        "same_content": left["content_hash"] == right["content_hash"],
        "changes": _expression_diff(
            {"expression": left["expression"], "metadata": left["metadata"], "dependencies": left["dependencies"]},
            {"expression": right["expression"], "metadata": right["metadata"], "dependencies": right["dependencies"]},
        ),
    }


@bp.get("/assets/{asset_id}/versions/{version}/dependencies")
def get_strategy_dependencies(asset_id: str, version: int) -> dict[str, Any]:
    try:
        record = _repository().get_version(asset_id, version)
    except StrategyNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    dependencies = record["dependencies"]
    nodes = dependencies.get("node_dependencies", [])
    features = dependencies.get("feature_dependencies", [])
    timeframes = sorted(set(dependencies.get("required_timeframes", []))
                       | set(dependencies.get("contract_dependencies", {}).get("required_timeframes", [])))
    contract_dependencies = dependencies.get("contract_dependencies", {})
    return {
        "ok": True,
        "asset_id": asset_id,
        "version": version,
        "content_hash": record["content_hash"],
        "graph": {
            "strategy": {"asset_id": asset_id, "version": version},
            "nodes": nodes,
            "features": sorted(set(features) | set(contract_dependencies.get("required_features", []))),
            "timeframes": timeframes,
            "required_state_fields": contract_dependencies.get("required_state_fields", []),
            "warmup_bars": dependencies.get("warmup_bars", 0),
        },
    }


@bp.get("/suites")
def list_strategy_suites(limit: Annotated[int, Query(ge=1, le=500)] = 100) -> dict[str, Any]:
    return {"ok": True, "suites": _suite_repository().list_suites(limit)}


@bp.post("/suites", status_code=201)
def create_strategy_suite(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    bindings = payload.get("bindings")
    if not isinstance(bindings, Mapping):
        raise HTTPException(422, "bindings 必须是包含四类精确版本的对象")
    name = payload.get("name")
    if not isinstance(name, str) or not name.strip():
        raise HTTPException(422, "套装名称不能为空")
    try:
        suite = _suite_repository().create_suite(name, bindings)
        return {"ok": True, "suite": suite}
    except (ValueError, StrategyNotFoundError) as exc:
        raise HTTPException(422, str(exc)) from exc


@bp.post("/suites/{suite_id}/versions", status_code=201)
def create_strategy_suite_version(suite_id: str, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    bindings = payload.get("bindings")
    if not isinstance(bindings, Mapping):
        raise HTTPException(422, "bindings 必须是对象")
    try:
        return {"ok": True, "suite": _suite_repository().create_version(suite_id, bindings)}
    except StrategyConflictError as exc:
        raise HTTPException(409, str(exc)) from exc
    except (ValueError, SuiteRepositoryError, StrategyNotFoundError) as exc:
        raise HTTPException(422, str(exc)) from exc


@bp.get("/suites/{suite_id}/versions/{version}")
def get_strategy_suite_version(suite_id: str, version: int) -> dict[str, Any]:
    try:
        return {"ok": True, "suite": _suite_repository().get_version(suite_id, version)}
    except SuiteRepositoryError as exc:
        raise HTTPException(404, str(exc)) from exc


@bp.post("/suites/{suite_id}/versions/{version}/risk-review")
def review_strategy_suite(suite_id: str, version: int,
                          payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    report_repository = BacktestReportRepository(os.getenv("STRATEGY_V2_DB_PATH", "data_cache/strategy_v2.db"))
    service = RiskReviewService(_suite_repository(), report_repository.get_report)
    try:
        report = service.review(suite_id, version,
                                backtest_report_id=payload.get("backtest_report_id"))
        return {"ok": True, "report": report}
    except SuiteRepositoryError as exc:
        raise HTTPException(404, str(exc)) from exc


@bp.post("/suites/{suite_id}/versions/{version}/approve")
def approve_strategy_suite(suite_id: str, version: int,
                           payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    report_id, actor = payload.get("report_id"), payload.get("actor")
    if not isinstance(report_id, str) or not report_id.strip():
        raise HTTPException(422, "report_id 必填")
    if not isinstance(actor, str) or not actor.strip():
        raise HTTPException(422, "actor 必须是实际审批人标识")
    try:
        approval = _suite_repository().approve(suite_id, version, report_id, actor)
        return {"ok": True, "approval": approval}
    except SuiteApprovalError as exc:
        raise HTTPException(409, str(exc)) from exc


@bp.post("/suites/{suite_id}/versions/{version}/snapshots")
def create_strategy_suite_snapshot(suite_id: str, version: int,
                                   payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    try:
        snapshot = _suite_repository().create_snapshot(
            suite_id, version, str(payload.get("approval_id", "")))
        return {"ok": True, "snapshot": snapshot}
    except SuiteApprovalError as exc:
        raise HTTPException(409, str(exc)) from exc


@bp.get("/suite-snapshots/{snapshot_id}")
def get_strategy_suite_snapshot(snapshot_id: str) -> dict[str, Any]:
    try:
        return {"ok": True, "snapshot": _suite_repository().get_snapshot(snapshot_id)}
    except SuiteRepositoryError as exc:
        raise HTTPException(404, str(exc)) from exc


@bp.get("/suites/{suite_id}/events")
def list_strategy_suite_events(suite_id: str) -> dict[str, Any]:
    return {"ok": True, "events": _suite_repository().list_events(suite_id)}


def _backtest_runs() -> BacktestRunRepository:
    return BacktestRunRepository(os.getenv("STRATEGY_V2_DB_PATH", "data_cache/strategy_v2.db"))


def _backtest_jobs() -> BacktestJobRepository:
    return BacktestJobRepository(os.getenv("STRATEGY_V2_DB_PATH", "data_cache/strategy_v2.db"))


@bp.post("/backtests/jobs", status_code=202)
def enqueue_strategy_backtest(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """Durably enqueue an approved-snapshot or research-snapshot backtest."""
    required = ("code", "timeframe", "start", "end", "account_name",
                "starting_cash", "idempotency_key")
    missing = [key for key in required if payload.get(key) is None]
    has_snapshot = payload.get("snapshot_id") is not None
    has_suite = payload.get("suite_id") is not None or payload.get("suite_version") is not None
    if not has_snapshot and not (
        payload.get("suite_id") is not None and payload.get("suite_version") is not None
    ):
        missing.append("snapshot_id or suite_id+suite_version")
    if has_snapshot and has_suite:
        raise HTTPException(422, detail={
            "code": "BACKTEST_SNAPSHOT_AMBIGUOUS",
            "message": "snapshot_id 与 suite_id/suite_version 只能选择一种方式",
        })
    if missing:
        raise HTTPException(422, detail={"code": "BACKTEST_JOB_REQUEST_INCOMPLETE", "missing": missing})
    forbidden = sorted(set(payload) & {
        "contexts", "features", "future_bars", "future_bars_by_timestamp",
    })
    if forbidden:
        raise HTTPException(422, detail={
            "code": "CLIENT_MARKET_DATA_FORBIDDEN",
            "message": "行情、特征和未来成交 Bar 必须由服务端生成",
            "fields": forbidden,
        })
    if not isinstance(payload.get("idempotency_key"), str) or not payload["idempotency_key"].strip():
        raise HTTPException(422, "idempotency_key 必须是非空字符串")

    def parse_job_datetime(value: Any, field: str) -> datetime:
        if isinstance(value, datetime):
            parsed = value
        elif isinstance(value, str):
            try:
                parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            except ValueError as exc:
                raise ValueError(f"{field} 时间格式无效") from exc
        else:
            raise ValueError(f"{field} 必须是 ISO-8601 时间")
        if parsed.tzinfo is None:
            raise ValueError(f"{field} 必须包含时区")
        return parsed

    try:
        suites = _suite_repository()
        if has_snapshot:
            snapshot_id = str(payload["snapshot_id"]).strip()
            snapshot = suites.get_snapshot(snapshot_id)
        else:
            suite_id = str(payload["suite_id"]).strip()
            suite_version = payload["suite_version"]
            if not suite_id:
                raise ValueError("suite_id 不能为空")
            if not isinstance(suite_version, int) or isinstance(suite_version, bool) or suite_version < 1:
                raise ValueError("suite_version 必须是正整数")
            # This repository operation is idempotent for an immutable suite
            # version. If the API process crashes after freezing the research
            # snapshot but before inserting the job, a retry reuses this ID.
            snapshot = suites.create_research_snapshot(suite_id, suite_version)
            snapshot_id = snapshot["snapshot_id"]
        BacktestRunService._validate_snapshot(snapshot)
        start = parse_job_datetime(payload["start"], "start")
        end = parse_job_datetime(payload["end"], "end")
        if start >= end:
            raise ValueError("回测开始时间必须早于结束时间")
        window_type = str(payload.get("window_type", "in_sample"))
        out_of_sample_start = (
            parse_job_datetime(payload["out_of_sample_start"], "out_of_sample_start")
            if payload.get("out_of_sample_start") is not None else None
        )
        if window_type == "out_of_sample":
            if out_of_sample_start is None or start < out_of_sample_start:
                raise ValueError("样本外回测必须提供有效的 out_of_sample_start")
        elif window_type != "in_sample" or out_of_sample_start is not None:
            raise ValueError("window_type 或 out_of_sample_start 无效")
        normalized = {
            "snapshot_id": snapshot_id,
            "code": str(payload["code"]).strip(),
            "timeframe": str(payload["timeframe"]),
            "start": start.isoformat(),
            "end": end.isoformat(),
            "account_name": str(payload["account_name"]).strip(),
            "starting_cash": payload["starting_cash"],
            "window_type": window_type,
            "out_of_sample_start": out_of_sample_start.isoformat() if out_of_sample_start else None,
            "participation_rate": payload.get("participation_rate", 0.05),
            "slippage_bps": payload.get("slippage_bps", 5.0),
            "fee_rate": payload.get("fee_rate", 0.0005),
            "index_code": (
                str(payload["index_code"]).strip()
                if payload.get("index_code") is not None else None
            ),
        }
        if not normalized["code"] or not normalized["account_name"]:
            raise ValueError("code 和 account_name 不能为空")
        job = _backtest_jobs().create_job(
            payload=normalized,
            idempotency_key=payload["idempotency_key"].strip(),
        )
        return {
            "ok": True, "job": job,
            "job_id": job["job_id"], "run_id": job["run_id"],
            "status": job["status"],
        }
    except BacktestJobConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except (ValueError, TypeError, SuiteRepositoryError, FileNotFoundError) as exc:
        raise HTTPException(422, str(exc)) from exc

@bp.get("/backtests/jobs/{job_id}")
def get_strategy_backtest_job(job_id: str) -> dict[str, Any]:
    try:
        return {"ok": True, "job": _backtest_jobs().get_job(job_id)}
    except BacktestJobError as exc:
        raise HTTPException(404, str(exc)) from exc


@bp.get("/backtests/jobs/{job_id}/events")
def list_strategy_backtest_job_events(job_id: str) -> dict[str, Any]:
    try:
        repository = _backtest_jobs()
        repository.get_job(job_id)
        return {"ok": True, "events": repository.list_events(job_id)}
    except BacktestJobError as exc:
        raise HTTPException(404, str(exc)) from exc


@bp.post("/backtests/runs")
def start_strategy_backtest(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """Start a server-built historical run; callers cannot inject contexts or features."""
    required = ("code", "timeframe", "start", "end", "account_name", "starting_cash")
    missing = [key for key in required if payload.get(key) is None]
    has_snapshot = payload.get("snapshot_id") is not None
    has_suite = payload.get("suite_id") is not None or payload.get("suite_version") is not None
    if not has_snapshot and not (payload.get("suite_id") is not None and payload.get("suite_version") is not None):
        missing.append("snapshot_id or suite_id+suite_version")
    if has_snapshot and has_suite:
        raise HTTPException(422, detail={
            "code": "BACKTEST_SNAPSHOT_AMBIGUOUS",
            "message": "snapshot_id 与 suite_id/suite_version 只能选择一种方式",
        })
    if missing:
        raise HTTPException(422, detail={"code": "BACKTEST_REQUEST_INCOMPLETE", "missing": missing})
    forbidden = sorted(set(payload) & {"contexts", "features", "future_bars", "future_bars_by_timestamp"})
    if forbidden:
        raise HTTPException(422, detail={
            "code": "CLIENT_MARKET_DATA_FORBIDDEN",
            "message": "历史行情、特征和未来成交 Bar 必须由服务端只读数据适配器生成",
            "fields": forbidden,
        })

    def parse_datetime(value: Any, field: str) -> datetime:
        if isinstance(value, datetime):
            parsed = value
        elif isinstance(value, str):
            try:
                parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            except ValueError as exc:
                raise ValueError(f"{field} 时间格式无效") from exc
        else:
            raise ValueError(f"{field} 必须是 ISO-8601 时间")
        if parsed.tzinfo is None:
            raise ValueError(f"{field} 必须包含时区")
        return parsed

    try:
        service = BacktestRunService(
            strategy_database_path=os.getenv("STRATEGY_V2_DB_PATH", "data_cache/strategy_v2.db"),
            market_database_path=os.getenv("V1_MARKET_DB_PATH", "data_cache/store.db"),
        )
        result = service.run(
            run_id=payload.get("run_id"),
            snapshot_id=str(payload["snapshot_id"]) if payload.get("snapshot_id") is not None else None,
            suite_id=str(payload["suite_id"]) if payload.get("suite_id") is not None else None,
            suite_version=payload.get("suite_version"),
            code=str(payload["code"]),
            timeframe=str(payload["timeframe"]),
            start=parse_datetime(payload["start"], "start"),
            end=parse_datetime(payload["end"], "end"),
            account_name=str(payload["account_name"]),
            starting_cash=payload["starting_cash"],
            window_type=str(payload.get("window_type", "in_sample")),
            out_of_sample_start=(
                parse_datetime(payload["out_of_sample_start"], "out_of_sample_start")
                if payload.get("out_of_sample_start") is not None else None
            ),
            participation_rate=payload.get("participation_rate", 0.05),
            slippage_bps=payload.get("slippage_bps", 5.0),
            fee_rate=payload.get("fee_rate", 0.0005),
            index_code=(
                str(payload["index_code"]).strip()
                if payload.get("index_code") is not None else None
            ),
        )
        return {"ok": True, **result}
    except BacktestRunConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except AccountError as exc:
        raise HTTPException(409, str(exc)) from exc
    except (ValueError, TypeError, SuiteRepositoryError, FileNotFoundError) as exc:
        raise HTTPException(422, str(exc)) from exc


@bp.get("/backtests/runs")
def list_strategy_backtest_runs(
    snapshot_id: Annotated[str, Query(min_length=1, max_length=128)],
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> dict[str, Any]:
    return {"ok": True, "runs": _backtest_runs().list_runs(snapshot_id, limit)}


@bp.get("/backtests/runs/{run_id}")
def get_strategy_backtest_run(run_id: str) -> dict[str, Any]:
    try:
        return {"ok": True, "run": _backtest_runs().get_run(run_id)}
    except BacktestRunError as exc:
        raise HTTPException(404, str(exc)) from exc


@bp.get("/backtests/runs/{run_id}/decision-evidence")
def list_strategy_backtest_decision_evidence(
    run_id: str,
    include_payload: Annotated[bool, Query()] = False,
    limit: Annotated[int, Query(ge=1, le=10000)] = 2000,
) -> dict[str, Any]:
    """Inspect hash-verified per-Bar evidence; payload inclusion is explicit."""
    try:
        repository = _backtest_runs()
        repository.get_run(run_id)
        evidence = repository.list_decision_evidence(run_id)
        selected = evidence[-limit:]
        if not include_payload:
            selected = [
                {key: value for key, value in item.items()
                 if key not in {"payload", "payload_json"}}
                for item in selected
            ]
        return {
            "ok": True, "run_id": run_id,
            "total": len(evidence), "returned": len(selected),
            "include_payload": include_payload, "evidence": selected,
        }
    except BacktestRunError as exc:
        raise HTTPException(404, str(exc)) from exc


@bp.get("/backtests/runs/{run_id}/events")
def list_strategy_backtest_run_events(run_id: str) -> dict[str, Any]:
    try:
        repository = _backtest_runs()
        repository.get_run(run_id)
        return {"ok": True, "events": repository.list_events(run_id)}
    except BacktestRunError as exc:
        raise HTTPException(404, str(exc)) from exc


@bp.get("/backtests/runs/{run_id}/timeline")
def get_strategy_backtest_run_timeline(run_id: str) -> dict[str, Any]:
    """Merge immutable decision/run events and account ledger events without conflating clocks."""
    try:
        run = _backtest_runs().get_run(run_id)
        events: list[dict[str, Any]] = []
        for item in _backtest_runs().list_events(run_id):
            payload = item.get("payload") if isinstance(item.get("payload"), Mapping) else {}
            event_type = str(item.get("event_type") or "UNKNOWN")
            market_at = payload.get("bar_timestamp")
            if event_type in {
                "DECISION_EVIDENCE_RECORDED", "DECISION_EVALUATED",
                "MONITOR_POOL_MEMBERSHIP_OBSERVED", "BUY_BLOCKED",
            } and market_at:
                event_at, time_kind = market_at, "market_bar"
            else:
                event_at, time_kind = item.get("created_at"), "recorded_at"
            events.append({
                "event_id": item.get("event_id"), "source": "run",
                "event_type": event_type, "event_at": event_at,
                "event_time_kind": time_kind, "recorded_at": item.get("created_at"),
                "run_id": run_id, "snapshot_id": run.get("snapshot_id"),
                "payload": dict(payload),
            })
        if run.get("account_id"):
            for item in _paper_accounts().list_account_events(run["account_id"], run_id=run_id):
                payload = item.get("payload") if isinstance(item.get("payload"), Mapping) else {}
                event_type = str(item.get("event_type") or "UNKNOWN")
                if event_type == "FILL_RECORDED":
                    event_at, time_kind = payload.get("fill_timestamp") or item.get("created_at"), "market_fill"
                elif event_type == "ORDER_BAR_PROCESSED":
                    event_at, time_kind = payload.get("bar_timestamp") or item.get("created_at"), "market_bar"
                elif event_type == "ORDER_SUBMITTED":
                    event_at, time_kind = item.get("created_at"), "order_submitted_at"
                elif event_type == "ORDER_CANCELLED":
                    event_at, time_kind = item.get("created_at"), "cancelled_at"
                elif event_type == "ORDER_EXPIRED":
                    event_at, time_kind = item.get("created_at"), "expired_at"
                else:
                    event_at, time_kind = item.get("created_at"), "recorded_at"
                events.append({
                    "event_id": item.get("event_id"), "source": "paper_ledger",
                    "event_type": event_type, "event_at": event_at,
                    "event_time_kind": time_kind, "recorded_at": item.get("created_at"),
                    "signal_at": payload.get("signal_timestamp"),
                    "run_id": run_id, "snapshot_id": item.get("snapshot_id") or run.get("snapshot_id"),
                    "order_id": payload.get("order_id") or item.get("reference_id"),
                    "symbol": item.get("symbol") or payload.get("symbol"),
                    "side": item.get("side") or payload.get("side"),
                    "payload": dict(payload),
                })

        def sort_key(item: Mapping[str, Any]) -> tuple[datetime, str]:
            raw = str(item.get("event_at") or item.get("recorded_at") or "")
            try:
                stamp = datetime.fromisoformat(raw.replace("Z", "+00:00"))
                if stamp.tzinfo is None:
                    stamp = stamp.replace(tzinfo=timezone.utc)
                stamp = stamp.astimezone(timezone.utc)
            except (TypeError, ValueError):
                stamp = datetime.min.replace(tzinfo=timezone.utc)
            return stamp, str(item.get("event_id") or "")

        events.sort(key=sort_key)
        return {
            "ok": True, "run_id": run_id, "snapshot_id": run.get("snapshot_id"),
            "account_id": run.get("account_id"), "events": events,
            "time_semantics": {
                "market_bar": "策略决策/Bar 推进使用的行情时间",
                "market_fill": "成交所属的可执行 Bar 时间",
                "recorded_at": "事件写入持久化账本的服务器时间",
                "order_submitted_at": "订单成功写入账本的服务器时间",
                "cancelled_at": "撤单状态成功写入账本的服务器时间",
                "expired_at": "过期状态成功写入账本的服务器时间",
            },
        }
    except (BacktestRunError, AccountError) as exc:
        raise HTTPException(404, str(exc)) from exc



def _replay_ema(values: list[float], period: int) -> list[float]:
    if not values:
        return []
    alpha = 2.0 / (period + 1.0)
    output = [values[0]]
    for value in values[1:]:
        output.append(alpha * value + (1.0 - alpha) * output[-1])
    return output


def _replay_indicators(
    highs: list[float], lows: list[float], closes: list[float],
) -> dict[str, list[float | None]]:
    """Calculate chart indicators from this run's persisted close-bar sequence."""
    def moving_average(period: int) -> list[float | None]:
        return [
            None if index + 1 < period else sum(closes[index + 1 - period:index + 1]) / period
            for index in range(len(closes))
        ]

    ema12, ema26 = _replay_ema(closes, 12), _replay_ema(closes, 26)
    dif = [left - right for left, right in zip(ema12, ema26)]
    dea = _replay_ema(dif, 9)
    hist = [(left - right) * 2.0 for left, right in zip(dif, dea)]
    k_values: list[float] = []
    d_values: list[float] = []
    k, d = 50.0, 50.0
    for index, close in enumerate(closes):
        start = max(0, index - 8)
        highest, lowest = max(highs[start:index + 1]), min(lows[start:index + 1])
        rsv = 50.0 if highest == lowest else (close - lowest) / (highest - lowest) * 100.0
        k = (2.0 * k + rsv) / 3.0
        d = (2.0 * d + k) / 3.0
        k_values.append(k)
        d_values.append(d)
    gains = [0.0]
    losses = [0.0]
    for previous, current in zip(closes, closes[1:]):
        delta = current - previous
        gains.append(max(delta, 0.0))
        losses.append(max(-delta, 0.0))
    rsi: list[float | None] = []
    for index in range(len(closes)):
        start = max(1, index - 13)
        gain = sum(gains[start:index + 1])
        loss = sum(losses[start:index + 1])
        count = max(1, index - start + 1)
        avg_gain, avg_loss = gain / count, loss / count
        rsi.append(None if index < 14 else (100.0 if avg_loss == 0 else 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)))
    return {
        "ma5": moving_average(5), "ma10": moving_average(10), "ma20": moving_average(20),
        "dif": dif, "dea": dea, "hist": hist,
        "kdj_k": k_values, "kdj_d": d_values,
        "kdj_j": [3.0 * kv - 2.0 * dv for kv, dv in zip(k_values, d_values)],
        "rsi": rsi,
    }


@bp.get("/backtests/runs/{run_id}/replay-kline")
def get_strategy_backtest_run_replay_kline(
    run_id: str,
    code: Annotated[str, Query(min_length=6, max_length=6)],
    start_at: Annotated[datetime, Query()],
    end_at: Annotated[datetime, Query()],
) -> dict[str, Any]:
    """Return only hash-verified OHLCV bars and FIFO markers persisted for this exact run."""
    if not code.isdigit():
        raise HTTPException(422, "code 必须是六位数字转债代码")
    if start_at.tzinfo is None or end_at.tzinfo is None or start_at >= end_at:
        raise HTTPException(422, "start_at/end_at 必须是有效且带时区的时间范围")
    if (end_at - start_at).total_seconds() > 31 * 24 * 3600:
        raise HTTPException(422, "单次运行回放时间范围不能超过31天")
    try:
        run = _backtest_runs().get_run(run_id)
        if run.get("status") not in {"completed", "blocked"} or not run.get("report_id"):
            raise HTTPException(409, "回测运行尚未完成或没有正式报告，不能回放")
        report = BacktestReportRepository(
            os.getenv("STRATEGY_V2_DB_PATH", "data_cache/strategy_v2.db")
        ).get_report(run["report_id"])
        if (
            report is None or report.get("run_id") != run_id
            or report.get("snapshot_id") != run.get("snapshot_id")
        ):
            raise HTTPException(409, "回测报告与运行实例/快照绑定不一致")
        evidence = _backtest_runs().list_decision_evidence(run_id)
        manifest = report.get("market_bar_manifest")
        if not isinstance(manifest, Mapping) or manifest.get("complete") is not True:
            raise HTTPException(409, "该运行没有完整、可验证的运行内行情 Bar manifest")
        if (
            manifest.get("expected_bar_count") != len(evidence)
            or manifest.get("bar_count") != len(evidence)
        ):
            raise HTTPException(409, "行情 Bar manifest 与逐 Bar 证据数量不一致")
        timeframe = str((report.get("trade_reconstruction") or {}).get("timeframe") or "")
        bars: list[dict[str, Any]] = []
        for record in evidence:
            if record.get("symbol") != code or record.get("timeframe") != timeframe:
                continue
            payload = record.get("payload")
            if (
                not isinstance(payload, Mapping)
                or record.get("run_id") != run_id
                or record.get("snapshot_id") != run.get("snapshot_id")
                or payload.get("run_id") != run_id
                or payload.get("snapshot_id") != run.get("snapshot_id")
                or payload.get("symbol") != code
                or payload.get("timeframe") != timeframe
                or payload.get("closed_bar") is not True
                or payload.get("as_of") != record.get("bar_timestamp")
                or payload.get("bar_timestamp") != record.get("bar_timestamp")
            ):
                raise HTTPException(409, "运行内逐 Bar 证据的 run/snapshot/标的/时间身份不一致")
            market = payload.get("market_bar")
            if (
                not isinstance(market, Mapping)
                or market.get("complete") is not True
                or market.get("timestamp") != record.get("bar_timestamp")
                or market.get("timeframe") != timeframe
            ):
                raise HTTPException(409, "该运行的标的行情 Bar 存在缺失、未收盘或时间身份不一致")
            stamp = datetime.fromisoformat(str(market.get("timestamp") or "").replace("Z", "+00:00"))
            if stamp.tzinfo is None:
                raise HTTPException(409, "运行内行情 Bar 时间戳缺少时区")
            # Normalize to UTC before sorting, de-duplicating, comparing windows,
            # and joining MFE/MAE markers. ISO strings with different offsets are
            # not chronologically sortable as plain strings.
            stamp = stamp.astimezone(timezone.utc)
            ohlcv = market.get("ohlcv")
            if not isinstance(ohlcv, Mapping):
                raise HTTPException(409, "运行内行情 Bar 缺少 OHLCV")
            values = [ohlcv.get(key) for key in ("open", "high", "low", "close", "volume")]
            if any(not isinstance(value, (int, float)) or isinstance(value, bool)
                   or not math.isfinite(float(value)) for value in values):
                raise HTTPException(409, "运行内行情 Bar 含有无效 OHLCV 数值")
            open_price, high_price, low_price, close_price, volume = map(float, values)
            if (
                min(open_price, high_price, low_price, close_price) <= 0
                or volume < 0
                or high_price < max(open_price, close_price, low_price)
                or low_price > min(open_price, close_price, high_price)
            ):
                raise HTTPException(409, "运行内行情 Bar 的 OHLC 关系或成交量不合法")
            bars.append({
                "timestamp": stamp.isoformat(),
                "open": open_price, "high": high_price,
                "low": low_price, "close": close_price, "volume": volume,
            })
        bars.sort(key=lambda item: datetime.fromisoformat(item["timestamp"]))
        bar_instants = [datetime.fromisoformat(item["timestamp"]) for item in bars]
        if len(set(bar_instants)) != len(bar_instants):
            raise HTTPException(409, "运行内行情 Bar 存在重复时间点")
        start_utc = start_at.astimezone(timezone.utc)
        end_utc = end_at.astimezone(timezone.utc)
        window_bars = [
            item for item in bars
            if start_utc <= datetime.fromisoformat(item["timestamp"]) <= end_utc
        ]
        if not window_bars:
            raise HTTPException(404, "该回测运行没有此标的在指定区间内的持久化行情 Bar；不会回退到实时行情")
        warmup_bars = [
            item for item in bars
            if datetime.fromisoformat(item["timestamp"]) < start_utc
        ][-26:]
        bars = warmup_bars + window_bars
        if len(bars) > 2000:
            raise HTTPException(422, "回放区间超过2000根 Bar，请缩小时间范围")
        reconstruction = report.get("trade_reconstruction") or {}
        trades = []
        marks = []
        bars_by_stamp = {item["timestamp"]: item for item in bars}
        for trade in reconstruction.get("closed_trade_lots", []):
            if not isinstance(trade, Mapping) or str(trade.get("code") or "") != code:
                continue
            entry_at, exit_at = str(trade.get("entry_at") or ""), str(trade.get("exit_at") or "")
            if not entry_at or not exit_at:
                continue
            entry_stamp = datetime.fromisoformat(entry_at.replace("Z", "+00:00"))
            exit_stamp = datetime.fromisoformat(exit_at.replace("Z", "+00:00"))
            if entry_stamp.tzinfo is None or exit_stamp.tzinfo is None:
                raise HTTPException(409, "FIFO 交易回合时间戳缺少时区")
            entry_stamp = entry_stamp.astimezone(timezone.utc)
            exit_stamp = exit_stamp.astimezone(timezone.utc)
            if entry_stamp > end_utc or exit_stamp < start_utc:
                continue
            entry_price = float(trade.get("entry_price") or 0)
            exit_price = float(trade.get("exit_price") or 0)
            trade_ret = float(trade.get("ret") or 0)
            if any(not math.isfinite(value) for value in (entry_price, exit_price, trade_ret)) or min(entry_price, exit_price) <= 0:
                raise HTTPException(409, "FIFO 交易回合包含无效价格或收益率")
            trades.append({
                "entry_time": entry_stamp.isoformat(), "exit_time": exit_stamp.isoformat(),
                "entry_price": entry_price, "exit_price": exit_price, "ret": trade_ret,
            })
            for field, kind, key in (
                ("mfe_at", "mfe_peak", "high"), ("mae_at", "mae_trough", "low"),
            ):
                stamp = str(trade.get(field) or "")
                bar = bars_by_stamp.get(stamp)
                if bar is None:
                    # ISO offsets may differ while denoting the same instant.
                    try:
                        target = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
                        bar = next((item for item in bars if datetime.fromisoformat(
                            item["timestamp"].replace("Z", "+00:00")) == target), None)
                    except ValueError:
                        bar = None
                if bar is not None:
                    marks.append({
                        "time": bar["timestamp"], "price": bar[key], "kind": kind,
                        "text": f"{'MFE' if kind == 'mfe_peak' else 'MAE'} {float(trade.get('max_favorable_excursion_pct' if kind == 'mfe_peak' else 'max_adverse_excursion_pct') or 0) * 100:.2f}%",
                    })
        opens = [item["open"] for item in bars]
        highs = [item["high"] for item in bars]
        lows = [item["low"] for item in bars]
        closes = [item["close"] for item in bars]
        return {
            "ok": True, "run_id": run_id, "code": code,
            "day": start_at.date().isoformat(), "timeframe": timeframe,
            "fill_count": sum(1 for item in report.get("fills", []) if isinstance(item, Mapping) and str(item.get("symbol") or "") == code),
            "times": [item["timestamp"] for item in bars],
            "ohlc": [[item["open"], item["close"], item["low"], item["high"]] for item in bars],
            "volume": [item["volume"] for item in bars],
            "indicators": _replay_indicators(highs, lows, closes),
            "trades": trades, "marks": marks,
            "provenance": {
                "source": "v2_persisted_run_decision_evidence",
                "run_id": run_id, "snapshot_id": run.get("snapshot_id"),
                "evidence_count": len(evidence), "returned_bar_count": len(bars), "warmup_bar_count": len(warmup_bars),
                "market_bar_manifest_hash": manifest.get("sha256") or manifest.get("manifest_hash"),
            },
        }
    except HTTPException:
        raise
    except BacktestRunError as exc:
        raise HTTPException(404, str(exc)) from exc
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise HTTPException(409, "运行内行情/成交证据无法构成安全回放") from exc


@bp.post("/backtests/runs/{run_id}/review")
def create_strategy_backtest_review(run_id: str) -> dict[str, Any]:
    """Generate a V2-native review from immutable decision, trade and ledger evidence."""
    try:
        run = _backtest_runs().get_run(run_id)
        if run.get("status") not in {"completed", "blocked"} or not run.get("report_id"):
            raise HTTPException(409, "回测尚未完成或没有可复盘的正式回测报告")
        backtest = BacktestReportRepository(
            os.getenv("STRATEGY_V2_DB_PATH", "data_cache/strategy_v2.db")
        ).get_report(run["report_id"])
        if backtest is None:
            raise HTTPException(409, "回测运行引用的报告不存在")
        if backtest.get("run_id") != run_id or backtest.get("snapshot_id") != run.get("snapshot_id"):
            raise HTTPException(409, "回测报告与运行快照绑定不一致")
        evidence = _backtest_runs().list_decision_evidence(run_id)
        report_evidence_manifest = backtest.get("decision_evidence_manifest")
        actual_evidence_manifest = [
            {
                "evidence_id": item.get("evidence_id"),
                "symbol": item.get("symbol"),
                "timeframe": item.get("timeframe"),
                "bar_timestamp": item.get("bar_timestamp"),
                "payload_hash": item.get("payload_hash"),
            }
            for item in evidence
        ]
        if report_evidence_manifest != actual_evidence_manifest:
            raise NativeReviewUnavailable("原始回测报告决策证据 manifest 与持久化逐 Bar 证据不一致")
        # Cross-check the immutable report fill stream against the account ledger
        # and the fills embedded in each persisted decision record.
        report_fills = backtest.get("fills")
        if not isinstance(report_fills, list):
            raise NativeReviewUnavailable("原始回测报告缺少逐笔成交明细")
        persisted_fills = (
            _paper_accounts().list_account_fills(run["account_id"], run_id=run_id)
            if run.get("account_id") else []
        )
        persisted_orders = (
            _paper_accounts().list_account_orders(run["account_id"], run_id=run_id)
            if run.get("account_id") else []
        )
        if backtest.get("orders") != persisted_orders:
            raise NativeReviewUnavailable("回测报告委托明细与持久化账户委托账本不一致")

        def fill_projection(item: Mapping[str, Any]) -> dict[str, Any]:
            return {
                key: item.get(key) for key in (
                    "fill_id", "order_id", "symbol", "side", "timestamp",
                    "quantity", "price", "fee", "run_id", "snapshot_id",
                    "execution_sequence",
                )
            }

        report_fill_map = {str(item.get("fill_id")): fill_projection(item)
                           for item in report_fills if isinstance(item, Mapping)}
        persisted_fill_map = {str(item.get("fill_id")): fill_projection(item)
                              for item in persisted_fills}
        if len(report_fill_map) != len(report_fills) or report_fill_map != persisted_fill_map:
            raise NativeReviewUnavailable("回测报告成交明细与持久化账户成交账本不一致")
        report_orders = backtest.get("orders")
        if not isinstance(report_orders, list):
            raise NativeReviewUnavailable("原始回测报告缺少委托明细")
        order_sides = {
            str(item.get("order_id")): item.get("side")
            for item in report_orders if isinstance(item, Mapping)
        }
        evidence_fill_map: dict[str, dict[str, Any]] = {}
        for record in evidence:
            payload = record.get("payload") if isinstance(record.get("payload"), Mapping) else {}
            fills = payload.get("fills", [])
            if not isinstance(fills, list):
                raise NativeReviewUnavailable("逐 Bar 决策证据 fills 必须是列表")
            for item in fills:
                if not isinstance(item, Mapping):
                    raise NativeReviewUnavailable("逐 Bar 决策证据包含非法成交对象")
                fill_id = str(item.get("fill_id") or "")
                if not fill_id or fill_id in evidence_fill_map:
                    raise NativeReviewUnavailable("逐 Bar 决策证据成交 fill_id 缺失或重复")
                evidence_fill_map[fill_id] = {
                    "fill_id": fill_id,
                    "order_id": item.get("order_id"),
                    "symbol": record.get("symbol"),
                    "side": order_sides.get(str(item.get("order_id") or "")),
                    "timestamp": item.get("timestamp"),
                    "quantity": item.get("quantity"),
                    "price": item.get("price"),
                    "fee": item.get("fee"),
                    "run_id": run_id,
                    "snapshot_id": run["snapshot_id"],
                    "execution_sequence": None,
                }
        if set(evidence_fill_map) != set(report_fill_map):
            raise NativeReviewUnavailable("决策证据成交集合与原始回测报告成交集合不一致")
        for fill_id, projected in evidence_fill_map.items():
            expected = report_fill_map[fill_id]
            for key in ("fill_id", "order_id", "symbol", "side", "timestamp", "quantity", "price", "fee"):
                if projected.get(key) != expected.get(key):
                    raise NativeReviewUnavailable(
                        f"成交 {fill_id} 的决策证据字段 {key} 与回测报告不一致"
                    )

        trade_reconstruction = backtest.get("trade_reconstruction")
        if not isinstance(trade_reconstruction, Mapping):
            raise NativeReviewUnavailable("原始回测报告缺少 FIFO 交易回合")
        market_bars = []
        for record in evidence:
            payload = record.get("payload") if isinstance(record.get("payload"), Mapping) else {}
            market = payload.get("market_bar")
            if isinstance(market, Mapping) and market.get("complete") is True:
                market_bars.append({
                    "run_id": run_id, "snapshot_id": run["snapshot_id"],
                    "symbol": record.get("symbol"), **dict(market),
                })
        market_manifest = backtest.get("market_bar_manifest", {})
        if not isinstance(market_manifest, Mapping):
            raise NativeReviewUnavailable("回测报告缺少行情 Bar manifest")
        market_complete = market_manifest.get("complete") is True
        if len(market_bars) != market_manifest.get("bar_count"):
            raise NativeReviewUnavailable("回测报告行情 manifest 与逐 Bar 决策证据数量不一致")
        if market_manifest.get("expected_bar_count") != len(evidence):
            raise NativeReviewUnavailable("回测报告预期行情 Bar 数量与逐 Bar 决策证据数量不一致")
        if market_complete and len(market_bars) != len(evidence):
            raise NativeReviewUnavailable("回测报告声明行情完整，但逐 Bar 决策证据存在缺口")
        try:
            rebuilt = rebuild_round_trips(
                persisted_fills, run_id=run_id, snapshot_id=run["snapshot_id"],
                timeframe=str(trade_reconstruction.get("timeframe") or ""),
                market_bars=market_bars if market_complete else (),
                market_bars_complete=market_complete,
                as_of_timestamp=datetime.fromisoformat(
                    str(backtest["window_end"]).replace("Z", "+00:00")
                ),
            )
        except (TradeReconstructionError, KeyError, TypeError, ValueError) as exc:
            raise NativeReviewUnavailable("无法从当前运行的持久化成交和行情证据重建 FIFO 交易回合") from exc
        fifo_differences = compare_round_trip_reconstructions(
            trade_reconstruction, rebuilt, limit=200,
        )
        if fifo_differences:
            # Keep the variance report machine-readable for callers; flattening
            # it into an exception string made individual lot/fill differences
            # difficult to render, export, or compare between review attempts.
            raise HTTPException(
                status_code=409,
                detail={
                    "message": "原始回测报告 FIFO 与持久化账户成交/行情重建存在逐笔差异",
                    "difference_count_returned": len(fifo_differences),
                    "truncated": len(fifo_differences) >= 200,
                    "differences": fifo_differences,
                },
            )
        events = []
        for item in _backtest_runs().list_events(run_id):
            payload = item.get("payload") if isinstance(item.get("payload"), Mapping) else {}
            events.append({
                **item, "run_id": run_id, "snapshot_id": run["snapshot_id"],
                "occurred_at": payload.get("bar_timestamp") or item.get("created_at"),
            })
        if run.get("account_id"):
            events.extend(_paper_accounts().list_account_events(
                run["account_id"], run_id=run_id,
            ))
        context = V2NativeReviewContextBuilder().build(
            evidence_records=evidence,
            trade_reconstruction=backtest.get("trade_reconstruction") or {},
            events=events,
            run_id=run_id,
            snapshot_id=run["snapshot_id"],
            strategy_repository=_repository(),
        )
        report_id = "v2-review-" + hashlib.sha256(
            f"{run_id}:{context.evidence_manifest_hash}".encode("utf-8")
        ).hexdigest()[:24]
        report = V2NativeReviewCalculationService().calculate(
            context, report_id=report_id,
            generated_at=run.get("finished_at") or datetime.now(timezone.utc).isoformat(),
        )
        saved = ReviewReportRepository(
            os.getenv("STRATEGY_V2_DB_PATH", "data_cache/strategy_v2.db")
        ).save_report(report)
        return {"ok": True, "review": saved}
    except HTTPException:
        raise
    except (BacktestRunError, AccountError) as exc:
        raise HTTPException(404, str(exc)) from exc
    except (NativeReviewUnavailable, ValueError, TypeError) as exc:
        raise HTTPException(409, str(exc)) from exc


@bp.get("/backtests/runs/{run_id}/review")
def get_strategy_backtest_review(run_id: str) -> dict[str, Any]:
    try:
        run = _backtest_runs().get_run(run_id)
    except BacktestRunError as exc:
        raise HTTPException(404, str(exc)) from exc
    review = ReviewReportRepository(
        os.getenv("STRATEGY_V2_DB_PATH", "data_cache/strategy_v2.db")
    ).get_latest_for_run(run_id)
    if review is None:
        raise HTTPException(404, "该回测尚未生成 V2 复盘报告")
    if review.get("snapshot_id") != run.get("snapshot_id"):
        raise HTTPException(409, "复盘报告与回测快照绑定不一致")
    return {"ok": True, "review": review}


@bp.get("/reviews/{report_id}")
def get_strategy_review_report(report_id: str) -> dict[str, Any]:
    report = ReviewReportRepository(
        os.getenv("STRATEGY_V2_DB_PATH", "data_cache/strategy_v2.db")
    ).get_report(report_id)
    if report is None:
        raise HTTPException(404, "V2 复盘报告不存在")
    return {"ok": True, "review": report}


@bp.post("/backtests/runs/{run_id}/review-parity")
def create_strategy_backtest_review_parity(
    run_id: str, payload: dict[str, Any] = Body(...),
) -> dict[str, Any]:
    """Replay the pinned V1 baseline over this run's persisted 5m market frames."""
    try:
        run = _backtest_runs().get_run(run_id)
        evidence = _backtest_runs().list_decision_evidence(run_id)
        report_id = run.get("report_id")
        backtest_report = (
            BacktestReportRepository(
                os.getenv("STRATEGY_V2_DB_PATH", "data_cache/strategy_v2.db")
            ).get_report(report_id)
            if report_id else None
        )
        run_result = run.get("result") if isinstance(run.get("result"), Mapping) else {}
        if (
            not isinstance(backtest_report, Mapping)
            or backtest_report.get("run_id") != run.get("run_id")
            or backtest_report.get("snapshot_id") != run.get("snapshot_id")
            or not run_result.get("report_hash")
            or run_result.get("report_hash") != backtest_report.get("report_hash")
        ):
            raise ReviewParityUnavailable("回测原始报告缺失或与当前 run/snapshot/report_hash 不一致")
        trade_reconstruction = backtest_report.get("trade_reconstruction")
        result = ReviewParityService().run_for_backtest(
            run=run, evidence_records=evidence,
            v2_trade_reconstruction=trade_reconstruction,
            v1_strategy_id=str(payload.get("v1_strategy_id") or ""),
            v1_strategy_version=payload.get("v1_strategy_version"),
            repository=ReviewParityRepository(
                os.getenv("STRATEGY_V2_DB_PATH", "data_cache/strategy_v2.db")
            ),
        )
        return {"ok": True, "parity": result}
    except BacktestRunError as exc:
        raise HTTPException(404, str(exc)) from exc
    except (ReviewParityUnavailable, ReviewParityError, ValueError, TypeError) as exc:
        raise HTTPException(409, str(exc)) from exc


@bp.get("/review-parity")
def list_strategy_review_parity_reports(
    run_id: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> dict[str, Any]:
    reports = ReviewParityRepository(
        os.getenv("STRATEGY_V2_DB_PATH", "data_cache/strategy_v2.db")
    ).list_reports(run_id=run_id, limit=limit)
    return {"ok": True, "reports": reports}


@bp.get("/review-parity/{parity_report_id}")
def get_strategy_review_parity_report(parity_report_id: str) -> dict[str, Any]:
    report = ReviewParityRepository(
        os.getenv("STRATEGY_V2_DB_PATH", "data_cache/strategy_v2.db")
    ).get_report(parity_report_id)
    if report is None:
        raise HTTPException(404, "V1/V2 parity 报告不存在")
    return {"ok": True, "parity": report}


@bp.post("/review-parity/{parity_report_id}/assessment")
def assess_strategy_review_parity(
    parity_report_id: str, payload: dict[str, Any] = Body(...),
) -> dict[str, Any]:
    try:
        result = ReviewParityRepository(
            os.getenv("STRATEGY_V2_DB_PATH", "data_cache/strategy_v2.db")
        ).assess(
            parity_report_id,
            reviewer=str(payload.get("reviewer") or ""),
            explanations=payload.get("explanations") or [],
            accept=payload.get("accept") is True,
        )
        return {"ok": True, "assessment": result}
    except ReviewParityError as exc:
        raise HTTPException(409, str(exc)) from exc


@bp.get("/monitor-pools/{pool_id}/snapshots")
def list_strategy_monitor_pool_snapshots(
    pool_id: str, limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> dict[str, Any]:
    snapshots = MonitorPoolRepository(
        os.getenv("STRATEGY_V2_DB_PATH", "data_cache/strategy_v2.db")
    ).list_snapshots(pool_id, limit)
    return {"ok": True, "snapshots": snapshots}


@bp.get("/monitor-pools/snapshots/{pool_snapshot_id}")
def get_strategy_monitor_pool_snapshot(pool_snapshot_id: str) -> dict[str, Any]:
    snapshot = MonitorPoolRepository(
        os.getenv("STRATEGY_V2_DB_PATH", "data_cache/strategy_v2.db")
    ).get_snapshot(pool_snapshot_id)
    if snapshot is None:
        raise HTTPException(404, "监控池快照不存在")
    return {"ok": True, "snapshot": snapshot}


@bp.get("/backtests/reports/{report_id}")
def get_strategy_backtest_report(report_id: str) -> dict[str, Any]:
    try:
        report = BacktestReportRepository(
            os.getenv("STRATEGY_V2_DB_PATH", "data_cache/strategy_v2.db")
        ).get_report(report_id)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    if report is None:
        raise HTTPException(404, "回测报告不存在")
    return {"ok": True, "report": report}


def _paper_accounts() -> SQLitePaperAccountRepository:
    return SQLitePaperAccountRepository(os.getenv("STRATEGY_V2_DB_PATH", "data_cache/strategy_v2.db"))


def _external_broker_evidence() -> ExternalBrokerEvidenceRepository:
    return ExternalBrokerEvidenceRepository(os.getenv("STRATEGY_V2_DB_PATH", "data_cache/strategy_v2.db"))


@bp.post("/paper/external/order-mappings", status_code=201)
def create_external_broker_order_mapping(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    source = str(payload.get("source") or "eastmoney").strip().lower()
    if source != "eastmoney":
        raise HTTPException(422, "当前仅支持 eastmoney 成交来源")
    external_account_id = str(payload.get("external_account_id") or "").strip()
    external_order_id = str(payload.get("external_order_id") or "").strip()
    v2_account_id = str(payload.get("v2_account_id") or "").strip()
    v2_order_id = str(payload.get("v2_order_id") or "").strip()
    run_id = str(payload.get("run_id") or "").strip()
    timeframe = str(payload.get("timeframe") or "").strip()
    if not all((external_account_id, external_order_id, v2_order_id, run_id, timeframe)):
        raise HTTPException(422, "券商账户、券商委托号、V2委托号、运行ID和周期均必填")
    try:
        run = _backtest_runs().get_run(run_id)
        if run.get("status") not in {"completed", "blocked"}:
            raise HTTPException(409, "只能绑定已完成或已阻断且已持久化的 V2 运行实例")
        run_account_id = str(run.get("account_id") or "")
        if not run_account_id:
            raise HTTPException(409, "运行实例没有关联持久化模拟账户")
        if v2_account_id and run_account_id != v2_account_id:
            raise HTTPException(409, "V2账户与运行实例绑定账户不一致")
        v2_account_id = run_account_id
        v2_order = _paper_accounts().get_order(v2_order_id)
        if (v2_order.get("account_id") != v2_account_id or v2_order.get("run_id") != run_id
                or v2_order.get("snapshot_id") != run.get("snapshot_id")):
            raise HTTPException(409, "V2委托不属于指定账户、运行实例或选债快照")
        if v2_order.get("strategy_version") != str(payload.get("strategy_version") or ""):
            raise HTTPException(409, "策略版本与 V2 原始委托不一致")
        report = (BacktestReportRepository(os.getenv("STRATEGY_V2_DB_PATH", "data_cache/strategy_v2.db"))
                  .get_report(run.get("report_id")) if run.get("report_id") else None)
        reconstruction = report.get("trade_reconstruction") if isinstance(report, Mapping) else None
        report_timeframe = reconstruction.get("timeframe") if isinstance(reconstruction, Mapping) else None
        if report_timeframe and report_timeframe != timeframe:
            raise HTTPException(409, "周期与 V2 回测报告交易重建周期不一致")
        mapping = _external_broker_evidence().create_order_mapping({
            "source": source, "external_account_id": external_account_id,
            "external_order_id": external_order_id, "v2_account_id": v2_account_id,
            "v2_order_id": v2_order_id, "run_id": run_id,
            "snapshot_id": str(run.get("snapshot_id") or ""), "timeframe": timeframe,
            "strategy_version": str(v2_order.get("strategy_version") or ""),
        })
        return {"ok": True, "mapping": mapping}
    except HTTPException:
        raise
    except (BacktestRunError, AccountError) as exc:
        raise HTTPException(404, str(exc)) from exc
    except ExternalBrokerEvidenceError as exc:
        raise HTTPException(409, str(exc)) from exc


@bp.get("/backtests/runs/{run_id}/paper-orders")
def list_backtest_run_paper_orders(run_id: str) -> dict[str, Any]:
    try:
        run = _backtest_runs().get_run(run_id)
        account_id = str(run.get("account_id") or "")
        if not account_id:
            raise HTTPException(409, "运行实例没有关联持久化模拟账户")
        return {
            "ok": True, "run_id": run_id, "snapshot_id": run.get("snapshot_id"),
            "account_id": account_id,
            "orders": _paper_accounts().list_account_orders(account_id, run_id=run_id),
        }
    except HTTPException:
        raise
    except BacktestRunError as exc:
        raise HTTPException(404, str(exc)) from exc
    except AccountError as exc:
        raise HTTPException(404, str(exc)) from exc


@bp.get("/paper/external/order-mappings")
def list_external_broker_order_mappings(
    external_account_id: Annotated[str, Query(min_length=1, max_length=128)],
    run_id: Annotated[str | None, Query(max_length=128)] = None,
) -> dict[str, Any]:
    mappings = _external_broker_evidence().list_order_mappings(
        source="eastmoney", external_account_id=external_account_id, run_id=run_id,
    )
    return {"ok": True, "mappings": mappings}


@bp.get("/paper/external/deals")
def list_external_broker_deals(
    external_account_id: Annotated[str, Query(min_length=1, max_length=128)],
    run_id: Annotated[str | None, Query(max_length=128)] = None,
) -> dict[str, Any]:
    fills = _external_broker_evidence().list_account_fills(
        source="eastmoney", external_account_id=external_account_id, run_id=run_id,
    )
    return {"ok": True, "fills": fills, "count": len(fills)}


@bp.post("/paper/external/deals")
def ingest_external_broker_deals(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    external_account_id = str(payload.get("external_account_id") or "").strip()
    timezone_name = str(payload.get("timezone") or "").strip()
    rows = payload.get("rows")
    if not external_account_id or not isinstance(rows, list):
        raise HTTPException(422, "external_account_id 和 rows 列表必填")
    mappings = _external_broker_evidence().list_order_mappings(
        source="eastmoney", external_account_id=external_account_id,
    )
    mapping_by_order = {
        item["external_order_id"]: {
            "run_id": item["run_id"], "snapshot_id": item["snapshot_id"],
            "timeframe": item["timeframe"], "strategy_version": item["strategy_version"],
            "v2_account_id": item["v2_account_id"], "v2_order_id": item["v2_order_id"],
        } for item in mappings
    }
    try:
        normalized = normalize_eastmoney_deals(
            rows, account_id=external_account_id, timezone_name=timezone_name,
            order_mapping=mapping_by_order,
        )
        persisted = _external_broker_evidence().persist_candidates(
            source="eastmoney", external_account_id=external_account_id,
            candidates=normalized["candidates"],
        )
        return {"ok": True, "normalization": {
            key: normalized[key] for key in (
                "source", "account_id", "timezone", "candidate_count",
                "accounting_eligible_count", "blocked_count", "limitations",
            )
        }, "persistence": persisted, "candidates": normalized["candidates"]}
    except (EastMoneyDealMappingError, ExternalBrokerEvidenceError) as exc:
        raise HTTPException(422, str(exc)) from exc


@bp.post("/paper/external/deals/sync-from-ocr")
def sync_external_broker_deals_from_ocr(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """Read the existing V1 em_deal OCR table without invoking V1 migrations or GUI actions."""
    external_account_id = str(payload.get("external_account_id") or "").strip()
    timezone_name = str(payload.get("timezone") or "").strip()
    if not external_account_id:
        raise HTTPException(422, "external_account_id 必填")
    try:
        reader = V1EastMoneyDealReader(
            os.getenv("V1_MARKET_DB_PATH", "data_cache/store.db")
        )
        loaded = reader.load_deals(limit=payload.get("limit", 2000))
        mappings = _external_broker_evidence().list_order_mappings(
            source="eastmoney", external_account_id=external_account_id,
        )
        mapping_by_order = {
            item["external_order_id"]: {
                "run_id": item["run_id"], "snapshot_id": item["snapshot_id"],
                "timeframe": item["timeframe"], "strategy_version": item["strategy_version"],
                "v2_account_id": item["v2_account_id"], "v2_order_id": item["v2_order_id"],
            } for item in mappings
        }
        normalized = normalize_eastmoney_deals(
            loaded["rows"], account_id=external_account_id,
            timezone_name=timezone_name, order_mapping=mapping_by_order,
        )
        persisted = _external_broker_evidence().persist_candidates(
            source="eastmoney", external_account_id=external_account_id,
            candidates=normalized["candidates"],
        )
        return {"ok": True, "source": loaded["source"], "database": loaded["database"],
            "ocr_rows": loaded["row_count"],
            "missing_deal_id_count": loaded["missing_deal_id_count"],
            "normalization": {
                key: normalized[key] for key in (
                    "candidate_count", "accounting_eligible_count", "blocked_count", "limitations",
                )
            },
            "persistence": persisted, "candidates": normalized["candidates"]}
    except HTTPException:
        raise
    except (FileNotFoundError, V1EastMoneyDealReadError, EastMoneyDealMappingError, ExternalBrokerEvidenceError, ValueError) as exc:
        raise HTTPException(409, str(exc)) from exc


@bp.get("/backtests/runs/{run_id}/external-reconciliation")
def get_external_broker_run_reconciliation(
    run_id: str,
    external_account_id: Annotated[str, Query(min_length=1, max_length=128)],
) -> dict[str, Any]:
    try:
        run = _backtest_runs().get_run(run_id)
        if run.get("status") not in {"completed", "blocked"} or not run.get("account_id"):
            raise HTTPException(409, "运行实例尚无可复盘的持久化账户账本")
        external = _external_broker_evidence().list_fills(run_id=run_id, source="eastmoney")
        external = [item for item in external if item["external_account_id"] == external_account_id]
        if not external:
            raise HTTPException(404, "该运行实例没有已导入的东方财富成交证据")
        blocked = [item for item in external if not item["accounting_eligible"]]
        if blocked:
            return {"ok": True, "status": "blocked", "run_id": run_id,
                "snapshot_id": run.get("snapshot_id"), "blocked_count": len(blocked),
                "blockers": [{"external_deal_id": item["external_deal_id"], "blockers": item["blockers"]}
                             for item in blocked],
                "message": "存在未完成委托映射或费用核验的券商成交；不生成 FIFO 一致性结论"}
        if any(item["snapshot_id"] != run.get("snapshot_id") for item in external):
            raise HTTPException(409, "外部成交映射的选债快照与运行实例不一致")
        timeframes = {item["payload"].get("timeframe") for item in external}
        if len(timeframes) != 1 or not next(iter(timeframes)):
            raise HTTPException(409, "外部成交映射周期缺失或不一致")
        timeframe = str(next(iter(timeframes)))
        paper_fills = _paper_accounts().list_account_fills(run["account_id"], run_id=run_id)
        paper_orders = _paper_accounts().list_account_orders(run["account_id"], run_id=run_id)
        order_map = {item["order_id"]: item for item in paper_orders}
        external_for_fifo = []
        external_order_by_fill: dict[str, str] = {}
        seen_times: set[tuple[str, str]] = set()
        for item in external:
            if item["v2_account_id"] != run["account_id"]:
                raise HTTPException(409, "券商成交映射到账户与当前运行实例不一致")
            mapped_order = order_map.get(item["v2_order_id"])
            if (mapped_order is None or mapped_order.get("snapshot_id") != run.get("snapshot_id")
                    or mapped_order.get("symbol") != item["symbol"]
                    or mapped_order.get("side") != item["side"]):
                raise HTTPException(409, "券商成交映射的 V2 委托与代码/方向/快照不一致")
            tie = (item["symbol"], item["timestamp"])
            if tie in seen_times:
                raise HTTPException(409, "同一代码存在相同秒级成交时间，券商记录缺少可靠执行顺序，拒绝猜测 FIFO")
            seen_times.add(tie)
            external_order_by_fill[item["fill_id"]] = item["v2_order_id"]
            external_for_fifo.append({
                "fill_id": item["fill_id"], "order_id": item["v2_order_id"],
                "run_id": run_id, "snapshot_id": run["snapshot_id"],
                "symbol": item["symbol"], "side": item["side"], "timestamp": item["timestamp"],
                "quantity": item["quantity"], "price": item["price"], "fee": item["fee"],
            })
        for item in paper_fills:
            item["run_id"] = run_id
            item["snapshot_id"] = run["snapshot_id"]
        paper_fifo = rebuild_round_trips(
            paper_fills, run_id=run_id, snapshot_id=run["snapshot_id"], timeframe=timeframe,
        )
        external_fifo = rebuild_round_trips(
            external_for_fifo, run_id=run_id, snapshot_id=run["snapshot_id"], timeframe=timeframe,
        )

        def grouped_fills(items: list[dict[str, Any]], is_external: bool) -> dict[str, dict[str, Any]]:
            groups: dict[str, dict[str, Any]] = {}
            for item in items:
                order_id = item["v2_order_id"] if is_external else item["order_id"]
                key = f"{order_id}|{item['symbol']}|{item['side']}"
                group = groups.setdefault(key, {"v2_order_id": order_id, "symbol": item["symbol"],
                    "side": item["side"], "fill_count": 0, "quantity": 0, "gross": 0.0, "fee": 0.0})
                group["fill_count"] += 1
                group["quantity"] += int(item["quantity"])
                group["gross"] += float(item["quantity"]) * float(item["price"])
                group["fee"] += float(item["fee"])
            for group in groups.values():
                group["average_price"] = round(group["gross"] / group["quantity"], 8)
                group["gross"] = round(group["gross"], 8)
                group["fee"] = round(group["fee"], 8)
            return groups

        paper_groups = grouped_fills(paper_fills, False)
        broker_groups = grouped_fills(external, True)
        differences = []
        for key in sorted(set(paper_groups) | set(broker_groups)):
            left, right = paper_groups.get(key), broker_groups.get(key)
            if left is None or right is None:
                differences.append({"scope": "order_fill_group", "identity": key,
                    "field": "record_presence", "paper": "present" if left else "missing",
                    "broker": "present" if right else "missing"})
                continue
            for field in ("fill_count", "quantity", "average_price", "fee"):
                if left[field] != right[field]:
                    differences.append({"scope": "order_fill_group", "identity": key,
                        "field": field, "paper": left[field], "broker": right[field]})

        def grouped_fifo(result: Mapping[str, Any], fill_orders: Mapping[str, str]) -> dict[str, dict[str, Any]]:
            groups: dict[str, dict[str, Any]] = {}
            for lot in result.get("closed_trade_lots", []):
                entry_order = fill_orders.get(str(lot.get("entry_fill_id")), str(lot.get("entry_fill_id")))
                exit_order = fill_orders.get(str(lot.get("exit_fill_id")), str(lot.get("exit_fill_id")))
                key = f"{lot.get('symbol') or lot.get('code')}|{entry_order}|{exit_order}"
                group = groups.setdefault(key, {"symbol": lot.get("symbol"),
                    "entry_v2_order_id": entry_order, "exit_v2_order_id": exit_order,
                    "quantity": 0, "pnl": 0.0, "entry_fee": 0.0, "exit_fee": 0.0})
                for field in ("quantity",):
                    group[field] += int(lot.get(field) or 0)
                for field in ("pnl", "entry_fee", "exit_fee"):
                    group[field] += float(lot.get(field) or 0)
            return groups

        paper_by_fill = {item["fill_id"]: item["order_id"] for item in paper_fills}
        paper_lots = grouped_fifo(paper_fifo, paper_by_fill)
        broker_lots = grouped_fifo(external_fifo, external_order_by_fill)
        for key in sorted(set(paper_lots) | set(broker_lots)):
            left, right = paper_lots.get(key), broker_lots.get(key)
            if left is None or right is None:
                differences.append({"scope": "fifo_lot_group", "identity": key,
                    "field": "record_presence", "paper": "present" if left else "missing",
                    "broker": "present" if right else "missing"})
                continue
            for field in ("quantity", "pnl", "entry_fee", "exit_fee"):
                if round(float(left[field]), 8) != round(float(right[field]), 8):
                    differences.append({"scope": "fifo_lot_group", "identity": key,
                        "field": field, "paper": left[field], "broker": right[field]})
        return {"ok": True, "status": "matched" if not differences else "variance",
            "run_id": run_id, "snapshot_id": run["snapshot_id"],
            "external_account_id": external_account_id, "timeframe": timeframe,
            "external_fill_count": len(external), "paper_fill_count": len(paper_fills),
            "external_fifo": external_fifo, "paper_fifo": paper_fifo,
            "difference_count": len(differences), "differences": differences,
            "limitations": [
                "券商成交保存在独立证据表，绝不写入 paper_fills",
                "按精确 V2 委托映射比较，不使用代码/时间相近匹配",
                "同代码同秒成交因缺乏可靠执行序列而拒绝 FIFO 猜测",
                "MFE/MAE 仍需同一运行实例完整的点时行情 Bar",
            ]}
    except HTTPException:
        raise
    except (BacktestRunError, AccountError) as exc:
        raise HTTPException(404, str(exc)) from exc
    except (TradeReconstructionError, ExternalBrokerEvidenceError, ValueError, TypeError) as exc:
        raise HTTPException(409, str(exc)) from exc


@bp.post("/paper/accounts", status_code=201)
def create_paper_account(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    try:
        account = _paper_accounts().create_account(
            str(payload.get("name", "")), payload.get("starting_cash", 0))
        return {"ok": True, "account": account}
    except (ValueError, AccountError) as exc:
        raise HTTPException(422, str(exc)) from exc


@bp.get("/paper/accounts/{account_id}")
def get_paper_account(account_id: str) -> dict[str, Any]:
    try:
        return {"ok": True, "account": _paper_accounts().get_account(account_id)}
    except AccountError as exc:
        raise HTTPException(404, str(exc)) from exc


@bp.get("/paper/accounts/{account_id}/reconciliation")
def reconcile_paper_account(account_id: str) -> dict[str, Any]:
    try:
        return {"ok": True, "reconciliation": _paper_accounts().reconcile_account(account_id)}
    except AccountError as exc:
        raise HTTPException(404, str(exc)) from exc

@bp.get("/backtests/data-preflight")
def preflight_v1_backtest_data(
    code: Annotated[str, Query(min_length=1, max_length=16)],
    start: Annotated[datetime, Query()],
    end: Annotated[datetime, Query()],
    timeframe: Annotated[str, Query(max_length=8)] = "5m",
) -> dict[str, Any]:
    """Read-only diagnostics; a green result is necessary but not sufficient to run a backtest."""
    try:
        result = V1BacktestDataPreflight(
            os.getenv("V1_MARKET_DB_PATH", "data_cache/store.db")
        ).inspect(code=code, timeframe=timeframe, start=start, end=end)
        # Do not expose server filesystem paths through the public API.
        result["database"] = "configured V1 market database"
        return {"ok": True, "preflight": result}
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc



@bp.get("/migrations/v1-audit")
def audit_v1_migration_sources() -> dict[str, Any]:
    """Read-only inventory of V1 strategy stores and remaining migration gaps."""
    try:
        return {"ok": True, "audit": audit_v1_strategy_inventory()}
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(409, str(exc)) from exc


@bp.post("/migrations/v1-presets/import-native")
def import_v1_presets_into_native_v2() -> dict[str, Any]:
    """Import V1 presets into immutable V2 assets and research-only suites."""
    try:
        result = import_v1_presets_native(_repository(), _suite_repository())
        return {"ok": True, "migration": result}
    except (ValueError, RuntimeError, StrategyConflictError) as exc:
        raise HTTPException(409, str(exc)) from exc
