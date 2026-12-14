# -*- coding: utf-8 -*-
"""沪深可转债匹配成交规则（2025 现行规则）。

本模块只实现可由明确输入确定的规则；不会猜测交易所临停、盘口或行情状态。
动态申报价格笼子需要交易所盘口/阶段数据，缺失时返回 review_required。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any

PRICE_TICK = Decimal("0.001")
FACE_VALUE_PER_BOND = Decimal("100")
LOT_BONDS = 10
MAX_ORDER_FACE_VALUE = Decimal("100000000")
MAX_ORDER_BONDS = int(MAX_ORDER_FACE_VALUE / FACE_VALUE_PER_BOND)


def resolve_exchange(code: str, exchange: str | None = None) -> str | None:
    """优先使用证券档案交易所字段；缺失时按可转债代码段作保守识别。"""
    value = str(exchange or "").strip().lower()
    if value in ("sse", "sh", "上海", "上交所"):
        return "SSE"
    if value in ("szse", "sz", "深圳", "深交所"):
        return "SZSE"
    if value:
        return None
    code = str(code or "").strip()
    if code.startswith("11"):
        return "SSE"
    if code.startswith("12"):
        return "SZSE"
    return None


def _decimal(value: Any, field_name: str) -> Decimal:
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError(f"{field_name}必须是有效数字") from None
    if not result.is_finite():
        raise ValueError(f"{field_name}必须是有限数字")
    return result


def round_to_tick(value: Any) -> Decimal:
    return _decimal(value, "价格").quantize(PRICE_TICK, rounding=ROUND_HALF_UP)


def validate_quantity(
    code: str,
    side: str,
    quantity: int,
    available_quantity: int | None = None,
    exchange: str | None = None,
) -> dict:
    """按沪深可转债匹配成交数量规则校验张数（每张100元面额）。"""
    venue = resolve_exchange(code, exchange)
    if venue is None:
        return {"allowed": False, "status": "review_required",
                "reason": "无法识别交易所，不能安全判断申报数量规则"}
    if side not in ("buy", "sell"):
        return {"allowed": False, "status": "blocked", "reason": "非法买卖方向"}
    try:
        raw_qty = _decimal(quantity, "申报数量")
        if raw_qty != raw_qty.to_integral_value():
            raise ValueError("申报数量必须为整数张")
        qty = int(raw_qty)
    except (TypeError, ValueError):
        return {"allowed": False, "status": "blocked", "reason": "申报数量必须为整数张"}
    if qty <= 0:
        return {"allowed": False, "status": "blocked", "reason": "申报数量必须大于0"}
    if qty > MAX_ORDER_BONDS:
        return {"allowed": False, "status": "blocked",
                "reason": f"单笔申报不得超过{MAX_ORDER_BONDS:,}张（1亿元面额）"}
    if qty % LOT_BONDS == 0:
        return {"allowed": True, "status": "clear", "exchange": venue,
                "quantity": qty, "odd_lot": False}
    if side == "sell" and venue == "SZSE":
        try:
            raw_available = _decimal(available_quantity, "可用数量") if available_quantity is not None else None
            available = (
                int(raw_available)
                if raw_available is not None and raw_available == raw_available.to_integral_value()
                else None
            )
        except (TypeError, ValueError):
            available = None
        if available is not None and available == qty and available > 0:
            return {"allowed": True, "status": "clear", "exchange": venue,
                    "quantity": qty, "odd_lot": True,
                    "reason": "深交所卖出不足1000元面额余额，一次性全部申报"}
        return {"allowed": False, "status": "blocked", "exchange": venue,
                "reason": "深交所不足10张的零余额只能一次性全部卖出"}
    return {"allowed": False, "status": "blocked", "exchange": venue,
            "reason": "买入申报及上交所卖出申报数量须为10张（即10的整数倍）"}


@dataclass
class RuleContext:
    code: str
    side: str
    trade_date: date
    listing_date: date | None
    price: Any
    quantity: int | None = None
    available_quantity: int | None = None
    exchange: str | None = None
    issue_price: Any = None
    previous_close: Any = None
    market_phase: str | None = None
    latest_price: Any = None
    best_bid: Any = None
    best_ask: Any = None
    trading_status: str = "unknown"


def evaluate_order_rules(context: RuleContext) -> dict:
    """校验申报价格、数量和可确认的交易状态。

    first-day 动态价格笼子需要盘口/交易阶段；若缺少必要数据，不伪造价格范围。
    """
    venue = resolve_exchange(context.code, context.exchange)
    blockers: list[str] = []
    warnings: list[str] = []
    missing: list[str] = []
    if venue is None:
        missing.append("交易所")
    trading_status = str(context.trading_status or "unknown").strip().lower()
    if trading_status in ("suspended", "halted", "temporary_halt", "停牌", "临时停牌"):
        blockers.append("证券当前处于停牌/临时停牌状态，禁止新申报")
    elif trading_status not in ("normal", "trading", "active", "continuous", "正常", "正常交易", "复牌"):
        missing.append("交易所实时停复牌状态")

    quantity_result = None
    if context.quantity is not None:
        quantity_result = validate_quantity(
            context.code, context.side, context.quantity,
            context.available_quantity, venue)
        if not quantity_result["allowed"]:
            if quantity_result["status"] == "review_required":
                missing.append(quantity_result["reason"])
            else:
                blockers.append(quantity_result["reason"])

    daily_range = None
    effective_range = None
    if context.listing_date is None:
        missing.append("上市日期")
    elif context.listing_date > context.trade_date:
        blockers.append(f"证券尚未上市（上市日期 {context.listing_date.isoformat()}）")
    first_day = bool(context.listing_date and context.listing_date == context.trade_date)
    reference = None
    if first_day:
        if context.issue_price is None:
            missing.append("发行价")
        else:
            try:
                reference = _decimal(context.issue_price, "发行价")
            except ValueError as exc:
                missing.append(str(exc))
            if reference is not None and reference <= 0:
                missing.append("发行价必须大于0")
                reference = None
            if reference is not None:
                daily_range = (
                    round_to_tick(reference * Decimal("0.567")),
                    round_to_tick(reference * Decimal("1.573")),
                )
    else:
        if context.previous_close is None:
            missing.append("前收盘价")
        else:
            try:
                reference = _decimal(context.previous_close, "前收盘价")
            except ValueError as exc:
                missing.append(str(exc))
            if reference is not None and reference <= 0:
                missing.append("前收盘价必须大于0")
                reference = None
            if reference is not None:
                daily_range = (
                    round_to_tick(reference * Decimal("0.8")),
                    round_to_tick(reference * Decimal("1.2")),
                )

    phase = (context.market_phase or "").strip().lower()
    if daily_range:
        if not first_day:
            effective_range = daily_range
        elif phase in ("opening_auction", "开盘集合竞价"):
            effective_range = (
                round_to_tick(reference * Decimal("0.7")),
                round_to_tick(reference * Decimal("1.3")),
            )
        elif venue == "SZSE" and phase in (
            "continuous", "intraday_halt", "closing_auction", "连续竞价", "临停复牌", "收盘集合竞价"
        ):
            if context.latest_price is None:
                missing.append("深交所首日当前有效申报价格基准（最近成交价）")
            else:
                last = _decimal(context.latest_price, "最近成交价")
                effective_range = (
                    round_to_tick(last * Decimal("0.9")),
                    round_to_tick(last * Decimal("1.1")),
                )
        elif venue == "SSE" and phase in ("continuous", "连续竞价"):
            if context.best_bid is None or context.best_ask is None:
                missing.append("上交所首日连续竞价盘口最优买卖价")
            else:
                bid = _decimal(context.best_bid, "最优买价")
                ask = _decimal(context.best_ask, "最优卖价")
                if bid <= 0 or ask <= 0 or ask < bid:
                    missing.append("有效的上交所首日连续竞价盘口")
                else:
                    midpoint = (bid + ask) / Decimal("2")
                    low = max(bid * Decimal("0.9"), midpoint * Decimal("0.7"))
                    high = min(ask * Decimal("1.1"), midpoint * Decimal("1.3"))
                    effective_range = (round_to_tick(low), round_to_tick(high))
        else:
            missing.append("适用的交易阶段及申报价格笼子")

    price = None
    if context.price is not None:
        try:
            price = _decimal(context.price, "申报价格")
            if price <= 0:
                blockers.append("申报价格必须大于0")
            if price != price.quantize(PRICE_TICK):
                blockers.append("可转债申报价格最小变动单位为0.001元")
            if daily_range and not (daily_range[0] <= price <= daily_range[1]):
                blockers.append(
                    f"申报价格超出当日涨跌幅范围 {daily_range[0]:.3f}～{daily_range[1]:.3f}")
            if effective_range and not (effective_range[0] <= price <= effective_range[1]):
                blockers.append(
                    f"申报价格超出当前阶段有效申报范围 {effective_range[0]:.3f}～{effective_range[1]:.3f}")
        except ValueError as exc:
            blockers.append(str(exc))
    else:
        warnings.append("未提供委托面板实际申报价，未执行价格笼子校验")

    status = "blocked" if blockers else ("review_required" if missing else "clear")
    return {
        "allowed": not blockers and not missing,
        "status": status,
        "exchange": venue,
        "first_trading_day": first_day,
        "daily_price_range": tuple(str(x) for x in daily_range) if daily_range else None,
        "effective_price_range": tuple(str(x) for x in effective_range) if effective_range else None,
        "quantity": quantity_result,
        "blockers": list(dict.fromkeys(blockers)),
        "missing_fields": list(dict.fromkeys(missing)),
        "warnings": warnings,
        "rule_version": "SSE-2025-03/SZSE-2025",
    }
