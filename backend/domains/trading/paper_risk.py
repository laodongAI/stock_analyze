"""Pure paper-entry eligibility and sizing policy.

No database, cache, broker or HTTP dependencies are permitted in this module.
The caller may inject a UTC clock value for deterministic evaluation.
"""
from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any


def _finite(value: Any, label: str, minimum: float = 0.0) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label}必须是有效数字") from exc
    if not math.isfinite(result) or result < minimum:
        raise ValueError(f"{label}必须是大于等于{minimum}的有限数字")
    return result


def evaluate_live_candidate(snapshot: dict, account: dict, policy: dict,
                            approval: dict | None = None, *, now: datetime | None = None) -> dict:
    """对单只转债做可解释的实时准入与仓位评估，不生成真实委托。"""
    if not isinstance(snapshot, dict) or not isinstance(account, dict):
        raise ValueError("行情快照和账户信息必须是对象")
    code = str(snapshot.get("code", "")).strip()
    if not code:
        raise ValueError("缺少转债代码")
    as_of = snapshot.get("as_of")
    try:
        stamp = datetime.fromisoformat(str(as_of).replace("Z", "+00:00"))
        now = now or datetime.now(timezone.utc)
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        age = max(0.0, (now - stamp.astimezone(timezone.utc)).total_seconds())
    except (TypeError, ValueError):
        raise ValueError("行情as_of必须是ISO-8601时间戳")
    max_age = _finite(policy.get("max_quote_age_seconds", 30), "最大行情年龄", 1)
    price = _finite(snapshot.get("price"), "转债价格", 0.01)
    volume = _finite(snapshot.get("volume"), "成交量")
    amount = _finite(snapshot.get("amount"), "成交额")
    try:
        premium = float(snapshot.get("premium"))
    except (TypeError, ValueError) as exc:
        raise ValueError("转股溢价率必须是有效数字") from exc
    if not math.isfinite(premium):
        raise ValueError("转股溢价率必须是有限数字")
    issue_scale = _finite(snapshot.get("remaining_scale"), "剩余规模")
    score = _finite(snapshot.get("signal_score"), "信号评分")
    if score > 1:
        raise ValueError("信号评分必须在0~1之间")
    regime = str(snapshot.get("market_regime", "unknown"))
    strategy_id = str(snapshot.get("strategy_id", ""))
    version = int(snapshot.get("strategy_version", 0))
    variant = str(snapshot.get("variant_key", ""))
    reasons = []
    if (stamp.astimezone(timezone.utc) - now).total_seconds() > 5:
        reasons.append("行情时间戳来自未来，拒绝使用")
    if age > max_age:
        reasons.append("行情数据过期")
    if regime not in ("bull", "sideways", "bear", "high_risk"):
        reasons.append("市场状态未知，禁止新开仓")
    if snapshot.get("price_anomaly"):
        reasons.append("价格异常标记")
    max_price = policy.get("max_price")
    min_price = policy.get("min_price")
    if max_price is not None and price > _finite(max_price, "最高价格", 0.01):
        reasons.append("价格超过策略上限")
    if min_price is not None and price < _finite(min_price, "最低价格", 0.01):
        reasons.append("价格低于策略下限")
    if volume < _finite(policy.get("min_volume", 1), "最低成交量"):
        reasons.append("成交量不足")
    if amount < _finite(policy.get("min_amount", 1_000_000), "最低成交额"):
        reasons.append("成交额不足")
    if premium > _finite(policy.get("max_premium", 40), "最高转股溢价率"):
        reasons.append("转股溢价率过高")
    if issue_scale < _finite(policy.get("min_remaining_scale", 0), "最低剩余规模"):
        reasons.append("剩余规模不足")
    if not approval or not approval.get("approved"):
        reasons.append("该策略版本/市场状态尚无通过样本外验证的人工批准记录")
    equity = _finite(account.get("equity"), "账户权益", 1)
    cash = _finite(account.get("available_cash"), "可用资金")
    current_exposure = _finite(account.get("exposure_ratio", 0), "当前仓位比例")
    max_exposure = _finite(policy.get("max_total_exposure", 0.5), "总仓位上限")
    max_single = _finite(policy.get("max_single_position", 0.1), "单券仓位上限")
    daily_loss = _finite(account.get("daily_loss_ratio", 0), "当日亏损比例")
    max_daily_loss = _finite(policy.get("max_daily_loss", 0.03), "当日亏损上限")
    if current_exposure >= max_exposure:
        reasons.append("账户总仓位已达上限")
    if daily_loss >= max_daily_loss:
        reasons.append("账户触发当日亏损保护")
    regime_scale = {"bull": 1.0, "sideways": 0.65, "bear": 0.35, "high_risk": 0.0}.get(regime, 0.0)
    score_scale = min(1.0, max(0.0, score))
    remaining_capacity = max(0.0, max_exposure - current_exposure) * equity
    target_amount = min(equity * max_single * regime_scale * score_scale,
                        remaining_capacity, cash)
    quantity = int(target_amount // (price * 10)) * 10
    if quantity <= 0:
        reasons.append("风险预算或可用资金不足以买入最小单位")
    allowed = not reasons
    return {
        "allowed": allowed, "code": code, "as_of": as_of, "quote_age_seconds": round(age, 2),
        "strategy_id": strategy_id, "strategy_version": version, "variant_key": variant,
        "market_regime": regime, "signal_score": score,
        "risk_budget": round(target_amount, 2), "quantity": quantity if allowed else 0,
        "estimated_amount": round(quantity * price, 2) if allowed else 0.0,
        "reasons": reasons,
        "checks": {"quote_fresh": age <= max_age, "volume": volume,
                   "amount": amount, "premium": premium, "remaining_scale": issue_scale,
                   "price_anomaly": bool(snapshot.get("price_anomaly")),
                   "approval": bool(approval and approval.get("approved"))},
        "paper_only": True,
    }


__all__ = ["evaluate_live_candidate"]
