"""Deterministic FIFO round-trip reconstruction from immutable paper fills."""
from __future__ import annotations

from collections import defaultdict, deque
from datetime import datetime, timezone
import hashlib
from typing import Any, Mapping, Sequence


class TradeReconstructionError(ValueError):
    """The immutable fill stream cannot form a valid position history."""


def rebuild_round_trips(
    fills: Sequence[Mapping[str, Any]],
    *,
    run_id: str,
    snapshot_id: str,
    timeframe: str,
) -> dict[str, Any]:
    """Rebuild closed FIFO trade lots and remaining open lots without inventing prices.

    Fees are allocated pro-rata to each fill. Each SELL fill closes the oldest
    remaining BUY lots. Intrabar maximum gain is deliberately not inferred here;
    it requires a separate, complete point-in-time market-bar stream.
    """
    if (not isinstance(run_id, str) or not run_id.strip()
            or not isinstance(snapshot_id, str) or not snapshot_id.strip()
            or not isinstance(timeframe, str) or not timeframe.strip()):
        raise TradeReconstructionError("run_id, snapshot_id and timeframe are required")
    try:
        minutes = int(timeframe[:-1]) * (1 if timeframe.endswith("m") else 60 if timeframe.endswith("h") else 0)
    except (TypeError, ValueError):
        minutes = 0
    if minutes <= 0 or timeframe[-1:] not in {"m", "h"}:
        raise TradeReconstructionError("timeframe must be a positive minute/hour interval such as 5m or 1h")

    def chronological_key(item: Mapping[str, Any]):
        try:
            stamp = datetime.fromisoformat(str(item.get("timestamp", "")).replace("Z", "+00:00"))
        except ValueError as exc:
            raise TradeReconstructionError("fill timestamp must be ISO-8601") from exc
        if stamp.tzinfo is None:
            raise TradeReconstructionError("fill timestamp must include timezone")
        return stamp.astimezone(timezone.utc), str(item.get("fill_id", ""))

    ordered = sorted(fills, key=chronological_key)
    queues: dict[str, deque[dict[str, Any]]] = defaultdict(deque)
    trades: list[dict[str, Any]] = []
    total_buy_qty = total_sell_qty = 0

    for fill in ordered:
        if fill.get("run_id") != run_id or fill.get("snapshot_id") != snapshot_id:
            raise TradeReconstructionError("fill run_id/snapshot_id does not match requested run")
        symbol = str(fill.get("symbol") or "")
        side = fill.get("side")
        quantity, price, fee = fill.get("quantity"), fill.get("price"), fill.get("fee")
        if not symbol or side not in {"BUY", "SELL"} or not str(fill.get("fill_id") or "").strip():
            raise TradeReconstructionError("fill id, symbol or side is invalid")
        if (not isinstance(quantity, int) or isinstance(quantity, bool) or quantity <= 0
                or not isinstance(price, (int, float)) or isinstance(price, bool) or price <= 0
                or not isinstance(fee, (int, float)) or isinstance(fee, bool) or fee < 0):
            raise TradeReconstructionError("fill quantity, price or fee is invalid")
        try:
            timestamp = datetime.fromisoformat(str(fill["timestamp"]).replace("Z", "+00:00"))
        except (KeyError, ValueError) as exc:
            raise TradeReconstructionError("fill timestamp must be ISO-8601") from exc
        if timestamp.tzinfo is None:
            raise TradeReconstructionError("fill timestamp must include timezone")
        fee_per_unit = float(fee) / quantity

        if side == "BUY":
            total_buy_qty += quantity
            queues[symbol].append({
                "fill_id": str(fill.get("fill_id") or ""),
                "timestamp": timestamp,
                "remaining": quantity,
                "unit_cost": float(price) + fee_per_unit,
                "entry_price": float(price),
                "entry_fee_per_unit": fee_per_unit,
            })
            continue

        total_sell_qty += quantity
        remaining_to_close = quantity
        exit_fee_per_unit = fee_per_unit
        while remaining_to_close:
            if not queues[symbol]:
                raise TradeReconstructionError(f"sell fill exceeds available FIFO position for {symbol}")
            lot = queues[symbol][0]
            matched = min(remaining_to_close, int(lot["remaining"]))
            entry_cost = float(lot["unit_cost"]) * matched
            net_proceeds = (float(price) - exit_fee_per_unit) * matched
            pnl = net_proceeds - entry_cost
            ret = pnl / entry_cost if entry_cost > 0 else 0.0
            entry_at = lot["timestamp"]
            elapsed_minutes = max(0.0, (timestamp - entry_at).total_seconds() / 60.0)
            bars_held = max(0, int(elapsed_minutes // minutes))
            identity = "|".join((
                run_id, snapshot_id, symbol, lot["fill_id"],
                str(fill.get("fill_id") or ""), str(matched),
            ))
            trade_id = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:24]
            trades.append({
                "trade_id": trade_id,
                "run_id": run_id,
                "snapshot_id": snapshot_id,
                "code": symbol,
                "day": entry_at.date().isoformat(),
                "entry_at": entry_at.isoformat(),
                "exit_at": timestamp.isoformat(),
                "entry_price": round(entry_cost / matched, 8),
                "exit_price": round(net_proceeds / matched, 8),
                "quantity": matched,
                "pnl": round(pnl, 8),
                "ret": round(ret, 10),
                "entry_fee": round(float(lot["entry_fee_per_unit"]) * matched, 8),
                "exit_fee": round(exit_fee_per_unit * matched, 8),
                "bars_held": bars_held,
                "stages": [],
                "exit_fill_id": str(fill.get("fill_id") or ""),
                "entry_fill_id": lot["fill_id"],
            })
            lot["remaining"] -= matched
            remaining_to_close -= matched
            if lot["remaining"] == 0:
                queues[symbol].popleft()

    open_lots = []
    for symbol, lots in sorted(queues.items()):
        for lot in lots:
            open_lots.append({
                "symbol": symbol,
                "entry_fill_id": lot["fill_id"],
                "entry_at": lot["timestamp"].isoformat(),
                "remaining_quantity": int(lot["remaining"]),
                "entry_price_with_allocated_fee": round(float(lot["unit_cost"]), 8),
                "remaining_cost": round(float(lot["unit_cost"]) * int(lot["remaining"]), 8),
            })
    return {
        "run_id": run_id,
        "snapshot_id": snapshot_id,
        "timeframe": timeframe,
        "method": "FIFO",
        "closed_trade_lots": trades,
        "open_lots": open_lots,
        "summary": {
            "buy_quantity": total_buy_qty,
            "sell_quantity": total_sell_qty,
            "closed_quantity": sum(item["quantity"] for item in trades),
            "open_quantity": sum(item["remaining_quantity"] for item in open_lots),
            "closed_trade_lots": len(trades),
            "open_lots": len(open_lots),
        },
        "limitations": [
            "max_gain is not inferred; it requires complete high/low market bars over each holding interval",
            "FIFO lots are separate review units when one sell fill closes multiple entry fills",
        ],
    }
