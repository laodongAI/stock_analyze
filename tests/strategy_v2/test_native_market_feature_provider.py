from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from backend.strategy_v2.application.native_market_feature_provider import (
    NativeMarketFeatureProvider, _bar_volume_profile,
)
from backend.strategy_v2.indicators import Bar, IndicatorRequest


TZ = ZoneInfo("Asia/Shanghai")
AS_OF = datetime(2026, 12, 14, 14, 20, tzinfo=TZ)


class FakeMarketData:
    def __init__(self, delay_minutes=0):
        self.delay_minutes = delay_minutes

    def indicator_request(self, *, asset, code, timeframe, as_of, limit):
        minutes = {"5m": 5, "15m": 15, "30m": 30, "1d": 1440}[timeframe]
        bars = []
        if timeframe == "5m":
            stamps = [
                datetime.combine(as_of.date(), datetime.min.time(), TZ).replace(hour=9, minute=35)
                + timedelta(minutes=5 * i) for i in range(24)
            ] + [
                datetime.combine(as_of.date(), datetime.min.time(), TZ).replace(hour=13, minute=5)
                + timedelta(minutes=5 * i) for i in range(16)
            ]
        else:
            stamps = [as_of - timedelta(minutes=(39 - i) * minutes) for i in range(40)]
        for index, stamp in enumerate(stamps):
            if index == len(stamps) - 1:
                stamp -= timedelta(minutes=self.delay_minutes)
            close = 100.0 + index
            bars.append(Bar(
                timestamp=stamp, open=close - 0.2, high=close + 0.5,
                low=close - 0.5, close=close, volume=1000.0 + index,
                is_closed=True,
            ))
        return IndicatorRequest(
            symbol=code,
            market="CB" if asset == "bond" else "CN",
            timeframe=timeframe,
            bars=tuple(bars),
            as_of=as_of,
            source="fake-v1-read-only",
            source_revision=f"{asset}-{code}-{timeframe}-rev1",
            price_basis="raw",
        )


def test_provider_builds_per_asset_and_timeframe_snapshots():
    provider = NativeMarketFeatureProvider(FakeMarketData())
    snapshots = provider.build(
        symbols={"bond": "123001", "stock": "300001", "index": "399006"},
        as_of=AS_OF,
    )
    assert len(snapshots) == 12
    bond15 = next(x for x in snapshots if x.asset_type == "bond" and x.timeframe == "15m")
    index5 = next(x for x in snapshots if x.asset_type == "index" and x.timeframe == "5m")
    assert bond15.values["kdj_j"] is not None
    assert bond15.values["prev_kdj_j"] is not None
    assert bond15.values["close"] == 139.0
    assert bond15.feature_validity["kdj_j"] is True
    assert bond15.feature_fresh["kdj_j"] is True
    assert bond15.feature_warmup_complete["kdj_j"] is True
    assert index5.source_revision != "index-399006-5m-rev1"


def test_provider_preserves_indicator_warmup_and_staleness_flags():
    provider = NativeMarketFeatureProvider(
        FakeMarketData(delay_minutes=2),
        max_age={"5m": timedelta(minutes=1), "15m": timedelta(minutes=20),
                 "30m": timedelta(minutes=40), "1d": timedelta(days=4)},
    )
    snapshots = provider.build(symbols={"bond": "123001"}, as_of=AS_OF)
    five = next(x for x in snapshots if x.timeframe == "5m")
    assert five.feature_fresh["macd_hist"] is False


def test_provider_rejects_missing_symbol_and_invalid_timeframe():
    provider = NativeMarketFeatureProvider(FakeMarketData())
    try:
        provider.build(symbols={}, as_of=AS_OF)
        assert False, "expected missing symbol failure"
    except ValueError as exc:
        assert "symbols_missing" in str(exc)
    try:
        provider.build(symbols={"bond": "123001"}, as_of=AS_OF, timeframes=("2m",))
        assert False, "expected unsupported timeframe failure"
    except ValueError as exc:
        assert "timeframes_invalid" in str(exc)



def test_provider_builds_strict_cross_asset_alignment_for_one_timeframe():
    provider = NativeMarketFeatureProvider(FakeMarketData())
    aligned = provider.build_aligned(
        symbols={"bond": "123001", "stock": "300001", "index": "399006"},
        as_of=AS_OF, timeframe="5m",
    )
    assert aligned.alignment_status == "exact"
    assert set(aligned.members) == {"bond", "stock", "index"}
    assert aligned.anchor_symbol == "123001"
    assert aligned.alignment_id


def test_provider_alignment_blocks_stale_cross_asset_snapshots():
    provider = NativeMarketFeatureProvider(
        FakeMarketData(delay_minutes=2),
        max_age={"5m": timedelta(minutes=1), "15m": timedelta(minutes=20),
                 "30m": timedelta(minutes=40), "1d": timedelta(days=4)},
    )
    try:
        provider.build_aligned(
            symbols={"bond": "123001", "stock": "300001"},
            as_of=AS_OF, timeframe="5m",
        )
        assert False, "expected stale cross-asset snapshot to be blocked"
    except ValueError as exc:
        assert "cross_asset_bar_stale" in str(exc)



def test_provider_builds_cross_asset_alignment_for_daily_15m_and_5m():
    provider = NativeMarketFeatureProvider(FakeMarketData())
    aligned = provider.build_multi_timeframe_aligned(
        symbols={"bond": "123001", "stock": "300001", "index": "399006"},
        as_of=AS_OF, timeframes=("5m", "15m", "1d"),
    )
    assert set(aligned.groups) == {"5m", "15m", "1d"}
    assert all(group.alignment_status == "exact" for group in aligned.groups.values())



def test_volume_profile_uses_only_trusted_completed_bar_volume_proxy():
    bars = tuple(
        Bar(
            timestamp=AS_OF - timedelta(minutes=5 * (39 - index)),
            open=100 + index * 0.02, high=100.3 + index * 0.02,
            low=99.8 + index * 0.02, close=100.1 + index * 0.02,
            volume=1000.0 + (500.0 if 15 <= index <= 24 else 0.0),
            is_closed=True,
        )
        for index in range(40)
    )
    metadata = {
        "source": "eastmoney_push2his", "unit": "手",
        "mode": "per_bar", "period": "5",
    }
    values, evidence = _bar_volume_profile(bars, "5m", metadata)
    assert evidence["warmup_complete"] is True
    assert evidence["method"] == "completed_bar_hlc3_volume_proxy"
    assert values["volume_profile_poc"] is not None
    assert values["volume_area_high"] >= values["volume_area_low"]
    assert 0 < values["volume_profile_coverage"] <= 1

    untrusted, untrusted_evidence = _bar_volume_profile(
        bars, "5m", {"source": "unknown", "unit": "手", "mode": "per_bar", "period": "5"},
    )
    assert untrusted_evidence["warmup_complete"] is False
    assert untrusted["volume_profile_poc"] is None
