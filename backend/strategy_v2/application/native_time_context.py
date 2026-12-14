"""V1-compatible exchange clock phase features for completed 5m decisions."""
from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from backend.strategy_v2.indicators import Bar
from .native_price_features import NativePriceFeatureError

TZ = ZoneInfo("Asia/Shanghai")


def derive_time_context_features(*, as_of: datetime, latest_bar: Bar,
                                 source: str, source_revision: str,
                                 price_basis: str) -> dict:
    if as_of.tzinfo is None or as_of.utcoffset() is None:
        raise NativePriceFeatureError("time_context_as_of_timezone_missing")
    if latest_bar.timestamp.tzinfo is None or latest_bar.timestamp.utcoffset() is None:
        raise NativePriceFeatureError("time_context_bar_timezone_missing")
    if not latest_bar.is_closed or latest_bar.timestamp > as_of:
        raise NativePriceFeatureError("time_context_requires_completed_point_in_time_bar")
    if not all(isinstance(x, str) and x.strip() for x in (source, source_revision, price_basis)):
        raise NativePriceFeatureError("time_context_provenance_missing")
    local = latest_bar.timestamp.astimezone(TZ)
    mod = local.hour * 60 + local.minute
    slot = mod % 15
    phase = "AT" if slot == 0 else "POST" if slot == 5 else "PRE"
    node_mod = mod + (5 if slot == 10 else 0) - (5 if slot == 5 else 0)
    values = {"mod": float(mod), "phase": phase, "node_mod": float(node_mod)}
    stamp = latest_bar.timestamp.astimezone(timezone.utc).isoformat()
    return {
        **values,
        "__meta__": {
            "source": source, "source_revision": source_revision,
            "price_basis": price_basis, "asset_type": "bond", "timeframe": "5m",
            "bar_timestamp": stamp, "as_of": as_of.astimezone(timezone.utc).isoformat(),
            "closed_bar": True, "fresh": True, "validity": "valid",
            "warmup_complete": True,
            "feature_validity": {key: True for key in values},
            "feature_fresh": {key: True for key in values},
            "feature_warmup_complete": {key: True for key in values},
            "feature_provenance": {
                key: {"asset_type": "bond", "timeframe": "5m", "bar_timestamp": stamp,
                      "source": source, "source_revision": source_revision,
                      "price_basis": price_basis}
                for key in values
            },
        },
    }
