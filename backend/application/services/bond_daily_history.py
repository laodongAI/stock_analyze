"""Application use case for bounded convertible-bond daily history sync."""
from __future__ import annotations

import logging
from collections.abc import Callable

import pandas as pd

from application.ports.daily_bars import DailyBarRepository


class BondDailyHistoryService:
    """Synchronize a bounded daily window and return a local SQLite page.

    Provider protocols and normalization are injected; this service owns only
    the application fallback order and incremental persistence use case.
    """

    def __init__(
        self,
        repository: DailyBarRepository,
        fetch_eastmoney: Callable[[str, str, str], pd.DataFrame],
        fetch_sina: Callable[[str], pd.DataFrame],
        fetch_tencent: Callable[[str], pd.DataFrame],
        normalizer: Callable[[pd.DataFrame, str], pd.DataFrame],
        fetched_today: Callable[[str], bool],
        mark_fetched: Callable[[str], object],
        logger: logging.Logger | None = None,
        now: Callable[[], pd.Timestamp] | None = None,
    ):
        self.repository = repository
        self.fetch_eastmoney = fetch_eastmoney
        self.fetch_sina = fetch_sina
        self.fetch_tencent = fetch_tencent
        self.normalizer = normalizer
        self.fetched_today = fetched_today
        self.mark_fetched = mark_fetched
        self.logger = logger or logging.getLogger(__name__)
        self.now = now or pd.Timestamp.now

    def fetch_page(self, code: str, limit: int = 500) -> tuple[pd.DataFrame, bool]:
        limit = max(100, min(int(limit), 5000))
        latest = self.repository.load_daily_page("bond", code, limit=1)
        last = latest["date"].iloc[-1] if not latest.empty else None
        now = pd.Timestamp(self.now())
        target = pd.Timestamp(self.repository.last_trading_day())

        if last is not None and pd.Timestamp(last).date() >= target.date():
            page = self.repository.load_daily_page("bond", code, limit=limit + 1)
        elif last is not None and self.fetched_today(f"bond_daily_{code}"):
            page = self.repository.load_daily_page("bond", code, limit=limit + 1)
        else:
            days = max(800, limit * 3) if last is None else 10
            beg = (
                (pd.Timestamp(last) - pd.Timedelta(days=days)).strftime("%Y%m%d")
                if last is not None
                else (now - pd.Timedelta(days=days)).strftime("%Y%m%d")
            )
            end = now.strftime("%Y%m%d")
            try:
                eastmoney = self.fetch_eastmoney(code, beg, end)
                raw = (
                    self.normalizer(eastmoney, "date")
                    if not eastmoney.empty else eastmoney
                )
            except Exception as eastmoney_error:
                self.logger.info(
                    "转债 %s 日线东财窗口同步失败，尝试新浪：%s",
                    code, eastmoney_error,
                )
                try:
                    raw = self.normalizer(self.fetch_sina(code), "date")
                except Exception as sina_error:
                    self.logger.info(
                        "转债 %s 日线新浪失败（%s），改用腾讯窗口",
                        code, sina_error,
                    )
                    raw = self.normalizer(self.fetch_tencent(code), "date")
                raw = raw[
                    (raw["date"] >= pd.to_datetime(beg))
                    & (raw["date"] <= pd.to_datetime(end))
                ]

            if not raw.empty:
                self.repository.merge_daily("bond", code, raw)
            self.mark_fetched(f"bond_daily_{code}")
            page = self.repository.load_daily_page("bond", code, limit=limit + 1)

        has_more = len(page) > limit
        return page.tail(limit).reset_index(drop=True), has_more


__all__ = ["BondDailyHistoryService"]
