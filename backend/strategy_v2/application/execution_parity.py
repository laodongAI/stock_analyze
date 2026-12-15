"""Real V1/V2 single-Bar fill comparison using production execution functions."""
from __future__ import annotations

from typing import Any, Mapping

from backend.strategy_v2.application.execution_model import (
    ExecutionBar, ExecutionRequest, NextBarExecutionModel, OrderSide,
)
from backend.strategy_v2.application.strategy_domain_parity import compare_strategy_domain
from stock_analysis.paper_execution import calculate_bar_fill


def _v1_fill(payload: Mapping[str, Any]) -> dict[str, Any]:
    result = calculate_bar_fill(
        payload["v1"]["bar"], int(payload["quantity"]),
        side=str(payload["side"]),
        max_participation=float(payload["participation_rate"]),
        commission=float(payload["fee_rate"]),
        min_commission=float(payload["v1"].get("min_commission", 0.0)),
        slippage=float(payload["slippage_bps"]) / 10000.0,
        lot_size=int(payload["lot_size"]),
        expected_period=str(payload["v1"].get("expected_period", "1")),
    )
    return {
        "executable": bool(result.get("eligible")),
        "quantity": int(result.get("quantity") or 0),
        "price": float(result["price"]) if result.get("eligible") else None,
        "fee": float(result["fee"]) if result.get("eligible") else None,
    }


def _v2_fill(payload: Mapping[str, Any]) -> dict[str, Any]:
    raw = payload["v2"]["bar"]
    bar = ExecutionBar(
        timestamp=raw["timestamp"], open=float(raw["open"]),
        high=float(raw["high"]), low=float(raw["low"]), close=float(raw["close"]),
        volume=float(raw["volume"]), is_closed=raw.get("is_closed", True),
        is_suspended=raw.get("is_suspended", False),
        limit_up=raw.get("limit_up"), limit_down=raw.get("limit_down"),
        volume_trusted=raw.get("volume_trusted", False),
        status_trusted=raw.get("status_trusted", False),
        limits_trusted=raw.get("limits_trusted", False),
        volume_unit=str(raw.get("volume_unit") or "张"),
        volume_multiplier=int(raw.get("volume_multiplier") or 1),
        bar_open_timestamp=raw.get("bar_open_timestamp"),
    )
    request = ExecutionRequest(
        signal_timestamp=payload["signal_timestamp"],
        side=OrderSide(str(payload["side"])),
        quantity=int(payload["quantity"]), lot_size=int(payload["lot_size"]),
        participation_rate=float(payload["participation_rate"]),
        slippage_bps=float(payload["slippage_bps"]),
        fee_rate=float(payload["fee_rate"]), max_wait_bars=1,
    )
    result = NextBarExecutionModel().execute(request, [bar])
    executable = result.filled_quantity > 0
    return {
        "executable": executable,
        "quantity": int(result.filled_quantity),
        "price": float(result.fills[0].price) if executable else None,
        "fee": float(result.fills[0].fee) if executable else None,
    }


def run_execution_bar_parity(case: Mapping[str, Any]) -> dict[str, Any]:
    """Compare the common fill fields; keep different model statuses as diagnostics."""
    if not isinstance(case, Mapping) or not isinstance(case.get("v1"), Mapping) or not isinstance(case.get("v2"), Mapping):
        raise ValueError("execution parity requires frozen V1 and V2 bar inputs")
    result = compare_strategy_domain(
        "execution", inputs=dict(case), v1_runner=_v1_fill, v2_runner=_v2_fill,
    )
    result["acceptance_scope"] = "single_bar_executable_quantity_price_and_fee"
    result["multi_bar_order_lifecycle_claimed_equivalent"] = False
    return result


__all__ = ["run_execution_bar_parity"]
