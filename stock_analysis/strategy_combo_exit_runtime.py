# -*- coding: utf-8 -*-
"""Run-scoped MACD exit decision and paper-order queue.

This module consumes completed indicator snapshots supplied by the market-data layer.
It never connects to a broker. Orders and fills are isolated by run_id in
strategy_run_ledger.
"""
from __future__ import annotations

import uuid
from typing import Any

from . import strategy_run_ledger
from .strategy_sell_policy import MacdSellPolicy, evaluate_macd_exit


def evaluate_and_queue_macd_exit(
    run_id: str,
    code: str,
    policy: MacdSellPolicy,
    snapshot: dict[str, Any],
    *,
    price: float,
    occurred_at: str,
    lot_size: int = 10,
) -> dict[str, Any]:
    """Evaluate one completed-bar snapshot and queue at most one run-scoped SELL."""
    if lot_size <= 0:
        raise ValueError("lot_size必须为正数")
    position = strategy_run_ledger.get_position(run_id, code)
    if not position or position["status"] != "open" or position["quantity"] <= 0:
        return {"action": "no_position", "run_id": run_id, "code": code, "paper_only": True}

    payload = dict(position.get("payload") or {})
    state = dict(payload.get("macd_exit_state") or {})
    peak = max(float(state.get("peak_after_first_exit") or 0), float(price))
    if state.get("first_exit_done"):
        state["peak_after_first_exit"] = peak
        strategy_run_ledger.update_position_payload(
            run_id, code, {"macd_exit_state": state}
        )

    decision = evaluate_macd_exit(
        policy, snapshot, state, avg_entry_price=float(position["avg_price"]),
        close=float(price), peak_close=peak,
    )
    if decision["action"] == "hold":
        return {"action": "hold", "run_id": run_id, "code": code,
                "reason": decision.get("reason", ""), "indicators": decision.get("indicators", snapshot),
                "paper_only": True}

    quantity = int(position["quantity"])
    if decision["action"] == "exit_partial":
        quantity = int(quantity * float(decision["fraction"]) // lot_size) * lot_size
        if quantity < lot_size:
            return {"action": "hold", "run_id": run_id, "code": code,
                    "reason": "持仓不足一个可卖出手数，无法执行首次分批退出",
                    "paper_only": True}
    order_id = uuid.uuid4().hex
    order = {
        "order_id": order_id, "code": code, "side": "SELL",
        "quantity": quantity, "signal_at": str(occurred_at),
        "reason": str(decision.get("reason") or "MACD卖出信号"),
        "macd_exit_stage": decision.get("stage"),
        "macd_exit_policy": policy.to_dict(),
        "indicators": decision.get("indicators", snapshot),
        "paper_only": True,
    }
    queued = strategy_run_ledger.queue_sell_order(run_id, order)
    if not queued.get("queued"):
        return {"action": "order_exists", "run_id": run_id, "code": code,
                "order_id": queued.get("order_id"), "reason": queued.get("reason"),
                "paper_only": True}
    strategy_run_ledger.record_event(
        run_id, "MACD_SELL_SIGNAL",
        {"order_id": order_id, "stage": decision.get("stage"),
         "quantity": quantity, "reason": decision.get("reason"),
         "policy": policy.to_dict(), "indicators": decision.get("indicators", snapshot)},
        code=code, occurred_at=str(occurred_at),
    )
    return {"action": "sell_order_queued", "run_id": run_id, "code": code,
            "order_id": order_id, "quantity": quantity, "stage": decision.get("stage"),
            "reason": decision.get("reason"), "paper_only": True}
