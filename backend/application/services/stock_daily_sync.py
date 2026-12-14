"""Application use cases for incremental and bulk stock daily-bar sync."""
from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Any

import pandas as pd

from application.ports.daily_bars import DailyBarRepository


class StockDailySyncService:
    """Persist daily stock bars and expose bounded history pages."""

    def __init__(
        self,
        repository: DailyBarRepository,
        fetch_eastmoney: Callable[[str, str, str], pd.DataFrame],
        fetch_fallback: Callable[[str], pd.DataFrame],
        normalizer: Callable[[pd.DataFrame, str], pd.DataFrame],
        logger: logging.Logger | None = None,
        now: Callable[[], pd.Timestamp] | None = None,
        sleep: Callable[[float], Any] = time.sleep,
    ):
        self.repository = repository
        self.fetch_eastmoney = fetch_eastmoney
        self.fetch_fallback = fetch_fallback
        self.normalizer = normalizer
        self.logger = logger or logging.getLogger(__name__)
        self.now = now or pd.Timestamp.now
        self.sleep = sleep

    def fetch_page(
        self, symbol: str, limit: int,
        before: pd.Timestamp | None = None,
    ) -> pd.DataFrame:
        now = pd.Timestamp(self.now())
        latest = self.repository.load_daily_page("stock", symbol, limit=1)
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
                    symbol, beg, now.strftime("%Y%m%d"),
                )
                daily = self.normalizer(raw, "date")
                if not daily.empty:
                    self.repository.merge_daily("stock", symbol, daily)
            except Exception as eastmoney_error:
                try:
                    full = self.fetch_fallback(symbol)
                    full = (
                        self.normalizer(full, "date")
                        if "date" in full.columns else full
                    )
                    if last_date is not None:
                        full = full[
                            (full["date"] >= pd.Timestamp(beg))
                            & (full["date"] <= now)
                        ]
                    if not full.empty:
                        self.repository.merge_daily("stock", symbol, full)
                        self.logger.info(
                            "正股%s日线经备用源同步成功 %d 行（东财失败：%s）",
                            symbol, len(full), str(eastmoney_error)[:80],
                        )
                except Exception as fallback_error:
                    if last_date is None:
                        self.logger.warning(
                            "正股%s日线有限初始化失败（三源均不可用）：%s | %s",
                            symbol, eastmoney_error, str(fallback_error)[:80],
                        )
                    else:
                        self.logger.info(
                            "正股%s日线增量同步失败，使用本地数据：%s",
                            symbol, eastmoney_error,
                        )
        before_text = (
            pd.Timestamp(before).strftime("%Y-%m-%d")
            if before is not None else None
        )
        return self.repository.load_daily_page(
            "stock", symbol, before_text, int(limit) + 1,
        )

    def sync_all(
        self, limit: int | None = None, sleep_sec: float = 0.2,
    ) -> dict:
        universe = self.repository.load_universe()
        if universe is None or "stock_code" not in getattr(universe, "columns", []):
            self.logger.warning(
                "正股日线批量同步跳过：转债清单缺少 stock_code 列"
            )
            return {"total": 0, "synced": 0, "fail": 0, "errors": []}
        codes = sorted({
            str(code).strip()
            for code in universe["stock_code"].dropna().astype(str)
            if str(code).strip().isdigit()
        })
        if limit:
            codes = codes[:int(limit)]
        synced = fail = 0
        errors: list[str] = []
        for index, code in enumerate(codes):
            try:
                self.fetch_page(code, limit=1)
                synced += 1
            except Exception as exc:  # one symbol must not abort the batch
                fail += 1
                if len(errors) < 5:
                    errors.append(f"{code}: {str(exc)[:80]}")
                self.logger.warning(
                    "正股 %s 日线批量同步失败（%d/%d）：%s",
                    code, index + 1, len(codes), exc,
                )
            if sleep_sec > 0:
                self.sleep(sleep_sec)
        self.logger.info(
            "全市场正股日线同步完成：总数 %d，成功 %d，失败 %d",
            len(codes), synced, fail,
        )
        return {
            "total": len(codes), "synced": synced,
            "fail": fail, "errors": errors,
        }


__all__ = ["StockDailySyncService"]
