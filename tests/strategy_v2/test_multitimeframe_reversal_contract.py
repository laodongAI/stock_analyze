from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from backend.strategy_v2.application.multi_timeframe_features import (
    AssemblyPolicy,
    FeatureAlias,
    FeatureAssemblyError,
    FeatureSnapshot,
    assemble_multi_timeframe_features,
    elapsed_market_age,
)
from backend.strategy_v2.application.native_feature_catalog import build_direct_feature_aliases
from backend.strategy_v2.application.native_evaluator_feature_builder import build_strategy_suite_feature_view
from backend.strategy_v2.application.native_market_feature_provider import (
    NativeMarketFeatureProvider,
    _confirmed_swing_structure,
)
from backend.strategy_v2.application.decision_runtime import (
    _explicit_feature_timeframe_issues,
    _timestamp_matches_instant,
)
from backend.strategy_v2.domain.builtin_nodes import BUILTIN_NODE_REGISTRY
from backend.strategy_v2.domain.type_checker import ExpressionTypeChecker
from backend.strategy_v2.indicators import Bar, IndicatorRequest
from backend.strategy_v2.indicators.feature_specs import (
    build_all_feature_specs,
    build_multi_timeframe_indicator_feature_specs,
)


AS_OF = datetime(2026, 12, 21, 14, 0, tzinfo=timezone.utc)


def test_runtime_metadata_timestamps_compare_by_instant_not_timezone_spelling():
    local_stamp = AS_OF.astimezone(ZoneInfo("Asia/Shanghai")).isoformat()
    assert _timestamp_matches_instant(local_stamp, AS_OF)
    assert _timestamp_matches_instant(AS_OF.isoformat(), AS_OF)
    assert not _timestamp_matches_instant("2026-12-21T14:00:00", AS_OF)


def test_intraday_freshness_excludes_the_exchange_lunch_break_but_not_overnight():
    tz = ZoneInfo("Asia/Shanghai")
    observed = datetime(2026, 12, 18, 11, 30, tzinfo=tz)
    decision = datetime(2026, 12, 18, 13, 5, tzinfo=tz)
    assert elapsed_market_age(decision, observed, "60m") == timedelta(minutes=5)

    next_session = datetime(2026, 12, 21, 9, 35, tzinfo=tz)
    assert elapsed_market_age(next_session, observed, "60m") > timedelta(minutes=125)

    snapshot = FeatureSnapshot(
        asset_type="bond", symbol="123001", timeframe="15m",
        as_of=decision, bar_timestamp=observed, source="test",
        source_revision="lunch-r1", price_basis="raw", closed_bar=True,
        values={"macd_hist": 0.2}, feature_validity={"macd_hist": True},
        feature_fresh={"macd_hist": True}, feature_warmup_complete={"macd_hist": True},
    )
    result = assemble_multi_timeframe_features(
        [snapshot],
        [FeatureAlias("hist15", "bond", "123001", "15m", "macd_hist")],
        as_of=decision,
        policy=AssemblyPolicy(
            required_timeframes=("15m",),
            max_age={"15m": timedelta(minutes=20)},
        ),
        primary_timeframe="15m",
    )
    assert result["hist15"] == 0.2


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


