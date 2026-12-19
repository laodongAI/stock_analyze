"""Application use cases for sector/industry market history."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Callable

import pandas as pd


class SectorMarketDataService:
    """Resolve industry names and incrementally persist EastMoney sector bars."""

    def __init__(
        self, *, match_sector: Callable[[str], str | None],
        board_map: Callable[[], dict],
        load_daily: Callable[[str, str], pd.DataFrame],
        last_trading_day: Callable[[], object],
        fetched_today: Callable[[str], bool],
        merge_daily: Callable[[str, str, pd.DataFrame], object],
        mark_fetched: Callable[[str], object],
        em_get_json: Callable[..., dict],
        normalize_ohlc: Callable[..., pd.DataFrame],
        accumulate_minute: Callable[..., pd.DataFrame],
        em_trends: Callable[[str], pd.DataFrame],
        em_kline: Callable[..., pd.DataFrame],
        ut_trends: str, logger,
    ) -> None:
        self._match_sector, self._board_map = match_sector, board_map
        self._load_daily, self._last_trading_day = load_daily, last_trading_day
        self._fetched_today, self._merge_daily = fetched_today, merge_daily
        self._mark_fetched, self._em_get_json = mark_fetched, em_get_json
        self._normalize_ohlc, self._accumulate_minute = normalize_ohlc, accumulate_minute
        self._em_trends, self._em_kline = em_trends, em_kline
        self._ut_trends, self._logger = ut_trends, logger

    def fetch_minute(self, industry: str, period: str = "1") -> pd.DataFrame:
        sector = self._match_sector(industry)
        if not sector:
            return pd.DataFrame()
        secid = f"90.{self._board_map()[sector]}"

        def window(beg: str, end: str) -> pd.DataFrame:
            if period == "1":
                frame = self._em_trends(secid)
                return frame if beg == "0" else frame[
                    frame["datetime"] >= pd.to_datetime(beg)
                ]
            return self._em_kline(secid, str(period), fq="0", beg=beg, end=end)

        return self._accumulate_minute("sector", sector, period, window)

    def fetch_daily(self, industry: str) -> pd.DataFrame:
        sector = self._match_sector(industry)
        if not sector:
            return pd.DataFrame()
        frame = self._load_daily("sector", sector)
        if len(frame) and frame["date"].max().date() >= self._last_trading_day():
            return frame
        if len(frame) and self._fetched_today(f"sector_{sector}"):
            return frame

        start = (
            (frame["date"].max() + timedelta(days=1)).strftime("%Y%m%d")
            if len(frame) else "20240101"
        )
        params = {
            "secid": f"90.{self._board_map()[sector]}", "ut": self._ut_trends,
            "fields1": "f1,f2,f3,f4,f5,f6",
            "fields2": "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61",
            "klt": "101", "fqt": "0", "beg": start,
            "end": datetime.now().strftime("%Y%m%d"),
        }
        try:
            payload = self._em_get_json("/api/qt/stock/kline/get", params)
            klines = (payload.get("data") or {}).get("klines") or []
            if not klines:
                return frame
            new = pd.DataFrame(
                [item.split(",")[:6] for item in klines],
                columns=["日期", "开盘", "收盘", "最高", "最低", "成交量"],
            )
            self._merge_daily("sector", sector, self._normalize_ohlc(new, "date"))
        except Exception as exc:
            self._logger.warning(
                "板块 %s 日线增量抓取失败（beg=%s）：%s", sector, start, exc,
            )
            if frame.empty:
                raise
            return frame
        updated = self._load_daily("sector", sector)
        if len(updated) and updated["date"].max().date() >= self._last_trading_day():
            self._mark_fetched(f"sector_{sector}")
        return updated
