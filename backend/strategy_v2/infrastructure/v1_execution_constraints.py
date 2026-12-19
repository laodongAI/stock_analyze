"""Versioned convertible-bond trading status and daily price-limit constraints."""
from __future__ import annotations

from infrastructure.persistence.sqlite import connect_sqlite

from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP
import json
import math
import sqlite3
from pathlib import Path
from typing import Any, Mapping
from zoneinfo import ZoneInfo


EXCHANGE_TZ = ZoneInfo("Asia/Shanghai")
_NORMAL_STATUS = {"交易中", "正常", "交易"}
_SUSPENDED_STATUS = {"停牌", "暂停交易", "停牌中"}
_CONTINUOUS_PHASES = {"连续竞价", "连续匹配"}
_RULE_EFFECTIVE_DATE = "2022-08-01"


def continuous_status(status, phase):
    return (str(status or "").strip() in _NORMAL_STATUS
            and str(phase or "").strip() in _CONTINUOUS_PHASES)


def previous_close(db, code, day):
    """Reject invalid references and gaps demonstrated by other bond sessions."""
    previous = db.execute("""SELECT date,close FROM daily_bar
        WHERE asset='bond' AND code=? AND date<? ORDER BY date DESC LIMIT 1""",
        (str(code), day.isoformat())).fetchone()
    if (previous is None or not isinstance(previous["close"], (int, float))
            or not math.isfinite(previous["close"]) or previous["close"] <= 0):
        return None
    try:
        reference_day = date.fromisoformat(previous["date"])
    except (ValueError, TypeError):
        return None
    if reference_day >= day:
        return None
    if (day - reference_day).days > 1 and db.execute(
        "SELECT 1 FROM daily_bar WHERE asset='bond' AND date>? AND date<? LIMIT 1",
        (previous["date"], day.isoformat()),
    ).fetchone():
        return None
    return reference_day, float(previous["close"])


@dataclass(frozen=True, slots=True)
class ExecutionConstraints:
    is_suspended: bool
    status_trusted: bool
    limit_up: float | None
    limit_down: float | None
    limits_trusted: bool
    reason: str
    rule_version: str = "cn-convertible-price-limit-2022-v1"


