from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from backend.strategy_v2.application.cross_asset_alignment import (
    CrossAssetAlignmentPolicy,
    align_cross_asset_snapshots,
)
from backend.strategy_v2.application.multi_timeframe_features import (
    FeatureAssemblyError,
    FeatureSnapshot,
)


AS_OF = datetime(2026, 12, 18, 10, 30, tzinfo=timezone.utc)


def _snapshot(asset, *, symbol=None, minutes_ago=0, as_of=AS_OF, closed=True,
              price_basis="raw", provenance=None):
    symbol = symbol or {"bond": "123001", "stock": "000001", "index": "399006"}[asset]
    stamp = as_of - timedelta(minutes=minutes_ago)
    return FeatureSnapshot(
        asset_type=asset, symbol=symbol, timeframe="5m",
        as_of=as_of, bar_timestamp=stamp, source="test",
        source_revision=f"{asset}-rev", price_basis=price_basis,
        closed_bar=closed, values={"macd_hist": 0.2},
        feature_validity={"macd_hist": True},
        feature_fresh={"macd_hist": True},
        feature_warmup_complete={"macd_hist": True},
        feature_provenance=provenance or {},
    )


def _policy(**kwargs):
    return CrossAssetAlignmentPolicy(
        timeframe="5m", max_age=timedelta(minutes=8), **kwargs
    )


def _rows():
    return [_snapshot("bond"), _snapshot("stock"), _snapshot("index")]


def test_aligns_exact_completed_cross_asset_bars_and_builds_stable_fingerprint():
    first = align_cross_asset_snapshots(
        _rows(), required_assets={"bond": "123001", "stock": "000001", "index": "399006"},
        as_of=AS_OF, policy=_policy(),
    )
    second = align_cross_asset_snapshots(
        _rows(), required_assets={"bond": "123001", "stock": "000001", "index": "399006"},
        as_of=AS_OF, policy=_policy(),
    )
    assert first.alignment_status == "exact"
    assert first.timestamp_skew == timedelta(0)
    assert first.alignment_id == second.alignment_id
    assert set(first.members) == {"bond", "stock", "index"}


def test_cross_asset_bars_remain_fresh_across_the_exchange_lunch_break():
    tz = ZoneInfo("Asia/Shanghai")
    as_of = datetime(2026, 12, 18, 13, 5, tzinfo=tz)
    stamp = datetime(2026, 12, 18, 11, 30, tzinfo=tz)
    rows = [
        _snapshot(asset, as_of=as_of, minutes_ago=0)
        for asset in ("bond", "stock", "index")
    ]
    rows = [
        FeatureSnapshot(
            asset_type=row.asset_type, symbol=row.symbol, timeframe=row.timeframe,
            as_of=as_of, bar_timestamp=stamp, source=row.source,
            source_revision=row.source_revision, price_basis=row.price_basis,
            closed_bar=True, values=row.values, feature_validity=row.feature_validity,
            feature_fresh=row.feature_fresh, feature_warmup_complete=row.feature_warmup_complete,
        )
        for row in rows
    ]
    aligned = align_cross_asset_snapshots(
        rows, required_assets={"bond": "123001", "stock": "000001", "index": "399006"},
        as_of=as_of, policy=_policy(),
    )
    assert aligned.alignment_status == "exact"


def test_requires_exact_timestamp_by_default_and_never_forward_fills():
    rows = [_snapshot("bond"), _snapshot("stock", minutes_ago=5), _snapshot("index")]
    with pytest.raises(FeatureAssemblyError, match="cross_asset_bar_timestamp_mismatch"):
        align_cross_asset_snapshots(
            rows, required_assets={"bond": "123001", "stock": "000001", "index": "399006"},
            as_of=AS_OF, policy=_policy(),
        )


def test_allows_only_explicitly_configured_small_timestamp_skew():
    rows = [_snapshot("bond"), _snapshot("stock", minutes_ago=1), _snapshot("index")]
    result = align_cross_asset_snapshots(
        rows, required_assets={"bond": "123001", "stock": "000001", "index": "399006"},
        as_of=AS_OF,
        policy=_policy(require_exact_timestamp=False, max_timestamp_skew=timedelta(minutes=1)),
    )
    assert result.alignment_status == "within_tolerance"
    assert result.timestamp_skew == timedelta(minutes=1)


