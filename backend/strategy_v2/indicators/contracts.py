"""Immutable contracts for point-in-time indicator calculation."""
from __future__ import annotations

from dataclasses import dataclass, field
from types import MappingProxyType
from datetime import datetime
import math
import re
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

    def __post_init__(self) -> None:
        if not isinstance(self.timestamp, datetime) or self.timestamp.tzinfo is None or self.timestamp.utcoffset() is None:
            raise ValueError("Bar timestamp must be timezone-aware")
        if not isinstance(self.is_closed, bool):
            raise ValueError("Bar is_closed must be boolean")
        values = (self.open, self.high, self.low, self.close, self.volume)
        if any(
            isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(float(value))
            for value in values
        ):
            raise ValueError("Bar OHLCV values must be finite numbers")
        if any(value <= 0 for value in (self.open, self.high, self.low, self.close)):
            raise ValueError("Bar OHLC prices must be positive")
        if self.high < max(self.open, self.close, self.low) or self.low > min(self.open, self.close, self.high):
            raise ValueError("Bar OHLC range is invalid")
        if self.volume < 0:
            raise ValueError("Bar volume cannot be negative")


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
    volume_metadata: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))

    def __post_init__(self) -> None:
        if not isinstance(self.symbol, str) or not self.symbol.strip():
            raise ValueError("indicator request symbol is required")
        if not isinstance(self.market, str) or not self.market.strip():
            raise ValueError("indicator request market is required")
        if not isinstance(self.timeframe, str) or (self.timeframe != "daily" and not re.fullmatch(r"[1-9][0-9]*[mhd]", self.timeframe)):
            raise ValueError("indicator request timeframe must be daily or a positive m/h/d interval")
        if not isinstance(self.as_of, datetime) or self.as_of.tzinfo is None or self.as_of.utcoffset() is None:
            raise ValueError("indicator request as_of must be timezone-aware")
        if not all(isinstance(value, str) and value.strip() for value in (
            self.source, self.source_revision, self.price_basis,
        )):
            raise ValueError("indicator request source, revision and price basis are required")
        if not isinstance(self.include_unclosed_tail, bool):
            raise ValueError("include_unclosed_tail must be boolean")
        bars = tuple(self.bars)
        if any(not isinstance(bar, Bar) for bar in bars):
            raise ValueError("indicator request bars must contain Bar values")
        for index, bar in enumerate(bars):
            if bar.timestamp > self.as_of:
                raise ValueError("future bar exceeds as_of")
            if index and bar.timestamp <= bars[index - 1].timestamp:
                raise ValueError("bars must be strictly time ordered without duplicates")
            if not bar.is_closed:
                if not self.include_unclosed_tail or index != len(bars) - 1:
                    raise ValueError("unclosed bar is only allowed as the optional final tail")
        metadata = self.volume_metadata
        if not isinstance(metadata, Mapping):
            raise ValueError("volume_metadata must be a mapping")
        if metadata and (
            set(metadata) != {"source", "unit", "mode", "period"}
            or any(not isinstance(value, str) or not value.strip() for value in metadata.values())
        ):
            raise ValueError("volume_metadata requires source, unit, mode and period strings")
        object.__setattr__(self, "bars", bars)
        object.__setattr__(self, "volume_metadata", MappingProxyType(dict(metadata)))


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
    history: Mapping[str, tuple[IndicatorValue, ...]] = field(default_factory=lambda: MappingProxyType({}))

    def as_features(self, *, fresh: bool = False) -> dict:
        """Build a strategy feature payload with explicit provenance and quality metadata."""
        features = {key: item.value for key, item in self.values.items()}
        previous_values = {
            f"prev_{key}": series[-2]
            for key, series in self.history.items() if len(series) >= 2
        }
        features.update({key: item.value for key, item in previous_values.items()})
        features.update({
            "bar_timestamp": self.bar_timestamp.isoformat() if self.bar_timestamp else None,
            "timeframe": self.timeframe,
            "__meta__": {
                "as_of": self.as_of.isoformat(),
                "bar_timestamp": self.bar_timestamp.isoformat() if self.bar_timestamp else None,
                "source": self.source,
                "source_revision": self.source_revision,
                "price_basis": self.price_basis,
                "validity": self.validity,
                "warmup_complete": self.warmup_complete,
                "closed_bar": True,
                "fresh": bool(fresh),
                "feature_units": {
                    **{key: item.unit for key, item in self.values.items()},
                    **{key: item.unit for key, item in previous_values.items()},
                },
                "feature_validity": {
                    **{key: item.valid for key, item in self.values.items()},
                    **{key: item.valid for key, item in previous_values.items()},
                },
                "feature_fresh": {key: bool(fresh) for key in (*self.values, *previous_values)},
                "feature_warmup_complete": {
                    key: self.warmup_complete for key in (*self.values, *previous_values)
                },
            },
        })
        return features
