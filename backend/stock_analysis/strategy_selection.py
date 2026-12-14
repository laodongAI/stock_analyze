# -*- coding: utf-8 -*-
"""Per-combination convertible-bond selection pools with isolated snapshots."""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Any, Mapping

import pandas as pd

from application.ports.selection_runs import SelectionRunRepository
from domains.selection.performance import (
    forward_performance_from_frame as _domain_forward_performance,
)
from domains.selection.candidate_rules import evaluate_selection_candidate
from domains.selection.scoring import weighted_score as _domain_weighted_score
from infrastructure.persistence.repositories.v1_strategy_selection import (
    SQLiteV1StrategySelectionRepository,
)

from . import bonds, paper_watchlist, store, strategy_repository
from .strategy_domain import StrategyKind

_selection_repository: SelectionRunRepository | None = None


def _get_selection_repository() -> SelectionRunRepository:
    global _selection_repository
    if _selection_repository is None:
        _selection_repository = SQLiteV1StrategySelectionRepository(
            lambda: store.connect(),
        )
    return _selection_repository


def ensure_schema() -> None:
    """兼容入口：委托 Infrastructure 初始化选债快照表。"""
    return _get_selection_repository().ensure_schema()


def _fetch_spot():
    spot = bonds.fetch_bond_spot()
    if spot is None or getattr(spot, "empty", True):
        return spot
    spot = spot.copy()
    if "price" not in spot.columns and "trade" in spot.columns:
        spot = spot.rename(columns={"trade": "price"})
    if "chg_pct" not in spot.columns and "changepercent" in spot.columns:
        spot = spot.rename(columns={"changepercent": "chg_pct"})
    if "code" in spot.columns:
        spot["code"] = spot["code"].astype(str)
    required = {"premium", "stock_code", "stock_chg"}
    if not required.issubset(spot.columns):
        comparison = bonds.fetch_comparison()
        if comparison is not None and not comparison.empty and "code" in comparison.columns:
            comparison = comparison.copy()
            comparison["code"] = comparison["code"].astype(str)
            extra = [field for field in ("code", "premium", "stock_code", "stock_chg")
                     if field in comparison.columns]
            spot = spot.merge(comparison[extra].drop_duplicates("code", keep="last"),
                              on="code", how="left", suffixes=("", "_comparison"))
    return spot


def _weighted_score(item: Mapping[str, Any], weights: Mapping[str, Any],
                    enabled_rules: Mapping[str, Any] | None = None) -> float:
    """兼容入口：委托 Selection Domain 执行规范化因子评分。"""
    return _domain_weighted_score(item, weights, enabled_rules)


