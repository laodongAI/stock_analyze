# -*- coding: utf-8 -*-
"""实时模拟与历史回归共用的Bar可执行性和成交计算。"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd

from domains.market.volume_provenance import validate_minute_volume_metadata

EXCHANGE_TZ = ZoneInfo("Asia/Shanghai")


def _utc(value: Any) -> datetime:
    stamp = pd.Timestamp(value)
    if stamp.tzinfo is None:
        stamp = stamp.tz_localize(EXCHANGE_TZ)
    return stamp.tz_convert("UTC").to_pydatetime()


def _exchange(value: Any) -> datetime:
    return _utc(value).astimezone(EXCHANGE_TZ)


def validate_next_completed_bar(bar_at: Any, signal_at: Any, now: Any,
                                period_minutes: int = 1) -> dict:
    """Bar必须晚于信号且已经完整结束，杜绝同Bar成交和未来数据。"""
    bar_ts, signal_ts, now_ts = _utc(bar_at), _utc(signal_at), _utc(now)
    if bar_ts <= signal_ts:
        return {"eligible": False, "reason": "成交Bar不晚于信号时间"}
    if bar_ts + timedelta(minutes=int(period_minutes)) > now_ts:
        return {"eligible": False, "reason": "成交Bar尚未完成"}
    local = bar_ts.astimezone(EXCHANGE_TZ)
    minute = local.hour * 60 + local.minute
    period_end = minute + int(period_minutes)
    in_session = ((570 <= minute and period_end <= 690)
                  or (780 <= minute and period_end <= 900))
    if not in_session:
        return {"eligible": False, "reason": "Bar不在连续交易时段"}
    return {"eligible": True, "bar_at": bar_ts.isoformat(),
            "exchange_time": local.isoformat()}


def validate_bond_price_band(bar: Any, bar_at: Any, previous_close: float | None,
                             listing_date: Any, status: str | None) -> dict:
    """校验在市状态、上市首日和可转债常规±20%价格边界。"""
    if not listing_date or str(status or "") != "active":
        return {"eligible": False, "reason": "转债上市日期或在市状态缺失"}
    local_day = _exchange(bar_at).date()
    try:
        listed = pd.Timestamp(str(listing_date)[:10]).date()
    except (TypeError, ValueError):
        return {"eligible": False, "reason": "转债上市日期无效"}
    if listed == local_day:
        return {"eligible": False, "reason": "上市首日价格笼子/临停需盘口与交易所状态数据，当前保守拒绝"}
    if previous_close is None or not pd.notna(previous_close) or float(previous_close) <= 0:
        return {"eligible": False, "reason": "缺少有效上一交易日收盘价"}
    try:
        open_price, high_price, low_price = (
            float(bar["open"]), float(bar["high"]), float(bar["low"])
        )
    except (KeyError, TypeError, ValueError):
        return {"eligible": False, "reason": "Bar OHLC字段无效"}
    upper, lower, tick = round(float(previous_close) * 1.2 + 1e-9, 3), round(
        float(previous_close) * 0.8 + 1e-9, 3), 0.001
    if (open_price >= upper - tick / 2 or open_price <= lower + tick / 2
            or high_price > upper + tick or low_price < lower - tick):
        return {"eligible": False, "reason": "触及或越过涨跌幅价格边界，保守不模拟排队成交"}
    return {"eligible": True, "upper_limit": upper, "lower_limit": lower}


def calculate_bar_fill(bar: Any, remaining_quantity: int, *,
                        side: str = "BUY", max_participation: float = 0.05,
                        commission: float = 0.0005, min_commission: float = 5.0,
                        slippage: float = 0.001, lot_size: int = 10,
                        expected_period: str = "1") -> dict:
    """按可信单Bar成交量参与率、最小交易单位、滑点和最低手续费计算成交。"""
    metadata = {
        "volume_source": bar.get("volume_source"),
        "volume_unit": bar.get("volume_unit"),
        "volume_mode": bar.get("volume_mode"),
        "volume_period": bar.get("volume_period"),
    }
    volume_check = validate_minute_volume_metadata(metadata, expected_period)
    if not volume_check["trusted"]:
        return {"eligible": False, "reason": "成交量口径不可信：" + str(volume_check["reason"])}
    try:
        volume = float(bar["volume"])
        open_price = float(bar["open"])
        high_price = float(bar["high"])
        low_price = float(bar["low"])
    except (KeyError, TypeError, ValueError):
        return {"eligible": False, "reason": "Bar成交量或OHLC字段缺失"}
    if (not all(pd.notna(value) for value in (volume, open_price, high_price, low_price))
            or volume <= 0 or open_price <= 0 or high_price < low_price):
        return {"eligible": False, "reason": "Bar无有效成交量或OHLC数据"}
    if not 0 < float(max_participation) <= 1:
        return {"eligible": False, "reason": "最大成交参与率必须在0至1之间"}
    if int(remaining_quantity) <= 0 or int(lot_size) <= 0:
        return {"eligible": False, "reason": "剩余委托数量或最小交易单位无效"}
    quantity = min(int(remaining_quantity),
                   int(volume * float(max_participation)) * int(lot_size))
    quantity = quantity // int(lot_size) * int(lot_size)
    if quantity < int(lot_size):
        return {"eligible": False, "reason": "参与率限制后不足1手"}
    normalized_side = str(side).upper()
    if normalized_side not in ("BUY", "SELL"):
        return {"eligible": False, "reason": "委托方向无效"}
    effective_price = open_price * (
        1 - float(slippage) if normalized_side == "SELL" else 1 + float(slippage)
    )
    fee = max(float(min_commission),
              effective_price * quantity * float(commission))
    return {
        "eligible": True, "quantity": quantity, "price": effective_price,
        "reference_price": open_price, "fee": fee, "slippage": float(slippage),
        "bar_volume": volume, "volume_metadata": volume_check,
    }



def calculate_risk_limited_target_quantity(
    requested_target_quantity: int, current_quantity: int, price: float,
    equity: float, market_value: float, stop_loss_pct: float,
    daily_realized_pnl: float, initial_cash: float, *,
    max_single_position_ratio: float = 0.2,
    max_total_exposure: float = 0.5,
    max_daily_loss_ratio: float = 0.03,
    max_trade_risk_ratio: float = 0.02,
    lot_size: int = 10,
    available_cash: float | None = None,
    reserved_exposure: float = 0.0,
) -> dict:
    """实时与历史共用的仓位预算：单券/总暴露/日亏损/单笔止损风险。"""
    values = (price, equity, market_value, stop_loss_pct, initial_cash,
              max_single_position_ratio, max_total_exposure,
              max_daily_loss_ratio, max_trade_risk_ratio)
    if not all(pd.notna(value) for value in values):
        return {"allowed": False, "target_quantity": int(current_quantity),
                "reason": "风险预算输入包含缺失值"}
    price, equity, market_value = float(price), float(equity), float(market_value)
    stop, initial_cash = float(stop_loss_pct), float(initial_cash)
    if 1 < stop <= 50:
        stop /= 100.0
    if price <= 0 or equity <= 0 or initial_cash <= 0 or not 0 < stop <= 0.5:
        return {"allowed": False, "target_quantity": int(current_quantity),
                "reason": "价格、权益、资金或止损比例无效"}
    if (not 0 < max_single_position_ratio <= 1
            or not 0 < max_total_exposure <= 1
            or not 0 < max_daily_loss_ratio <= 0.1
            or not 0 < max_trade_risk_ratio <= 0.02
            or max_single_position_ratio > max_total_exposure):
        return {"allowed": False, "target_quantity": int(current_quantity),
                "reason": "风险比例参数超出允许范围"}
    daily_loss_ratio = min(0.0, float(daily_realized_pnl)) / initial_cash
    if daily_loss_ratio <= -float(max_daily_loss_ratio):
        return {"allowed": False, "target_quantity": int(current_quantity),
                "reason": f"当日已实现亏损达到账户资金{abs(daily_loss_ratio)*100:.2f}%，触发日亏损保护",
                "daily_loss_ratio": daily_loss_ratio}
    reserved_exposure = float(reserved_exposure)
    if not pd.notna(reserved_exposure) or reserved_exposure < 0:
        return {"allowed": False, "target_quantity": int(current_quantity),
                "reason": "待成交委托预留暴露无效"}
    total_capacity = max(0.0, equity * float(max_total_exposure)
                         - market_value - reserved_exposure)
    max_total_target = int(
        (int(current_quantity) + total_capacity / price) // lot_size
    ) * lot_size
    max_single_target = int(
        (equity * float(max_single_position_ratio) / price) // lot_size
    ) * lot_size
    max_risk_target = int(
        (equity * float(max_trade_risk_ratio) / (price * stop)) // lot_size
    ) * lot_size
    cash_available = (equity - market_value - reserved_exposure
                      if available_cash is None else float(available_cash))
    if not pd.notna(cash_available) or cash_available < 0:
        return {"allowed": False, "target_quantity": int(current_quantity),
                "reason": "可用资金无效"}
    max_cash_target = int(current_quantity) + int(cash_available / price // lot_size) * lot_size
    allowed_target = min(int(requested_target_quantity), max_total_target,
                         max_single_target, max_risk_target, max_cash_target)
    if allowed_target <= int(current_quantity):
        return {"allowed": False, "target_quantity": int(current_quantity),
                "reason": "单券仓位、总仓位或单笔2%风险预算已达到上限",
                "daily_loss_ratio": daily_loss_ratio,
                "max_total_target": max_total_target,
                "max_single_target": max_single_target,
                "max_risk_target": max_risk_target,
                "max_cash_target": max_cash_target}
    return {
        "allowed": True, "target_quantity": allowed_target,
        "reason": "账户风险预算校验通过",
        "daily_loss_ratio": daily_loss_ratio,
        "max_total_target": max_total_target,
        "max_single_target": max_single_target,
        "max_risk_target": max_risk_target,
        "max_cash_target": max_cash_target,
    }