class V1ExecutionConstraintProvider:
    """Requires as-of profile, tick status and an unadjusted previous-close reference."""

    def __init__(self, database_path: str = "data_cache/store.db",
                 *, max_tick_age_seconds: int | float = 120) -> None:
        if (
            not isinstance(max_tick_age_seconds, (int, float))
            or isinstance(max_tick_age_seconds, bool)
            or not math.isfinite(float(max_tick_age_seconds))
            or max_tick_age_seconds < 0
        ):
            raise ValueError("max_tick_age_seconds must be a finite non-negative number")
        self.database_path = str(Path(database_path).expanduser().resolve())
        self.max_tick_age_seconds = float(max_tick_age_seconds)

    def _connect(self) -> sqlite3.Connection:
        if not Path(self.database_path).is_file():
            raise FileNotFoundError(self.database_path)
        return connect_sqlite(Path(self.database_path).as_uri() + "?mode=ro",
                               uri=True, timeout=10, query_only=True)

    @staticmethod
    def _price(value: float) -> float:
        return float(Decimal(str(value)).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP))

    def for_timestamp(self, *, code: str, timestamp: datetime) -> ExecutionConstraints:
        if timestamp.tzinfo is None:
            raise ValueError("timestamp must be timezone-aware")
        local = timestamp.astimezone(EXCHANGE_TZ)
        with closing(self._connect()) as db:
            try:
                tick_rows = db.execute("""SELECT ts,trading_status,market_phase FROM market_tick
                    WHERE code=? AND substr(ts,1,10)<=? ORDER BY ts DESC LIMIT 10000""", (str(code), local.date().isoformat())).fetchall()
                profile_rows = db.execute("""SELECT profile_json,observed_at FROM bond_profile_history
                    WHERE code=? AND substr(observed_at,1,10)<=? ORDER BY observed_at DESC,id DESC LIMIT 1000""",
                    (str(code), local.date().isoformat())).fetchall()
            except sqlite3.OperationalError as exc:
                if "no such table" not in str(exc).lower():
                    raise
                return ExecutionConstraints(False, False, None, None, False,
                                            "缺少市场状态或历史债券档案表")
            def parse_local(value: str) -> datetime:
                parsed = datetime.fromisoformat(str(value))
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=EXCHANGE_TZ)
                return parsed.astimezone(EXCHANGE_TZ)
            tick = max((row for row in tick_rows if parse_local(row["ts"]) <= local),
                       key=lambda row: parse_local(row["ts"]), default=None)
            profile_row = max((row for row in profile_rows
                               if parse_local(row["observed_at"]) <= local),
                              key=lambda row: parse_local(row["observed_at"]), default=None)
            if tick is None or profile_row is None:
                return ExecutionConstraints(False, False, None, None, False,
                                            "缺少 as-of 行情状态或债券档案")
            tick_time = datetime.fromisoformat(str(tick["ts"]))
            if tick_time.tzinfo is None:
                tick_time = tick_time.replace(tzinfo=EXCHANGE_TZ)
            age = (local - tick_time.astimezone(EXCHANGE_TZ)).total_seconds()
            if age < 0 or age > self.max_tick_age_seconds:
                return ExecutionConstraints(False, False, None, None, False,
                                            "行情状态过期")
            status = str(tick["trading_status"] or "").strip()
            phase = str(tick["market_phase"] or "").strip()
            if status in _SUSPENDED_STATUS:
                return ExecutionConstraints(True, True, None, None, False, "标的停牌")
            if not continuous_status(status, phase):
                return ExecutionConstraints(False, False, None, None, False,
                                            f"交易状态或市场阶段未识别: {status}/{phase}")
            try:
                profile = json.loads(profile_row["profile_json"])
            except (TypeError, json.JSONDecodeError) as exc:
                raise ValueError("历史债券档案 profile_json 无法解析") from exc
            if not isinstance(profile, Mapping):
                raise ValueError("历史债券档案 profile_json 必须是对象")
            listing_date = str(profile.get("listing_date") or profile.get("list_date") or "")[:10]
            issue_price = profile.get("issue_price") or profile.get("issuePrice")
            try:
                listed = date.fromisoformat(listing_date)
            except ValueError:
                return ExecutionConstraints(False, True, None, None, False, "上市日期不可验证")
            if local.date().isoformat() < _RULE_EFFECTIVE_DATE or listed > local.date():
                return ExecutionConstraints(False, True, None, None, False,
                                            "规则生效日期或上市日期不可验证")
            if local.date() == listed:
                if (not isinstance(issue_price, (int, float)) or isinstance(issue_price, bool)
                        or not math.isfinite(issue_price) or issue_price <= 0):
                    return ExecutionConstraints(False, True, None, None, False, "上市首日发行价缺失")
                reference = float(issue_price)
                upper, lower = reference * 1.573, reference * 0.567
                # Daily limits alone are insufficient on listing day: the dynamic
                # declaration price cage and intraday suspension/resumption rules
                # also apply. Keep actual fills blocked until those are modeled.
                return ExecutionConstraints(False, True, self._price(upper), self._price(lower),
                    False, "上市首日动态申报价格范围和临停机制尚未完整建模")
            else:
                # Coupon/ex-interest events require the exchange-provided reference price;
                # V1 daily_bar does not persist that reference, so block on such dates.
                try:
                    event_rows = db.execute("""SELECT event_type,effective_date,announced_date,observed_at
                        FROM bond_profile_event_history WHERE code=? AND substr(observed_at,1,10)<=?
                        AND (event_type LIKE '%付息%' OR event_type LIKE '%除息%')
                        ORDER BY observed_at DESC,id DESC LIMIT 1000""",
                        (str(code), local.date().isoformat())).fetchall()
                except sqlite3.OperationalError as exc:
                    if "no such table" not in str(exc).lower():
                        raise
                    return ExecutionConstraints(False, True, None, None, False,
                                                "缺少付息/除息事件历史，无法确认价格参考价")
                ex_event = any(
                    parse_local(row["observed_at"]) <= local
                    and (str(row["effective_date"] or "")[:10] == local.date().isoformat()
                         or str(row["announced_date"] or "")[:10] == local.date().isoformat())
                    for row in event_rows
                )
                if ex_event:
                    return ExecutionConstraints(False, True, None, None, False,
                                                "除息/付息日缺少交易所除息参考价")
                previous = previous_close(db, code, local.date())
                if previous is None or previous[0] < listed:
                    return ExecutionConstraints(False, True, None, None, False, "缺少上一交易日收盘参考价或日期无效")
                reference = previous[1]
                upper, lower = reference * 1.2, reference * 0.8
            return ExecutionConstraints(
                False, True, self._price(upper), self._price(lower), True,
                "已验证连续竞价状态和可转债日涨跌幅限制",
            )
