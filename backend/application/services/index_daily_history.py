"""Application use case for bounded index daily-history synchronization."""
from __future__ import annotations

import logging
import time
from uuid import uuid4
from collections.abc import Callable

import pandas as pd

from application.ports.daily_bars import DailyBarRepository


class IndexDailyHistoryService:
    """Synchronize index daily bars with ordered provider failover and cursor paging."""

    def __init__(
        self,
        repository: DailyBarRepository,
        fetch_eastmoney: Callable[[str, str, str], pd.DataFrame],
        normalizer: Callable[[pd.DataFrame, str], pd.DataFrame],
        logger: logging.Logger | None = None,
        now: Callable[[], pd.Timestamp] | None = None,
        fetch_fallbacks: tuple[tuple[str, Callable[[str, str, str], pd.DataFrame]], ...] = (),
        health_observer: Callable[..., None] | None = None,
    ):
        self.repository = repository
        self.fetch_eastmoney = fetch_eastmoney
        self.fetch_fallbacks = tuple(fetch_fallbacks)
        self.health_observer = health_observer
        self.normalizer = normalizer
        self.logger = logger or logging.getLogger(__name__)
        self.now = now or pd.Timestamp.now
        self._retry_after: dict[str, float] = {}

    def _fetch_window(
        self,
        code: str,
        beg: str,
        end: str,
        minimum_latest_date: pd.Timestamp | None = None,
        correlation_id: str | None = None,
    ) -> pd.DataFrame | None:
        """按配置顺序尝试数据源，返回首个通过日期校验的规范化日线窗口。"""
        # 主数据源与备用源共同组成有序故障转移链。
        providers = (("eastmoney", self.fetch_eastmoney), *self.fetch_fallbacks)
        correlation_id = correlation_id or uuid4().hex
        errors = []
        start_date = pd.to_datetime(beg, format="%Y%m%d")
        end_date = pd.to_datetime(end, format="%Y%m%d")
        for provider_name, fetch in providers:
            started = time.monotonic()
            try:
                raw = fetch(code, beg, end)
                if raw is None or raw.empty:
                    raise ValueError("provider returned an empty daily window")
                daily = self.normalizer(raw, "date")
                if daily.empty:
                    raise ValueError("normalized daily window is empty")
                dates = pd.to_datetime(daily["date"], errors="coerce")
                daily = daily.loc[(dates >= start_date) & (dates <= end_date)].copy()
                if daily.empty:
                    raise ValueError("provider returned no bars inside the requested date window")
                if minimum_latest_date is not None and pd.Timestamp(daily["date"].max()).date() < minimum_latest_date.date():
                    raise ValueError("provider daily window does not reach the latest expected trading date")
                daily.attrs.update(getattr(raw, "attrs", {}))
                daily.attrs["source_provider"] = provider_name
                if self.health_observer:
                    try:
                        self.health_observer(
                            code=code, provider=provider_name, success=True,
                            started_at=started, bar_timestamp=daily["date"].max(),
                            fallback_used=provider_name != "eastmoney",
                            correlation_id=correlation_id,
                        )
                    except Exception:
                        self.logger.exception("指数行情健康状态记录失败")
                return daily
            except Exception as exc:
                if self.health_observer:
                    try:
                        self.health_observer(
                            code=code, provider=provider_name, success=False,
                            started_at=started, error=exc,
                            fallback_used=provider_name != "eastmoney",
                            correlation_id=correlation_id,
                        )
                    except Exception:
                        self.logger.exception("指数行情健康状态记录失败")
                errors.append(f"{provider_name}: {type(exc).__name__}: {exc}")
        if errors:
            self.logger.warning(
                "指数%s日线多源同步失败，保留本地数据：%s",
                code, " | ".join(errors),
            )
        return None

    def fetch_page(
        self, code: str, limit: int,
        before: pd.Timestamp | None = None,
    ) -> pd.DataFrame:
        now = pd.Timestamp(self.now())
        latest = self.repository.load_daily_page("index", code, limit=1)
        last_date = latest["date"].max() if not latest.empty else None
        target = pd.Timestamp(self.repository.last_trading_day())
        if last_date is None or last_date.date() < target.date():
            if time.monotonic() >= self._retry_after.get(str(code), 0.0):
                correlation_id = uuid4().hex
                beg = (
                    (last_date - pd.Timedelta(days=10)).strftime("%Y%m%d")
                    if last_date is not None
                    else (now - pd.Timedelta(days=5 * 365)).strftime("%Y%m%d")
                )
                daily = self._fetch_window(
                    code, beg, now.strftime("%Y%m%d"),
                    minimum_latest_date=target,
                    correlation_id=correlation_id,
                )
                if daily is not None and not daily.empty:
                    try:
                        self.repository.merge_daily("index", code, daily)
                    except Exception as exc:
                        if self.health_observer:
                            try:
                                self.health_observer(
                                    code=code, provider="daily_repository", success=False,
                                    started_at=time.monotonic(), error=exc,
                                    correlation_id=correlation_id,
                                )
                            except Exception:
                                self.logger.exception("指数行情健康状态记录失败")
                        raise
                    self._retry_after.pop(str(code), None)
                else:
                    # Avoid turning a provider outage into a request-rate storm.
                    self._retry_after[str(code)] = time.monotonic() + 60.0
        before_text = (
            pd.Timestamp(before).strftime("%Y-%m-%d")
            if before is not None else None
        )
        return self.repository.load_daily_page(
            "index", code, before_text, int(limit),
        )

    def fetch_history(self, code: str, page_size: int = 1000) -> pd.DataFrame:
        """Compatibility full-history view assembled from bounded cursor pages.

        Synchronize once, then walk older rows with an exclusive date cursor.
        This preserves the historical DataFrame-returning API without issuing
        an unbounded database read.
        """
        size = max(100, min(int(page_size), 5000))
        page = self.fetch_page(code, size)
        if page.empty:
            return page
        pages = [page]
        while len(page) == size:
            cursor = pd.Timestamp(page["date"].min())
            page = self.repository.load_daily_page(
                "index", code, cursor.strftime("%Y-%m-%d"), size,
            )
            if page.empty:
                break
            pages.append(page)
        combined = pd.concat(pages, ignore_index=True)
        return (
            combined.drop_duplicates("date")
            .sort_values("date")
            .reset_index(drop=True)
        )


__all__ = ["IndexDailyHistoryService"]
