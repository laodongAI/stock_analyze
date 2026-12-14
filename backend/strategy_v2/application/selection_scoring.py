"""Deterministic top-10 scoring engine for V2 selection contracts."""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, Mapping, Sequence


class SelectionScoringError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class SelectionResult:
    status: str
    snapshot_id: str
    target_count: int
    candidates: tuple[dict[str, Any], ...]
    selected: tuple[dict[str, Any], ...]
    excluded: tuple[dict[str, Any], ...]
    blockers: tuple[str, ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "snapshot_id": self.snapshot_id,
            "target_count": self.target_count,
            "candidate_count": len(self.candidates),
            "selected_count": len(self.selected),
            "candidates": list(self.candidates),
            "selected": list(self.selected),
            "excluded": list(self.excluded),
            "blockers": list(self.blockers),
        }


def rank_candidates(
    contract: Mapping[str, Any],
    candidates: Sequence[Mapping[str, Any]],
    *,
    snapshot_id: str,
) -> SelectionResult:
    """Rank a frozen candidate universe using pre-normalized 0..100 factor scores.

    Missing factors are exclusions, never silently reweighted. If fewer than the
    contract target remain eligible, no partial selection is published.
    """
    if not isinstance(snapshot_id, str) or not snapshot_id.strip():
        raise SelectionScoringError("snapshot_id 必填")
    target = contract.get("target_count")
    if target != 10:
        raise SelectionScoringError("V2 选债目标必须固定为 10 只")
    filters = contract.get("filters")
    factors = contract.get("score_factors")
    if not isinstance(filters, Mapping) or not isinstance(factors, list) or not factors:
        raise SelectionScoringError("选债 contract 缺少 filters 或 score_factors")
    weights: dict[str, float] = {}
    for item in factors:
        if not isinstance(item, Mapping) or not isinstance(item.get("factor"), str):
            raise SelectionScoringError("评分因子定义无效")
        factor = item["factor"]
        weight = item.get("weight")
        if factor in weights or not isinstance(weight, (int, float)) or isinstance(weight, bool):
            raise SelectionScoringError("评分因子重复或权重无效")
        weight = float(weight)
        if not math.isfinite(weight) or weight < 0:
            raise SelectionScoringError("评分因子权重必须是非负有限数")
        weights[factor] = weight
    total_weight = sum(weights.values())
    if total_weight <= 0:
        raise SelectionScoringError("评分因子权重合计必须大于 0")

    seen: set[str] = set()
    scored: list[dict[str, Any]] = []
    excluded: list[dict[str, Any]] = []
    for row in candidates:
        symbol = str(row.get("symbol") or "").strip()
        if not symbol:
            raise SelectionScoringError("候选代码不能为空")
        if symbol in seen:
            raise SelectionScoringError(f"候选代码重复: {symbol}")
        seen.add(symbol)
        reasons: list[str] = []
        amount = row.get("amount")
        history_days = row.get("history_days")
        if not isinstance(amount, (int, float)) or isinstance(amount, bool) or not math.isfinite(float(amount)):
            reasons.append("amount_missing_or_invalid")
        elif filters.get("min_amount") is not None and float(amount) < float(filters["min_amount"]):
            reasons.append("amount_below_minimum")
        if not isinstance(history_days, (int, float)) or isinstance(history_days, bool) or not math.isfinite(float(history_days)):
            reasons.append("history_days_missing_or_invalid")
        elif filters.get("min_hist_days") is not None and float(history_days) < float(filters["min_hist_days"]):
            reasons.append("history_below_minimum")
        raw_scores = row.get("factor_scores")
        if not isinstance(raw_scores, Mapping):
            reasons.append("factor_scores_missing")
            raw_scores = {}
        factor_evidence: dict[str, float] = {}
        weighted = 0.0
        for factor, weight in weights.items():
            value = raw_scores.get(factor)
            if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(float(value)):
                reasons.append(f"factor_missing:{factor}")
                continue
            numeric = float(value)
            if not 0.0 <= numeric <= 100.0:
                reasons.append(f"factor_out_of_range:{factor}")
                continue
            factor_evidence[factor] = numeric
            weighted += numeric * weight
        if reasons:
            excluded.append({"symbol": symbol, "reasons": sorted(set(reasons))})
            continue
        scored.append({
            "symbol": symbol,
            "score": round(weighted / total_weight, 8),
            "amount": float(amount),
            "history_days": float(history_days),
            "factor_scores": factor_evidence,
            "snapshot_id": snapshot_id,
        })

    scored.sort(key=lambda item: (-item["score"], -item["amount"], item["symbol"]))
    ready = len(scored) >= target
    selected = tuple(scored[:target]) if ready else ()
    blockers = () if ready else (f"eligible_candidates_below_target:{len(scored)}/{target}",)
    return SelectionResult(
        status="ready" if ready else "insufficient_candidates",
        snapshot_id=snapshot_id,
        target_count=target,
        candidates=tuple(scored),
        selected=selected,
        excluded=tuple(sorted(excluded, key=lambda item: item["symbol"])),
        blockers=blockers,
    )
