"""Compose direct native feature aliases from the multi-asset market provider."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Mapping, Sequence

from .multi_timeframe_features import AssemblyPolicy, assemble_multi_timeframe_features
from .native_feature_catalog import build_direct_feature_aliases
from .native_market_feature_provider import NativeMarketFeatureProvider


def build_direct_evaluator_feature_view(
    provider: NativeMarketFeatureProvider,
    *,
    symbols: Mapping[str, str],
    required_keys: Sequence[str],
    as_of: datetime,
    required_timeframes: Sequence[str] = ("5m", "15m", "30m", "1d"),
    max_age: Mapping[str, timedelta] | None = None,
) -> dict:
    """Build the auditable direct-mapping subset of an evaluator feature view.

    Any derived/context-pending key raises before market data is evaluated. This
    intentionally returns only the direct subset; callers must add independently
    computed derived/context features and merge their quality/provenance metadata
    before invoking entry/exit evaluators.
    """
    if "5m" not in required_timeframes:
        raise ValueError("native_evaluator_primary_5m_required")
    aliases = build_direct_feature_aliases(
        symbols=dict(symbols),
        required_keys=required_keys,
    )
    snapshots = provider.build(
        symbols=symbols,
        as_of=as_of,
        timeframes=required_timeframes,
    )
    return assemble_multi_timeframe_features(
        snapshots,
        aliases,
        as_of=as_of,
        policy=AssemblyPolicy(
            required_timeframes=tuple(required_timeframes),
            max_age=max_age,
            require_closed_bars=True,
            require_same_as_of=True,
        ),
        primary_timeframe="5m",
    )
