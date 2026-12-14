from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import threading
import time

import pytest

from backend.strategy_v2.indicators import (
    Bar, IndicatorCache, IndicatorRequest, IndicatorService,
    WarmupManager, WarmupState,
)


def _sample(count: int = 80) -> tuple[Bar, ...]:
    start = datetime(2026, 1, 5, 9, 30, tzinfo=timezone.utc)
    result = []
    close = 100.0
    for i in range(count):
        close += ((i % 7) - 3) * 0.17 + 0.04
        result.append(Bar(start + timedelta(minutes=5 * i), close - 0.08,
            close + 0.65, close - 0.55, close, 1000.0 + i * 13))
    return tuple(result)


def _request(bars: tuple[Bar, ...]) -> IndicatorRequest:
    return IndicatorRequest("123001", "CB", "5m", bars, bars[-1].timestamp,
                             "test-fixture", "fixture-v1", "raw")


class CountingService(IndicatorService):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.calls = 0
        self.lock = threading.Lock()

    def calculate(self, request, *, stock_bars=None):
        with self.lock:
            self.calls += 1
        time.sleep(0.03)
        return super().calculate(request, stock_bars=stock_bars)


def test_cache_hits_same_request_and_returns_immutable_snapshot() -> None:
    cache = IndicatorCache(max_entries=2)
    request = _request(_sample())
    first = cache.calculate(request)
    second = cache.calculate(request)
    assert first is second
    assert cache.info()["hits"] == 1
    with pytest.raises(TypeError):
        first.values["macd_hist"] = first.values["rsi"]


def test_cache_key_separates_revision_price_basis_and_indicator_parameters() -> None:
    request = _request(_sample())
    base = IndicatorCache(IndicatorService())
    changed_service = IndicatorCache(IndicatorService(rsi_period=9))
    assert base._key(request) != changed_service._key(request)
    changed_revision = IndicatorRequest(
        request.symbol, request.market, request.timeframe, request.bars,
        request.as_of, request.source, "revision-2", request.price_basis,
    )
    assert base._key(request) != base._key(changed_revision)
    changed_basis = IndicatorRequest(
        request.symbol, request.market, request.timeframe, request.bars,
        request.as_of, request.source, request.source_revision, "adjusted",
    )
    assert base._key(request) != base._key(changed_basis)


def test_single_flight_coalesces_concurrent_same_key_calculation() -> None:
    service = CountingService()
    cache = IndicatorCache(service)
    request = _request(_sample())
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: cache.calculate(request), range(8)))
    assert service.calls == 1
    assert all(result is results[0] for result in results)


def test_cache_is_bounded_and_evicts_lru() -> None:
    cache = IndicatorCache(max_entries=2)
    bars = _sample()
    for i in range(3):
        modified = list(bars)
        last = modified[-1]
        modified[-1] = Bar(last.timestamp, last.open, last.high + i * 0.01,
                           last.low, last.close, last.volume)
        cache.calculate(_request(tuple(modified)))
    assert cache.info()["size"] == 2
    assert cache.info()["evictions"] == 1


def test_warmup_blocks_until_required_history_is_available() -> None:
    manager = WarmupManager(IndicatorCache())
    bars = _sample(20)
    insufficient = manager.prepare(_request(bars), required_bars=40)
    assert insufficient.state is WarmupState.DEGRADED
    assert insufficient.reason == "WARMUP_BARS_INSUFFICIENT"
    enough = manager.prepare(_request(_sample(80)), required_bars=40)
    assert enough.state is WarmupState.READY
    assert enough.snapshot is not None and enough.snapshot.warmup_complete


def test_warmup_loader_error_is_explicit() -> None:
    manager = WarmupManager()
    result = manager.prepare(_request(_sample()), required_bars=10,
                             loader=lambda: (_ for _ in ()).throw(RuntimeError("feed offline")))
    assert result.state is WarmupState.FAILED
    assert "feed offline" in result.reason
