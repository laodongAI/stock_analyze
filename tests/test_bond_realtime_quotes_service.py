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


def test_raw_akshare_symbol_frame_keeps_public_columns_and_records_normalized_codes():
    history = []
    raw = pd.DataFrame({
        "symbol": [f"sh113{i:03d}" for i in range(50)],
        "name": [f"转债{i}" for i in range(50)],
        "trade": [100.0 + i for i in range(50)],
        "changepercent": [1.0] * 50,
        "open": [99.0] * 50,
        "high": [102.0] * 50,
        "low": [98.0] * 50,
        "volume": [1000] * 50,
        "amount": [10000] * 50,
    })
    service = _service(spot_source=lambda: raw.copy(), spot_history=history)

    result = service.fetch_bond_spot()

    assert list(result.columns) == list(raw.columns)
    assert history[-1][1]["113000"] == 100.0
    assert len(history[-1][1]) == 50


def test_injected_comparison_converter_is_used_for_off_hours_snapshot():
    calls = []
    converted = pd.DataFrame([{"legacy": "converted"}])
    service = _service(
        is_trading_time=lambda: False,
        local_comparison=_comparison,
        spot_from_comparison=lambda frame: calls.append(frame) or converted,
        spot_source=lambda: (_ for _ in ()).throw(AssertionError("network must not run")),
    )

    result = service.fetch_bond_spot()

    assert result.equals(converted)
    assert len(calls) == 1


def _spot_frame(price: float = 100.0) -> pd.DataFrame:
    return pd.DataFrame({
        "symbol": [f"sh113{i:03d}" for i in range(50)],
        "name": [f"转债{i}" for i in range(50)],
        "trade": [price + i for i in range(50)],
        "changepercent": [1.0] * 50,
        "open": [99.0] * 50,
        "high": [102.0] * 50,
        "low": [98.0] * 50,
        "volume": [1000] * 50,
        "amount": [10000] * 50,
    })


def _install_isolated_ttl(monkeypatch, local_ttl, clock):
    monkeypatch.setattr(local_ttl, "_ttl_cache", {})
    monkeypatch.setattr(local_ttl, "_inflight", {})
    monkeypatch.setattr(local_ttl.time, "time", lambda: clock[0])
    monkeypatch.setattr(local_ttl._cache, "cache_get", lambda key: local_ttl._cache.MISS)
    monkeypatch.setattr(local_ttl._cache, "cache_set", lambda key, value, seconds: True)


def test_spot_ttl_hits_cache_until_expiry_then_refetches(monkeypatch):
    from infrastructure.cache import local_ttl

    clock = [1000.0]
    _install_isolated_ttl(monkeypatch, local_ttl, clock)
    calls = []
    service = _service(
        ttl=local_ttl.ttl,
        spot_source=lambda: calls.append(clock[0]) or _spot_frame(100.0 + len(calls)),
    )

    first = service.fetch_bond_spot()
    cached = service.fetch_bond_spot()
    clock[0] += 14.9
    still_cached = service.fetch_bond_spot()
    clock[0] += 0.2
    refreshed = service.fetch_bond_spot()

    assert len(calls) == 2
    assert first.iloc[0]["trade"] == cached.iloc[0]["trade"]
    assert cached.iloc[0]["trade"] == still_cached.iloc[0]["trade"]
    assert refreshed.iloc[0]["trade"] != cached.iloc[0]["trade"]


def test_comparison_ttl_uses_60_seconds_and_force_bypasses_cache(monkeypatch):
    from infrastructure.cache import local_ttl

    clock = [2000.0]
    _install_isolated_ttl(monkeypatch, local_ttl, clock)
    calls = []
    service = _service(
        ttl=local_ttl.ttl,
        comparison_fetcher=lambda: calls.append(clock[0]) or _comparison().assign(price=100 + len(calls)),
    )

    first = service.fetch_comparison(lambda: _comparison())
    cached = service.fetch_comparison(lambda: _comparison())
    clock[0] += 60.1
    expired = service.fetch_comparison(lambda: _comparison())
    forced = service.fetch_comparison(lambda: _comparison(), force=True)

    assert len(calls) == 0
    assert first.equals(cached)
    assert not expired.equals(first)
    assert forced.equals(expired)
