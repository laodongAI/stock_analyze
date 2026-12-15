from __future__ import annotations

import logging
import time

import pandas as pd

from application.services.bond_realtime_quotes import BondRealtimeQuoteService


def _comparison():
    return pd.DataFrame([{
        "code": "123001", "name": "测试转债", "price": 101.2,
        "chg_pct": 1.2, "open": 100.0, "high": 102.0, "low": 99.0,
        "volume": 10, "amount": 1000,
    }])


def _service(**overrides):
    values = {
        "is_trading_time": lambda: True,
        "local_comparison": _comparison,
        "spot_source": lambda: pd.DataFrame(),
        "spot_from_comparison": BondRealtimeQuoteService._spot_from_comparison,
        "comparison_fetcher": _comparison,
        "ttl": lambda key, seconds, callback, **kwargs: callback(),
        "spot_history": [],
        "wall_time": time.time,
        "monotonic": time.monotonic,
        "logger": logging.getLogger("test.bond.realtime"),
        "sina_comparison": _comparison,
        "tencent_comparison": _comparison,
        "last_good_comparison": lambda: (None, 0.0),
        "freshen_local": lambda frame: frame,
        "source_unavailable_error": RuntimeError,
    }
    values.update(overrides)
    return BondRealtimeQuoteService(**values)


def test_spot_off_hours_uses_local_snapshot_without_network():
    calls = []
    service = _service(
        is_trading_time=lambda: False,
        local_comparison=_comparison,
        spot_source=lambda: calls.append("spot") or pd.DataFrame(),
    )

    result = service.fetch_bond_spot()

    assert list(result.columns) == [
        "code", "name", "trade", "changepercent", "open",
        "high", "low", "volume", "amount",
    ]
    assert result.iloc[0]["code"] == "123001"
    assert calls == []


def test_spot_failure_falls_back_to_comparison_and_records_price_history():
    history = []
    service = _service(
        spot_source=lambda: (_ for _ in ()).throw(RuntimeError("sina down")),
        comparison_fetcher=_comparison,
        spot_history=history,
    )

    result = service.fetch_bond_spot()

    assert result.iloc[0]["trade"] == 101.2
    assert history[-1][1] == {"123001": 101.2}


def test_comparison_fallback_uses_sina_then_tencent_and_preserves_ttl():
    calls = []
    ttl_calls = []

    def ttl(key, seconds, callback, **kwargs):
        ttl_calls.append((key, seconds, kwargs.get("force")))
        return callback()

    def fail_sina():
        calls.append("sina")
        raise RuntimeError("sina unavailable")

    def tencent():
        calls.append("tencent")
        return _comparison()

    service = _service(
        sina_comparison=fail_sina,
        tencent_comparison=tencent,
        ttl=ttl,
    )

    result = service.fetch_comparison(
        lambda: (_ for _ in ()).throw(RuntimeError("eastmoney unavailable")),
        force=True,
    )

    assert result.iloc[0]["code"] == "123001"
    assert calls == ["sina", "tencent"]
    assert ttl_calls == [("bond_comparison", 60, True)]


def test_comparison_fallback_uses_recent_success_before_local_snapshot():
    local_calls = []
    recent = _comparison()
    service = _service(
        sina_comparison=lambda: (_ for _ in ()).throw(RuntimeError("sina down")),
        tencent_comparison=lambda: (_ for _ in ()).throw(RuntimeError("tencent down")),
        last_good_comparison=lambda: (recent, 95.0),
        monotonic=lambda: 100.0,
        local_comparison=lambda: local_calls.append("local") or _comparison(),
    )

    result = service.fetch_comparison(
        lambda: (_ for _ in ()).throw(RuntimeError("eastmoney down")),
    )

    assert result.equals(recent)
    assert local_calls == []
