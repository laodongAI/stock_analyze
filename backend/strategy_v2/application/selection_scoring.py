"""Deterministic selection scoring with legacy and ranged-universe semantics."""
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
    min_count: int
    max_count: int
    cash_reserve_ratio: float
    execution_ready: bool

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status, "snapshot_id": self.snapshot_id,
            "target_count": self.target_count, "min_count": self.min_count,
            "max_count": self.max_count, "cash_reserve_ratio": self.cash_reserve_ratio,
            "execution_ready": self.execution_ready,
            "selection_mode": "partial_cash_reserve" if 0 < len(self.selected) < self.target_count else "target_filled",
            "candidate_count": len(self.candidates), "selected_count": len(self.selected),
            "candidates": list(self.candidates), "selected": list(self.selected),
            "excluded": list(self.excluded), "blockers": list(self.blockers),
        }


def _finite(value: Any) -> float | None:
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(float(value)):
        return None
    return float(value)


def _percentile_ranks(values: Mapping[str, float | None]) -> dict[str, float]:
    """Pandas Series.rank(pct=True, average ties, missing->0) equivalent."""
    ordered = sorted((value, symbol) for symbol, value in values.items() if value is not None)
    result = {symbol: 0.0 for symbol in values}
    count, cursor = len(ordered), 0
    while cursor < count:
        end = cursor + 1
        while end < count and ordered[end][0] == ordered[cursor][0]:
            end += 1
        percentile = (((cursor + 1) + end) / 2.0) / count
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
    """Rank a frozen universe. Missing min/max retain exact legacy target semantics."""
    if not isinstance(snapshot_id, str) or not snapshot_id.strip():
        raise SelectionScoringError("snapshot_id 必填")
    target = contract.get("target_count")
    if not isinstance(target, int) or isinstance(target, bool) or not 1 <= target <= 50:
        raise SelectionScoringError("选债目标数量必须为1..50")
    minimum, maximum = contract.get("min_count", target), contract.get("max_count", target)
    if (not isinstance(minimum, int) or isinstance(minimum, bool)
            or not isinstance(maximum, int) or isinstance(maximum, bool)
            or not 1 <= minimum <= target <= maximum <= 50):
        raise SelectionScoringError("选债数量范围必须满足1 <= min_count <= target_count <= max_count <= 50")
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
    total_weight = sum(weights.values()) or 1.0

    hard_filter_config = contract.get("hard_filters")
    if hard_filter_config is None and isinstance(filters.get("hard_filters"), Mapping):
        hard_filter_config = filters.get("hard_filters")
    hard_filters_enabled = isinstance(hard_filter_config, Mapping) and hard_filter_config.get("enabled") is True
    hard_filter_thresholds = (
        {key: value for key, value in hard_filter_config.items() if key != "enabled"}
        if hard_filters_enabled else None
    )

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
        hard_evidence = None
        if hard_filters_enabled:
            hard_evidence = evaluate_hard_filters(row, hard_filter_thresholds)
            if not hard_evidence["passed"]:
                excluded.append({"symbol": symbol, "reasons": list(hard_evidence["reasons"]),
                                 "hard_filter": hard_evidence})
                continue
        reasons: list[str] = []
        amount, history_days = _finite(row.get("amount")), _finite(row.get("history_days"))
        if amount is None:
            reasons.append("amount_missing_or_invalid")
        elif filters.get("min_amount") is not None and amount < float(filters["min_amount"]):
            reasons.append("amount_below_minimum")
        if history_days is None:
            reasons.append("history_days_missing_or_invalid")
        elif filters.get("min_hist_days") is not None and history_days < float(filters["min_hist_days"]):
            reasons.append("history_below_minimum")
        price, premium = _finite(row.get("price")), _finite(row.get("premium_pct"))
        if filters.get("min_price") is not None:
            if price is None: reasons.append("price_missing_or_invalid")
            elif price < float(filters["min_price"]): reasons.append("price_below_minimum")
        if filters.get("max_price") is not None:
            if price is None and "price_missing_or_invalid" not in reasons: reasons.append("price_missing_or_invalid")
            elif price is not None and price > float(filters["max_price"]): reasons.append("price_above_maximum")
        if filters.get("max_premium") is not None:
            if premium is None: reasons.append("premium_missing_or_invalid")
            elif premium > float(filters["max_premium"]): reasons.append("premium_above_maximum")
        if filters.get("require_stock_linkage") is True and not str(row.get("stock_code") or "").strip():
            reasons.append("stock_linkage_missing")
        if reasons:
            excluded.append({"symbol": symbol, "reasons": reasons})
            continue
        raw = row.get("factor_values")
        if not isinstance(raw, Mapping):
            raw = {}
        required_factor_evidence = contract.get("required_factor_evidence", [])
        if (not isinstance(required_factor_evidence, list)
                or any(not isinstance(item, str) or not item for item in required_factor_evidence)):
            raise SelectionScoringError("required_factor_evidence 必须是字符串数组")
        missing_factors = [
            factor for factor in required_factor_evidence
            if _finite(raw.get(factor)) is None
        ]
        if missing_factors:
            excluded.append({
                "symbol": symbol,
                "reasons": ["factor_evidence_missing:" + ",".join(missing_factors)],
            })
            continue
        eligible.append({
            "symbol": symbol, "amount": amount, "history_days": history_days,
            "raw_factor_values": {factor: _finite(raw.get(factor)) for factor in weights},
            "hard_filter": hard_evidence,
        })

    ranks_by_factor = {
        factor: _percentile_ranks({item["symbol"]: item["raw_factor_values"][factor] for item in eligible})
        for factor in weights
    }
    scored: list[dict[str, Any]] = []
    for item in eligible:
        symbol = item["symbol"]
        normalized = {factor: round(ranks_by_factor[factor][symbol] * 100.0, 8) for factor in weights}
        score = sum(normalized[factor] / 100.0 * weight for factor, weight in weights.items()) / total_weight
        scored.append({
            "symbol": symbol, "score": round(score, 8),
            "amount": item["amount"], "history_days": item["history_days"],
            "factor_values": item["raw_factor_values"], "factor_scores": normalized,
            "snapshot_id": snapshot_id, "hard_filter": item["hard_filter"],
        })
    scored.sort(key=lambda item: (-item["score"], -item["amount"], item["symbol"]))
    execution_ready = len(scored) >= minimum
    selected = tuple(scored[:maximum]) if execution_ready else ()
    cash_reserve_ratio = max(0.0, (target - len(selected)) / target)
    blockers = () if execution_ready else (f"eligible_candidates_below_minimum:{len(scored)}/{minimum}",)
    return SelectionResult(
        status="ready" if execution_ready else "insufficient_candidates",
        snapshot_id=snapshot_id, target_count=target, min_count=minimum,
        max_count=maximum, cash_reserve_ratio=round(cash_reserve_ratio, 8),
        execution_ready=execution_ready, candidates=tuple(scored), selected=selected,
        excluded=tuple(sorted(excluded, key=lambda item: item["symbol"])), blockers=blockers,
    )
