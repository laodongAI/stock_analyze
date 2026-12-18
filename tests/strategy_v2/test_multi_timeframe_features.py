from datetime import datetime, timedelta, timezone

import pytest

from backend.strategy_v2.application.multi_timeframe_features import (
    AssemblyPolicy,
    FeatureAlias,
    FeatureAssemblyError,
    FeatureSnapshot,
    assemble_multi_timeframe_features,
)


AS_OF = datetime(2026, 12, 14, 10, 30, tzinfo=timezone.utc)


def snapshot(timeframe, *, asset="bond", symbol="123001", minutes=0,
             closed=True, as_of=AS_OF, value=1.0, fresh=True):
    stamp = AS_OF - timedelta(minutes=minutes)
    return FeatureSnapshot(
        asset_type=asset,
        symbol=symbol,
        timeframe=timeframe,
        as_of=as_of,
        bar_timestamp=stamp,
        source="unit-test-market-data",
        source_revision=f"rev-{asset}-{symbol}-{timeframe}",
        price_basis="unadjusted",
        closed_bar=closed,
        values={"macd_hist": value},
        feature_validity={"macd_hist": True},
        feature_fresh={"macd_hist": fresh},
        feature_warmup_complete={"macd_hist": True},
    )


def aliases():
    return [
        FeatureAlias("hist5", "bond", "123001", "5m", "macd_hist"),
        FeatureAlias("hist15", "bond", "123001", "15m", "macd_hist"),
        FeatureAlias("hist30", "bond", "123001", "30m", "macd_hist"),
        FeatureAlias("hist_day", "bond", "123001", "1d", "macd_hist"),
    ]


def valid_snapshots():
    return [
        snapshot("5m", minutes=0, value=0.5),
        snapshot("15m", minutes=5, value=1.5),
        snapshot("30m", minutes=10, value=2.5),
        snapshot("1d", minutes=30, value=3.5),
    ]


def test_assembles_multiple_timeframes_with_per_feature_provenance():
    result = assemble_multi_timeframe_features(
        valid_snapshots(), aliases(), as_of=AS_OF,
        policy=AssemblyPolicy(max_age={
            "5m": timedelta(minutes=5),
            "15m": timedelta(minutes=15),
            "30m": timedelta(minutes=30),
            "1d": timedelta(days=2),
        }),
    )
    assert [result[key] for key in ("hist5", "hist15", "hist30", "hist_day")] == [
        0.5, 1.5, 2.5, 3.5
    ]
    meta = result["__meta__"]
    assert meta["closed_bar"] is True
    assert meta["validity"] == "valid"
    assert meta["fresh"] is True
    assert meta["warmup_complete"] is True
    assert set(meta["timeframes"]) == {"5m", "15m", "30m", "1d"}
    assert meta["feature_provenance"]["hist30"]["timeframe"] == "30m"


def test_blocks_snapshot_as_of_mismatch():
    rows = valid_snapshots()
    rows[1] = snapshot("15m", minutes=5, as_of=AS_OF - timedelta(seconds=1))
    with pytest.raises(FeatureAssemblyError, match="snapshot_as_of_mismatch"):
        assemble_multi_timeframe_features(rows, aliases(), as_of=AS_OF)


def test_blocks_forming_bar_when_completed_bars_required():
    rows = valid_snapshots()
    rows[2] = snapshot("30m", minutes=10, closed=False)
    with pytest.raises(FeatureAssemblyError, match="bar_not_closed"):
        assemble_multi_timeframe_features(rows, aliases(), as_of=AS_OF)


def test_blocks_stale_timeframe():
    rows = valid_snapshots()
    rows[2] = snapshot("30m", minutes=45)
    with pytest.raises(FeatureAssemblyError, match="snapshot_stale"):
        assemble_multi_timeframe_features(
            rows, aliases(), as_of=AS_OF,
            policy=AssemblyPolicy(max_age={"30m": timedelta(minutes=30)}),
        )


def test_blocks_missing_required_timeframe():
    with pytest.raises(FeatureAssemblyError, match="required_timeframes_missing"):
        assemble_multi_timeframe_features(
            valid_snapshots()[:3], aliases(), as_of=AS_OF,
        )


def test_blocks_alias_when_feature_quality_is_not_fresh():
    rows = valid_snapshots()
    rows[0] = snapshot("5m", fresh=False)
    result = assemble_multi_timeframe_features(rows, aliases(), as_of=AS_OF)
    assert result["__meta__"]["feature_fresh"]["hist5"] is False
    assert result["__meta__"]["fresh"] is False


def test_alias_requires_explicit_asset_symbol_and_timeframe():
    bad_aliases = [
        FeatureAlias("hist5", "bond", "wrong-symbol", "5m", "macd_hist"),
        *aliases()[1:],
    ]
    with pytest.raises(FeatureAssemblyError, match="alias_snapshot_missing"):
        assemble_multi_timeframe_features(valid_snapshots(), bad_aliases, as_of=AS_OF)


