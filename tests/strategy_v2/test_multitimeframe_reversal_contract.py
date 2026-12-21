from datetime import datetime, timedelta, timezone

from backend.strategy_v2.application.multi_timeframe_features import (
    AssemblyPolicy,
    FeatureAlias,
    FeatureSnapshot,
    assemble_multi_timeframe_features,
)
from backend.strategy_v2.application.native_feature_catalog import build_direct_feature_aliases
from backend.strategy_v2.application.native_market_feature_provider import NativeMarketFeatureProvider
from backend.strategy_v2.application.decision_runtime import _explicit_feature_timeframe_issues
from backend.strategy_v2.domain.builtin_nodes import BUILTIN_NODE_REGISTRY
from backend.strategy_v2.domain.type_checker import ExpressionTypeChecker
from backend.strategy_v2.indicators import Bar, IndicatorRequest
from backend.strategy_v2.indicators.feature_specs import (
    build_all_feature_specs,
    build_multi_timeframe_indicator_feature_specs,
)


AS_OF = datetime(2026, 12, 21, 14, 0, tzinfo=timezone.utc)


def test_60m_is_a_supported_point_in_time_assembly_timeframe():
    snapshot = FeatureSnapshot(
        asset_type="bond",
        symbol="123001",
        timeframe="60m",
        as_of=AS_OF,
        bar_timestamp=AS_OF,
        source="test-provider",
        source_revision="r60",
        price_basis="raw",
        closed_bar=True,
        values={"macd_hist": 0.25},
        feature_validity={"macd_hist": True},
        feature_fresh={"macd_hist": True},
        feature_warmup_complete={"macd_hist": True},
    )
    result = assemble_multi_timeframe_features(
        [snapshot],
        [FeatureAlias("macd_hist_60m", "bond", "123001", "60m", "macd_hist")],
        as_of=AS_OF,
        policy=AssemblyPolicy(required_timeframes=("60m",)),
        primary_timeframe="60m",
    )
    assert result["macd_hist_60m"] == 0.25
    assert result["__meta__"]["feature_provenance"]["macd_hist_60m"]["timeframe"] == "60m"


def test_catalog_maps_timeframe_qualified_features_to_independent_snapshots():
    aliases = build_direct_feature_aliases(
        symbols={"bond": "123001"},
        required_keys=["macd_hist_5m", "prev_macd_hist_15m", "volume_ratio_30m", "macd_dif_60m"],
    )
    assert [(item.output_key, item.timeframe, item.source_key) for item in aliases] == [
        ("macd_hist_5m", "5m", "macd_hist"),
        ("prev_macd_hist_15m", "15m", "prev_macd_hist"),
        ("volume_ratio_30m", "30m", "volume_ratio"),
        ("macd_dif_60m", "60m", "macd_dif"),
    ]


def test_type_checker_records_feature_timeframe_and_contract():
    expression = {
        "type": "operator",
        "op": "GT",
        "args": [
            {"type": "feature", "key": "macd_hist_60m"},
            {"type": "literal", "value": 0.0},
        ],
    }
    report = ExpressionTypeChecker(BUILTIN_NODE_REGISTRY).validate(expression)
    assert report.valid
    assert report.required_timeframes == ("60m",)
    binding = report.feature_contracts[0]
    assert binding["feature_id"] == "macd_hist_60m"
    assert binding["input_timeframes"] == ("60m",)
    assert binding["binding_status"] == "bound"


def test_previous_bar_feature_binds_to_same_timeframe_series_with_negative_offset():
    expression = {
        "type": "operator",
        "op": "LT",
        "args": [
            {"type": "feature", "key": "prev_macd_hist_15m"},
            {"type": "literal", "value": 0.0},
        ],
    }
    report = ExpressionTypeChecker(BUILTIN_NODE_REGISTRY).validate(expression)
    assert report.valid
    binding = report.feature_contracts[0]
    assert binding["feature_id"] == "macd_hist_15m"
    assert binding["series_offset"] == -1
    assert binding["input_timeframes"] == ("15m",)


def test_multitimeframe_feature_specs_are_explicit_and_versioned():
    specs = {item.feature_id: item for item in build_multi_timeframe_indicator_feature_specs()}
    assert specs["macd_hist_5m"].input_timeframes == ("5m",)
    assert specs["macd_hist_15m"].input_timeframes == ("15m",)
    assert specs["macd_hist_30m"].input_timeframes == ("30m",)
    assert specs["macd_hist_60m"].input_timeframes == ("60m",)
    assert specs["macd_hist_60m"].implementation_version == "v2-mtf-indicators-1"
    assert "macd_hist_60m" in {item.feature_id for item in build_all_feature_specs()}


class _SixtyMinuteMarketData:
    def indicator_request(self, *, asset, code, timeframe, as_of, limit):
        assert timeframe == "60m"
        bars = tuple(
            Bar(
                timestamp=as_of - timedelta(hours=39 - index),
                open=100 + index - 0.2,
                high=100 + index + 0.5,
                low=100 + index - 0.5,
                close=100 + index,
                volume=1000 + index,
                is_closed=True,
            )
            for index in range(40)
        )
        return IndicatorRequest(
            symbol=code,
            market="CB",
            timeframe=timeframe,
            bars=bars,
            as_of=as_of,
            source="test-read-only",
            source_revision="sixty-minute-r1",
            price_basis="raw",
        )


def test_market_provider_calculates_a_separate_60m_snapshot():
    provider = NativeMarketFeatureProvider(
        _SixtyMinuteMarketData(),
        max_age={"60m": timedelta(minutes=75)},
    )
    snapshots = provider.build(
        symbols={"bond": "123001"},
        as_of=AS_OF,
        timeframes=("60m",),
    )
    assert len(snapshots) == 1
    item = snapshots[0]
    assert item.timeframe == "60m"
    assert item.values["macd_hist"] is not None
    assert item.feature_fresh["macd_hist"] is True
    assert item.feature_provenance["prev_macd_hist"]["bar_timestamp"] == (
        AS_OF - timedelta(hours=1)
    ).isoformat()
    assert item.feature_provenance["macd_hist"]["bar_timestamp"] == AS_OF.isoformat()


def test_runtime_rejects_wrong_timeframe_or_future_feature_provenance():
    expression = {
        "type": "operator",
        "op": "GT",
        "args": [
            {"type": "feature", "key": "macd_hist_60m"},
            {"type": "literal", "value": 0.0},
        ],
    }
    validation = ExpressionTypeChecker(BUILTIN_NODE_REGISTRY).validate(expression)
    validations = {"buy": validation}
    wrong_timeframe = _explicit_feature_timeframe_issues(
        validations,
        {"macd_hist_60m": {
            "timeframe": "5m", "bar_timestamp": AS_OF.isoformat(),
        }},
        as_of=AS_OF,
    )
    assert any("timeframe_mismatch:macd_hist_60m" in item for item in wrong_timeframe)

    future_bar = _explicit_feature_timeframe_issues(
        validations,
        {"macd_hist_60m": {
            "timeframe": "60m",
            "bar_timestamp": (AS_OF + timedelta(minutes=1)).isoformat(),
        }},
        as_of=AS_OF,
    )
    assert "future_feature_bar:macd_hist_60m" in future_bar

    valid = _explicit_feature_timeframe_issues(
        validations,
        {"macd_hist_60m": {
            "timeframe": "60m",
            "bar_timestamp": (AS_OF - timedelta(minutes=60)).isoformat(),
        }},
        as_of=AS_OF,
    )
    assert valid == []
