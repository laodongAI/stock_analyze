"""Strategy V2 catalog, static validation and immutable asset APIs."""
from __future__ import annotations
import os
from typing import Any, Mapping
from fastapi import APIRouter, Body, HTTPException, Query
from backend.strategy_v2.domain.builtin_nodes import BUILTIN_NODE_REGISTRY
from backend.strategy_v2.domain.type_checker import DEFAULT_FEATURE_TYPES, ExpressionTypeChecker
from backend.strategy_v2.infrastructure.strategy_repository import (
    SQLiteStrategyRepository, StrategyConflictError, StrategyNotFoundError,
)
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
def _validate(expression: Mapping[str,Any]) -> dict[str,Any]:
    return ExpressionTypeChecker(BUILTIN_NODE_REGISTRY).validate(expression).as_dict()

@bp.get("/nodes")
def list_nodes(category: str|None=Query(default=None,max_length=64))->dict[str,Any]:
    return {"ok":True,"nodes":[
      {"node_id":n.node_id,"version":n.version,"title":n.title,"category":n.category,
       "description":n.description,"parameter_schema":n.parameter_schema,"output_type":n.output_type,
       "required_timeframes":list(n.required_timeframes),"warmup_bars":n.warmup_bars}
      for n in BUILTIN_NODE_REGISTRY.list_definitions(category)]}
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
    try:
      repo=_repository()
      version=repo.create_asset(name=str(payload.get("name","")),strategy_type=str(payload.get("strategy_type","")),
        description=str(payload.get("description","")),expression=expression,validation=validation,
        metadata=payload.get("metadata") or {})
      return {"ok":True,"asset":repo.get_asset(version["asset_id"]),"version":version}
    except ValueError as exc: raise HTTPException(422,str(exc)) from exc
@bp.post("/assets/{asset_id}/versions",status_code=201)
def create_strategy_version(asset_id:str,payload:dict[str,Any]=Body(...))->dict[str,Any]:
    expression=payload.get("expression")
    if not isinstance(expression,Mapping): raise HTTPException(422,"expression 必须是对象")
    validation=_validate(expression)
    if not validation["valid"]: raise HTTPException(422,detail={"code":"EXPRESSION_INVALID","validation":validation})
    try: return {"ok":True,"version":_repository().create_version(asset_id,expression=expression,
        validation=validation,metadata=payload.get("metadata") or {})}
    except StrategyNotFoundError as exc: raise HTTPException(404,str(exc)) from exc
    except StrategyConflictError as exc: raise HTTPException(409,str(exc)) from exc
@bp.get("/assets/{asset_id}")
def get_strategy_asset(asset_id:str)->dict[str,Any]:
    try: return {"ok":True,"asset":_repository().get_asset(asset_id)}
    except StrategyNotFoundError as exc: raise HTTPException(404,str(exc)) from exc
@bp.get("/assets/{asset_id}/versions")
def list_strategy_versions(asset_id:str)->dict[str,Any]:
    try: return {"ok":True,"versions":_repository().list_versions(asset_id)}
    except StrategyNotFoundError as exc: raise HTTPException(404,str(exc)) from exc
@bp.get("/assets/{asset_id}/versions/{version}")
def get_strategy_version(asset_id:str,version:int)->dict[str,Any]:
    try: return {"ok":True,"version":_repository().get_version(asset_id,version)}
    except StrategyNotFoundError as exc: raise HTTPException(404,str(exc)) from exc
