"""Application orchestration for local-Bar manual paper matching.

All market/bar decisions live here. The repository receives only precomputed
fill facts and performs atomic, lock-protected ledger mutations.
"""
from __future__ import annotations

from datetime import datetime, timezone
import math
from typing import Any, Callable

import pandas as pd


class ManualPaperMatchingService:
    def __init__(
        self,
        ledger_repository: Any,
        market_bar_reader: Callable[[str, str], Any],
        volume_validator: Callable[[dict, str], dict],
        cost_model: Any,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.repository = ledger_repository
        self.market_bar_reader = market_bar_reader
        self.volume_validator = volume_validator
        self.cost = cost_model
        self.clock = clock or (lambda: datetime.now(timezone.utc))

    @staticmethod
    def _aware(value: Any) -> pd.Timestamp:
        stamp = pd.Timestamp(value)
        return stamp.tz_localize("Asia/Shanghai") if stamp.tzinfo is None else stamp

    @staticmethod
    def _participation(value: Any) -> float:
        try:
            result = float(value)
        except (TypeError, ValueError) as exc:
            raise ValueError("成交量参与率必须是有效数字") from exc
        if not math.isfinite(result) or result < 0.0001:
            raise ValueError("成交量参与率必须大于0")
        if result > 0.2:
            raise ValueError("成交量参与率不能超过20%")
        return result

    @staticmethod
    def _volume_cap(bar: Any, period: str, participation: float,
                    validator: Callable[[dict, str], dict]) -> tuple[int, str | None]:
        metadata = {
            key: bar.get(key)
            for key in ("volume_source", "volume_unit", "volume_mode", "volume_period")
        }
        trusted = validator(metadata, period)
        if not trusted.get("trusted"):
            return 0, str(trusted.get("reason") or "成交量口径不可信")
        try:
            volume = float(bar.get("volume"))
        except (TypeError, ValueError):
            return 0, "Bar成交量无效"
        if not math.isfinite(volume) or volume < 0:
            return 0, "Bar成交量无效"
        return int(volume * participation) * 10, None

    def match_pending(
        self, account_id: str | None = None, period: str = "15",
        max_participation: float = 0.05,
    ) -> dict:
        """Match stops first, ordinary orders second, then newly activated stops."""
        if str(period) not in ("1", "5", "15"):
            raise ValueError("撮合周期仅支持1/5/15分钟")
        period = str(period)
        participation = self._participation(max_participation)

        stop_before = self._match_stops(period, participation)
        fills: list[dict] = []
        no_fill: list[dict] = []
        expired: list[str] = []
        now = pd.Timestamp(self.clock())

        for order in self.repository.list_pending_manual_orders(account_id):
            order_id = order["order_id"]
            signal_at = self._aware(order["signal_at"])
            expiry_at = self._aware(order["expires_at"])
            if now.tzinfo is None:
                now = now.tz_localize("UTC")
            if now.tz_convert("UTC") > expiry_at.tz_convert("UTC"):
                result = self.repository.expire_order(order_id)
                if result.get("status") == "expired":
                    expired.append(order_id)
                continue

            bars = self.market_bar_reader(str(order["code"]), period)
            if bars is None or getattr(bars, "empty", True):
                no_fill.append({"order_id": order_id, "reason": "本地没有可用分钟Bar"})
                continue
            cursor_value = self.repository.get_order_fill_cursor(order_id)
            cursor = self._aware(cursor_value) if cursor_value else signal_at
            bars = bars.sort_values("datetime")
            times = pd.to_datetime(bars["datetime"])
            if times.dt.tz is None:
                times = times.dt.tz_localize("Asia/Shanghai")
            candidates = bars.loc[(times > cursor) & (times <= expiry_at)]

            for _, bar in candidates.iterrows():
                bar_at = self._aware(bar["datetime"])
                if bar_at <= signal_at:
                    continue
                side = str(order["side"]).upper()
                stop_price = order.get("stop_price")
                if (side == "BUY" and int(order["filled_quantity"]) > 0
                        and stop_price is not None and float(bar["low"]) <= float(stop_price)):
                    no_fill.append({
                        "order_id": order_id, "bar_at": bar_at.isoformat(),
                        "reason": "部分买入后已触及保护止损，停止剩余买入",
                    })
                    break

                cap, volume_error = self._volume_cap(
                    bar, period, participation, self.volume_validator
                )
                if volume_error:
                    no_fill.append({
                        "order_id": order_id, "bar_at": bar_at.isoformat(),
                        "reason": volume_error,
                    })
                    continue
                if cap < 10:
                    continue
                limit = float(order["limit_price"])
                op, high, low = float(bar["open"]), float(bar["high"]), float(bar["low"])
                if side == "BUY":
                    if low > limit:
                        continue
                    base_price = min(op, limit)
                    price = min(base_price * (1 + float(self.cost.slippage)), limit)
                else:
                    if high < limit:
                        continue
                    base_price = max(op, limit)
                    price = max(base_price * (1 - float(self.cost.slippage)), limit)

                def calculate_fill(current_order: dict, position: dict | None) -> dict:
                    current_stop_price = current_order.get("stop_price")
                    if (side == "BUY" and int(current_order["filled_quantity"]) > 0
                            and current_stop_price is not None
                            and float(bar["low"]) <= float(current_stop_price)):
                        return {"filled": False, "reason": "protective_stop_touched"}
                    remaining = max(
                        0, int(current_order["requested_quantity"]) - int(current_order["filled_quantity"])
                    )
                    permitted = remaining if side == "BUY" else min(
                        remaining, int(current_order["reserved_quantity"] or 0)
                    )
                    quantity = min(cap, permitted) // 10 * 10
                    if quantity < 10:
                        return {"filled": False, "reason": "no_remaining_quantity"}
                    gross = price * quantity
                    fee = max(
                        gross * float(self.cost.commission), float(self.cost.min_commission)
                    ) + gross * float(self.cost.stamp_tax_sell)
                    if side == "BUY":
                        reserve_part = float(current_order["reserved_cash"] or 0) * quantity / max(remaining, 1)
                        cash_cost = gross + fee
                        if cash_cost > reserve_part + 0.02:
                            return {"filled": False, "reason": "reserved_cash_insufficient"}
                        if position:
                            old_quantity = int(position["quantity"])
                            new_quantity = old_quantity + quantity
                            average_cost = (
                                float(position["average_cost"]) * old_quantity + price * quantity
                            ) / new_quantity
                            entry_fee = float(position["entry_fee"]) + fee
                        else:
                            new_quantity = quantity
                            average_cost = price
                            entry_fee = fee
                        return {
                            "filled": True, "quantity": quantity, "price": price,
                            "fee": fee, "slippage": float(self.cost.slippage),
                            "reserve_part": reserve_part, "cash_cost": cash_cost,
                            "position_quantity": new_quantity, "average_cost": average_cost,
                            "entry_fee": entry_fee,
                        }

                    if not position or int(position["quantity"]) < quantity:
                        return {"filled": False, "reason": "position_insufficient"}
                    old_quantity = int(position["quantity"])
                    allocated = float(position["entry_fee"]) * quantity / old_quantity
                    pnl = gross - fee - float(position["average_cost"]) * quantity - allocated
                    return {
                        "filled": True, "quantity": quantity, "price": price,
                        "fee": fee, "slippage": float(self.cost.slippage),
                        "position_quantity": old_quantity - quantity,
                        "entry_fee": float(position["entry_fee"]) - allocated,
                        "realized_pnl": pnl, "cash_proceeds": gross - fee,
                    }

                result = self.repository.apply_manual_order_fill(
                    order_id=order_id, bar_at=bar_at.isoformat(),
                    fill_calculator=calculate_fill,
                )
                if result.get("filled"):
                    fills.append(result)
                    order["filled_quantity"] = int(order["filled_quantity"]) + int(result["quantity"])
                    if result.get("status") == "filled":
                        break
                elif result.get("reason") == "order_not_pending":
                    break
                elif result.get("reason") not in ("duplicate_bar", "stale_bar"):
                    no_fill.append({
                        "order_id": order_id, "bar_at": bar_at.isoformat(),
                        "reason": result.get("reason", "成交未完成"),
                    })
                    break

        stop_after = self._match_stops(period, participation)
        # Trigger events are an at-least-once outbox stream. They remain pending
        # until an explicit consumer acknowledgement; a lost HTTP response can
        # therefore be recovered by the next matching request.
        pending_trigger_events = (
            self.repository.list_pending_manual_stop_events(account_id=account_id)
            if hasattr(self.repository, "list_pending_manual_stop_events") else []
        )
        stop_result = {
            "fills": stop_before["fills"] + stop_after["fills"],
            "triggered": stop_before["triggered"] + stop_after["triggered"],
            "trigger_events": pending_trigger_events,
            "warnings": stop_before["warnings"] + stop_after["warnings"],
            "filled_count": stop_before["filled_count"] + stop_after["filled_count"],
            "triggered_count": stop_before["triggered_count"] + stop_after["triggered_count"],
        }
        return {
            "fills": fills, "stop_loss": stop_result, "no_fill": no_fill,
            "expired": expired, "filled_count": len(fills),
            "expired_count": len(expired), "stop_filled_count": stop_result["filled_count"],
        }

    def _match_stops(self, period: str, participation: float) -> dict:
        stop_fills: list[dict] = []
        triggered: list[dict] = []
        warnings: list[dict] = []
        for stop in self.repository.list_active_manual_stops():
            bars = self.market_bar_reader(str(stop["code"]), period)
            if bars is None or getattr(bars, "empty", True):
                warnings.append({"stop_id": stop["stop_id"], "reason": "本地无分钟Bar，止损无法判断"})
                continue
            cursor = self._aware(stop["last_checked_at"]) if stop.get("last_checked_at") else None
            bars = bars.sort_values("datetime")
            times = pd.to_datetime(bars["datetime"])
            if times.dt.tz is None:
                times = times.dt.tz_localize("Asia/Shanghai")
            candidates = bars.loc[times > cursor] if cursor is not None else bars

            for _, bar in candidates.iterrows():
                if stop["status"] not in ("active", "triggered"):
                    break
                bar_at = self._aware(bar["datetime"])
                is_triggered = stop["status"] == "triggered" or float(bar["low"]) <= float(stop["stop_price"])
                if not is_triggered:
                    self.repository.advance_manual_stop_cursor(stop["stop_id"], bar_at.isoformat())
                    continue

                trigger_result = self.repository.trigger_manual_stop(
                    stop["stop_id"], bar_at.isoformat()
                )
                trigger_reason = trigger_result.get("reason")
                if trigger_reason == "position_empty":
                    stop["status"] = "cancelled"
                    break
                if trigger_reason == "inactive":
                    stop["status"] = "cancelled"
                    break
                if trigger_reason == "already_checked":
                    current_stop = self.repository.get_manual_stop_snapshot(stop["stop_id"])
                    stop["status"] = current_stop["status"] if current_stop else "cancelled"
                    continue
                if trigger_result.get("triggered"):
                    triggered.append({
                        "stop_id": stop["stop_id"], "code": stop["code"],
                        "stop_price": float(stop["stop_price"]),
                        "triggered_at": bar_at.isoformat(),
                    })
                stop["status"] = "triggered"

                cap, volume_error = self._volume_cap(
                    bar, period, participation, self.volume_validator
                )
                if volume_error:
                    warnings.append({
                        "stop_id": stop["stop_id"], "bar_at": bar_at.isoformat(),
                        "reason": volume_error,
                    })
                    # Trigger state remains committed even when volume evidence is invalid.
                    self.repository.advance_manual_stop_cursor(
                        stop["stop_id"], bar_at.isoformat()
                    )
                    continue
                def calculate_stop_fill(current_stop: dict, position: dict) -> dict:
                    quantity = min(
                        max(0, int(current_stop["requested_quantity"]) - int(current_stop["filled_quantity"])),
                        cap, int(position["quantity"]),
                    ) // 10 * 10
                    if quantity < 10:
                        return {"filled": False, "reason": "below_lot"}
                    price = max(
                        0.001,
                        min(float(bar["open"]), float(current_stop["stop_price"]))
                        * (1 - float(self.cost.slippage)),
                    )
                    gross = price * quantity
                    fee = max(
                        gross * float(self.cost.commission), float(self.cost.min_commission)
                    ) + gross * float(self.cost.stamp_tax_sell)
                    allocated = float(position["entry_fee"]) * quantity / int(position["quantity"])
                    pnl = (
                        gross - fee - float(position["average_cost"]) * quantity - allocated
                    )
                    return {
                        "filled": True, "quantity": quantity, "price": price,
                        "fee": fee, "slippage": float(self.cost.slippage),
                        "position_quantity": int(position["quantity"]) - quantity,
                        "entry_fee": float(position["entry_fee"]) - allocated,
                        "realized_pnl": pnl, "cash_proceeds": gross - fee,
                    }

                result = self.repository.apply_manual_stop_fill(
                    stop_id=stop["stop_id"], bar_at=bar_at.isoformat(),
                    fill_calculator=calculate_stop_fill,
                )
                if result.get("filled"):
                    stop_fills.append(result)
                    stop["filled_quantity"] = int(stop["filled_quantity"]) + int(result["quantity"])
                    stop["status"] = result["status"]
                    stop["last_checked_at"] = bar_at.isoformat()
                    if result["status"] == "filled":
                        break
                elif result.get("reason") in ("position_empty", "stop_not_triggered"):
                    break
        return {
            "fills": stop_fills, "triggered": triggered, "warnings": warnings,
            "filled_count": len(stop_fills), "triggered_count": len(triggered),
        }


__all__ = ["ManualPaperMatchingService"]
