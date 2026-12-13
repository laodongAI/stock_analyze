"""Explicit warmup lifecycle; a strategy is not ready before required history exists."""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from threading import RLock
from typing import Callable

from .contracts import IndicatorRequest, IndicatorSnapshot
from .cache import IndicatorCache


class WarmupState(str, Enum):
    NOT_STARTED = "NOT_STARTED"
    LOADING = "LOADING"
    READY = "READY"
    DEGRADED = "DEGRADED"
    FAILED = "FAILED"


@dataclass(frozen=True, slots=True)
class WarmupStatus:
    key: str
    state: WarmupState
    required_bars: int
    available_bars: int
    reason: str | None = None
    snapshot: IndicatorSnapshot | None = None


class WarmupManager:
    def __init__(self, cache: IndicatorCache | None = None) -> None:
        self.cache = cache or IndicatorCache()
        self._lock = RLock()
        self._states: dict[str, WarmupStatus] = {}

    @staticmethod
    def key(symbol: str, market: str, timeframe: str, source_revision: str) -> str:
        return "|".join((symbol, market, timeframe, source_revision))

    def status(self, key: str) -> WarmupStatus:
        with self._lock:
            return self._states.get(key, WarmupStatus(key, WarmupState.NOT_STARTED, 0, 0))

    def prepare(self, request: IndicatorRequest, *, required_bars: int,
                loader: Callable[[], tuple] | None = None, stock_bars: tuple = ()) -> WarmupStatus:
        if required_bars < 1:
            raise ValueError("required_bars must be positive")
        key = self.key(request.symbol, request.market, request.timeframe, request.source_revision)
        with self._lock:
            self._states[key] = WarmupStatus(key, WarmupState.LOADING, required_bars, 0)
        try:
            bars = tuple(loader()) if loader is not None else tuple(request.bars)
            hydrated = IndicatorRequest(
                symbol=request.symbol, market=request.market, timeframe=request.timeframe,
                bars=bars, as_of=request.as_of, source=request.source,
                source_revision=request.source_revision, price_basis=request.price_basis,
                include_unclosed_tail=request.include_unclosed_tail,
                volume_metadata=request.volume_metadata,
            )
            snapshot = self.cache.calculate(hydrated, stock_bars=stock_bars)
            count = snapshot.bars_used
            if count < required_bars or not snapshot.warmup_complete:
                status = WarmupStatus(key, WarmupState.DEGRADED, required_bars, count,
                                      "WARMUP_BARS_INSUFFICIENT", snapshot)
            else:
                status = WarmupStatus(key, WarmupState.READY, required_bars, count,
                                      None, snapshot)
        except Exception as exc:
            status = WarmupStatus(key, WarmupState.FAILED, required_bars, 0,
                                  f"{type(exc).__name__}: {exc}")
        with self._lock:
            self._states[key] = status
        return status

    def invalidate(self, symbol: str, market: str, timeframe: str, source_revision: str) -> None:
        key = self.key(symbol, market, timeframe, source_revision)
        with self._lock:
            self._states.pop(key, None)
