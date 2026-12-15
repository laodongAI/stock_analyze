"""Application service for loading the exchange trading calendar."""
from __future__ import annotations

from typing import Callable


class TradingCalendarLoader:
    """Load exchange dates once, preserving a safe weekend-only fallback."""

    def __init__(self, *, provider, build_holiday_dates: Callable, logger) -> None:
        self._provider = provider
        self._build_holiday_dates = build_holiday_dates
        self._logger = logger

    def refresh(self, *, is_loaded: Callable[[], bool], lock, set_loaded: Callable[[set[str]], None]) -> bool:
        if is_loaded():
            return True
        with lock:
            if is_loaded():
                return True
            try:
                holidays = self._build_holiday_dates(self._provider.fetch_trade_dates())
                set_loaded(holidays)
                self._logger.info("交易日历已加载：休市工作日 %d 个", len(holidays))
                return True
            except Exception as exc:
                self._logger.warning(
                    "交易日历加载失败，节假日暂时退化为按周末判断：%s", exc,
                )
                return False
