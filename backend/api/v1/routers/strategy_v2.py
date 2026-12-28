"""Strategy V2 catalog, static validation and immutable asset APIs."""
from __future__ import annotations
import json
import math
import os
from datetime import datetime
from typing import Annotated, Any, Mapping
from fastapi import APIRouter, Body, HTTPException, Query
from app.strategy_v2_composition import (
    strategy_repository, suite_repository, backtest_report_repository,
    backtest_job_repository, backtest_run_repository, paper_account_repository,
    v1_backtest_preflight, backtest_run_service, backtest_submission_service, risk_review_service,
    strategy_catalog_service, strategy_catalog_read_service,
    backtest_timeline_query_service, native_backtest_review_service, strategy_suite_service,
    external_broker_run_reconciliation_service, external_broker_evidence_ingestion_service,
    backtest_review_parity_service,
    backtest_run_replay_kline_service, strategy_evidence_query_service,
)
from backend.strategy_v2.application.errors import (
    StrategyConflictError, StrategyNotFoundError,
    SuiteApprovalError, SuiteRepositoryError,
    BacktestJobConflict, BacktestJobError,
    BacktestRunConflict, BacktestRunError,
    AccountError, ReviewParityError, MonitorPoolError,
    ExternalBrokerEvidenceError, V1EastMoneyDealReadError,
)
from backend.strategy_v2.application.catalog_service import StrategyExpressionValidationError
from backend.strategy_v2.application.backtest_submission import BacktestSubmissionError
from backend.strategy_v2.application.backtest_run_replay_kline import ReplayKlineError
from backend.strategy_v2.application.v1_native_migration import import_v1_presets_native
from backend.strategy_v2.application.v1_fusion_migration import import_v1_fusion_versions_native, V1FusionMigrationError
from backend.strategy_v2.application.v1_migration_audit import audit_v1_strategy_inventory
from backend.strategy_v2.application.v1_migration_runner import run_v1_migration_batch
from backend.strategy_v2.application.native_review import (
    NativeReviewUnavailable,
)
from backend.strategy_v2.application.native_backtest_review import NativeReviewConflict
from backend.strategy_v2.application.external_reconciliation import ExternalReconciliationError
from backend.strategy_v2.application.review_parity_service import (
    ReviewParityUnavailable,
)
from backend.strategy_v2.application.trade_reconstructor import TradeReconstructionError

from backend.strategy_v2.application.eastmoney_deal_adapter import (
    EastMoneyDealMappingError,
)
from backend.strategy_v2.application.strategy_file_import import (
    import_strategy_document, scan_strategy_data_files,
)
from backend.strategy_v2.infrastructure.strategy_repository import SQLiteStrategyRepository
from app.strategy_v2_composition import strategy_database_path
from datetime import timezone
from pathlib import Path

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
def _repository() -> Any:
    return strategy_repository()
def _suite_repository() -> Any:
    return suite_repository()
def _validate(expression: Mapping[str,Any]) -> dict[str,Any]:
    return strategy_catalog_read_service().validate_expression(expression)

