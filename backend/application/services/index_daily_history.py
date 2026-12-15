"""Application use case for bounded index daily-history synchronization."""
from __future__ import annotations

import logging
from collections.abc import Callable

import pandas as pd

from application.ports.daily_bars import DailyBarRepository


class IndexDailyHistoryService:
    """Keep the established EastMoney-only index sync and local cursor semantics."""

    def __init__(
        self,
        repository: DailyBarRepository,
        fetch_eastmoney: Callable[[str, str, str], pd.DataFrame],
        normalizer: Callable[[pd.DataFrame, str], pd.DataFrame],
        logger: logging.Logger | None = None,
        now: Callable[[], pd.Timestamp] | None = None,
    ):
        self.repository = repository
        self.fetch_eastmoney = fetch_eastmoney
        self.normalizer = normalizer
        self.logger = logger or logging.getLogger(__name__)
        self.now = now or pd.Timestamp.now

    def fetch_page(
        self, code: str, limit: int,
        before: pd.Timestamp | None = None,
    ) -> pd.DataFrame:
        now = pd.Timestamp(self.now())
        latest = self.repository.load_daily_page("index", code, limit=1)
        last_date = latest["date"].max() if not latest.empty else None
        target = pd.Timestamp(self.repository.last_trading_day())
        if last_date is None or last_date.date() < target.date():
            beg = (
                (last_date - pd.Timedelta(days=10)).strftime("%Y%m%d")
                if last_date is not None
                else (now - pd.Timedelta(days=5 * 365)).strftime("%Y%m%d")
            )
            try:
                raw = self.fetch_eastmoney(
                    code, beg, now.strftime("%Y%m%d"),
                )
                daily = self.normalizer(raw, "date")
                if not daily.empty:
                    self.repository.merge_daily("index", code, daily)
            except Exception as exc:
                self.logger.info(
                    "指数%s日线有限同步失败，使用本地数据：%s", code, exc,
                )
        before_text = (
            pd.Timestamp(before).strftime("%Y-%m-%d")
            if before is not None else None
        )
        return self.repository.load_daily_page(
            "index", code, before_text, int(limit),
        )


__all__ = ["IndexDailyHistoryService"]
