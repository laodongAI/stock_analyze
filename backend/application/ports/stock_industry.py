"""Provider port for primary industry classification of a listed stock."""
from __future__ import annotations

from typing import Protocol


class StockIndustrySource(Protocol):
    def fetch_industry(self, stock_code: str) -> str: ...


__all__ = ["StockIndustrySource"]
