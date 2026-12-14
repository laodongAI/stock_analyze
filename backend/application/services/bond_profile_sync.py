"""Application use case for paginated convertible-bond profile synchronization."""
from __future__ import annotations

import logging
from typing import Any, Callable

from application.ports.bond_profiles import BondProfileRepository


class BondProfileSyncService:
    def __init__(
        self,
        repository: BondProfileRepository,
        provider: Any,
        logger: logging.Logger | None = None,
        page_size: int = 500,
        max_pages: int = 5,
    ):
        self.repository = repository
        self.provider = provider
        self.logger = logger or logging.getLogger(__name__)
        self.page_size = max(1, int(page_size))
        self.max_pages = max(1, int(max_pages))

    def sync(self) -> dict:
        total = 0
        upserted = 0
        page = 1
        while page <= self.max_pages:
            try:
                payload = self.provider.fetch_page(page, self.page_size)
            except Exception as exc:
                self.logger.warning("转债档案第 %s 页拉取失败：%s", page, exc)
                break
            result = payload.get("result") or {}
            data = result.get("data") or []
            if not data:
                break
            rows = []
            for item in data:
                raw_code = item.get("SECURITY_CODE")
                if raw_code in (None, ""):
                    continue
                code = str(raw_code).zfill(6)
                delist_value = (item.get("DELIST_DATE") or "").split(" ")[0]
                stock_code_value = item.get("CONVERT_STOCK_CODE")
                rows.append({
                    "code": code,
                    "name": str(item.get("SECURITY_NAME_ABBR") or ""),
                    "status": "delisted" if delist_value else "active",
                    "listing_date": (
                        (item.get("LISTING_DATE") or "").split(" ")[0] or None
                    ),
                    "delist_date": delist_value or None,
                    "expire_date": (
                        (item.get("EXPIRE_DATE") or "").split(" ")[0] or None
                    ),
                    "rating": item.get("RATING") or None,
                    "issue_scale": item.get("ACTUAL_ISSUE_SCALE"),
                    "coupon_ir": item.get("COUPON_IR"),
                    "convert_price": (
                        item.get("TRANSFER_PRICE")
                        or item.get("INITIAL_TRANSFER_PRICE")
                    ),
                    "stock_code": (
                        str(stock_code_value).zfill(6)
                        if stock_code_value not in (None, "") else None
                    ),
                    "stock_name": item.get("SECURITY_SHORT_NAME") or None,
                })
            if rows:
                self.repository.upsert_bond_profiles(rows)
                upserted += len(rows)
            total = int(result.get("count") or total)
            page += 1
        stats = self.repository.profile_stats()
        complete = bool(total > 0 and upserted >= total)
        self.logger.info(
            "转债档案同步完成：接口 total=%s upsert=%s complete=%s 库内=%s "
            "(active=%s delisted=%s industry=%s)",
            total, upserted, complete, stats["total"], stats["active"],
            stats["delisted"], stats["with_industry"],
        )
        return {
            **stats, "source_total": total, "upserted": upserted,
            "sync_complete": complete,
        }


__all__ = ["BondProfileSyncService"]
