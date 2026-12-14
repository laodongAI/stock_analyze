"""AkShare adapter for the convertible-bond basic-info endpoint."""
from __future__ import annotations

from typing import Any


class AkShareBondStockMappingProvider:
    def __init__(self, client: Any):
        self.client = client

    def fetch_mapping(self, bond_code: str) -> dict:
        frame = self.client.bond_zh_cov_info(
            symbol=bond_code, indicator="基本信息",
        )
        row = frame.iloc[0]
        return {
            "stock_code": str(row["CONVERT_STOCK_CODE"]),
            "bond_name": str(row["SECURITY_NAME_ABBR"]),
        }


__all__ = ["AkShareBondStockMappingProvider"]
