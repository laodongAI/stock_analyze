"""Application use case for incremental minute-bar synchronization."""
from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Any

import pandas as pd

from application.ports.minute_bars import MinuteBarRepository
from domains.market import bar_schedule


class MarketDataSyncService:
    """Synchronize minute bars through injected persistence and provider boundaries."""

    def __init__(
        self,
        repository: MinuteBarRepository,
        fetch_params: Any,
        normalizer: Callable[[pd.DataFrame, str], pd.DataFrame],
        source_unavailable_types: tuple[type[BaseException], ...] = (),
        source_busy_types: tuple[type[BaseException], ...] = (),
        logger: logging.Logger | None = None,
        now: Callable[[], pd.Timestamp] | None = None,
        monotonic: Callable[[], float] = time.monotonic,
        gap_cooldown: dict[tuple[str, str, str], float] | None = None,
        gap_cooldown_seconds: float = 300.0,
        busy_retry_seconds: float = 5.0,
    ):
        self.repository = repository
        self.fetch_params = fetch_params
        self.normalizer = normalizer
        self.source_unavailable_types = source_unavailable_types
        self.source_busy_types = source_busy_types
        self.logger = logger or logging.getLogger(__name__)
        self.now = now or pd.Timestamp.now
        self.monotonic = monotonic
        self.gap_cooldown = gap_cooldown if gap_cooldown is not None else {}
        self.gap_cooldown_seconds = float(gap_cooldown_seconds)
        self.busy_retry_seconds = float(busy_retry_seconds)

    def clear_gap_cooldown(self) -> None:
        self.gap_cooldown.clear()

    def accumulate_minute(
        self,
        asset: str,
        code: str,
        period: str,
        fetch_window: Callable[[str, str], pd.DataFrame],
        ttl_seconds: float | None = None,
        volume_metadata: dict | None = None,
        page_limit: int | None = None,
    ) -> pd.DataFrame:
        repository = self.repository
        params = self.fetch_params
        period_min = int(period)
        seconds = params.minute_ttl if ttl_seconds is None else ttl_seconds
        gap_key = (asset, str(code), period)

        def load_local() -> pd.DataFrame:
            if page_limit is None:
                return repository.load_minute(asset, code, period)
            return repository.load_minute_page(
                asset, code, period, limit=max(1, int(page_limit))
            )

        def run() -> pd.DataFrame:
            local = load_local()
            current = pd.Timestamp(self.now())
            last = None if local.empty else local["datetime"].max()
            trading = repository.is_trading_time(current.to_pydatetime())
            if last is not None and not trading:
                expected = bar_schedule.expected_last_bar(
                    period_min, current, repository.last_trading_day
                )
                if last >= expected:
                    return local
            cooldown_at = self.gap_cooldown.get(gap_key)
            if (last is not None and cooldown_at is not None
                    and self.monotonic() - cooldown_at < self.gap_cooldown_seconds):
                return local
            if last is None:
                beg = bar_schedule.initial_beg_date(
                    period_min, params.initial_bars, current, repository.is_trading_day
                )
            else:
                missing = bar_schedule.count_missing_bars(
                    last, period_min, current, repository.is_trading_day,
                    cap=params.max_gap_bars,
                )
                if missing <= 0 and not trading:
                    return local
                if missing > params.max_gap_bars:
                    beg = (
                        bar_schedule.initial_beg_date(
                            period_min,
                            max(params.initial_bars, int(page_limit or 0) * 2),
                            current,
                            repository.is_trading_day,
                        ) if page_limit is not None else "0"
                    )
                else:
                    beg = (last - pd.Timedelta(
                        minutes=period_min * params.overlap_bars
                    )).strftime("%Y%m%d")
            end = current.strftime("%Y%m%d")
            try:
                fetched = fetch_window(beg, end)
                resolved_volume_metadata = volume_metadata
                if resolved_volume_metadata is None:
                    resolved_volume_metadata = getattr(fetched, "attrs", {}).get(
                        "volume_metadata"
                    )
                frame = self.normalizer(fetched, "datetime")
            except Exception as exc:
                if not local.empty:
                    if self.source_unavailable_types and isinstance(
                        exc, self.source_unavailable_types
                    ):
                        self.logger.info(
                            "%s %s %s分钟 数据源暂不可用，读本地沉淀 %d 根：%s",
                            asset, code, period, len(local), exc,
                        )
                    else:
                        self.logger.warning(
                            "%s %s %s分钟 增量抓取失败（beg=%s），退回本地沉淀 %d 根，"
                            "冷却 %.0fs 内不再重试：%s",
                            asset, code, period, beg, len(local),
                            self.gap_cooldown_seconds, exc,
                        )
                    if self.source_busy_types and isinstance(exc, self.source_busy_types):
                        self.gap_cooldown[gap_key] = (
                            self.monotonic()
                            - (self.gap_cooldown_seconds - self.busy_retry_seconds)
                        )
                    else:
                        self.gap_cooldown[gap_key] = self.monotonic()
                    return local
                raise
            if frame.empty:
                # An empty provider response is a failed refresh during a fetch
                # window, not a successful cache update. Cool it down so repeated
                # chart/API reads cannot hammer all fallback providers.
                self.gap_cooldown[gap_key] = self.monotonic()
                self.logger.warning(
                    "%s %s %s分钟 数据源返回空窗口（beg=%s），保留本地 %d 根并冷却 %.0fs",
                    asset, code, period, beg, len(local), self.gap_cooldown_seconds,
                )
                return local
            if last is not None and frame["datetime"].min() > last + pd.Timedelta(
                minutes=period_min
            ):
                self.logger.warning(
                    "%s %s %s分钟 缺口无法回补：本地最后 %s，数据源最早 %s"
                    "（源历史深度不足），冷却 %.0fs 内读本地",
                    asset, code, period, last, frame["datetime"].min(),
                    self.gap_cooldown_seconds,
                )
                self.gap_cooldown[gap_key] = self.monotonic()
            else:
                self.gap_cooldown.pop(gap_key, None)
            frame = frame.copy()
            frame["date"] = frame["datetime"].dt.normalize()
            repository.merge_minute(
                asset, code, period, frame, volume_metadata=resolved_volume_metadata
            )
            return load_local()

        cache_key = (
            f"{asset}_min_{code}_{period}"
            + (f"_page_{int(page_limit)}" if page_limit is not None else "")
        )
        return repository.ttl(cache_key, seconds, run)


__all__ = ["MarketDataSyncService"]