def test_assembler_rejects_higher_timeframe_bar_after_primary_decision_bar():
    decision_bar = AS_OF
    decision_as_of = AS_OF + timedelta(minutes=5)
    primary = FeatureSnapshot(
        asset_type="bond", symbol="123001", timeframe="5m",
        as_of=decision_as_of, bar_timestamp=decision_bar, source="test",
        source_revision="primary-r1", price_basis="raw", closed_bar=True,
        values={"macd_hist": 0.1}, feature_validity={"macd_hist": True},
        feature_fresh={"macd_hist": True}, feature_warmup_complete={"macd_hist": True},
    )
    future_higher_tf = FeatureSnapshot(
        asset_type="bond", symbol="123001", timeframe="60m",
        as_of=decision_as_of, bar_timestamp=decision_bar + timedelta(minutes=1),
        source="test", source_revision="higher-r1", price_basis="raw", closed_bar=True,
        values={"macd_hist": 0.2}, feature_validity={"macd_hist": True},
        feature_fresh={"macd_hist": True}, feature_warmup_complete={"macd_hist": True},
    )
    with pytest.raises(FeatureAssemblyError, match="snapshot_after_primary_decision_bar"):
        assemble_multi_timeframe_features(
            [primary, future_higher_tf],
            [
                FeatureAlias("macd_hist_5m", "bond", "123001", "5m", "macd_hist"),
                FeatureAlias("macd_hist_60m", "bond", "123001", "60m", "macd_hist"),
            ],
            as_of=decision_as_of,
            policy=AssemblyPolicy(required_timeframes=("5m", "60m")),
            primary_timeframe="5m",
            primary_asset_type="bond",
            primary_symbol="123001",
        )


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
    same_slot = build_direct_feature_aliases(
        symbols={"bond": "123001"},
        required_keys=["volume_ratio_same_slot_5m"],
    )
    assert same_slot[0].timeframe == "5m"
    assert same_slot[0].source_key == "volume_ratio_same_slot"
    support = build_direct_feature_aliases(
        symbols={"bond": "123001"},
        required_keys=["support_price_5m", "risk_reward_to_resistance_60m"],
    )
    assert [(item.output_key, item.timeframe, item.source_key) for item in support] == [
        ("support_price_5m", "5m", "support_price"),
        ("risk_reward_to_resistance_60m", "60m", "risk_reward_to_resistance"),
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


def test_derived_swing_features_do_not_claim_unimplemented_previous_bar_aliases():
    expression = {
        "type": "operator",
        "op": "GT",
        "args": [
            {"type": "feature", "key": "prev_support_price_5m"},
            {"type": "literal", "value": 0.0},
        ],
    }
    report = ExpressionTypeChecker(BUILTIN_NODE_REGISTRY).validate(expression)
    assert not report.valid
    assert any(issue.code == "UNKNOWN_FEATURE" for issue in report.issues)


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
    slot_spec = specs["volume_ratio_same_slot_60m"]
    assert slot_spec.input_timeframes == ("60m",)
    assert slot_spec.unit == "ratio"
    assert slot_spec.missing_policy == "unknown_if_untrusted"
    assert "volume_unit=手" in slot_spec.required_metadata
    assert specs["support_price_60m"].input_timeframes == ("60m",)
    assert specs["support_price_60m"].implementation_version == "v2-mtf-swing-structure-1"


class _SuiteFeatureProvider:
    def build(self, *, symbols, as_of, timeframes):
        offsets = {"5m": 0, "15m": 5, "30m": 10, "60m": 20}
        periods = {"5m": 5, "15m": 15, "30m": 30, "60m": 60}
        output = []
        for timeframe in timeframes:
            values = {"macd_hist": 0.25, "prev_macd_hist": -0.1}
            latest_stamp = as_of - timedelta(minutes=offsets[timeframe])
            source_revision = f"suite-{timeframe}-r1"
            common = {
                "asset_type": "bond", "symbol": symbols["bond"],
                "timeframe": timeframe, "source": "suite-test-provider",
                "source_revision": source_revision, "price_basis": "raw",
            }
            provenance = {
                "macd_hist": {**common, "bar_timestamp": latest_stamp.isoformat()},
                "prev_macd_hist": {
                    **common,
                    "bar_timestamp": (latest_stamp - timedelta(minutes=periods[timeframe])).isoformat(),
                },
            }
            output.append(FeatureSnapshot(
                asset_type="bond",
                symbol=symbols["bond"],
                timeframe=timeframe,
                as_of=as_of,
                bar_timestamp=latest_stamp,
                source="suite-test-provider",
                source_revision=source_revision,
                price_basis="raw",
                closed_bar=True,
                values=values,
                feature_validity={key: True for key in values},
                feature_fresh={key: True for key in values},
                feature_warmup_complete={key: True for key in values},
                feature_provenance=provenance,
            ))
        return tuple(output)


def _feature_comparison(key, operator, value):
    return {
        "type": "operator",
        "op": operator,
        "args": [
            {"type": "feature", "key": key},
            {"type": "literal", "value": value},
        ],
    }


def test_suite_builder_derives_all_required_timeframes_from_four_expressions():
    expressions = {
        "selection": _feature_comparison("macd_hist_15m", "LT", 0.0),
        "buy": _feature_comparison("macd_hist_5m", "GT", 0.0),
        "sell": _feature_comparison("prev_macd_hist_5m", "LT", 0.0),
        "risk": {
            "type": "operator",
            "op": "AND",
            "args": [
                _feature_comparison("macd_hist_30m", "GT", -10.0),
                _feature_comparison("macd_hist_60m", "GT", -10.0),
            ],
        },
    }
    features = build_strategy_suite_feature_view(
        _SuiteFeatureProvider(),
        symbols={"bond": "123001"},
        expressions=expressions,
        as_of=AS_OF,
    )
    assert features["macd_hist_5m"] == 0.25
    assert features["macd_hist_15m"] == 0.25
    assert features["macd_hist_30m"] == 0.25
    assert features["macd_hist_60m"] == 0.25
    assert features["__meta__"]["feature_provenance"]["prev_macd_hist_5m"]["bar_timestamp"] == (
        AS_OF - timedelta(minutes=5)
    ).isoformat()
    assert features["__meta__"]["timeframe"] == "5m"
    assert set(features["__meta__"]["timeframes"]) == {"5m", "15m", "30m", "60m"}


class _SixtyMinuteMarketData:
    def __init__(self, *, latest_lag_minutes=0):
        self.latest_lag_minutes = latest_lag_minutes

    def indicator_request(self, *, asset, code, timeframe, as_of, limit):
        assert timeframe == "60m"
        latest_stamp = as_of - timedelta(minutes=self.latest_lag_minutes)
        bars = tuple(
            Bar(
                timestamp=latest_stamp - timedelta(hours=39 - index),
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


class _SameSlotVolumeMarketData:
    def __init__(self, *, trusted=True):
        self.trusted = trusted

    def indicator_request(self, *, asset, code, timeframe, as_of, limit):
        assert timeframe == "5m"
        tz = ZoneInfo("Asia/Shanghai")
        sessions = (
            date(2026, 12, 14), date(2026, 12, 15), date(2026, 12, 16),
            date(2026, 12, 17), date(2026, 12, 18),
        )
        slot_volumes = (1000, 1100, 900, 1000, 2000)
        bars = []
        for session_index, session in enumerate(sessions):
            for slot_index in range(10):
                stamp = datetime.combine(session, time(9, 35), tz) + timedelta(minutes=5 * slot_index)
                close = 100 + len(bars)
                volume = slot_volumes[session_index] if slot_index == 9 else 1000 + slot_index
                bars.append(Bar(
                    timestamp=stamp, open=close - 0.2, high=close + 0.5,
                    low=close - 0.5, close=close, volume=volume, is_closed=True,
                ))
        metadata = ({
            "source": "eastmoney_push2his",
            "unit": "手",
            "mode": "per_bar",
            "period": "5",
        } if self.trusted else {})
        return IndicatorRequest(
            symbol=code, market="CB", timeframe=timeframe, bars=tuple(bars),
            as_of=as_of, source="test-read-only", source_revision="same-slot-r1",
            price_basis="raw", volume_metadata=metadata,
        )


def test_previous_indicator_feature_has_its_own_freshness_window():
    as_of = datetime(2026, 12, 18, 11, 10, tzinfo=ZoneInfo("Asia/Shanghai"))
    provider = NativeMarketFeatureProvider(
        _SixtyMinuteMarketData(latest_lag_minutes=70),
        max_age={"60m": timedelta(minutes=75)},
    )
    item = provider.build(
        symbols={"bond": "123001"}, as_of=as_of, timeframes=("60m",),
    )[0]
    assert item.feature_fresh["macd_hist"] is True
    assert item.feature_fresh["prev_macd_hist"] is False


def test_same_slot_volume_ratio_uses_only_prior_sessions_at_the_same_clock_slot():
    as_of = datetime(2026, 12, 18, 10, 20, tzinfo=ZoneInfo("Asia/Shanghai"))
    provider = NativeMarketFeatureProvider(_SameSlotVolumeMarketData())
    snapshots = provider.build(
        symbols={"bond": "123001"}, as_of=as_of, timeframes=("5m",),
    )
    item = snapshots[0]
    assert item.values["volume_ratio_same_slot"] == pytest.approx(2.0)
    assert item.feature_validity["volume_ratio_same_slot"] is True
    evidence = item.feature_provenance["volume_ratio_same_slot"]
    assert evidence["baseline_observations"] == 4
    assert evidence["baseline_method"] == "median_prior_sessions_same_hhmm"
    assert evidence["volume_baseline"] == pytest.approx(1000.0)


def test_same_slot_volume_ratio_is_unknown_when_volume_provenance_is_untrusted():
    as_of = datetime(2026, 12, 18, 10, 20, tzinfo=ZoneInfo("Asia/Shanghai"))
    provider = NativeMarketFeatureProvider(_SameSlotVolumeMarketData(trusted=False))
    item = provider.build(
        symbols={"bond": "123001"}, as_of=as_of, timeframes=("5m",),
    )[0]
    assert item.values["volume_ratio_same_slot"] is None
    assert item.feature_validity["volume_ratio_same_slot"] is False
    assert item.feature_warmup_complete["volume_ratio_same_slot"] is False


def test_swing_support_is_unavailable_until_two_right_confirmation_bars_close():
    tz = ZoneInfo("Asia/Shanghai")
    lows = (100.0, 99.0, 98.0, 95.0, 97.0, 98.0)
    highs = (102.0, 101.0, 100.0, 97.0, 99.0, 102.0)
    closes = (101.0, 100.0, 99.0, 96.0, 98.0, 100.0)
    bars = tuple(
        Bar(
            timestamp=datetime(2026, 12, 18, 9, 35, tzinfo=tz) + timedelta(minutes=5 * index),
            open=close, high=high, low=low, close=close, volume=1000.0,
        )
        for index, (low, high, close) in enumerate(zip(lows, highs, closes, strict=True))
    )
    before_confirmation, before_evidence = _confirmed_swing_structure(bars[:5])
    assert before_confirmation["support_price"] is None
    assert before_evidence["warmup_complete"] is False

    confirmed, evidence = _confirmed_swing_structure(bars)
    assert confirmed["support_price"] == 95.0
    assert confirmed["support_distance_pct"] == pytest.approx(0.05)
    assert evidence["support"]["level_timestamp"] == bars[3].timestamp.isoformat()
    assert evidence["support"]["confirmed_at"] == bars[5].timestamp.isoformat()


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

    after_primary = _explicit_feature_timeframe_issues(
        validations,
        {"macd_hist_60m": {
            "timeframe": "60m",
            "bar_timestamp": (AS_OF + timedelta(minutes=1)).isoformat(),
        }},
        as_of=AS_OF + timedelta(minutes=5),
        decision_bar_timestamp=AS_OF,
    )
    assert "feature_after_primary_decision_bar:macd_hist_60m" in after_primary

    valid = _explicit_feature_timeframe_issues(
        validations,
        {"macd_hist_60m": {
            "timeframe": "60m",
            "bar_timestamp": (AS_OF - timedelta(minutes=60)).isoformat(),
        }},
        as_of=AS_OF,
    )
    assert valid == []

    previous_bar_at_as_of = _explicit_feature_timeframe_issues(
        {"sell": ExpressionTypeChecker(BUILTIN_NODE_REGISTRY).validate({
            "type": "operator",
            "op": "LT",
            "args": [
                {"type": "feature", "key": "prev_macd_hist_60m"},
                {"type": "literal", "value": 0.0},
            ],
        })},
        {"prev_macd_hist_60m": {
            "timeframe": "60m", "bar_timestamp": AS_OF.isoformat(),
        }},
        as_of=AS_OF,
    )
    assert "previous_feature_timestamp_not_before_decision_bar:prev_macd_hist_60m" in previous_bar_at_as_of
