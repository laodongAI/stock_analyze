"""AkShare adapter for exchange trading-calendar dates."""
from __future__ import annotations


class AkShareTradingCalendarProvider:
    """Resolve AkShare's version-sensitive calendar function lazily."""

    def fetch_trade_dates(self) -> set[str]:
        import akshare as ak

        calendar = (
            getattr(ak, "calendar_trade_date_hist_sina", None)
            or getattr(ak, "tool_trade_date_hist_sina")
        )
        frame = calendar()
        if "trade_date" not in frame.columns:
            raise ValueError("AkShare trading calendar has no trade_date column")
        return {str(value) for value in frame["trade_date"]}


__all__ = ["AkShareTradingCalendarProvider"]
