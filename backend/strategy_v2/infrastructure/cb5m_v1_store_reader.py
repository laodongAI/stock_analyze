"""Read-only bridge to V1 store.db 5m bars with explicit legacy time semantics.

The current minute_bar schema has dt and volume provenance, but no exchange_ts,
ingested_ts, provider event id, or source batch id. Results from this reader are
therefore offline research inputs only and must never be upgraded to FRESH.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from backend.domains.market.volume_provenance import validate_minute_volume_metadata


@dataclass(frozen=True, slots=True)
class LegacyCB5MBarBatch:
    asset: str
    code: str
    period: str
    bars: tuple[dict[str, Any], ...]
    time_semantics: str
    data_completeness: str
    volume_metadata_status: str
    source_batch_id: None = None
    exchange_ts_available: bool = False
    live_signal_eligible: bool = False


class V1StoreCB5MBarReader:
    """Read stored 5m bars through the existing store facade; never writes."""

    def __init__(self, store_module: Any | None = None) -> None:
        if store_module is None:
            from backend.stock_analysis import store as store_module
        self._store = store_module

    def load_5m(self, *, asset: str, code: str, limit: int = 120) -> LegacyCB5MBarBatch:
        if asset not in {"bond", "stock", "index"}:
            raise ValueError("unsupported_market_asset")
        if not isinstance(code, str) or not code.strip():
            raise ValueError("security_code_required")
        if not isinstance(limit, int) or isinstance(limit, bool) or not 24 <= limit <= 20000:
            raise ValueError("limit_must_be_between_24_and_20000")
        frame = self._store.load_minute_page(asset, code, "5", limit=limit)
        if frame is None or frame.empty:
            return LegacyCB5MBarBatch(
                asset, code, "5", (), "LEGACY_INGEST_ONLY", "UNKNOWN",
                "MISSING",
            )
        required = {"datetime", "open", "high", "low", "close", "volume"}
        missing = required.difference(frame.columns)
        if missing:
            raise ValueError("minute_bar_schema_missing:" + ",".join(sorted(missing)))

        bars: list[dict[str, Any]] = []
        metadata_status = "TRUSTED"
        for row in frame.to_dict(orient="records"):
            metadata = {
                "volume_source": row.get("volume_source"),
                "volume_unit": row.get("volume_unit"),
                "volume_mode": row.get("volume_mode"),
                "volume_period": row.get("volume_period"),
            }
            volume_check = validate_minute_volume_metadata(metadata, "5")
            if not volume_check.get("trusted"):
                metadata_status = "UNVERIFIED"
            bars.append({
                "bar_timestamp": str(row["datetime"]),
                "open": float(row["open"]), "high": float(row["high"]),
                "low": float(row["low"]), "close": float(row["close"]),
                "volume": float(row["volume"]),
                "volume_metadata": volume_check,
                "completed": None,
                "time_semantics": "LEGACY_BAR_TIME_ONLY",
                "exchange_ts": None, "ingested_ts": None,
                "source_provider": metadata.get("volume_source"),
                "source_batch_id": None,
            })
        completeness = "PARTIAL" if metadata_status != "TRUSTED" else "PARTIAL"
        return LegacyCB5MBarBatch(
            asset, code, "5", tuple(bars), "LEGACY_INGEST_ONLY",
            completeness, metadata_status,
        )


__all__ = ["LegacyCB5MBarBatch", "V1StoreCB5MBarReader"]
