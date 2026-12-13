"""Read-only discovery API for the Strategy V2 workbench."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query

from backend.strategy_v2.domain.builtin_nodes import BUILTIN_NODE_REGISTRY

bp = APIRouter(prefix="/api/v2/strategy", tags=["strategy-v2"])

_OPERATORS: tuple[dict[str, Any], ...] = (
    {"value": "AND", "label": "并且 AND", "min_args": 2, "max_args": 16, "group": "logic"},
    {"value": "OR", "label": "或者 OR", "min_args": 2, "max_args": 16, "group": "logic"},
    {"value": "NOT", "label": "取反 NOT", "min_args": 1, "max_args": 1, "group": "logic"},
    {"value": "IN", "label": "属于 IN", "min_args": 2, "max_args": 2, "group": "set"},
    {"value": "NOT_IN", "label": "不属于 NOT IN", "min_args": 2, "max_args": 2, "group": "set"},
    {"value": "EQ", "label": "等于", "min_args": 2, "max_args": 2, "group": "compare"},
    {"value": "NE", "label": "不等于", "min_args": 2, "max_args": 2, "group": "compare"},
    {"value": "GT", "label": "大于", "min_args": 2, "max_args": 2, "group": "compare"},
    {"value": "GTE", "label": "大于等于", "min_args": 2, "max_args": 2, "group": "compare"},
    {"value": "LT", "label": "小于", "min_args": 2, "max_args": 2, "group": "compare"},
    {"value": "LTE", "label": "小于等于", "min_args": 2, "max_args": 2, "group": "compare"},
    {"value": "BETWEEN", "label": "区间 BETWEEN", "min_args": 3, "max_args": 3, "group": "compare"},
)


@bp.get("/nodes")
def list_nodes(category: str | None = Query(default=None, max_length=64)) -> dict[str, Any]:
    definitions = BUILTIN_NODE_REGISTRY.list_definitions(category)
    return {
        "ok": True,
        "nodes": [
            {
                "node_id": item.node_id,
                "version": item.version,
                "title": item.title,
                "category": item.category,
                "description": item.description,
                "parameter_schema": item.parameter_schema,
                "output_type": item.output_type,
                "required_timeframes": list(item.required_timeframes),
                "warmup_bars": item.warmup_bars,
            }
            for item in definitions
        ],
    }


@bp.get("/operators")
def list_operators() -> dict[str, Any]:
    return {"ok": True, "operators": list(_OPERATORS)}
