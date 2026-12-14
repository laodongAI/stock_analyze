from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from backend.strategy_v2.indicators import Bar
from backend.strategy_v2.application.multi_timeframe_features import (
    AssemblyPolicy, FeatureAlias, FeatureSnapshot,
)
from backend.strategy_v2.application.native_snapshot_provider import (
    build_native_multi_asset_decision_snapshot,
)

TZ = ZoneInfo("Asia/Shanghai")
AS_OF = datetime(2026, 12, 14, 15, 0, tzinfo=TZ)


def sessions(start, days=12, offset=0):
    output = []
    trading_date = start.date()
    for day_index in range(days):
        while trading_date.weekday() >= 5:
            trading_date += timedelta(days=1)
        date = trading_date
        trading_date += timedelta(days=1)
        for hour, minute, count in ((9, 35, 24), (13, 5, 24)):
            begin = datetime(date.year, date.month, date.day, hour, minute, tzinfo=TZ)
            for i in range(count):
                stamp = begin + timedelta(minutes=5*i)
                idx = len(output)
                close = 100 + offset + idx*.01 + 1.2*__import__("math").sin(idx/23)
                output.append(Bar(stamp, close-.03, close+.15, close-.15, close, 1000+idx, True))
    return tuple(output)


def test_builder_combines_bond_stock_index_and_daily_at_one_as_of():
    previous = sessions(datetime(2026, 11, 30, tzinfo=TZ), days=1)
    current = sessions(datetime(2026, 12, 1, tzinfo=TZ), days=10)
    # Use the last 10 trading sessions through Dec 14 as current history; prior is earlier.
    current = tuple(x for x in current if x.timestamp <= AS_OF)
    daily = FeatureSnapshot(
        asset_type="bond", symbol="123001", timeframe="1d", as_of=AS_OF,
        bar_timestamp=datetime(2026, 12, 11, 15, 0, tzinfo=TZ),
        source="daily", source_revision="d1", price_basis="raw", closed_bar=True,
        values={"day_close": 101.0}, feature_validity={"day_close": True},
        feature_fresh={"day_close": True}, feature_warmup_complete={"day_close": True},
    )
    # Current and previous session inputs are separate; all three assets have distinct provenance.
    info = {
        "bond": {"source": "bond-feed", "source_revision": "b1", "price_basis": "raw"},
        "stock": {"source": "stock-feed", "source_revision": "s1", "price_basis": "raw"},
        "index": {"source": "index-feed", "source_revision": "i1", "price_basis": "raw"},
    }
    aliases = [
        FeatureAlias("close", "bond", "123001", "5m", "close"),
        FeatureAlias("phase", "bond", "123001", "5m", "phase"),
        FeatureAlias("j15l", "bond", "123001", "5m", "j15l"),
        FeatureAlias("c15_j", "bond", "123001", "15m", "c15_j"),
        FeatureAlias("sel_amount5", "bond", "123001", "1d", "sel_amount5"),
        FeatureAlias("sel_above_ratio", "bond", "123001", "15m", "sel_above_ratio"),
        FeatureAlias("sel_hist_days", "bond", "123001", "1d", "sel_hist_days"),
        FeatureAlias("stk_hist15", "stock", "600001", "15m", "stk_hist15"),
        FeatureAlias("idx_regime15", "index", "000001", "15m", "idx_regime15"),
        FeatureAlias("hist30", "bond", "123001", "30m", "hist30"),
        FeatureAlias("day_close", "bond", "123001", "1d", "day_close"),
    ]
    result = build_native_multi_asset_decision_snapshot(
        bond_symbol="123001", stock_symbol="600001", index_symbol="000001",
        bond_5m_bars=current, bond_previous_5m_bars=previous,
        stock_5m_bars=current, stock_previous_5m_bars=previous,
        index_5m_bars=current, index_previous_5m_bars=previous,
        daily_snapshots=[daily], source_info=info,
        volume_trusted={"bond": True, "stock": True, "index": True},
        aliases=aliases, as_of=AS_OF,
        policy=AssemblyPolicy(required_timeframes=("5m", "15m", "30m", "1d")),
    )
    assert result["close"] == current[-1].close
    assert result["phase"] == "AT"
    assert isinstance(result["j15l"], float)
    assert isinstance(result["c15_j"], float)
    assert isinstance(result["sel_amount5"], float)
    assert isinstance(result["sel_above_ratio"], float)
    assert result["sel_hist_days"] == 9.0
    assert result["__meta__"]["as_of"] == AS_OF.astimezone(__import__("datetime").timezone.utc).isoformat()
    assert result["__meta__"]["feature_provenance"]["hist30"]["source_revision"] == "b1"
    assert result["__meta__"]["feature_provenance"]["stk_hist15"]["source_revision"] == "s1"


def test_daily_snapshot_with_different_as_of_is_rejected():
    daily = FeatureSnapshot(
        asset_type="bond", symbol="123001", timeframe="1d",
        as_of=AS_OF - timedelta(minutes=1), bar_timestamp=AS_OF - timedelta(days=1),
        source="daily", source_revision="d1", price_basis="raw", closed_bar=True,
        values={"x": 1}, feature_validity={"x": True},
        feature_fresh={"x": True}, feature_warmup_complete={"x": True},
    )
    with pytest.raises(Exception, match="snapshot_as_of_mismatch"):
        from backend.strategy_v2.application.multi_timeframe_features import assemble_multi_timeframe_features
        assemble_multi_timeframe_features(
            [daily], [FeatureAlias("x", "bond", "123001", "1d", "x")],
            as_of=AS_OF,
            policy=AssemblyPolicy(required_timeframes=("1d",)),
        )
