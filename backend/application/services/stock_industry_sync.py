"""Application use case for industry mapping of the active bond-linked stock pool."""
from __future__ import annotations

import logging
from typing import Callable

from application.ports.bond_profiles import BondProfileRepository
from application.ports.industry_mapping import IndustryMappingRepository
from application.ports.stock_industry import StockIndustrySource


class StockIndustrySyncService:
    def __init__(
        self,
        scope_provider: Callable[[], dict],
        industry_provider: StockIndustrySource,
        mapping_repository: IndustryMappingRepository,
        profile_repository: BondProfileRepository,
        logger: logging.Logger | None = None,
    ):
        self.scope_provider = scope_provider
        self.industry_provider = industry_provider
        self.mapping_repository = mapping_repository
        self.profile_repository = profile_repository
        self.logger = logger or logging.getLogger(__name__)

    def fetch_one(self, stock_code: str) -> str:
        code = str(stock_code).zfill(6)
        cache = self.mapping_repository.load_mapping()
        if code in cache:
            return cache[code]
        try:
            industry = self.industry_provider.fetch_industry(code) or "未知"
        except Exception as exc:
            self.logger.warning("正股 %s 行业信息获取失败：%s", code, exc)
            industry = "未知"
        cache[code] = industry
        self.mapping_repository.save_mapping(cache)
        self.profile_repository.update_profile_industry(code, industry)
        return industry

    def sync(self) -> int:
        scope = self.scope_provider()
        stock_codes = {
            str(code).zfill(6) for code in scope.get("stock_codes", [])
            if code not in (None, "")
        }
        if not stock_codes:
            self.logger.warning(
                "正股行业同步跳过：当前有效可转债档案没有可用的关联正股代码"
            )
            return 0

        cache = {
            str(code).zfill(6): str(industry)
            for code, industry in scope.get("stock_industries", {}).items()
            if str(code).zfill(6) in stock_codes
            and industry and industry != "未知"
        }
        old_mapping = self.mapping_repository.load_mapping()
        for code, industry in old_mapping.items():
            normalized = str(code).zfill(6)
            if normalized in stock_codes and industry:
                cache.setdefault(normalized, str(industry))

        before = dict(cache)
        for stock_code in sorted(stock_codes):
            if cache.get(stock_code) and cache[stock_code] != "未知":
                continue
            try:
                industry = self.fetch_one(stock_code)
            except Exception as exc:
                self.logger.warning(
                    "正股 %s 行业信息写入失败：%s", stock_code, exc,
                )
                continue
            if industry and industry != "未知":
                cache[stock_code] = industry

        cache = {
            code: value for code, value in cache.items()
            if code in stock_codes and value and value != "未知"
        }
        self.mapping_repository.save_mapping(cache)
        try:
            self.profile_repository.upsert_industry_bulk(cache)
        except Exception as exc:
            self.logger.warning("正股行业映射写入转债档案失败：%s", exc)

        changed = sum(
            1 for code, value in cache.items() if before.get(code) != value
        )
        self.logger.info(
            "有效可转债关联正股行业同步完成：有效转债=%d，目标正股=%d，"
            "已映射=%d，新增/变更=%d",
            scope.get("bond_count", 0), len(stock_codes), len(cache), changed,
        )
        return changed


__all__ = ["StockIndustrySyncService"]
