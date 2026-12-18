"""Deterministic top-10 scoring engine with V1 percentile-rank semantics."""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, Mapping, Sequence

from backend.strategy_v2.application.selection_hard_filters import evaluate_hard_filters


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
            "status": self.status, "snapshot_id": self.snapshot_id,
            "target_count": self.target_count, "candidate_count": len(self.candidates),
            "selected_count": len(self.selected), "candidates": list(self.candidates),
            "selected": list(self.selected), "excluded": list(self.excluded),
            "blockers": list(self.blockers),
        }


def _finite(value: Any) -> float | None:
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(float(value)):
        return None
    return float(value)


def _percentile_ranks(values: Mapping[str, float | None]) -> dict[str, float]:
    """Pandas Series.rank(pct=True, method='average').fillna(0) equivalent."""
    ordered = sorted((value, symbol) for symbol, value in values.items() if value is not None)
    result = {symbol: 0.0 for symbol in values}
    count = len(ordered)
    cursor = 0
    while cursor < count:
        end = cursor + 1
        while end < count and ordered[end][0] == ordered[cursor][0]:
            end += 1
        average_rank = ((cursor + 1) + end) / 2.0
        percentile = average_rank / count
        for _, symbol in ordered[cursor:end]:
            result[symbol] = percentile
        cursor = end
    return result


def rank_candidates(
    contract: Mapping[str, Any],
    candidates: Sequence[Mapping[str, Any]],
    *,
    snapshot_id: str,
) -> SelectionResult:
    """Rank a frozen universe using cross-sectional percentile ranks per factor.

    This mirrors V1's rank(pct=True, average ties, missing->0) weighted sum.
    The V2 top-10 requirement intentionally refuses to publish a partial list.
    """
    if not isinstance(snapshot_id, str) or not snapshot_id.strip():
        raise SelectionScoringError("snapshot_id 必填")
    target = contract.get("target_count")
    if target != 10:
        raise SelectionScoringError("V2 选债目标必须固定为 10 只")
    filters, factors = contract.get("filters"), contract.get("score_factors")
    if not isinstance(filters, Mapping) or not isinstance(factors, list) or not factors:
        raise SelectionScoringError("选债 contract 缺少 filters 或 score_factors")
    weights: dict[str, float] = {}
    for item in factors:
        if not isinstance(item, Mapping) or not isinstance(item.get("factor"), str):
            raise SelectionScoringError("评分因子定义无效")
        factor, weight = item["factor"], item.get("weight")
        if factor in weights or _finite(weight) is None or float(weight) < 0:
            raise SelectionScoringError("评分因子重复或权重无效")
        weights[factor] = float(weight)
    total_weight = sum(max(0.0, weight) for weight in weights.values()) or 1.0

    hard_filter_config = contract.get("hard_filters")
    if hard_filter_config is None and isinstance(filters.get("hard_filters"), Mapping):
        hard_filter_config = filters.get("hard_filters")
    hard_filters_enabled = isinstance(hard_filter_config, Mapping) and hard_filter_config.get("enabled") is True
    hard_filter_thresholds = ({key: value for key, value in hard_filter_config.items() if key != "enabled"} if hard_filters_enabled else None)
    seen: set[str] = set()
    eligible: list[dict[str, Any]] = []
    excluded: list[dict[str, Any]] = []
    for row in candidates:
        symbol = str(row.get("symbol") or "").strip()
        if not symbol:
            raise SelectionScoringError("候选代码不能为空")
        if symbol in seen:
            raise SelectionScoringError(f"候选代码重复: {symbol}")
        seen.add(symbol)
        reasons: list[str] = []
        hard_filter_evidence = None
        if hard_filters_enabled:
            hard_filter_evidence = evaluate_hard_filters(row, hard_filter_thresholds)
            if not hard_filter_evidence["passed"]:
                excluded.append({"symbol": symbol, "reasons": list(hard_filter_evidence["reasons"]), "hard_filter": hard_filter_evidence})
                continue
        amount, history_days = _finite(row.get("amount")), _finite(row.get("history_days"))
        if amount is None:
            reasons.append("amount_missing_or_invalid")
        elif filters.get("min_amount") is not None and amount < float(filters["min_amount"]):
            reasons.append("amount_below_minimum")
        if history_days is None:
            reasons.append("history_days_missing_or_invalid")
        elif filters.get("min_hist_days") is not None and history_days < float(filters["min_hist_days"]):
            reasons.append("history_below_minimum")
        if reasons:
            excluded.append({"symbol": symbol, "reasons": reasons})
            continue
        raw = row.get("factor_values")
        if not isinstance(raw, Mapping):
            raw = {}
        eligible.append({
            "symbol": symbol, "amount": amount, "history_days": history_days,
            "raw_factor_values": {factor: _finite(raw.get(factor)) for factor in weights},
            "hard_filter": hard_filter_evidence,
        })

    ranks_by_factor: dict[str, dict[str, float]] = {}
    for factor in weights:
        ranks_by_factor[factor] = _percentile_ranks({
            item["symbol"]: item["raw_factor_values"][factor] for item in eligible
        })

    scored: list[dict[str, Any]] = []
    for item in eligible:
        symbol = item["symbol"]
        normalized = {factor: round(ranks_by_factor[factor][symbol] * 100.0, 8)
                      for factor in weights}
        score = sum(normalized[factor] / 100.0 * weight for factor, weight in weights.items()) / total_weight
        scored.append({
            "symbol": symbol, "score": round(score, 8),
            "amount": item["amount"], "history_days": item["history_days"],
            "factor_values": item["raw_factor_values"],
            "factor_scores": normalized, "snapshot_id": snapshot_id,
        })
    scored.sort(key=lambda item: (-item["score"], -item["amount"], item["symbol"]))
    ready = len(scored) >= target
    selected = tuple(scored[:target]) if ready else ()
    blockers = () if ready else (f"eligible_candidates_below_target:{len(scored)}/{target}",)
    return SelectionResult(
        status="ready" if ready else "insufficient_candidates",
        snapshot_id=snapshot_id, target_count=target,
        candidates=tuple(scored), selected=selected,
        excluded=tuple(sorted(excluded, key=lambda item: item["symbol"])),
        blockers=blockers,
    )
