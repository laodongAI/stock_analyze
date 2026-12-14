"""Version-aware bounded single-flight cache for pure indicator snapshots."""
from __future__ import annotations

from collections import OrderedDict
from concurrent.futures import Future
from dataclasses import asdict
from datetime import datetime
import hashlib
import json
import threading
import time
from typing import Callable

from .contracts import IndicatorRequest, IndicatorSnapshot
from .service import IMPLEMENTATION_VERSION, IndicatorService


class IndicatorCache:
    def __init__(self, service: IndicatorService | None = None, *, max_entries: int = 512,
                 ttl_seconds: float = 3600.0) -> None:
        if max_entries < 1 or ttl_seconds <= 0:
            raise ValueError("max_entries and ttl_seconds must be positive")
        self.service = service or IndicatorService()
        self.max_entries, self.ttl_seconds = max_entries, ttl_seconds
        self._lock = threading.RLock()
        self._entries: OrderedDict[str, tuple[float, IndicatorSnapshot]] = OrderedDict()
        self._inflight: dict[str, Future[IndicatorSnapshot]] = {}
        self._stats = {"hits": 0, "misses": 0, "waits": 0, "evictions": 0, "errors": 0}

    def _key(self, request: IndicatorRequest, stock_bars=(), implementation_version: str = IMPLEMENTATION_VERSION) -> str:
        payload = {
            "symbol": request.symbol, "market": request.market, "timeframe": request.timeframe,
            "as_of": request.as_of.isoformat(), "source": request.source,
            "source_revision": request.source_revision, "price_basis": request.price_basis,
            "implementation_version": implementation_version,
            "indicator_parameters": {
                "macd_fast": self.service.macd_fast, "macd_slow": self.service.macd_slow,
                "macd_signal": self.service.macd_signal, "kdj_period": self.service.kdj_period,
                "rsi_period": self.service.rsi_period, "atr_period": self.service.atr_period,
                "volume_period": self.service.volume_period,
                "relative_period": self.service.relative_period,
            },
            "bars": [(b.timestamp.isoformat(), b.open, b.high, b.low, b.close, b.volume, b.is_closed)
                     for b in request.bars],
            "stock_bars": [(b.timestamp.isoformat(), b.open, b.high, b.low, b.close, b.volume, b.is_closed)
                           for b in stock_bars],
            "include_unclosed_tail": request.include_unclosed_tail,
            "volume_metadata": dict(request.volume_metadata),
        }
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
        return hashlib.sha256(encoded).hexdigest()

    def calculate(self, request: IndicatorRequest, *, stock_bars=()) -> IndicatorSnapshot:
        stock_bars = tuple(stock_bars)
        key = self._key(request, stock_bars)
        now = time.monotonic()
        with self._lock:
            cached = self._entries.get(key)
            if cached is not None:
                expires, snapshot = cached
                if expires > now:
                    self._entries.move_to_end(key)
                    self._stats["hits"] += 1
                    return snapshot
                del self._entries[key]
            future = self._inflight.get(key)
            if future is None:
                future = Future()
                self._inflight[key] = future
                self._stats["misses"] += 1
                owner = True
            else:
                self._stats["waits"] += 1
                owner = False
        if not owner:
            return future.result()
        try:
            result = self.service.calculate(request, stock_bars=tuple(stock_bars) or None)
            with self._lock:
                self._entries[key] = (time.monotonic() + self.ttl_seconds, result)
                self._entries.move_to_end(key)
                while len(self._entries) > self.max_entries:
                    self._entries.popitem(last=False)
                    self._stats["evictions"] += 1
            future.set_result(result)
            return result
        except BaseException as exc:
            with self._lock:
                self._stats["errors"] += 1
            future.set_exception(exc)
            raise
        finally:
            with self._lock:
                self._inflight.pop(key, None)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def info(self) -> dict[str, int]:
        with self._lock:
            return {"size": len(self._entries), "inflight": len(self._inflight),
                    "max_entries": self.max_entries, **self._stats}
