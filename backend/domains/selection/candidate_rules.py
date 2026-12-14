"""Pure candidate eligibility and score-part derivation rules."""
from __future__ import annotations

from typing import Any, Mapping

import pandas as pd

from domains.selection.scoring import weighted_score


HARD_EXCLUSION_REASONS = (
    "成交额低于策略下限",
    "转债价格低于策略下限",
    "转债价格高于策略上限",
    "溢价率超过策略上限",
    "正股走弱而转债走强，存在补跌风险",
    "债券档案缺失，暂不纳入自动监控",
)


def evaluate_selection_candidate(
    item: Mapping[str, Any],
    filters: Mapping[str, Any],
    enabled_rules: Mapping[str, Any],
    weights: Mapping[str, Any],
    daily: pd.DataFrame | None,
    market_block_reason: str | None = None,
) -> tuple[bool, dict[str, Any]]:
    """Evaluate hard exclusions and derive the canonical candidate score."""
    reasons = list(item.get("reasons") or [])
    if market_block_reason:
        reasons.append(market_block_reason)
    code = str(item.get("code") or "")
    amount = float(item.get("amount") or 0)
    price = float(item.get("price") or 0)
    premium = float(item.get("premium") or 0)
    if amount < float(filters.get("min_amount", 0) or 0):
        reasons.append("成交额低于策略下限")
    if price < float(filters.get("min_price", 0) or 0):
        reasons.append("转债价格低于策略下限")
    if filters.get("max_price") is not None and price > float(filters.get("max_price")):
        reasons.append("转债价格高于策略上限")
    if filters.get("max_premium") is not None and premium > float(filters.get("max_premium")):
        reasons.append("溢价率超过策略上限")
    if (
        filters.get("require_stock_linkage")
        and item.get("stock_linkage") == "bond_up_stock_weak"
    ):
        reasons.append("正股走弱而转债走强，存在补跌风险")

    min_history_days = int(filters.get("min_history_days", 0) or 0)
    history_missing = bool(
        min_history_days > 0 and (daily is None or len(daily) < min_history_days)
    )
    if history_missing:
        reasons.append(f"日线历史不足{min_history_days}个交易日")

    daily_closes = (
        pd.to_numeric(daily["close"], errors="coerce").dropna()
        if daily is not None and "close" in daily
        else pd.Series(dtype=float)
    )
    daily_volumes = (
        pd.to_numeric(daily["volume"], errors="coerce").dropna()
        if daily is not None and "volume" in daily
        else pd.Series(dtype=float)
    )
    prior_2day_score = 0.0
    if len(daily_closes) >= 3:
        prior_return = float(daily_closes.iloc[-1] / daily_closes.iloc[-3] - 1)
        prior_volume_ratio = (
            float(
                daily_volumes.iloc[-1]
                / daily_volumes.iloc[-3:-1].mean()
            )
            if (
                len(daily_volumes) >= 3
                and float(daily_volumes.iloc[-3:-1].mean()) > 0
            )
            else 0.0
        )
        price_component = (
            5.0 if prior_return > 0
            else 3.0 if prior_return >= -0.01
            else 0.0
        )
        volume_component = (
            5.0 if prior_volume_ratio >= 1.2
            else 3.0 if prior_volume_ratio >= 1
            else 1.0
        )
        prior_2day_score = price_component + volume_component
    elif enabled_rules.get("prior_2day_price_volume", False):
        history_missing = True
        reasons.append("前两日量价数据不足，无法确认短线结构")

    structure_score = 10.0 if item.get("higher_high_higher_low_15m") else 0.0
    second_bottom_score = 10.0 if item.get("second_bottom_confirmed_15m") else 0.0
    if item.get("profile_known") is False:
        reasons.append("债券档案缺失，暂不纳入自动监控")

    hard_excluded = (
        any(reason in reasons for reason in HARD_EXCLUSION_REASONS)
        or history_missing
        or bool(market_block_reason)
    )
    if hard_excluded:
        return False, {
            "code": code, "name": item.get("name"), "reasons": reasons,
        }

    score_item = dict(item)
    score_parts = dict(item.get("score_parts") or {})
    score_parts["prior_2day_price_volume"] = prior_2day_score
    score_parts["higher_high_higher_low"] = structure_score
    score_parts["second_bottom_15m"] = second_bottom_score
    score_item["score_parts"] = score_parts
    score = weighted_score(score_item, weights, enabled_rules)
    return True, {**score_item, "score": score, "reasons": reasons}


__all__ = ["HARD_EXCLUSION_REASONS", "evaluate_selection_candidate"]
