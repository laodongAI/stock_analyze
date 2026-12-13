"""Immutable contracts for point-in-time indicator calculation."""
from __future__ import annotations

from dataclasses import dataclass, field
from types import MappingProxyType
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
    volume_metadata: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))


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
                "feature_units": {key: item.unit for key, item in self.values.items()},
                "feature_validity": {key: item.valid for key, item in self.values.items()},
            },
        })
        return features
