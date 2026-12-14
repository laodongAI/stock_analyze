"""Next-executable-Bar fill model shared by backtest and paper execution."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum
import math
from typing import Sequence


class OrderSide(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


class FillStatus(str, Enum):
    FILLED = "filled"
    PARTIAL = "partial"
    BLOCKED = "blocked"
    EXPIRED = "expired"


@dataclass(frozen=True, slots=True)
class ExecutionBar:
    timestamp: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float
    is_closed: bool = True
    is_suspended: bool = False
    limit_up: float | None = None
    limit_down: float | None = None
    volume_trusted: bool = False
    status_trusted: bool = False
    limits_trusted: bool = False
    volume_unit: str = "张"
    volume_multiplier: int = 1
    bar_open_timestamp: datetime | None = None


@dataclass(frozen=True, slots=True)
class ExecutionRequest:
    signal_timestamp: datetime
    side: OrderSide
    quantity: int
    lot_size: int = 10
    participation_rate: float = 0.05
    slippage_bps: float = 5.0
    fee_rate: float = 0.0005
    max_wait_bars: int = 3


@dataclass(frozen=True, slots=True)
class ExecutionFill:
    timestamp: datetime
    quantity: int
    price: float
    fee: float
    source_bar_timestamp: datetime


@dataclass(frozen=True, slots=True)
class ExecutionResult:
    status: FillStatus
    requested_quantity: int
    filled_quantity: int
    remaining_quantity: int
    fills: tuple[ExecutionFill, ...]
    reason_code: str
    reason: str


class NextBarExecutionModel:
    """Fill only after the signal bar; no same-bar close/open look-ahead."""

    def execute(self, request: ExecutionRequest, bars: Sequence[ExecutionBar]) -> ExecutionResult:
        if not isinstance(request.signal_timestamp, datetime) or request.signal_timestamp.tzinfo is None:
            raise ValueError("signal_timestamp must be timezone-aware")
        if not isinstance(request.side, OrderSide):
            raise ValueError("side must be an OrderSide")
        if (not isinstance(request.quantity, int) or isinstance(request.quantity, bool)
                or not isinstance(request.lot_size, int) or isinstance(request.lot_size, bool)
                or request.quantity <= 0 or request.lot_size <= 0):
            raise ValueError("quantity and lot_size must be positive integers")
        if (not isinstance(request.participation_rate, (int, float))
                or isinstance(request.participation_rate, bool)
                or not math.isfinite(float(request.participation_rate))
                or not 0 < request.participation_rate <= 1):
            raise ValueError("participation_rate must be in (0,1]")
        if (not all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v))
                    for v in (request.slippage_bps, request.fee_rate))
                or request.slippage_bps < 0 or request.slippage_bps >= 10000
                or request.fee_rate < 0 or request.fee_rate >= 1
                or not isinstance(request.max_wait_bars, int)
                or isinstance(request.max_wait_bars, bool) or request.max_wait_bars < 1):
            raise ValueError("slippage/fee/max_wait_bars invalid")

        ordered = tuple(bars)
        for bar in ordered:
            if not isinstance(bar.timestamp, datetime) or bar.timestamp.tzinfo is None:
                raise ValueError("execution bar close timestamps must be timezone-aware")
            if bar.bar_open_timestamp is not None and (
                not isinstance(bar.bar_open_timestamp, datetime)
                or bar.bar_open_timestamp.tzinfo is None
                or bar.bar_open_timestamp > bar.timestamp
            ):
                raise ValueError("execution bar open timestamp must be aware and no later than close")
        if any(ordered[i].timestamp >= ordered[i + 1].timestamp for i in range(len(ordered) - 1)):
            raise ValueError("execution bars must be strictly time ordered")

        eligible = [
            bar for bar in ordered
            if bar.timestamp > request.signal_timestamp and bar.is_closed is True
            and (bar.bar_open_timestamp is None
                 or bar.bar_open_timestamp >= request.signal_timestamp)
        ]
        if not eligible:
            return ExecutionResult(FillStatus.EXPIRED, request.quantity, 0, request.quantity,
                                   (), "NO_NEXT_BAR", "信号后没有可执行 Bar")

        remaining = request.quantity
        fills: list[ExecutionFill] = []
        considered = 0
        for bar in eligible:
            considered += 1
            if considered > request.max_wait_bars:
                break
            if (not isinstance(bar.is_closed, bool) or not isinstance(bar.is_suspended, bool)
                    or not isinstance(bar.volume_trusted, bool)
                    or not isinstance(bar.status_trusted, bool)
                    or not isinstance(bar.limits_trusted, bool)):
                continue
            if (bar.is_suspended or not bar.is_closed or not bar.volume_trusted
                    or not bar.status_trusted or not bar.limits_trusted):
                continue
            if (bar.volume_unit not in {"张", "手"}
                    or not isinstance(bar.volume_multiplier, int)
                    or isinstance(bar.volume_multiplier, bool)
                    or bar.volume_multiplier != (10 if bar.volume_unit == "手" else 1)):
                continue

            numeric = (bar.open, bar.high, bar.low, bar.close, bar.volume,
                       bar.limit_up, bar.limit_down)
            if not all(isinstance(v, (int, float)) and not isinstance(v, bool)
                       and math.isfinite(float(v)) for v in numeric):
                continue
            if (bar.open <= 0 or bar.low <= 0 or bar.volume <= 0
                    or bar.high < max(bar.open, bar.close, bar.low)
                    or bar.low > min(bar.open, bar.close, bar.high)
                    or bar.limit_up <= 0 or bar.limit_down <= 0
                    or bar.limit_up < bar.limit_down
                    or not bar.limit_down <= bar.open <= bar.limit_up):
                continue
            if request.side is OrderSide.BUY and bar.close >= bar.limit_up:
                continue
            if request.side is OrderSide.SELL and bar.close <= bar.limit_down:
                continue

            capacity = (
                int(bar.volume * bar.volume_multiplier * request.participation_rate)
                // request.lot_size * request.lot_size
            )
            quantity = min(remaining, capacity)
            quantity = quantity // request.lot_size * request.lot_size
            if quantity <= 0:
                continue

            slip = request.slippage_bps / 10000.0
            # The next Bar is fully observed before this close-proxy fill is recorded;
            # using its opening price together with its full volume would introduce look-ahead.
            price = bar.close * (1.0 + slip if request.side is OrderSide.BUY else 1.0 - slip)
            # A close-proxy plus slippage is still required to be inside the observed
            # OHLC range. Otherwise the assumed fill price was never traded in this Bar.
            if not bar.low <= price <= bar.high:
                continue
            if request.side is OrderSide.BUY and price > bar.limit_up:
                continue
            if request.side is OrderSide.SELL and price < bar.limit_down:
                continue

            fee = price * quantity * request.fee_rate
            fills.append(ExecutionFill(bar.timestamp, quantity, price, fee, bar.timestamp))
            remaining -= quantity
            if remaining <= 0:
                return ExecutionResult(FillStatus.FILLED, request.quantity, request.quantity,
                                       0, tuple(fills), "FILLED", "订单全部成交")

        if fills:
            return ExecutionResult(FillStatus.PARTIAL, request.quantity,
                request.quantity - remaining, remaining, tuple(fills),
                "PARTIAL_FILL", "订单在有效窗口内部分成交")
        return ExecutionResult(FillStatus.BLOCKED, request.quantity, 0, request.quantity,
            (), "NO_EXECUTABLE_LIQUIDITY", "有效窗口内无可执行流动性")
