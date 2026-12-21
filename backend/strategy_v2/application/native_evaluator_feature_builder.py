"""Compose direct native feature aliases from the multi-asset market provider."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Mapping, Sequence

from backend.strategy_v2.domain.builtin_nodes import BUILTIN_NODE_REGISTRY
from backend.strategy_v2.domain.type_checker import ExpressionTypeChecker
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
        primary_asset_type="bond" if symbols.get("bond") else None,
        primary_symbol=symbols.get("bond"),
    )



def build_strategy_suite_feature_view(
    provider: NativeMarketFeatureProvider,
    *,
    symbols: Mapping[str, str],
    expressions: Mapping[str, Mapping],
    as_of: datetime,
    max_age: Mapping[str, timedelta] | None = None,
) -> dict:
    """Build one fail-closed feature view for a four-strategy expression suite.

    Required periods are derived from the static FeatureSpec contracts, not
    guessed from a caller's primary timeframe. Only direct, catalogued feature
    aliases are accepted here; derived/context features need their dedicated
    builders and must not be silently fabricated.
    """
    required_types = {"selection", "buy", "sell", "risk"}
    if not isinstance(expressions, Mapping):
        raise ValueError("strategy_suite_expressions_must_be_mapping")
    if set(expressions) != required_types or any(
        not isinstance(expressions[key], Mapping) for key in required_types
    ):
        raise ValueError("strategy_suite_expressions_must_include_selection_buy_sell_risk")
    checker = ExpressionTypeChecker(BUILTIN_NODE_REGISTRY)
    feature_keys: set[str] = set()
    timeframes: set[str] = set()
    for strategy_type in ("selection", "buy", "sell", "risk"):
        validation = checker.validate(expressions[strategy_type])
        if not validation.valid:
            codes = ",".join(issue.code for issue in validation.issues)
            raise ValueError(f"strategy_expression_invalid:{strategy_type}:{codes}")
        if validation.node_dependencies:
            raise ValueError(
                f"strategy_expression_requires_node_derived_features:{strategy_type}"
            )
        feature_keys.update(validation.feature_dependencies)
        timeframes.update(validation.required_timeframes)

    if "5m" not in timeframes:
        raise ValueError("strategy_suite_primary_5m_feature_required")
    order = ("5m", "15m", "30m", "60m", "1d")
    unsupported = sorted(timeframes - set(order))
    if unsupported:
        raise ValueError("strategy_suite_timeframes_unsupported:" + ",".join(unsupported))
    ordered_timeframes = tuple(item for item in order if item in timeframes)
    if not feature_keys:
        raise ValueError("strategy_suite_feature_dependencies_empty")
    return build_direct_evaluator_feature_view(
        provider,
        symbols=symbols,
        required_keys=tuple(sorted(feature_keys)),
        as_of=as_of,
        required_timeframes=ordered_timeframes,
        max_age=max_age,
    )
