"""Application use cases for approved fusion-paper evaluation and execution commands."""
from __future__ import annotations

from typing import Any, Mapping


class FusionPaperExecutionService:
    """Own HTTP-independent orchestration for the legacy paper execution ledger."""

    def __init__(self, gateway: Any, *, evaluate_candidate_policy: Any = None) -> None:
        self._gateway = gateway
        if evaluate_candidate_policy is None:
            from domains.trading.paper_risk import evaluate_live_candidate
            evaluate_candidate_policy = evaluate_live_candidate
        self._evaluate_candidate_policy = evaluate_candidate_policy

    def evaluate_candidate(self, body: Mapping[str, Any]) -> dict:
        snapshot = body.get("snapshot", {})
        account = body.get("account", {})
        policy = body.get("policy", {})
        if not isinstance(snapshot, Mapping) or not isinstance(account, Mapping) or not isinstance(policy, Mapping):
            raise ValueError("snapshot/account/policy必须是对象")
        strategy_id = str(snapshot.get("strategy_id", ""))
        version = int(snapshot.get("strategy_version", 0))
        regime = str(snapshot.get("market_regime", "unknown"))
        approval = self._gateway.select_approved_variant(strategy_id, version, regime)
        if approval and str(snapshot.get("variant_key", "")) != approval["variant_key"]:
            approval = None
        result = self._evaluate_candidate_policy(snapshot, account, policy, approval)
        if approval:
            result["selected_variant"] = approval
        event = {
            "event_type": "signal" if result["allowed"] else "risk_reject",
            "code": result["code"],
            "strategy_id": strategy_id,
            "strategy_version": version,
            "occurred_at": result["as_of"],
            "market_regime": regime,
            "signal_score": result["signal_score"],
            "price": snapshot.get("price"),
            "quantity": result["quantity"],
            "amount": result["estimated_amount"],
            "reason": ";".join(result["reasons"]),
            "decision": result,
        }
        result["event"] = self._gateway.record_paper_event(event)
        return result


    def select_variant(self, strategy_id: str, version: int, regime: str) -> dict:
        if regime not in ("bull", "sideways", "bear", "high_risk"):
            raise ValueError("市场状态不合法")
        selected = self._gateway.select_approved_variant(strategy_id, version, regime)
        if not selected:
            return {
                "approved": False, "strategy_id": strategy_id,
                "version": version, "regime": regime,
                "reason": "该策略版本在当前市场状态下没有已批准组合",
            }
        return {
            "approved": True, "strategy_id": strategy_id,
            "version": version, "regime": regime, "selection": selected,
        }

    def approve_variant(self, body: Mapping[str, Any]) -> dict:
        return self._gateway.approve_live_variant(
            str(body.get("strategy_id", "")),
            int(body.get("version", 0)),
            str(body.get("regime", "")),
            str(body.get("variant_key", "")),
            str(body.get("risk_profile", "")),
            body.get("evidence", {}),
            bool(body.get("approved", False)),
            force=bool(body.get("force", False)),
        )

    def record_event(self, body: Mapping[str, Any]) -> dict:
        return self._gateway.record_paper_event(body)

    def open_position(self, body: Mapping[str, Any]) -> dict:
        return self._gateway.open_paper_position(
            str(body.get("strategy_id", "")), int(body.get("version", 0)),
            str(body.get("code", "")), str(body.get("market_regime", "")),
            str(body.get("variant_key", "")), str(body.get("occurred_at", "")),
            float(body.get("price", 0)), int(body.get("quantity", 0)),
            float(body.get("fee", 0)),
        )

    def enqueue_exit_order(self, body: Mapping[str, Any]) -> dict:
        return self._gateway.enqueue_paper_exit_order(
            str(body.get("position_id", "")), str(body.get("signal_at", "")),
            str(body.get("expires_at", "")),
            int(body["quantity"]) if body.get("quantity") is not None else None,
            str(body.get("reason", "手动退出")),
        )

    def close_position(self, body: Mapping[str, Any]) -> dict:
        return self._gateway.close_paper_position(
            str(body.get("position_id", "")), str(body.get("occurred_at", "")),
            float(body.get("price", 0)), float(body.get("fee", 0)),
            str(body.get("reason", "策略退出")),
        )

    def enqueue_order(self, body: Mapping[str, Any]) -> dict:
        return self._gateway.enqueue_paper_order(
            str(body.get("strategy_id", "")), int(body.get("version", 0)),
            str(body.get("code", "")), str(body.get("market_regime", "")),
            str(body.get("variant_key", "")), str(body.get("signal_at", "")),
            str(body.get("expires_at", "")), int(body.get("quantity", 0)),
        )

    def apply_fill(self, body: Mapping[str, Any]) -> dict:
        return self._gateway.apply_paper_fill(
            str(body.get("order_id", "")), str(body.get("bar_at", "")),
            float(body.get("price", 0)), int(body.get("quantity", 0)),
            float(body.get("fee", 0)), float(body.get("slippage", 0)),
            volume_metadata=body.get("volume_metadata"),
            bar_volume=body.get("bar_volume"),
            max_participation=float(body.get("max_participation", 0.05)),
            bar_period=str(body.get("bar_period", "1")),
        )

    def cancel_order(self, order_id: str, reason: str = "用户取消模拟委托") -> dict:
        return self._gateway.cancel_paper_order(order_id, reason)


__all__ = ["FusionPaperExecutionService"]
