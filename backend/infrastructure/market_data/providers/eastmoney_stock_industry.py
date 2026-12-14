"""EastMoney F10 provider for the primary CSRC industry classification."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any


class EastMoneyStockIndustryProvider:
    URL = "https://emweb.securities.eastmoney.com/PC_HSF10/CompanySurvey/PageAjax"

    def __init__(self, fetch_json: Callable[..., dict[str, Any]]):
        self.fetch_json = fetch_json

    def fetch_industry(self, stock_code: str) -> str:
        code = str(stock_code).zfill(6)
        prefix = (
            "SH" if code.startswith("6")
            else "BJ" if code.startswith(("4", "8"))
            else "SZ"
        )
        payload = self.fetch_json(
            self.URL, params={"code": f"{prefix}{code}"}, timeout=15,
        )
        return (
            (payload.get("jbzl") or [{}])[0].get("INDUSTRYCSRC1", "")
            or "未知"
        )


__all__ = ["EastMoneyStockIndustryProvider"]
