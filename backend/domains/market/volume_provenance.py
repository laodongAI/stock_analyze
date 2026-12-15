"""Domain validation for trusted per-bar market-volume provenance."""
from __future__ import annotations

from typing import Any


TRUSTED_VOLUME_SOURCES = frozenset({
    "eastmoney_push2his",
    "akshare_eastmoney_cov_min",
    "sina_kline",
    "tencent_kline",
})


def validate_minute_volume_metadata(
    metadata: Any, expected_period: str | None = None,
) -> dict:
    """Reject unverified volume units/modes before participation-rate calculations."""
    if hasattr(metadata, "to_dict"):
        metadata = metadata.to_dict()
    if not isinstance(metadata, dict):
        return {"trusted": False, "reason": "成交量元数据缺失"}
    source = str(
        metadata.get("volume_source") or metadata.get("source") or ""
    ).strip()
    unit = str(
        metadata.get("volume_unit") or metadata.get("unit") or ""
    ).strip()
    mode = str(
        metadata.get("volume_mode") or metadata.get("mode") or ""
    ).strip()
    period = str(
        metadata.get("volume_period") or metadata.get("period") or ""
    ).strip()
    if source not in TRUSTED_VOLUME_SOURCES:
        return {"trusted": False, "reason": "成交量来源未知或不在可信来源白名单"}
    if unit != "手":
        return {"trusted": False, "reason": "成交量单位未知或非手"}
    if mode != "per_bar":
        return {"trusted": False, "reason": "成交量不是已确认的单根Bar口径"}
    if not period or (
        expected_period is not None and period != str(expected_period)
    ):
        return {"trusted": False, "reason": "成交量周期缺失或与撮合Bar周期不一致"}
    return {
        "trusted": True, "reason": None, "source": source,
        "unit": unit, "mode": mode, "period": period,
    }


__all__ = ["TRUSTED_VOLUME_SOURCES", "validate_minute_volume_metadata"]