@bp.get("/nodes")
def list_nodes(
    category: Annotated[str | None, Query(max_length=64)] = None,
    q: Annotated[str | None, Query(max_length=128)] = None,
    timeframe: Annotated[str | None, Query(max_length=16)] = None,
    output_type: Annotated[str | None, Query(max_length=16)] = None,
    status: Annotated[str | None, Query(max_length=16)] = None,
) -> dict[str, Any]:
    try:
        return strategy_catalog_read_service().list_nodes(
            category=category, q=q, timeframe=timeframe,
            output_type=output_type, status=status,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@bp.post("/nodes/{node_id}/versions/{version}/lifecycle")
def set_strategy_node_lifecycle(node_id: str, version: int,
                                payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    try:
        return strategy_catalog_service().set_node_status(node_id, version, payload)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@bp.get("/elements")
def list_strategy_elements(status: Annotated[str | None, Query(max_length=16)] = None,
                           q: Annotated[str | None, Query(max_length=128)] = None) -> dict[str, Any]:
    try:
        return strategy_catalog_read_service().list_elements(status=status, q=q)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@bp.post("/elements", status_code=201)
def create_strategy_element(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    try:
        return strategy_catalog_service().create_element(payload)
    except StrategyExpressionValidationError as exc:
        raise HTTPException(422, detail={"code": "EXPRESSION_INVALID", "validation": exc.validation}) from exc
    except StrategyNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@bp.get("/elements/{element_id}")
def get_strategy_element(element_id: str) -> dict[str, Any]:
    try:
        return strategy_catalog_read_service().get_element(element_id)
    except StrategyNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc


@bp.get("/elements/{element_id}/versions")
def list_strategy_element_versions(element_id: str) -> dict[str, Any]:
    try:
        return strategy_catalog_read_service().list_element_versions(element_id)
    except StrategyNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc


@bp.post("/elements/{element_id}/versions", status_code=201)
def create_strategy_element_version(element_id: str, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    try:
        return strategy_catalog_service().create_element_version(element_id, payload)
    except StrategyExpressionValidationError as exc:
        raise HTTPException(422, detail={"code": "EXPRESSION_INVALID", "validation": exc.validation}) from exc
    except StrategyNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except StrategyConflictError as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@bp.post("/elements/{element_id}/lifecycle")
def set_strategy_element_lifecycle(element_id: str, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    try:
        return strategy_catalog_service().set_element_status(element_id, payload)
    except StrategyNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@bp.get("/features")
def list_features() -> dict[str, Any]:
    return strategy_catalog_read_service().list_features()


@bp.get("/operators")
def list_operators()->dict[str,Any]: return {"ok":True,"operators":list(_OPERATORS)}
@bp.post("/expressions/validate")
def validate_expression(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    expression = payload.get("expression")
    if not isinstance(expression, Mapping):
        raise HTTPException(422, "expression 必须是对象")
    return {"ok": True, "validation": _validate(expression)}


@bp.post("/assets", status_code=201)
def create_strategy_asset(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    try:
        return strategy_catalog_service().create_asset(payload)
    except StrategyExpressionValidationError as exc:
        raise HTTPException(422, detail={
            "code": "EXPRESSION_INVALID", "validation": exc.validation,
        }) from exc
    except StrategyNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@bp.post("/assets/{asset_id}/versions", status_code=201)
def create_strategy_version(asset_id: str, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    try:
        return strategy_catalog_service().create_version(asset_id, payload)
    except StrategyExpressionValidationError as exc:
        raise HTTPException(422, detail={
            "code": "EXPRESSION_INVALID", "validation": exc.validation,
        }) from exc
    except StrategyNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except StrategyConflictError as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@bp.get("/assets")
def list_strategy_assets(
    strategy_type: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> dict[str, Any]:
    try:
        return strategy_catalog_service().list_assets(
            strategy_type=strategy_type, limit=limit, offset=offset,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@bp.get("/assets/{asset_id}")
def get_strategy_asset(asset_id: str) -> dict[str, Any]:
    try:
        return strategy_catalog_service().get_asset(asset_id)
    except StrategyNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc


@bp.post("/assets/{asset_id}/lifecycle")
def set_strategy_asset_lifecycle(asset_id: str, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    try:
        return strategy_catalog_service().set_asset_status(asset_id, payload)
    except StrategyNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@bp.get("/assets/{asset_id}/versions")
def list_strategy_versions(asset_id: str) -> dict[str, Any]:
    try:
        return strategy_catalog_service().list_versions(asset_id)
    except StrategyNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc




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
        changes = []
        for index in range(max(len(before), len(after))):
            child = f"{path}[{index}]"
            if index >= len(before):
                changes.append({
                    "path": child, "change": "added", "before": None,
                    "after": after[index],
                })
            elif index >= len(after):
                changes.append({
                    "path": child, "change": "removed", "before": before[index],
                    "after": None,
                })
            else:
                changes.extend(_diff_values(before[index], after[index], child))
        return changes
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
    return {"ok": True, "suites": strategy_suite_service().list_suites(limit)}


@bp.post("/suites", status_code=201)
def create_strategy_suite(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    try:
        return {"ok": True, "suite": strategy_suite_service().create_suite(payload)}
    except (ValueError, StrategyNotFoundError) as exc:
        raise HTTPException(422, str(exc)) from exc


@bp.post("/suites/{suite_id}/versions", status_code=201)
def create_strategy_suite_version(suite_id: str, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    try:
        return {"ok": True, "suite": strategy_suite_service().create_version(suite_id, payload)}
    except StrategyConflictError as exc:
        raise HTTPException(409, str(exc)) from exc
    except (ValueError, SuiteRepositoryError, StrategyNotFoundError) as exc:
        raise HTTPException(422, str(exc)) from exc


@bp.post("/suites/{suite_id}/lifecycle")
def set_strategy_suite_lifecycle(suite_id: str, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    try:
        return {"ok": True, "suite": strategy_suite_service().set_status(suite_id, payload)}
    except SuiteRepositoryError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@bp.get("/suites/{suite_id}/versions/{version}")
def get_strategy_suite_version(suite_id: str, version: int) -> dict[str, Any]:
    try:
        return {"ok": True, "suite": strategy_suite_service().get_version(suite_id, version)}
    except SuiteRepositoryError as exc:
        raise HTTPException(404, str(exc)) from exc


@bp.post("/suites/{suite_id}/versions/{version}/risk-review")
def review_strategy_suite(suite_id: str, version: int,
                          payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    try:
        report = strategy_suite_service().risk_review(suite_id, version, payload)
        return {"ok": True, "report": report}
    except SuiteRepositoryError as exc:
        raise HTTPException(404, str(exc)) from exc


@bp.post("/suites/{suite_id}/versions/{version}/approve")
def approve_strategy_suite(suite_id: str, version: int,
                           payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    try:
        approval = strategy_suite_service().approve(suite_id, version, payload)
        return {"ok": True, "approval": approval}
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except SuiteApprovalError as exc:
        raise HTTPException(409, str(exc)) from exc


@bp.post("/suites/{suite_id}/versions/{version}/snapshots")
def create_strategy_suite_snapshot(suite_id: str, version: int,
                                   payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    try:
        snapshot = strategy_suite_service().create_snapshot(suite_id, version, payload)
        return {"ok": True, "snapshot": snapshot}
    except SuiteApprovalError as exc:
        raise HTTPException(409, str(exc)) from exc


@bp.get("/suite-snapshots/{snapshot_id}")
def get_strategy_suite_snapshot(snapshot_id: str) -> dict[str, Any]:
    try:
        return {"ok": True, "snapshot": strategy_suite_service().get_snapshot(snapshot_id)}
    except SuiteRepositoryError as exc:
        raise HTTPException(404, str(exc)) from exc


@bp.get("/suites/{suite_id}/events")
def list_strategy_suite_events(suite_id: str) -> dict[str, Any]:
    return {"ok": True, "events": strategy_suite_service().list_events(suite_id)}


def _backtest_runs() -> Any:
    return backtest_run_repository()


def _backtest_jobs() -> Any:
    return backtest_job_repository()


@bp.post("/backtests/jobs", status_code=202)
def enqueue_strategy_backtest(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """Durably enqueue an approved-snapshot or research-snapshot backtest."""
    try:
        job = backtest_submission_service().enqueue(payload)
        return {
            "ok": True, "job": job,
            "job_id": job["job_id"], "run_id": job["run_id"],
            "status": job["status"],
        }
    except BacktestSubmissionError as exc:
        raise HTTPException(422, detail=exc.detail) from exc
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
    try:
        result = backtest_submission_service().run(payload)
        return {"ok": True, **result}
    except BacktestSubmissionError as exc:
        raise HTTPException(422, detail=exc.detail) from exc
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
        return backtest_timeline_query_service().get_timeline(run_id)
    except (BacktestRunError, AccountError) as exc:
        raise HTTPException(404, str(exc)) from exc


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
        return backtest_run_replay_kline_service().query(
            run_id, code, start_at, end_at,
        )
    except ReplayKlineError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc




@bp.post("/backtests/runs/{run_id}/review")
def create_strategy_backtest_review(run_id: str) -> dict[str, Any]:
    """Generate a V2-native review from immutable decision, trade and ledger evidence."""
    try:
        report = native_backtest_review_service().create(run_id)
        return {"ok": True, "review": report}
    except NativeReviewConflict as exc:
        raise HTTPException(409, detail=exc.detail) from exc
    except (BacktestRunError, AccountError) as exc:
        raise HTTPException(404, str(exc)) from exc
    except (NativeReviewUnavailable, ValueError, TypeError) as exc:
        raise HTTPException(409, str(exc)) from exc


@bp.get("/backtests/runs/{run_id}/review")
def get_strategy_backtest_review(run_id: str) -> dict[str, Any]:
    try:
        return {"ok": True, "review": strategy_evidence_query_service().latest_review_for_run(run_id)}
    except BacktestRunError as exc:
        raise HTTPException(404, str(exc)) from exc
    except LookupError as exc:
        status = 409 if "绑定不一致" in str(exc) else 404
        raise HTTPException(status, str(exc)) from exc


@bp.get("/reviews/{report_id}")
def get_strategy_review_report(report_id: str) -> dict[str, Any]:
    try:
        return {"ok": True, "review": strategy_evidence_query_service().review_report(report_id)}
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc


@bp.post("/backtests/runs/{run_id}/review-parity")
def create_strategy_backtest_review_parity(
    run_id: str, payload: dict[str, Any] = Body(...),
) -> dict[str, Any]:
    """Replay the pinned V1 baseline over this run's persisted market frames."""
    try:
        result = backtest_review_parity_service().run(run_id, payload)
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
    reports = strategy_evidence_query_service().parity_reports(run_id=run_id, limit=limit)
    return {"ok": True, "reports": reports}


@bp.get("/review-parity/{parity_report_id}")
def get_strategy_review_parity_report(parity_report_id: str) -> dict[str, Any]:
    try:
        report = strategy_evidence_query_service().parity_report(parity_report_id)
        return {"ok": True, "parity": report}
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc


@bp.post("/review-parity/{parity_report_id}/assessment")
def assess_strategy_review_parity(
    parity_report_id: str, payload: dict[str, Any] = Body(...),
) -> dict[str, Any]:
    try:
        result = strategy_evidence_query_service().assess_parity(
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
    snapshots = strategy_evidence_query_service().monitor_snapshots(pool_id, limit)
    return {"ok": True, "snapshots": snapshots}


@bp.get("/monitor-pools/snapshots/{pool_snapshot_id}")
def get_strategy_monitor_pool_snapshot(pool_snapshot_id: str) -> dict[str, Any]:
    try:
        return {"ok": True, "snapshot": strategy_evidence_query_service().monitor_snapshot(pool_snapshot_id)}
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc


@bp.get("/backtests/reports/{report_id}")
def get_strategy_backtest_report(report_id: str) -> dict[str, Any]:
    try:
        return {"ok": True, "report": strategy_evidence_query_service().backtest_report(report_id)}
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc


def _paper_accounts() -> Any:
    return paper_account_repository()



@bp.post("/paper/external/order-mappings", status_code=201)
def create_external_broker_order_mapping(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    from backend.strategy_v2.application.external_broker_ingestion import ExternalBrokerIngestionError
    try:
        mapping = external_broker_evidence_ingestion_service().create_order_mapping(payload)
        return {"ok": True, "mapping": mapping}
    except ExternalBrokerIngestionError as exc:
        raise HTTPException(exc.status_code, str(exc)) from exc


@bp.get("/backtests/runs/{run_id}/paper-orders")
def list_backtest_run_paper_orders(run_id: str) -> dict[str, Any]:
    try:
        result = strategy_evidence_query_service().paper_orders(run_id)
        return {"ok": True, **result}
    except HTTPException:
        raise
    except BacktestRunError as exc:
        raise HTTPException(404, str(exc)) from exc
    except AccountError as exc:
        raise HTTPException(404, str(exc)) from exc
    except LookupError as exc:
        status = 409 if "没有关联" in str(exc) else 404
        raise HTTPException(status, str(exc)) from exc


@bp.get("/paper/external/order-mappings")
def list_external_broker_order_mappings(
    external_account_id: Annotated[str, Query(min_length=1, max_length=128)],
    run_id: Annotated[str | None, Query(max_length=128)] = None,
) -> dict[str, Any]:
    mappings = strategy_evidence_query_service().external_order_mappings(
        external_account_id=external_account_id, run_id=run_id,
    )
    return {"ok": True, "mappings": mappings}


@bp.get("/paper/external/deals")
def list_external_broker_deals(
    external_account_id: Annotated[str, Query(min_length=1, max_length=128)],
    run_id: Annotated[str | None, Query(max_length=128)] = None,
) -> dict[str, Any]:
    fills = strategy_evidence_query_service().external_deals(
        external_account_id=external_account_id, run_id=run_id,
    )
    return {"ok": True, "fills": fills, "count": len(fills)}


@bp.post("/paper/external/deals")
def ingest_external_broker_deals(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    from backend.strategy_v2.application.external_broker_ingestion import ExternalBrokerIngestionError
    try:
        return external_broker_evidence_ingestion_service().ingest_deals(payload)
    except ExternalBrokerIngestionError as exc:
        raise HTTPException(exc.status_code, str(exc)) from exc
    except (EastMoneyDealMappingError, ExternalBrokerEvidenceError) as exc:
        raise HTTPException(422, str(exc)) from exc


@bp.post("/paper/external/deals/sync-from-ocr")
def sync_external_broker_deals_from_ocr(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """Read the existing V1 em_deal OCR table without invoking V1 migrations or GUI actions."""
    from backend.strategy_v2.application.external_broker_ingestion import ExternalBrokerIngestionError
    try:
        return external_broker_evidence_ingestion_service().sync_from_ocr(payload)
    except ExternalBrokerIngestionError as exc:
        raise HTTPException(exc.status_code, str(exc)) from exc
    except (FileNotFoundError, V1EastMoneyDealReadError, EastMoneyDealMappingError,
            ExternalBrokerEvidenceError, ValueError) as exc:
        raise HTTPException(409, str(exc)) from exc


@bp.get("/backtests/runs/{run_id}/external-reconciliation")
def get_external_broker_run_reconciliation(
    run_id: str,
    external_account_id: Annotated[str, Query(min_length=1, max_length=128)],
) -> dict[str, Any]:
    try:
        return external_broker_run_reconciliation_service().reconcile(
            run_id, external_account_id,
        )
    except ExternalReconciliationError as exc:
        raise HTTPException(exc.status_code, detail=exc.detail) from exc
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
        result = v1_backtest_preflight().inspect(code=code, timeframe=timeframe, start=start, end=end)
        # Do not expose server filesystem paths through the public API.
        result["database"] = "configured market database"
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


@bp.post("/migrations/v1/run-batch")
def run_complete_v1_migration_batch() -> dict[str, Any]:
    """Import V1 strategy families and immutable historical ledgers; execution remains blocked."""
    try:
        return {"ok": True, "migration": run_v1_migration_batch()}
    except (V1FusionMigrationError, ValueError, RuntimeError, LookupError) as exc:
        raise HTTPException(409, str(exc)) from exc


@bp.post("/migrations/v1-fusion/import-native")
def import_v1_fusion_versions_into_native_v2() -> dict[str, Any]:
    """Import every immutable V1 fusion-combination version as blocked V2 assets/suites."""
    try:
        result = import_v1_fusion_versions_native(_repository(), _suite_repository())
        return {"ok": True, "migration": result}
    except (V1FusionMigrationError, ValueError, RuntimeError, StrategyConflictError) as exc:
        raise HTTPException(409, str(exc)) from exc


@bp.post("/migrations/v1-presets/import-native")
def import_v1_presets_into_native_v2() -> dict[str, Any]:
    """Import V1 presets into immutable V2 assets and research-only suites."""
    try:
        result = import_v1_presets_native(_repository(), _suite_repository())
        return {"ok": True, "migration": result}
    except (ValueError, RuntimeError, StrategyConflictError) as exc:
        raise HTTPException(409, str(exc)) from exc



def _strategy_data_root() -> Path:
    return (Path(__file__).resolve().parents[4] / "strategy_data" / "v2").resolve()


def _strategy_database_file() -> Path:
    project_root = Path(__file__).resolve().parents[4]
    database = Path(strategy_database_path()).expanduser()
    return database if database.is_absolute() else (project_root / database).resolve()


@bp.get("/data-files/scan")
def scan_strategy_data_files_api() -> dict[str, Any]:
    """Scan reviewed V2 strategy JSON files and show their DB diff without writes."""
    data_root = _strategy_data_root()
    database = _strategy_database_file()
    repository = None
    if database.is_file():
        repository = SQLiteStrategyRepository(str(database), initialize=False)
    try:
        files = scan_strategy_data_files(data_root, repository)
    except ValueError as exc:
        raise HTTPException(500, str(exc)) from exc
    return {
        "ok": True,
        "directory": "strategy_data/v2",
        "database_available": repository is not None,
        "files": files,
        "summary": {
            "file_count": len(files),
            "ready_count": sum(item["status"] == "ready" for item in files),
            "invalid_count": sum(item["status"] == "invalid" for item in files),
            "database_unavailable_count": sum(item["status"] == "database_unavailable" for item in files),
            "conflict_count": sum(item["status"] == "conflict" for item in files),
            "database_error_count": sum(item["status"] == "database_error" for item in files),
        },
    }


@bp.post("/data-files/import")
def import_strategy_data_file(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """Apply one explicitly confirmed file from the fixed strategy_data/v2 directory."""
    relative_path = payload.get("file_name")
    if payload.get("confirm") is not True:
        raise HTTPException(400, "必须显式确认导入")
    if not isinstance(relative_path, str) or not relative_path.strip() or Path(relative_path).name != relative_path:
        raise HTTPException(422, "file_name 必须是策略数据目录内的文件名")
    if relative_path in {"catalog.json", "strategy-data.schema.json"} or not relative_path.endswith(".json"):
        raise HTTPException(422, "该文件不是可导入的策略定义文件")
    data_root = _strategy_data_root()
    source = (data_root / relative_path).resolve()
    if source.parent != data_root or not source.is_file():
        raise HTTPException(404, "策略数据文件不存在或路径无效")
    database = _strategy_database_file()
    repository = SQLiteStrategyRepository(str(database), initialize=True)
    try:
        report = import_strategy_document(repository, source, dry_run=False)
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(422, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(409, f"策略文件导入失败: {type(exc).__name__}: {exc}") from exc
    return {"ok": True, "report": report}


# CB5M shadow research endpoints. These endpoints persist research state only;
# they do not submit, amend, or cancel Paper/Live orders.
def _cb5m_state_payload(state: Any) -> dict[str, Any]:
    return {
        "scope_id": state.scope_id, "strategy_id": state.strategy_id,
        "strategy_version": state.strategy_version, "symbol": state.symbol,
        "phase": state.phase.value, "entered_bar_index": state.entered_bar_index,
        "last_bar_index": state.last_bar_index,
        "last_bar_timestamp": state.last_bar_timestamp.isoformat() if state.last_bar_timestamp else None,
        "platform_high": state.platform_high, "platform_low": state.platform_low,
        "invalidation_price": state.invalidation_price,
        "breakout_high": state.breakout_high, "breakout_low": state.breakout_low,
        "trigger_bar_index": state.trigger_bar_index, "reason_code": state.reason_code,
    }


@bp.post("/cb5m/shadow/advance")
def advance_cb5m_shadow_observation(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """Legacy client-observation endpoint is retired; clients cannot assert market truth."""
    raise HTTPException(
        status_code=410,
        detail="客户端提交 observation 的入口已停用；请使用服务端 shadow scan 数据探测接口。",
    )


@bp.get("/cb5m/shadow/scan/{symbol}")
def scan_cb5m_shadow_from_server(
    symbol: str,
    strategy_id: Annotated[str, Query(min_length=1, max_length=128)],
    strategy_version: Annotated[int, Query(ge=1)],
    pool_tier: str = Query(...),
    scope_id: Annotated[str, Query(min_length=1, max_length=128)] = "shadow",
) -> dict[str, Any]:
    """Load EastMoney paired 5m candidate bars; preserve UNVERIFIED status in Shadow."""
    from datetime import datetime, timezone
    from backend.strategy_v2.domain.cb5m_state_machine import CB5MState
    from app.strategy_v2_composition import (
        cb5m_provider_registry, cb5m_shadow_pipeline, cb5m_scan_readiness_service,
    )

    if len(symbol) != 6 or not symbol.isdigit():
        raise HTTPException(422, "symbol must be a six-digit convertible-bond code")
    if pool_tier not in {"LINKAGE_CORE", "SPECULATIVE_GAMBLE"}:
        raise HTTPException(422, "invalid_pool_tier")

    now = datetime.now(timezone.utc)
    identity = CB5MState(
        strategy_id=strategy_id, strategy_version=strategy_version,
        symbol=symbol, scope_id=scope_id,
    )
    try:
        scan_readiness = cb5m_scan_readiness_service().inspect(
            bond_code=symbol, as_of=now,
        )
        readiness_service = cb5m_scan_readiness_service()
        mapping = readiness_service.resolve_underlying(bond_code=symbol, as_of=now)
        underlying_code = (
            mapping.get("underlying_code") or mapping.get("observed_underlying_code")
        )
        provider = cb5m_provider_registry().get_provider()
        paired = provider.load_bond_stock_bars(
            bond_code=symbol, underlying_code=underlying_code, limit=24,
        ) if provider is not None and underlying_code else {
            "bond_bars": [], "stock_bars": [], "source_batch_id": None,
        }
        scan_readiness = readiness_service.inspect(
            bond_code=symbol, as_of=now, candidate_pair=paired,
        )
        result = cb5m_shadow_pipeline().advance(
            identity=identity, bond_bars=paired.get("bond_bars") or (),
            stock_bars=paired.get("stock_bars") or (),
            underlying_code=underlying_code, session_state="UNKNOWN",
            calendar_verified=False,
            server_risk_assessment={},
            now_utc=now, pool_tier=pool_tier,
            premium_pct=None, st_or_delist_risk=None,
            call_status=None, liquidity_gate=None,
        )
        return {
            "ok": True, **result,
            "market_data": {
                "source_provider": "eastmoney",
                "contract_version": "eastmoney-5m-vendor-bar-end-candidate-v1",
                "time_semantics": "VENDOR_BAR_END_CANDIDATE",
                "provider_contract_status": "UNVERIFIED",
                "source_batch_id": paired.get("source_batch_id"),
                "bond_bar_count": len(paired.get("bond_bars") or []),
                "stock_bar_count": len(paired.get("stock_bars") or []),
                "underlying_code": underlying_code,
            },
            "scan_readiness": scan_readiness,
            "next_gate": (
                "CALENDAR_MAPPING_AND_FEATURE_EVALUATION_WIRING_REQUIRED"
                if scan_readiness["status"] == "CONTEXT_READY_FEATURE_EVALUATION_NOT_WIRED"
                else "SCAN_CONTEXT_PREREQUISITES_UNKNOWN_OR_BLOCKED"
            ),
            "live_signal_eligible": False,
            "execution_authorized": False,
            "order_submission": False,
        }
    except (ValueError, TypeError, KeyError) as exc:
        raise HTTPException(422, str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(503, "market data source unavailable") from exc


@bp.get("/cb5m/shadow/provider")
def get_cb5m_shadow_provider_status() -> dict[str, Any]:
    """Expose provider trust/readiness and replay-worker lifecycle as read-only diagnostics."""
    from app.strategy_v2_composition import cb5m_provider_registry
    from app.worker_supervisor import cb5m_replay_worker_status

    provider = cb5m_provider_registry().health()
    worker = cb5m_replay_worker_status()
    return {
        "ok": True,
        "mode": "SHADOW",
        "provider": provider,
        "replay_worker": worker,
        "live_signal_eligible": provider.get("live_signal_eligible") is True,
        "execution_authorized": False,
        "order_submission": False,
    }


@bp.get("/cb5m/shadow/gate")
def get_cb5m_shadow_gate_report() -> dict[str, Any]:
    """Return separate LINKAGE_CORE and SPECULATIVE_GAMBLE acceptance reports."""
    from backend.strategy_v2.application.cb5m_shadow_gate_evaluator import evaluate_cb5m_shadow_gate
    from app.strategy_v2_composition import cb5m_shadow_ledger

    events = cb5m_shadow_ledger().list_events(limit=5000, newest_first=True)
    report = evaluate_cb5m_shadow_gate(events)
    report["events_scanned"] = len(events)
    report["event_scan_limit"] = 5000
    report["truncated_possible"] = len(events) == 5000
    return {"ok": True, **report}


@bp.get("/cb5m/shadow/evidence")
def list_cb5m_shadow_evidence(
    signal_id: str | None = Query(default=None, max_length=128),
    source_batch_id: str | None = Query(default=None, max_length=128),
    limit: Annotated[int, Query(ge=1, le=5000)] = 500,
) -> dict[str, Any]:
    from app.strategy_v2_composition import cb5m_shadow_ledger
    events = cb5m_shadow_ledger().list_events(
        signal_id=signal_id, source_batch_id=source_batch_id, limit=limit,
    )
    return {
        "ok": True, "mode": "SHADOW", "order_submission": False,
        "count": len(events), "events": events,
    }


@bp.get("/cb5m/shadow/{symbol}")
def get_cb5m_shadow_state(
    symbol: str,
    strategy_id: Annotated[str, Query(min_length=1, max_length=128)],
    strategy_version: Annotated[int, Query(ge=1)],
    scope_id: Annotated[str, Query(min_length=1, max_length=128)] = "shadow",
    event_limit: Annotated[int, Query(ge=1, le=1000)] = 100,
) -> dict[str, Any]:
    from backend.strategy_v2.domain.cb5m_state_machine import CB5MState
    from app.strategy_v2_composition import cb5m_shadow_service

    identity = CB5MState(
        strategy_id=strategy_id, strategy_version=strategy_version,
        symbol=symbol, scope_id=scope_id,
    )
    service = cb5m_shadow_service()
    state, revision = service.get_state(identity)
    return {
        "ok": True, "mode": "SHADOW", "revision": revision,
        "state": _cb5m_state_payload(state),
        "events": service.list_events(identity, limit=event_limit),
        "order_submission": False,
    }
