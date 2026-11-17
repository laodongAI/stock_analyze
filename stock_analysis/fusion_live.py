# -*- coding: utf-8 -*-
"""融合策略实时决策与模拟交易账本。

本模块不连接真实券商、不发真实委托。实时评估只接受带时间戳的行情快照，
并执行数据新鲜度、市场状态、策略版本、流动性和账户风险闸门。
"""
from __future__ import annotations

import json
import math
import sqlite3
import uuid
from datetime import datetime, timezone
from typing import Any

from . import store

SCHEMA = """
CREATE TABLE IF NOT EXISTS fusion_paper_event (
  event_id TEXT PRIMARY KEY, event_type TEXT NOT NULL, code TEXT NOT NULL,
  strategy_id TEXT NOT NULL, strategy_version INTEGER NOT NULL,
  occurred_at TEXT NOT NULL, market_regime TEXT NOT NULL,
  signal_score REAL, price REAL, quantity INTEGER, amount REAL,
  pnl REAL, reason TEXT, payload_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_fusion_paper_code_time
  ON fusion_paper_event(code, occurred_at);
CREATE INDEX IF NOT EXISTS idx_fusion_paper_type_time
  ON fusion_paper_event(event_type, occurred_at);
CREATE TABLE IF NOT EXISTS fusion_live_approval (
  strategy_id TEXT NOT NULL, strategy_version INTEGER NOT NULL,
  regime TEXT NOT NULL, variant_key TEXT NOT NULL,
  risk_profile TEXT NOT NULL, evidence_json TEXT NOT NULL,
  approved INTEGER NOT NULL DEFAULT 0, updated_at TEXT NOT NULL,
  PRIMARY KEY(strategy_id, strategy_version, regime)
);
"""


def ensure_schema() -> None:
    store.connect().executescript(SCHEMA)


def _finite(value: Any, label: str, minimum: float = 0.0) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label}必须是有效数字") from exc
    if not math.isfinite(result) or result < minimum:
        raise ValueError(f"{label}必须是大于等于{minimum}的有限数字")
    return result


def evaluate_live_candidate(snapshot: dict, account: dict, policy: dict,
                            approval: dict | None = None) -> dict:
    """对单只转债做可解释的实时准入与仓位评估，不生成真实委托。"""
    if not isinstance(snapshot, dict) or not isinstance(account, dict):
        raise ValueError("行情快照和账户信息必须是对象")
    code = str(snapshot.get("code", "")).strip()
    if not code:
        raise ValueError("缺少转债代码")
    as_of = pd_ts = snapshot.get("as_of")
    try:
        stamp = datetime.fromisoformat(str(as_of).replace("Z", "+00:00"))
        now = datetime.now(timezone.utc)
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


def record_paper_event(event: dict) -> dict:
    """追加模拟交易事件，原始信号/成交/退出不可覆盖。"""
    ensure_schema()
    required = ("event_type", "code", "strategy_id", "strategy_version", "occurred_at", "market_regime")
    missing = [key for key in required if event.get(key) is None]
    if missing:
        raise ValueError("缺少事件字段：" + ",".join(missing))
    event_type = str(event["event_type"])
    if event_type not in ("signal", "entry", "exit", "risk_reject"):
        raise ValueError("event_type仅支持signal/entry/exit/risk_reject")
    event_id = str(event.get("event_id") or uuid.uuid4())
    values = (
        event_id, event_type, str(event["code"]), str(event["strategy_id"]),
        int(event["strategy_version"]), str(event["occurred_at"]),
        str(event["market_regime"]), event.get("signal_score"), event.get("price"),
        event.get("quantity"), event.get("amount"), event.get("pnl"),
        str(event.get("reason", "")), json.dumps(event, ensure_ascii=False, default=str),
    )
    conn = store.connect()
    conn.execute("""INSERT INTO fusion_paper_event
      (event_id,event_type,code,strategy_id,strategy_version,occurred_at,market_regime,
       signal_score,price,quantity,amount,pnl,reason,payload_json)
      VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", values)
    conn.commit()
    return {"event_id": event_id, "event_type": event_type, "persisted": True}


def paper_summary(strategy_id: str | None = None) -> dict:
    ensure_schema()
    conn = store.connect()
    where, args = (" WHERE strategy_id=?", [strategy_id]) if strategy_id else ("", [])
    rows = conn.execute(
        "SELECT event_type, COUNT(*), COALESCE(SUM(pnl),0) FROM fusion_paper_event"
        + where + " GROUP BY event_type", args).fetchall()
    events = conn.execute(
        "SELECT event_type,code,occurred_at,market_regime,signal_score,price,quantity,amount,pnl,reason "
        "FROM fusion_paper_event" + where + " ORDER BY occurred_at DESC LIMIT 500", args).fetchall()
    return {"counts": {r[0]: r[1] for r in rows}, "pnl_by_event": {r[0]: round(r[2], 4) for r in rows},
            "events": [dict(zip(("event_type","code","occurred_at","market_regime","signal_score",
                                "price","quantity","amount","pnl","reason"), row)) for row in events]}


def approve_live_variant(strategy_id: str, version: int, regime: str, variant_key: str,
                         risk_profile: str, evidence: dict, approved: bool) -> dict:
    """保存人工批准状态；不因回测收益自动批准。"""
    ensure_schema()
    if regime not in ("bull", "sideways", "bear", "high_risk"):
        raise ValueError("不支持的市场状态")
    if not strategy_id or version < 1 or not variant_key or not risk_profile:
        raise ValueError("策略版本、规律组合和风险画像不能为空")
    now = datetime.now(timezone.utc).isoformat()
    store.connect().execute("""INSERT INTO fusion_live_approval
      (strategy_id,strategy_version,regime,variant_key,risk_profile,evidence_json,approved,updated_at)
      VALUES (?,?,?,?,?,?,?,?)
      ON CONFLICT(strategy_id,strategy_version,regime) DO UPDATE SET
      variant_key=excluded.variant_key,risk_profile=excluded.risk_profile,
      evidence_json=excluded.evidence_json,approved=excluded.approved,updated_at=excluded.updated_at""",
      (strategy_id, version, regime, variant_key, risk_profile,
       json.dumps(evidence, ensure_ascii=False, default=str), int(bool(approved)), now))
    store.connect().commit()
    return {"strategy_id": strategy_id, "version": version, "regime": regime,
            "variant_key": variant_key, "risk_profile": risk_profile,
            "approved": bool(approved), "updated_at": now}