@pytest.mark.parametrize(
    "rows,policy,pattern",
    [
        ([_snapshot("bond"), _snapshot("stock", minutes_ago=9), _snapshot("index")], _policy(), "bar_stale"),
        ([_snapshot("bond"), _snapshot("stock", closed=False), _snapshot("index")], _policy(), "bar_not_closed"),
        ([_snapshot("bond"), _snapshot("stock", price_basis="adjusted"), _snapshot("index")], _policy(), "price_basis_mismatch"),
        ([_snapshot("bond"), _snapshot("stock", as_of=AS_OF-timedelta(seconds=1)), _snapshot("index")], _policy(), "as_of_mismatch"),
    ],
)
def test_blocks_stale_forming_mixed_basis_and_asof_mismatch(rows, policy, pattern):
    with pytest.raises(FeatureAssemblyError, match=pattern):
        align_cross_asset_snapshots(
            rows, required_assets={"bond": "123001", "stock": "000001", "index": "399006"},
            as_of=AS_OF, policy=policy,
        )


def test_blocks_missing_asset_instead_of_using_neighbouring_asset_bar():
    with pytest.raises(FeatureAssemblyError, match="member_missing"):
        align_cross_asset_snapshots(
            _rows()[:2], required_assets={"bond": "123001", "stock": "000001", "index": "399006"},
            as_of=AS_OF, policy=_policy(),
        )


def test_blocks_future_feature_provenance_even_when_snapshot_bar_is_valid():
    rows = _rows()
    future = (AS_OF + timedelta(seconds=1)).isoformat()
    rows[1] = _snapshot("stock", provenance={"macd_hist": {"bar_timestamp": future}})
    with pytest.raises(FeatureAssemblyError, match="feature_timestamp_not_point_in_time"):
        align_cross_asset_snapshots(
            rows, required_assets={"bond": "123001", "stock": "000001", "index": "399006"},
            as_of=AS_OF, policy=_policy(),
        )


def test_blocks_duplicate_member_snapshot_and_invalid_policy():
    rows = _rows()
    rows.append(rows[0])
    with pytest.raises(FeatureAssemblyError, match="duplicate_snapshot"):
        align_cross_asset_snapshots(
            rows, required_assets={"bond": "123001", "stock": "000001", "index": "399006"},
            as_of=AS_OF, policy=_policy(),
        )
    with pytest.raises(FeatureAssemblyError, match="exact_timestamp_requires_zero_skew"):
        CrossAssetAlignmentPolicy(
            timeframe="5m", max_age=timedelta(minutes=5),
            max_timestamp_skew=timedelta(seconds=1),
        )



def test_aligns_cross_assets_independently_across_multiple_timeframes():
    rows = []
    for timeframe in ("5m", "15m", "1d"):
        for asset in ("bond", "stock", "index"):
            symbol = {"bond": "123001", "stock": "000001", "index": "399006"}[asset]
            stamp = AS_OF - (timedelta(days=1) if timeframe == "1d" else timedelta(0))
            rows.append(FeatureSnapshot(
                asset_type=asset, symbol=symbol, timeframe=timeframe,
                as_of=AS_OF, bar_timestamp=stamp, source="test",
                source_revision=f"{asset}-{timeframe}", price_basis="raw",
                closed_bar=True, values={"macd_hist": 0.1},
                feature_validity={"macd_hist": True}, feature_fresh={"macd_hist": True},
                feature_warmup_complete={"macd_hist": True},
            ))
    from backend.strategy_v2.application.cross_asset_alignment import (
        align_cross_asset_multi_timeframe_snapshots,
    )
    policies = {
        timeframe: CrossAssetAlignmentPolicy(
            timeframe=timeframe,
            max_age=timedelta(days=2) if timeframe == "1d" else timedelta(minutes=8),
        )
        for timeframe in ("5m", "15m", "1d")
    }
    result = align_cross_asset_multi_timeframe_snapshots(
        rows, required_assets={"bond": "123001", "stock": "000001", "index": "399006"},
        as_of=AS_OF, policies=policies,
    )
    assert set(result.groups) == {"5m", "15m", "1d"}
    assert all(set(group.members) == {"bond", "stock", "index"} for group in result.groups.values())
    assert result.alignment_id
