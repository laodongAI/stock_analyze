"""Immutable contracts for point-in-time indicator calculation."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Mapping


@dataclass(frozen=True, slots=True)
class Bar:
    timestamp: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float
    is_closed: bool = True


@dataclass(frozen=True, slots=True)
class IndicatorRequest:
    symbol: str
    market: str
    timeframe: str
    bars: tuple[Bar, ...]
    as_of: datetime
    source: str
    source_revision: str
    price_basis: str = "raw"
    include_unclosed_tail: bool = False


@dataclass(frozen=True, slots=True)
class IndicatorValue:
    value: float | None
    unit: str
    valid: bool
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class IndicatorSnapshot:
    symbol: str
    market: str
    timeframe: str
    as_of: datetime
    bar_timestamp: datetime | None
    source: str
    source_revision: str
    price_basis: str
    validity: str
    warmup_complete: bool
    bars_used: int
    values: Mapping[str, IndicatorValue]
    implementation_version: str = "v2-indicators-1"
