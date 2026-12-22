"""Application service for validating and evaluating point-in-time dynamic pools."""
from __future__ import annotations

import logging
import math
import json
from collections.abc import Callable
from datetime import date
from typing import Any

from application.ports.unit_of_work import ConnectionUnitOfWork

from application.ports.dynamic_backtest_pools import DynamicBacktestPoolRepository


DYNAMIC_POOL_FIELDS = {
    "price": "收盘价",
    "premium": "转股溢价率",
    "amount": "成交额",
    "remaining_days": "剩余期限天数",
    "issue_scale": "发行规模",
}
DYNAMIC_POOL_FILTER_KEYS = set(DYNAMIC_POOL_FIELDS) | {"ratings"}


def validate_dynamic_pool_filters(filters: dict) -> dict:
    """Reject unknown/invalid filters rather than silently ignoring them."""
    if not isinstance(filters, dict) or not filters:
        raise ValueError("动态池至少需要设置一项筛选条件")
    unknown = set(filters) - DYNAMIC_POOL_FILTER_KEYS
    if unknown:
        raise ValueError("不支持的动态池条件：" + "、".join(sorted(unknown)))
    clean = {}
    for field in DYNAMIC_POOL_FIELDS:
        if field not in filters:
            continue
        spec = filters[field]
        if not isinstance(spec, dict) or not ({"min", "max"} & set(spec)):
            raise ValueError(f"{DYNAMIC_POOL_FIELDS[field]}需设置最小值或最大值")
        item = {}
        for bound in ("min", "max"):
            if bound in spec and spec[bound] is not None:
                try:
                    value = float(spec[bound])
                except (TypeError, ValueError) as exc:
                    raise ValueError(f"{DYNAMIC_POOL_FIELDS[field]}范围必须为数字") from exc
                if not math.isfinite(value):
                    raise ValueError(f"{DYNAMIC_POOL_FIELDS[field]}范围必须为有限数字")
                item[bound] = value
        if "min" in item and "max" in item and item["min"] > item["max"]:
            raise ValueError(f"{DYNAMIC_POOL_FIELDS[field]}最小值不能大于最大值")
        clean[field] = item
    if "ratings" in filters:
        ratings = filters["ratings"]
        if not isinstance(ratings, list) or not ratings:
            raise ValueError("评级筛选必须是非空数组")
        clean["ratings"] = list(dict.fromkeys(
            str(value).strip().upper()
            for value in ratings if str(value).strip()
        ))
        if not clean["ratings"]:
            raise ValueError("评级筛选必须至少包含一个评级")
    return clean