def run_combination_selection(combination_id: str, version: int) -> dict[str, Any]:
    """Rank and persist a distinct ten-bond pool for one immutable combination version."""
    combo = strategy_repository.get_version(combination_id, version)
    if not combo or combo.get("kind") != StrategyKind.COMBINATION.value:
        raise ValueError("策略组合版本不存在")
    if combo.get("lifecycle") == "disabled":
        raise ValueError("已停用组合不能运行选债")
    definition = combo["snapshot"].get("definition") or {}
    selection_ref = (definition.get("refs") or {}).get("selection") or {}
    selection_id = str(selection_ref.get("strategy_id") or "")
    selection_version = int(selection_ref.get("version") or 0)
    asset = strategy_repository.get_version(selection_id, selection_version)
    if not asset or asset.get("kind") != StrategyKind.SELECTION.value:
        raise ValueError("组合绑定的选债策略版本不存在或类型错误")
    if asset.get("lifecycle") == "disabled":
        raise ValueError("组合绑定的选债策略版本已停用")
    selection = asset["snapshot"].get("definition") or {}
    filters = selection.get("filters") or {}
    weights = (selection.get("ranking") or {}).get("weights") or {}
    enabled_rules = selection.get("factors") or {}
    market_state = "not_checked"
    market_block_reason = ""
    if enabled_rules.get("market_regime", False):
        from .fusion_paper_engine import growth_index_market_gate
        market_gate = growth_index_market_gate()
        if not market_gate.get("available"):
            raise ValueError("市场状态数据不可用，不能执行启用了市场过滤的选债策略：" + str(market_gate.get("reason") or "未知原因"))
        if market_gate.get("risk_off") and market_gate.get("five_minute_warning"):
            market_state = "high_risk"
        elif market_gate.get("risk_off"):
            market_state = "bear"
        elif market_gate.get("buy_environment"):
            market_state = "bull"
        else:
            market_state = "range"
        allowed_states = selection.get("market_states") or ["bull", "range"]
        if market_state not in allowed_states:
            market_block_reason = f"当前市场状态为{market_state}，不在策略允许范围"
    spot = _fetch_spot()
    ranked = paper_watchlist.rank_watchlist_candidates(spot, limit=1000)
    candidates = list(ranked.get("candidates") or [])
    accepted, excluded = [], list(ranked.get("excluded") or [])
    source_candidate_count = len(candidates) + len(excluded)
    needs_daily = (
        int(filters.get("min_history_days", 0) or 0) > 0
        or enabled_rules.get("prior_2day_price_volume", False)
    )
    for item in candidates:
        code = str(item.get("code") or "")
        daily = store.load_daily("bond", code) if needs_daily else None
        is_accepted, evaluated = evaluate_selection_candidate(
            item, filters, enabled_rules, weights, daily, market_block_reason,
        )
        if is_accepted:
            accepted.append(evaluated)
        else:
            excluded.append(evaluated)
    accepted.sort(key=lambda x: (float(x["score"]), float(x.get("amount") or 0)), reverse=True)
    selected = accepted[:10]
    # Accepted candidates outside the top ten are also exclusions and must carry an explicit reason.
    ranked_out = []
    for rank, item in enumerate(accepted[10:], start=11):
        ranked_out.append({**item, "excluded": True,
                           "reasons": list(item.get("reasons") or [])
                           + [f"综合评分排名第{rank}，未进入前10名"]})
    persisted_items = accepted[:10] + ranked_out + [
        {**item, "score": float(item.get("score") or 0), "excluded": True}
        for item in excluded
    ]
    as_of = str(ranked.get("as_of") or datetime.now(timezone.utc).isoformat())
    rule_version = str(asset["digest"])
    run_id = uuid.uuid4().hex
    state = "ready" if len(selected) == 10 else "insufficient_candidates"
    reason = "" if len(selected) == 10 else f"符合条件的候选仅{len(selected)}只，未达到10只；不应自动启动该组合"
    excluded_count = max(0, len(persisted_items) - len(selected))
    created_at = datetime.now(timezone.utc).isoformat()
    run_record = {
        "run_id": run_id,
        "combination_id": combination_id,
        "combination_version": int(version),
        "selection_strategy_id": selection_id,
        "selection_version": selection_version,
        "as_of": as_of,
        "rule_version": rule_version,
        "market_state": market_state,
        "candidate_count": source_candidate_count,
        "excluded_count": excluded_count,
        "selected_count": len(selected),
        "state": state,
        "reason": reason,
        "created_at": created_at,
    }
    persistence_result = _get_selection_repository().persist_run(
        run_record, persisted_items, selected,
    )
    previous_ranks = persistence_result["previous_ranks"]
    current_ranks = persistence_result["current_ranks"]
    change_count = persistence_result["change_count"]

    # Mirror the complete server-generated selection result into V2's immutable
    # monitor-pool evidence store. This includes selected, rank-excluded and
    # hard-filtered candidates; the older selection tables remain the source
    # for the existing V1 UI/history during migration.
    monitor_snapshot_id = None
    monitor_snapshot_error = None
    try:
        import os
        import hashlib
        from backend.strategy_v2.infrastructure.monitor_pool_repository import MonitorPoolRepository
        universe_revision = hashlib.sha256(json.dumps({
            "as_of": as_of,
            "candidate_symbols": sorted(
                str(item.get("code") or "").strip()
                for item in persisted_items if str(item.get("code") or "").strip()
            ),
            "selection_rule_hash": rule_version,
            "source": "paper_watchlist.rank_watchlist_candidates",
        }, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
        members = []
        for rank, item in enumerate(persisted_items, start=1):
            code = str(item.get("code") or "").strip()
            if not code:
                continue
            reasons = list(item.get("reasons") or [])
            selected_flag = rank <= 10 and not bool(item.get("excluded"))
            blocked = any(
                ("风控" in str(reason)) or ("市场状态" in str(reason))
                or ("赎回" in str(reason)) or ("到期" in str(reason))
                for reason in reasons
            )
            members.append({
                "symbol": code,
                "membership": "selected" if selected_flag else "blocked" if blocked else "excluded",
                "score": float(item.get("score") or 0.0),
                "rank": rank,
                "reason_code": (
                    "SELECTED_TOP10" if selected_flag else
                    "SELECTION_BLOCKED" if blocked else "SELECTION_FILTERED"
                ),
                "reasons": reasons,
                "evidence": {
                    "name": str(item.get("name") or ""),
                    "score_parts": item.get("score_parts") or {},
                    "selection_snapshot": item,
                    "combination_id": combination_id,
                    "combination_version": int(version),
                    "selection_strategy_id": selection_id,
                    "selection_strategy_version": selection_version,
                    "selection_rule_hash": rule_version,
                    "universe_revision": universe_revision,
                    "market_state": market_state,
                },
            })
        if members:
            monitor_snapshot = MonitorPoolRepository(
                os.getenv("STRATEGY_V2_DB_PATH", "data_cache/strategy_v2.db")
            ).record_snapshot(
                pool_id=f"combination:{combination_id}:v{int(version)}",
                as_of=as_of,
                source="stock_analysis.strategy_selection.run_combination_selection",
                universe_revision=universe_revision,
                members=members,
                run_id=run_id,
            )
            monitor_snapshot_id = monitor_snapshot["pool_snapshot_id"]
        else:
            monitor_snapshot_error = "selection result contained no auditable candidate members"
    except Exception as exc:
        # Never hide a split-brain result: selection is already committed in
        # the legacy store, so expose the failed V2 mirror explicitly.
        monitor_snapshot_error = f"{type(exc).__name__}: {exc}"
    return {
        "run_id": run_id, "combination_id": combination_id, "combination_version": int(version),
        "selection_strategy_id": selection_id, "selection_version": selection_version,
        "as_of": as_of, "rule_version": rule_version, "market_state": market_state,
        "candidate_count": source_candidate_count, "excluded_count": excluded_count, "selected_count": len(selected), "state": state, "reason": reason,
        "monitor_pool_snapshot_id": monitor_snapshot_id,
        "monitor_pool_snapshot_error": monitor_snapshot_error,
        "change_count": change_count,
        "items": [{
            "code": str(item.get("code") or ""), "name": str(item.get("name") or ""),
            "rank": rank, "score": float(item["score"]),
            "reasons": list(item.get("reasons") or []),
            "score_parts": item.get("score_parts") or {}, "snapshot": item,
        } for rank, item in enumerate(accepted[:10], start=1)],
    }


def get_combination_selection_pool(combination_id: str, version: int | None = None) -> dict[str, Any]:
    """兼容入口：读取选债快照、历史运行和排名变更。"""
    return _get_selection_repository().get_pool(combination_id, version)


def _forward_performance_from_frame(daily, base_price: float, as_of: str) -> dict[str, Any]:
    """兼容入口：委托 Selection Domain 计算前瞻表现。"""
    return _domain_forward_performance(daily, base_price, as_of)


def _forward_performance(code: str, base_price: float, as_of: str) -> dict[str, Any]:
    """Single-code wrapper retained for focused tests and diagnostics."""
    return _forward_performance_from_frame(store.load_daily("bond", code), base_price, as_of)


def _forward_performance_batch(candidates: list[dict[str, Any]], as_of: str) -> dict[str, dict[str, Any]]:
    """兼容入口：通过 V1 MarketBar Repository 一次读取候选债券前瞻日线。"""
    codes = sorted({
        str(item.get("code") or "")
        for item in candidates if item.get("code")
    })
    if not codes:
        return {}
    selection_date = pd.Timestamp(as_of).date().isoformat()
    daily = store._get_market_bar_repository().load_daily_history_for_codes(
        "bond", codes, selection_date,
    )
    grouped = {
        str(code): frame.drop(columns=["code"]).reset_index(drop=True)
        for code, frame in daily.groupby("code")
    } if not daily.empty else {}
    output = {}
    for item in candidates:
        code = str(item.get("code") or "")
        base_price = float(item.get("snapshot", {}).get("price") or 0)
        output[code] = _forward_performance_from_frame(
            grouped.get(code, pd.DataFrame()), base_price, as_of,
        )
    return output

def review_combination_selection_run(combination_id: str, run_id: str) -> dict[str, Any]:
    run, candidates = _get_selection_repository().get_run_for_review(
        combination_id, run_id,
    )
    if not run:
        raise ValueError("该组合的选债快照不存在")
    forward_map = _forward_performance_batch(candidates, run[1])
    for item in candidates:
        item["forward_performance"] = forward_map.get(item["code"], {"state": "no_daily_data", "horizons": {}})
    selected_rows = [item for item in candidates if item["selected"]]
    performance_summary: dict[str, Any] = {}
    for horizon in ("1d", "3d", "5d"):
        values = [
            item["forward_performance"]["horizons"][horizon]["close_return_pct"]
            for item in selected_rows
            if item["forward_performance"]["horizons"].get(horizon, {}).get("state") == "ready"
        ]
        performance_summary[horizon] = {
            "sample_count": len(values),
            "average_close_return_pct": round(sum(values) / len(values), 4) if values else None,
            "positive_ratio_pct": round(sum(value > 0 for value in values) / len(values) * 100, 2) if values else None,
        }
    return {
        "run_id": run_id, "combination_id": combination_id,
        "combination_version": int(run[0]), "as_of": run[1],
        "selected_count": int(run[2]), "state": run[3], "market_state": run[4],
        "candidates": candidates, "selected_performance_summary": performance_summary,
        "performance_basis": "按选债时点之后的下一个交易日起，使用已落库日线收盘/最高/最低价计算；未满对应交易日数显示待观察",
    }
