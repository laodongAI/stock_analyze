# -*- coding: utf-8 -*-
"""实时模拟成交与历史回归成交的逐笔一致性比较。"""
from __future__ import annotations

from collections import defaultdict
from typing import Any

import pandas as pd

from .paper_execution import _utc


def _key(row: dict[str, Any]) -> tuple[str, str, str]:
    return (
        _utc(row.get("signal_at")).isoformat(),
        str(row.get("side") or "").upper(),
        _utc(row.get("bar_at")).isoformat(),
    )


def _aggregate(rows: list[dict[str, Any]], *, live: bool) -> dict:
    grouped: dict[tuple[str, str, str], dict] = {}
    for row in rows:
        key = _key(row)
        item = grouped.setdefault(key, {
            "signal_at": key[0], "side": key[1], "bar_at": key[2],
            "quantity": 0, "amount": 0.0, "fee": 0.0,
        })
        quantity = int(row.get("quantity") or 0)
        raw_value = row.get("price", row.get("reference_price")) if live else row.get("effective_price")
        raw_price = float(raw_value)
        slippage = float(row.get("slippage") or 0) if live else 0.0
        effective = raw_price * (1 - slippage if key[1] == "SELL" else 1 + slippage) if live else raw_price
        item["quantity"] += quantity
        item["amount"] += effective * quantity
        item["fee"] += float(row.get("fee") or 0)
    for item in grouped.values():
        item["effective_price"] = item["amount"] / item["quantity"] if item["quantity"] else None
    return grouped


def compare_fill_records(historical_fills: list[dict[str, Any]],
                         live_fills: list[dict[str, Any]], *,
                         price_tolerance: float = 0.01,
                         fee_tolerance: float = 0.01) -> dict[str, Any]:
    """按信号、方向、成交Bar比较数量/有效价格/费用；缺少任一侧样本不判定通过。"""
    if not historical_fills or not live_fills:
        return {
            "status": "insufficient_data", "comparable": False,
            "historical_fill_count": len(historical_fills),
            "live_fill_count": len(live_fills),
            "historical_filled_quantity": sum(int(x.get("quantity") or 0) for x in historical_fills),
            "live_filled_quantity": sum(int(x.get("quantity") or 0) for x in live_fills),
            "reason": "历史回归或实时模拟缺少成交记录，不能判断两种模式是否一致",
            "matched_count": 0, "mismatches": [],
        }
    historical = _aggregate(historical_fills, live=False)
    live = _aggregate(live_fills, live=True)
    mismatches = []
    matched_records = []
    unmatched_historical = []
    unmatched_live = []
    for key in sorted(set(historical) | set(live)):
        left, right = historical.get(key), live.get(key)
        if left is None or right is None:
            record = {
                "key": {"signal_at": key[0], "side": key[1], "bar_at": key[2]},
                "type": "historical_only" if right is None else "live_only",
                "historical": left, "live": right,
            }
            mismatches.append(record)
            if right is None:
                unmatched_historical.append(left)
            if left is None:
                unmatched_live.append(right)
            continue
        differences = {}
        if left["quantity"] != right["quantity"]:
            differences["quantity"] = {"historical": left["quantity"], "live": right["quantity"]}
        price_delta = abs(float(left["effective_price"]) - float(right["effective_price"]))
        if price_delta > price_tolerance:
            differences["effective_price"] = {
                "historical": round(float(left["effective_price"]), 6),
                "live": round(float(right["effective_price"]), 6),
                "delta": round(price_delta, 6),
            }
        fee_delta = abs(float(left["fee"]) - float(right["fee"]))
        if fee_delta > fee_tolerance:
            differences["fee"] = {
                "historical": round(float(left["fee"]), 6),
                "live": round(float(right["fee"]), 6),
                "delta": round(fee_delta, 6),
            }
        matched_records.append({
            "signal_at": key[0], "side": key[1], "bar_at": key[2],
            "historical_quantity": left["quantity"], "live_quantity": right["quantity"],
            "quantity_equal": left["quantity"] == right["quantity"],
            "historical_price": left["effective_price"], "live_price": right["effective_price"],
            "price_diff": round(right["effective_price"] - left["effective_price"], 6),
            "historical_fee": left["fee"], "live_fee": right["fee"],
            "fee_diff": round(right["fee"] - left["fee"], 6),
        })
        if differences:
            mismatches.append({
                "key": {"signal_at": key[0], "side": key[1], "bar_at": key[2]},
                "type": "execution_difference", "differences": differences,
            })
    matched = len(set(historical) & set(live))
    return {
        "status": "matched" if not mismatches else "mismatch",
        "comparable": not mismatches,
        "historical_fill_count": len(historical_fills),
        "live_fill_count": len(live_fills),
        "historical_filled_quantity": sum(int(x.get("quantity") or 0) for x in historical_fills),
        "live_filled_quantity": sum(int(x.get("quantity") or 0) for x in live_fills),
        "matched_count": matched,
        "matched": matched_records,
        "unmatched_historical": unmatched_historical,
        "unmatched_live": unmatched_live,
        "unmatched_historical_fill_count": len(unmatched_historical),
        "unmatched_live_fill_count": len(unmatched_live),
        "historical_fill_events": len(historical),
        "live_fill_events": len(live),
        "mismatch_count": len(mismatches),
        "mismatches": mismatches[:200],
        "tolerances": {"effective_price": price_tolerance, "fee": fee_tolerance},
        "reason": "逐笔成交完全一致" if not mismatches else "发现逐笔成交差异，需按差异类型归因",
    }