class DynamicBacktestPoolService:
    def __init__(
        self,
        repository: DynamicBacktestPoolRepository,
        logger: logging.Logger | None = None,
        unit_of_work_factory: Callable[[], ConnectionUnitOfWork] | None = None,
    ):
        self.repository = repository
        self.logger = logger or logging.getLogger(__name__)
        self.unit_of_work_factory = unit_of_work_factory

    def save_rule(
        self, name: str, filters: dict, pool_id: str | None = None,
    ) -> dict:
        name = (name or "").strip()
        if not name or len(name) > 80:
            raise ValueError("标的池名称不能为空且不能超过80个字符")
        return self.repository.save_rule(
            name, validate_dynamic_pool_filters(filters), pool_id,
        )

    def evaluate(
        self, pool_id: str, snapshot_date: str, persist: bool = False,
    ) -> dict | None:
        if persist and self.unit_of_work_factory is not None:
            with self.unit_of_work_factory() as unit_of_work:
                return self._evaluate(
                    pool_id, snapshot_date, True, unit_of_work.connection,
                )
        return self._evaluate(pool_id, snapshot_date, persist, None)

    def _evaluate(
        self, pool_id: str, snapshot_date: str, persist: bool,
        connection: Any = None,
    ) -> dict | None:
        try:
            day = date.fromisoformat(snapshot_date)
        except (TypeError, ValueError) as exc:
            raise ValueError("动态池日期必须使用 YYYY-MM-DD") from exc
        pool = self.repository.get_rule(pool_id, connection)
        if not pool:
            return None
        if pool["pool_type"] != "dynamic":
            raise ValueError("该标的池不是动态池")
        filters = validate_dynamic_pool_filters(pool["filters"])
        rows = self.repository.load_candidates(day, connection)
        selected, metrics, unknown = [], {}, {}
        for row in rows:
            (
                code, profile_json, profile_observed_at, profile_source,
                price, amount, premium, market_as_of, bar_date,
            ) = row
            if not profile_json:
                unknown["profile"] = unknown.get("profile", 0) + 1
                continue
            try:
                profile = json.loads(profile_json)
            except (TypeError, ValueError, json.JSONDecodeError):
                unknown["profile"] = unknown.get("profile", 0) + 1
                continue
            if not isinstance(profile, dict):
                unknown["profile"] = unknown.get("profile", 0) + 1
                continue
            listing = profile.get("listing_date")
            delist = profile.get("delist_date")
            expire = profile.get("expire_date")
            try:
                if not listing:
                    raise ValueError("listing_date_missing")
                if not expire:
                    raise ValueError("expire_date_missing")
                listing_day = date.fromisoformat(str(listing)[:10])
                delist_day = date.fromisoformat(str(delist)[:10]) if delist else None
                expire_day = date.fromisoformat(str(expire)[:10])
            except ValueError:
                unknown["profile_dates"] = unknown.get("profile_dates", 0) + 1
                continue
            if listing_day > day:
                continue
            if delist_day is not None and delist_day <= day:
                continue
            if expire_day is not None and expire_day < day:
                continue
            remaining = (expire_day - day).days if expire_day is not None else None
            name = profile.get("name") or code
            rating = profile.get("rating")
            values = {
                "price": price, "amount": amount, "premium": premium,
                "remaining_days": remaining, "issue_scale": profile.get("issue_scale"),
            }
            reasons, matched = [], True
            for field, spec in filters.items():
                if field == "ratings":
                    if not rating:
                        reasons.append(field)
                        matched = False
                    elif str(rating).strip().upper() not in spec:
                        matched = False
                    continue
                value = values.get(field)
                if value is None:
                    reasons.append(field)
                    matched = False
                    continue
                try:
                    number = float(value)
                except (TypeError, ValueError):
                    reasons.append(field)
                    matched = False
                    continue
                if not math.isfinite(number):
                    reasons.append(field)
                    matched = False
                    continue
                if (
                    ("min" in spec and number < spec["min"])
                    or ("max" in spec and number > spec["max"])
                ):
                    matched = False
            for field in reasons:
                unknown[field] = unknown.get(field, 0) + 1
            if matched:
                selected.append(code)
                metrics[code] = {
                    "name": name, "rating": rating, **values,
                    "profile_observed_at": profile_observed_at,
                    "profile_source": profile_source,
                    "market_as_of": market_as_of, "bar_date": bar_date,
                }
        complete = bool(rows) and not unknown
        result = {
            "id": pool["id"], "name": pool["name"], "pool_type": "dynamic",
            "snapshot_date": day.isoformat(), "codes": selected,
            "count": len(selected), "candidate_count": len(rows),
            "unknown_metrics": unknown, "filters": filters, "metrics": metrics,
            "snapshot_available": complete, "snapshot_complete": complete,
        }
        if persist and complete:
            captured_at = self.repository.save_snapshot(
                pool_id, day.isoformat(), selected, filters, metrics, connection,
            )
            result.update({
                "captured_at": captured_at, "snapshot_source": "dynamic_eod",
            })
        return result

    def capture_all(self, snapshot_date: str) -> dict:
        pool_ids = self.repository.list_rule_ids()
        captured, skipped, errors = [], [], []
        for pool_id in pool_ids:
            try:
                result = self.evaluate(pool_id, snapshot_date, persist=True)
                if result and result["snapshot_available"]:
                    captured.append({"id": pool_id, "count": result["count"]})
                else:
                    skipped.append(pool_id)
            except Exception as exc:
                errors.append({"id": pool_id, "error": str(exc)[:200]})
        return {
            "date": snapshot_date, "captured": captured,
            "skipped": skipped, "errors": errors,
        }


__all__ = [
    "DYNAMIC_POOL_FIELDS", "DYNAMIC_POOL_FILTER_KEYS",
    "validate_dynamic_pool_filters", "DynamicBacktestPoolService",
]
