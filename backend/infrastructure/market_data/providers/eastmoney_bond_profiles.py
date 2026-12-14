"""EastMoney datacenter adapter for convertible-bond static profile pages."""
from __future__ import annotations

from typing import Any

from infrastructure.market_data.http_client import http_get_json


class EastMoneyBondProfileProvider:
    URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"

    def fetch_page(self, page_number: int, page_size: int = 500) -> dict[str, Any]:
        return http_get_json(
            self.URL,
            params={
                "reportName": "RPT_BOND_CB_LIST",
                "columns": "ALL",
                "quoteColumns": (
                    "f235~10~SECURITY_CODE~TRANSFER_PRICE,"
                    "f2~10~CONVERT_STOCK_CODE~CONVERT_STOCK_PRICE"
                ),
                "pageSize": str(page_size),
                "pageNumber": str(page_number),
                "sortColumns": "SECURITY_CODE",
                "sortTypes": "1",
            },
            timeout=20,
        )


__all__ = ["EastMoneyBondProfileProvider"]
