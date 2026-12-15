"""Application use case for validated convertible-bond minute-bar synchronization."""
from __future__ import annotations

import logging
from collections.abc import Callable

import pandas as pd


class BondMinuteHistoryService:
    """Apply V1's validated EastMoney/AKShare/Sina/Tencent fallback chain."""

    def __init__(
        self,
        accumulate_minute: Callable[..., pd.DataFrame],
        fetch_eastmoney: Callable[[str, str, str, str], pd.DataFrame],
        fetch_akshare: Callable[[str, str, str, str], pd.DataFrame],
        fetch_sina: Callable[[str, str, str, str], pd.DataFrame],
        fetch_tencent: Callable[[str, str, str, str], pd.DataFrame],
        validate_frame: Callable[[pd.DataFrame, str, str, str], pd.DataFrame],
        source_unavailable_types: tuple[type[BaseException], ...] = (),
        logger: logging.Logger | None = None,
    ):
        self.accumulate_minute = accumulate_minute
        self.fetch_eastmoney = fetch_eastmoney
        self.fetch_akshare = fetch_akshare
        self.fetch_sina = fetch_sina
        self.fetch_tencent = fetch_tencent
        self.validate_frame = validate_frame
        self.source_unavailable_types = source_unavailable_types
        self.logger = logger or logging.getLogger(__name__)

    def fetch_page(
        self, code: str, period: str = "15",
        page_limit: int | None = None,
    ) -> pd.DataFrame:
        period = str(period)
        if period not in {"1", "5", "15", "30", "60"}:
            raise ValueError(f"不支持的转债分钟周期：{period}")
        secid = ("1." if code.startswith("11") else "0.") + code
        source_used = {
            "source": "eastmoney_push2his", "unit": "手",
            "mode": "per_bar", "period": period,
        }

        def window(beg: str, end: str) -> pd.DataFrame:
            errors = []
            try:
                raw = self.fetch_eastmoney(secid, period, beg, end)
                checked = self.validate_frame(raw, "东财push2his", beg, end)
                source_used["source"] = "eastmoney_push2his"
                return checked
            except Exception as exc:
                errors.append(exc)
                self.logger.info(
                    "转债 %s %s分钟 东财主源失败/数据无效：%s", code, period, exc,
                )

            if not any(
                isinstance(exc, self.source_unavailable_types)
                for exc in errors
            ):
                try:
                    raw = self.fetch_akshare(code, period, beg, end)
                    checked = self.validate_frame(raw, "AKShare东财分钟接口", beg, end)
                    source_used["source"] = "akshare_eastmoney_cov_min"
                    return checked
                except Exception as exc:
                    errors.append(exc)
                    self.logger.info(
                        "转债 %s %s分钟 AKShare兼容端点失败/数据无效：%s",
                        code, period, exc,
                    )

            try:
                raw = self.fetch_sina(code, period, beg, end)
                checked = self.validate_frame(raw, "新浪分钟接口", beg, end)
                source_used["source"] = "sina_kline"
                return checked
            except Exception as exc:
                errors.append(exc)
                self.logger.info(
                    "转债 %s %s分钟 新浪失败/数据无效：%s", code, period, exc,
                )

            try:
                raw = self.fetch_tencent(code, period, beg, end)
                checked = self.validate_frame(raw, "腾讯分钟接口", beg, end)
                source_used["source"] = "tencent_kline"
                return checked
            except Exception as exc:
                errors.append(exc)
                raise RuntimeError(
                    f"转债 {code} {period}分钟所有数据源均失败："
                    + "；".join(str(item)[:160] for item in errors)
                ) from exc

        kwargs = {"volume_metadata": source_used}
        if page_limit is not None:
            kwargs["page_limit"] = page_limit
        return self.accumulate_minute("bond", code, period, window, **kwargs)


__all__ = ["BondMinuteHistoryService"]