def test_blocks_timezone_naive_decision_time():
    with pytest.raises(FeatureAssemblyError, match="decision_as_of_timezone_missing"):
        assemble_multi_timeframe_features(
            valid_snapshots(), aliases(), as_of=datetime(2026, 12, 14, 10, 30),
        )


def test_rejects_duplicate_asset_symbol_timeframe_snapshot():
    rows = valid_snapshots()
    rows.append(rows[0])
    with pytest.raises(FeatureAssemblyError, match="duplicate_snapshot"):
        assemble_multi_timeframe_features(rows, aliases(), as_of=AS_OF)


def test_rejects_non_boolean_closed_bar_contract():
    with pytest.raises(FeatureAssemblyError, match="closed_bar_must_be_boolean"):
        FeatureSnapshot(
            asset_type="bond", symbol="123001", timeframe="5m",
            as_of=AS_OF, bar_timestamp=AS_OF, source="test",
            source_revision="rev", price_basis="raw", closed_bar=1,
            values={"x": 1}, feature_validity={"x": True},
            feature_fresh={"x": True}, feature_warmup_complete={"x": True},
        )


def test_merges_same_asset_timeframe_snapshots_without_losing_feature_timestamps():
    rows = valid_snapshots()
    extra = FeatureSnapshot(
        asset_type="bond", symbol="123001", timeframe="5m",
        as_of=AS_OF, bar_timestamp=AS_OF - timedelta(minutes=2),
        source="secondary-feed", source_revision="r2", price_basis="raw",
        closed_bar=True, values={"other": 9.0},
        feature_validity={"other": True}, feature_fresh={"other": True},
        feature_warmup_complete={"other": True},
        feature_provenance={"other": {
            "asset_type": "bond", "symbol": "123001", "timeframe": "5m",
            "bar_timestamp": (AS_OF - timedelta(minutes=2)).isoformat(),
            "source": "secondary-feed", "source_revision": "r2", "price_basis": "raw",
        }},
    )
    result = assemble_multi_timeframe_features(
        [*rows, extra],
        [*aliases(), FeatureAlias("other", "bond", "123001", "5m", "other")],
        as_of=AS_OF,
    )
    assert result["other"] == 9.0
    assert result["__meta__"]["feature_provenance"]["other"]["source_revision"] == "r2"
    assert result["__meta__"]["feature_provenance"]["hist5"]["source_revision"] == "rev-bond-123001-5m"


def test_feature_level_freshness_is_checked_after_snapshot_merge():
    rows = valid_snapshots()
    extra = FeatureSnapshot(
        asset_type="bond", symbol="123001", timeframe="5m",
        as_of=AS_OF, bar_timestamp=AS_OF - timedelta(minutes=20),
        source="old-feed", source_revision="old", price_basis="raw",
        closed_bar=True, values={"old_feature": 1.0},
        feature_validity={"old_feature": True}, feature_fresh={"old_feature": True},
        feature_warmup_complete={"old_feature": True},
    )
    with pytest.raises(FeatureAssemblyError, match="feature_stale:old_feature"):
        assemble_multi_timeframe_features(
            [*rows, extra],
            [*aliases(), FeatureAlias("old_feature", "bond", "123001", "5m", "old_feature")],
            as_of=AS_OF, policy=AssemblyPolicy(max_age={"5m": timedelta(minutes=5)}),
        )



def test_feature_snapshot_freezes_values_quality_and_nested_provenance():
    values = {"macd_hist": 0.5}
    provenance = {"macd_hist": {"bar_timestamp": AS_OF.isoformat(), "source": "test"}}
    snap = FeatureSnapshot(
        asset_type="bond", symbol="123001", timeframe="5m",
        as_of=AS_OF, bar_timestamp=AS_OF, source="test", source_revision="rev",
        price_basis="raw", closed_bar=True, values=values,
        feature_validity={"macd_hist": True}, feature_fresh={"macd_hist": True},
        feature_warmup_complete={"macd_hist": True}, feature_provenance=provenance,
    )
    values["macd_hist"] = 99
    provenance["macd_hist"]["source"] = "mutated"
    assert snap.values["macd_hist"] == 0.5
    assert snap.feature_provenance["macd_hist"]["source"] == "test"
    with pytest.raises(TypeError):
        snap.values["macd_hist"] = 2
    with pytest.raises(TypeError):
        snap.feature_provenance["macd_hist"]["source"] = "changed"


def test_feature_snapshot_rejects_non_boolean_quality_flags():
    with pytest.raises(FeatureAssemblyError, match="feature_fresh_values_must_be_boolean"):
        FeatureSnapshot(
            asset_type="bond", symbol="123001", timeframe="5m",
            as_of=AS_OF, bar_timestamp=AS_OF, source="test", source_revision="rev",
            price_basis="raw", closed_bar=True, values={"macd_hist": 0.5},
            feature_validity={"macd_hist": True}, feature_fresh={"macd_hist": 1},
            feature_warmup_complete={"macd_hist": True},
        )
