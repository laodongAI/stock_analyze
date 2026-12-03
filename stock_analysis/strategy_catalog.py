# -*- coding: utf-8 -*-
"""统一策略目录只读适配层。

此模块先统一“发现与展示”契约，不把不同策略引擎伪装成可互换的执行器。
研究策略（StrategySpec）和融合策略（持久化不可变版本）保留各自来源，
后续写入、审批和运行实例迁移必须在完成引用关系迁移后逐步推进。
"""
from __future__ import annotations

from typing import Any


def _research_strategy_rows() -> list[dict[str, Any]]:
    from . import strategy_lab

    rows = []
    for spec in strategy_lab.STRATEGIES.values():
        rows.append({
            "strategy_id": spec.key,
            "version": 1,
            "strategy_type": "trading" if spec.kind == "trade" else "event",
            "category": "research",
            "name": spec.name,
            "description": spec.description,
            "timeframe": spec.timeframe,
            "evidence": spec.evidence,
            "parameters": {
                key: {
                    "default": value.default,
                    "values": list(value.values),
                    "label": value.label,
                }
                for key, value in spec.params.items()
            },
            "minimum_trades": spec.min_trades,
            "intraday_only": spec.intraday_only,
            "optimizable": spec.optimizable,
            "needs_macro": spec.needs_macro,
            "lifecycle_status": "research",
            "immutable": True,
            "source": "strategy_lab",
            "capabilities": {"backtest": spec.kind == "trade",
                             "event_study": spec.kind == "event",
                             "paper": False},
        })
    return rows


def _fusion_strategy_rows() -> list[dict[str, Any]]:
    from . import store

    rows = []
    for item in store.list_fusion_strategies(limit=200):
        rows.append({
            "strategy_id": item["strategy_id"],
            "version": int(item["version"]),
            "strategy_type": "trading",
            "category": "fusion",
            "name": item["name"],
            "description": item.get("description", ""),
            "timeframe": "multi",
            "parameters": {},
            "config": item.get("config", {}),
            "execution": item.get("execution", {}),
            "created_at": item.get("updated_at"),
            "lifecycle_status": "research",
            "immutable": True,
            "source": "fusion_strategy_version",
            "capabilities": {"backtest": True, "event_study": False,
                             "paper": True},
        })
    return rows


def _domain_strategy_rows() -> list[dict[str, Any]]:
    """Expose strategies created with the typed domain model without conflating legacy sources."""
    from . import strategy_repository

    rows = []
    for item in strategy_repository.list_latest_definitions(limit=500):
        snapshot = item.get("snapshot") or {}
        definition = snapshot.get("definition") or {}
        kind = item.get("kind", "trading")
        rows.append({
            "strategy_id": item["strategy_id"],
            "version": int(item["version"]),
            "strategy_type": kind,
            "category": "domain",
            "name": item["name"],
            "description": item.get("description", ""),
            "timeframe": definition.get("timeframe", "multi"),
            "parameters": definition,
            "config": {},
            "execution": definition.get("execution", {}),
            "lifecycle_status": item.get("lifecycle", "draft"),
            "immutable": True,
            "source": "strategy_definition_version",
            "digest": item.get("digest"),
            "capabilities": {
                "backtest": kind in ("trading", "combination"),
                "event_study": False,
                "paper": item.get("lifecycle") == "approved" and kind in ("trading", "combination"),
            },
        })
    return rows


def list_strategy_catalog(category: str | None = None) -> dict[str, Any]:
    """聚合现有策略定义，明确来源和能力边界；此接口不触发初始化或审批。"""
    if category not in (None, "research", "fusion", "domain"):
        raise ValueError("category仅支持research、fusion或domain")
    rows = _research_strategy_rows() + _fusion_strategy_rows() + _domain_strategy_rows()
    if category:
        rows = [row for row in rows if row["category"] == category]
    rows.sort(key=lambda row: (row["category"], row["name"], row["strategy_id"]))
    return {
        "items": rows,
        "total": len(rows),
        "categories": {
            "research": sum(row["category"] == "research" for row in rows),
            "fusion": sum(row["category"] == "fusion" for row in rows),
            "domain": sum(row["category"] == "domain" for row in rows),
        },
        "contract_version": 1,
        "writable": False,
        "note": "统一目录聚合旧研究策略、旧融合策略和新领域模型定义；能力标签仅表示目录声明，不代表运行时已完成统一迁移。",
    }
