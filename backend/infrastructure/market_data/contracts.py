"""Canonical, provenance-aware market-data value objects.

These objects intentionally preserve unknown upstream timing/quality facts as None;
adapters must not manufacture completion, source timestamps, or ingestion timestamps.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional


@dataclass(frozen=True, slots=True)
class DataQuality:
    status: str = "unknown"
    missing_fields: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    source_latency_ms: Optional[float] = None

    def __post_init__(self) -> None:
        if self.status not in {"complete", "partial", "stale", "unknown"}:
            raise ValueError(f"invalid data quality status: {self.status}")
        if self.source_latency_ms is not None:
            if not math.isfinite(self.source_latency_ms) or self.source_latency_ms < 0:
                raise ValueError("source_latency_ms must be finite and non-negative")


@dataclass(frozen=True, slots=True)
class MarketBar:
    provider_id: str
    symbol: str
    asset: str
    timestamp: datetime
    interval_min: Optional[int]
    open: float
    high: float
    low: float
    close: float
    volume: float
    volume_unit: str
    timestamp_timezone: str = "Asia/Shanghai"
    timestamp_semantics: str = "bar_end"
    source_timestamp: Optional[datetime] = None
    ingested_at: Optional[datetime] = None
    completed: Optional[bool] = None
    amount: Optional[float] = None
    amount_unit: Optional[str] = None
    source_version: Optional[str] = None
    conversion_version: Optional[str] = None
    quality: DataQuality = field(default_factory=DataQuality)

    def __post_init__(self) -> None:
        if not self.provider_id or not self.symbol:
            raise ValueError("provider_id and symbol are required")
        if self.asset not in {"stock", "bond", "index"}:
            raise ValueError(f"unsupported market asset: {self.asset}")
        if self.interval_min is not None and self.interval_min <= 0:
            raise ValueError("interval_min must be positive or None for daily bars")
        if self.timestamp_semantics not in {"bar_start", "bar_end", "unknown"}:
            raise ValueError("invalid timestamp_semantics")
        if not self.timestamp_timezone:
            raise ValueError("timestamp_timezone is required")
        if not self.volume_unit:
            raise ValueError("volume_unit is required")
        if not isinstance(self.timestamp, datetime):
            raise TypeError("timestamp must be a datetime")
        values = (self.open, self.high, self.low, self.close, self.volume)
        if not all(math.isfinite(value) for value in values):
            raise ValueError("OHLCV values must be finite")
        if self.volume < 0:
            raise ValueError("volume must be non-negative")
        if self.high < self.low or self.high < max(self.open, self.close):
            raise ValueError("bar high is inconsistent with OHLC")
        if self.low > min(self.open, self.close):
            raise ValueError("bar low is inconsistent with OHLC")
        if self.amount is not None and (not math.isfinite(self.amount) or self.amount < 0):
            raise ValueError("amount must be finite and non-negative")
        if self.amount is not None and not self.amount_unit:
            raise ValueError("amount_unit is required when amount is present")
        if not isinstance(self.quality, DataQuality):
            raise TypeError("quality must be a DataQuality instance")


@dataclass(frozen=True, slots=True)
class QuoteSnapshot:
    provider_id: str
    symbol: str
    asset: str
    timestamp: Optional[datetime]
    price: Optional[float]
    volume: Optional[float] = None
    volume_unit: Optional[str] = None
    amount: Optional[float] = None
    amount_unit: Optional[str] = None
    source_timestamp: Optional[datetime] = None
    ingested_at: Optional[datetime] = None
    source_version: Optional[str] = None
    quality: DataQuality = field(default_factory=DataQuality)
    timestamp_timezone: str = "Asia/Shanghai"

    def __post_init__(self) -> None:
        if not self.provider_id or not self.symbol:
            raise ValueError("provider_id and symbol are required")
        if self.asset not in {"stock", "bond", "index"}:
            raise ValueError(f"unsupported market asset: {self.asset}")
        if not self.timestamp_timezone:
            raise ValueError("timestamp_timezone is required")
        if self.timestamp is not None and not isinstance(self.timestamp, datetime):
            raise TypeError("timestamp must be a datetime or None when source time is unavailable")
        for name in ("price", "volume", "amount"):
            value = getattr(self, name)
            if value is not None and (not math.isfinite(value) or value < 0):
                raise ValueError(f"{name} must be finite and non-negative")
        if self.volume is not None and not self.volume_unit:
            raise ValueError("volume_unit is required when volume is present")
        if self.amount is not None and not self.amount_unit:
            raise ValueError("amount_unit is required when amount is present")
        if not isinstance(self.quality, DataQuality):
            raise TypeError("quality must be a DataQuality instance")


__all__ = ["DataQuality", "MarketBar", "QuoteSnapshot"]
