"""Application use case for evaluating an approved paper-entry decision.

The service owns the orchestration between the compiled behavior runtime, staged
position sizing, and the account risk gate. Persistence and market-data access
remain ports supplied by the composition root.
"""
from __future__ import annotations

from typing import Any, Callable, Mapping


class FusionPaperEntryDecisionService:
    """Evaluate one bond/strategy candidate without performing persistence."""

    def __init__(
        self,
        *,
        evaluate_strategy: Callable[..., Mapping[str, Any]],
        target_position_ratio: Callable[[Mapping[str, Any], float], float],
        evaluate_entry_capacity: Callable[..., Mapping[str, Any]],
    ) -> None:
        self._evaluate_strategy = evaluate_strategy
        self._target_position_ratio = target_position_ratio
        self._evaluate_entry_capacity = evaluate_entry_capacity

    def evaluate(
        self,
        *,
        bars: Any,
        now: Any,
        stock_1m: Any,
        market_5m: Any,
        market_15m: Any,
        previous_day: Any,
        strategy_config: Mapping[str, Any],
        current_ratio: float,
        current_quantity: int,
        configured_quantity: int,
        account_snapshot: Mapping[str, Any] | None,
        strategy_id: str,
        strategy_version: int,
        code: str,
        current_price: float,
        stop_loss_pct: float | None,
        max_single_position_ratio: float,
        max_total_exposure: float,
        max_daily_loss_ratio: float,
        max_trade_risk_ratio: float,
    ) -> dict[str, Any]:
        """Return the behavior decision, staged target and risk decision.

        A non-BUY or unavailable fusion decision is a normal non-actionable
        result. Risk evaluation is deliberately not called for such candidates.
        """
        behavior = self._evaluate_strategy(
            bars,
            now,
            stock_1m=stock_1m,
            market_5m=market_5m,
            market_15m=market_15m,
            previous_day=previous_day,
            strategy_config=strategy_config,
            position_ratio=current_ratio,
        )
        if (
            behavior.get("action") != "BUY"
            or behavior.get("runtime", {}).get("fusion_available") is not True
        ):
            return {
                "actionable": False,
                "behavior": behavior,
                "target_quantity": current_quantity,
                "risk": None,
            }

        if not behavior.get("runtime", {}).get("signal_bar_at"):
            return {
                "actionable": False,
                "missing_signal_bar": True,
                "behavior": behavior,
                "target_quantity": current_quantity,
                "risk": None,
            }

        target_ratio = float(self._target_position_ratio(behavior, current_ratio))
        # 首次只允许20%试探仓；后续由统一阶段映射提升至50%/100%。
        if current_quantity == 0:
            target_ratio = min(target_ratio, 0.20)
        target_quantity = int(int(configured_quantity) * target_ratio // 10) * 10

        risk = self._evaluate_entry_capacity(
            strategy_id,
            int(strategy_version),
            str(code),
            float(current_price or 0),
            int(current_quantity),
            int(target_quantity),
            account_snapshot,
            stop_loss_pct=stop_loss_pct,
            max_single_position_ratio=float(max_single_position_ratio),
            max_total_exposure=float(max_total_exposure),
            max_daily_loss_ratio=float(max_daily_loss_ratio),
            max_trade_risk_ratio=float(max_trade_risk_ratio),
        )
        return {
            "actionable": True,
            "behavior": behavior,
            "target_quantity": int(risk["target_quantity"]) if risk.get("allowed") else target_quantity,
            "risk": risk,
        }


__all__ = ["FusionPaperEntryDecisionService"]
