"""Compatibility facade converting legacy provider outputs to canonical contracts.

Only minute_window()/daily() are accepted for bars because their public contract
normalizes volume to lots. Low-level kline() is deliberately not accepted here.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

import pandas as pd

from infrastructure.market_data.contracts import DataQuality, MarketBar, QuoteSnapshot

VOLUME_CONVERSION_VERSION = "provider-window-lot-v1"


def _datetime(value: Any) -> datetime:
    stamp = pd.Timestamp(value)
    if pd.isna(stamp):
        raise ValueError("bar timestamp is missing")
    return stamp.to_pydatetime()


def _number(row, key: str) -> float:
    value = pd.to_numeric(row[key], errors="coerce")
    if pd.isna(value):
        raise ValueError(f"bar field {key} is missing or invalid")
    return float(value)


def market_bars_from_frame(
    provider_id: str,
    symbol: str,
    asset: str,
    frame,
    interval_min: int | None,
    *,
    source_version: str | None = None,
) -> tuple[MarketBar, ...]:
    """Convert a normalized provider window/daily DataFrame to immutable MarketBars."""
    if asset not in {"stock", "bond", "index"}:
        raise ValueError(f"unsupported market asset: {asset}")
    if frame is None or frame.empty:
        return ()
    time_column = "datetime" if "datetime" in frame.columns else "date"
    required = {time_column, "open", "high", "low", "close", "volume"}
    missing = required.difference(frame.columns)
    if missing:
        raise ValueError(f"provider bar frame missing columns: {sorted(missing)}")

    result = []
    for row in frame.to_dict(orient="records"):
        amount = None
        amount_unit = None
        if "amount" in row and pd.notna(row["amount"]):
            amount = float(pd.to_numeric(row["amount"], errors="raise"))
            amount_unit = "CNY"
        result.append(MarketBar(
            provider_id=provider_id,
            symbol=symbol,
            asset=asset,
            timestamp=_datetime(row[time_column]),
            interval_min=interval_min,
            open=_number(row, "open"),
            high=_number(row, "high"),
            low=_number(row, "low"),
            close=_number(row, "close"),
            volume=_number(row, "volume"),
            volume_unit="lot",
            amount=amount,
            amount_unit=amount_unit,
            source_version=source_version,
            conversion_version=VOLUME_CONVERSION_VERSION,
            quality=DataQuality(
                # OHLCV fields are structurally present, but temporal provenance
                # and exchange-confirmed completion are not supplied by legacy APIs.
                status="unknown",
                missing_fields=("source_timestamp", "completed"),
                warnings=("source_timestamp_not_provided", "bar_completion_not_provided"),
            ),
        ))
    return tuple(result)


def quote_snapshot_from_mapping(
    provider_id: str,
    symbol: str,
    asset: str,
    quote: dict,
    *,
    source_version: str | None = None,
) -> QuoteSnapshot:
    """Convert a legacy quote mapping without guessing its timestamp or volume unit."""
    if not isinstance(quote, dict):
        raise TypeError("quote must be a mapping")
    raw_price = quote.get("price")
    price = None if raw_price is None else float(pd.to_numeric(raw_price, errors="raise"))
    return QuoteSnapshot(
        provider_id=provider_id,
        symbol=symbol,
        asset=asset,
        timestamp=None,
        price=price,
        source_version=source_version,
        quality=DataQuality(
            status="partial",
            missing_fields=("source_timestamp", "volume", "volume_unit", "amount"),
            warnings=("quote_timestamp_and_volume_unit_not_declared_by_legacy_adapter",),
        ),
    )


class CanonicalMarketDataProvider:
    """Wrap an existing provider while preserving all legacy methods and outputs."""

    def __init__(self, provider_id: str, provider) -> None:
        self.provider_id = provider_id
        self.provider = provider

    def minute_bars(
        self, asset: str, symbol: str, period_min: int, beg: str,
        end: str = "20500000", priority: str = "normal",
    ) -> tuple[MarketBar, ...]:
        frame = self.provider.minute_window(asset, symbol, period_min, beg, end, priority)
        return market_bars_from_frame(
            self.provider_id, symbol, asset, frame, int(period_min),
        )

    def daily_bars(
        self, symbol: str, asset: str = "stock", bars: int = 800,
        priority: str = "normal",
    ) -> tuple[MarketBar, ...]:
        frame = self.provider.daily(symbol, asset, bars, priority)
        return market_bars_from_frame(self.provider_id, symbol, asset, frame, None)

    def quote_snapshot(
        self, asset: str, symbol: str, priority: str = "normal",
    ) -> QuoteSnapshot:
        quotes = self.provider.quotes([symbol], priority)
        quote = quotes.get(symbol)
        if quote is None:
            raise LookupError(f"provider {self.provider_id} returned no quote for {symbol}")
        return quote_snapshot_from_mapping(self.provider_id, symbol, asset, quote)


__all__ = [
    "CanonicalMarketDataProvider", "market_bars_from_frame",
    "quote_snapshot_from_mapping", "VOLUME_CONVERSION_VERSION",
]
