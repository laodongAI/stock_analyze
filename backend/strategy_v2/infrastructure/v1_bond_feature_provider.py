"""Point-in-time bond fundamentals/status feature provider over V1 history tables."""
from __future__ import annotations

from infrastructure.persistence.sqlite import connect_sqlite
from domains.market.bond_event_dates import split_historical_events

from contextlib import closing
from datetime import date, datetime, timezone
from collections.abc import Callable
import hashlib
import json
import math
import sqlite3
from typing import Any, Mapping
from zoneinfo import ZoneInfo


from backend.strategy_v2.domain.redemption_event_features import build_redemption_event_features

EXCHANGE_TZ = ZoneInfo("Asia/Shanghai")
_NORMAL_STATUS = {"交易中", "正常", "交易"}
_SUSPENDED_STATUS = {"停牌", "暂停交易", "停牌中"}
_REDEEM_RISK_STATUS = {"强赎", "已触发", "实施", "待赎回", "triggered", "announced", "in_progress"}
_REDEEM_SAFE_STATUS = {"未触发", "已撤销", "终止", "cancelled", "none", "no_event"}


class V1BondFeatureProvider:
    """Reads only observed historical profile/event/tick records; no current-state backfill."""

    def __init__(self, database_path: str = "data_cache/store.db",
                 *, max_tick_age_seconds: int = 120,
                 is_trading_day: Callable[[date], bool] | None = None,
                 trading_calendar_version: str | None = None) -> None:
        if (
            not isinstance(max_tick_age_seconds, (int, float))
            or isinstance(max_tick_age_seconds, bool)
            or not math.isfinite(float(max_tick_age_seconds))
            or max_tick_age_seconds < 0
        ):
            raise ValueError("max_tick_age_seconds must be a finite non-negative number")
        if trading_calendar_version is not None and (
            not isinstance(trading_calendar_version, str) or not trading_calendar_version.strip()
        ):
            raise ValueError("trading_calendar_version must be a non-empty string")
        self.database_path = database_path
        self.is_trading_day = is_trading_day if trading_calendar_version else None
        self.trading_calendar_version = trading_calendar_version
        self.max_tick_age_seconds = float(max_tick_age_seconds)

    @staticmethod
    def _tick_number(value: Any, field: str, *, positive: bool = False,
                     non_negative: bool = False) -> float | None:
        if value is None:
            return None
        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError(f"历史行情 Tick 字段 {field} 不是数值") from exc
        if not math.isfinite(number):
            raise ValueError(f"历史行情 Tick 字段 {field} 不是有限数值")
        if positive and number <= 0:
            raise ValueError(f"历史行情 Tick 字段 {field} 必须为正数")
        if non_negative and number < 0:
            raise ValueError(f"历史行情 Tick 字段 {field} 不能为负数")
        return number

    def _connect(self) -> sqlite3.Connection:
        from pathlib import Path
        path = Path(self.database_path).expanduser().resolve()
        if not path.is_file():
            raise FileNotFoundError(f"V1 market database not found: {path}")
        return connect_sqlite(path.as_uri() + "?mode=ro", uri=True, timeout=10, query_only=True)

    @staticmethod
    def _local(value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("as_of must be timezone-aware")
        return value.astimezone(EXCHANGE_TZ)

    def build(self, *, code: str, as_of: datetime, bar_timestamp: datetime,
              timeframe: str, indicator_features: Mapping[str, Any],
              indicator_metadata: Mapping[str, Any]) -> dict[str, Any]:
        as_of_local = self._local(as_of)
        bar_local = self._local(bar_timestamp)
        if bar_local > as_of_local:
            raise ValueError("bar_timestamp cannot exceed as_of")
        profile: dict[str, Any] = {}
        profile_revision = ""
        event_rows: list[dict] = []
        tick = None
        with closing(self._connect()) as db:
            def parse_local(value: str) -> datetime:
                parsed = datetime.fromisoformat(str(value))
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=EXCHANGE_TZ)
                return parsed.astimezone(EXCHANGE_TZ)
            profile_rows = db.execute("""SELECT observed_at,profile_json,fingerprint
                FROM bond_profile_history WHERE code=? AND substr(observed_at,1,10)<=?
                ORDER BY observed_at DESC,id DESC LIMIT 1000""",
                (str(code), as_of_local.date().isoformat())).fetchall()
            row = max((item for item in profile_rows
                       if parse_local(item["observed_at"]) <= as_of_local),
                      key=lambda item: parse_local(item["observed_at"]), default=None)
            if row:
                decoded = json.loads(row["profile_json"])
                if not isinstance(decoded, Mapping):
                    raise ValueError("历史债券档案 JSON 结构必须是对象")
                profile = dict(decoded)
                profile_revision = str(row["fingerprint"])

            all_events = db.execute("""SELECT id,event_type,event_status,announced_date,
                effective_date,last_trade_date,redemption_date,observed_at,source,raw_json
                FROM bond_profile_event_history WHERE code=? AND substr(observed_at,1,10)<=?
                AND (LOWER(TRIM(event_type)) IN
                     ('call','redemption','forced_redemption','redeem','put','resale','sellback')
                     OR event_type LIKE '%赎%' OR LOWER(event_type) LIKE '%redem%' OR LOWER(event_type) LIKE '%redeem%'
                     OR event_type LIKE '%回售%' OR LOWER(event_type) LIKE '%resale%' OR LOWER(event_type) LIKE '%sellback%')
                ORDER BY observed_at DESC,id DESC LIMIT 1000""",
                (str(code), as_of_local.date().isoformat())).fetchall()
            event_rows = split_historical_events([
                dict(item) for item in all_events if parse_local(item["observed_at"]) <= as_of_local
            ])
            event_rows.sort(key=lambda item: parse_local(item["observed_at"]), reverse=True)

            tick_rows = db.execute("""SELECT ts,price,amount,premium,convert_value,stock_code,stock_price,
                stock_chg,trading_status,market_phase,best_bid,best_ask
                FROM market_tick WHERE code=? AND substr(ts,1,10)<=? ORDER BY ts DESC LIMIT 10000""",
                (str(code), as_of_local.date().isoformat())).fetchall()
            tick = max((item for item in tick_rows if parse_local(item["ts"]) <= as_of_local),
                       key=lambda item: parse_local(item["ts"]), default=None)

        features = dict(indicator_features)
        feature_validity = dict(indicator_metadata.get("feature_validity", {}))
        feature_units = dict(indicator_metadata.get("feature_units", {}))
        profile_ok = bool(profile)
        rating = profile.get("rating") or profile.get("bond_rating")
        expire_date = profile.get("expire_date") or profile.get("expireDate")
        if rating:
            features["bond_rating"] = str(rating)
            feature_validity["bond_rating"] = True
            feature_units["bond_rating"] = "grade"
        else:
            features["bond_rating"] = None
            feature_validity["bond_rating"] = False
        if expire_date:
            try:
                expiry = datetime.fromisoformat(str(expire_date)[:10]).replace(tzinfo=EXCHANGE_TZ)
                features["remaining_years"] = (expiry - as_of_local).total_seconds() / (365.25 * 86400)
                feature_validity["remaining_years"] = True
                feature_units["remaining_years"] = "year"
                features["days_to_maturity_calendar"] = (expiry.date() - as_of_local.date()).days
                feature_validity["days_to_maturity_calendar"] = True
                feature_units["days_to_maturity_calendar"] = "calendar_day"
            except ValueError:
                features["remaining_years"] = None
                feature_validity["remaining_years"] = False
                features["days_to_maturity_calendar"] = None
                feature_validity["days_to_maturity_calendar"] = False
        else:
            features["remaining_years"] = None
            feature_validity["remaining_years"] = False
            features["days_to_maturity_calendar"] = None
            feature_validity["days_to_maturity_calendar"] = False

        redeem_rows = [row for row in event_rows
                       if str(row["event_type"] or "").strip().casefold()
                       in {"call", "redemption", "forced_redemption", "redeem"}
                       or "赎" in str(row["event_type"] or "")
                       or "redem" in str(row["event_type"] or "").casefold()
                       or "redeem" in str(row["event_type"] or "").casefold()]
        resale_rows = [row for row in event_rows
                       if str(row["event_type"] or "").strip().casefold()
                       in {"put", "resale", "sellback"}
                       or "回售" in str(row["event_type"] or "")
                       or "resale" in str(row["event_type"] or "").casefold()
                       or "sellback" in str(row["event_type"] or "").casefold()]
        latest_event = redeem_rows[0] if redeem_rows else None
        latest_resale_event = resale_rows[0] if resale_rows else None
        if latest_event is not None:
            status = str(latest_event["event_status"] or "").strip()
            normalized = status.casefold()
            # Status values are categorical, not free-text fragments. Unknown
            # aliases remain UNKNOWN and cannot be treated as a safe state.
            if normalized in _REDEEM_SAFE_STATUS:
                features["is_redeem_risk"] = False
                feature_validity["is_redeem_risk"] = True
            elif normalized in _REDEEM_RISK_STATUS:
                features["is_redeem_risk"] = True
                feature_validity["is_redeem_risk"] = True
            else:
                features["is_redeem_risk"] = None
                feature_validity["is_redeem_risk"] = False
        else:
            features["is_redeem_risk"] = None
            feature_validity["is_redeem_risk"] = False
        event_features = build_redemption_event_features(
            latest_event, as_of_local.date(), is_trading_day=self.is_trading_day,
        )
        for key, value in event_features["values"].items():
            features[key] = value
            feature_validity[key] = event_features["validity"][key]
            feature_units[key] = "calendar_day" if key.endswith("_calendar") else "trading_day"
        features["redeem_event_stage"] = event_features["stage"]
        feature_validity["redeem_event_stage"] = event_features["stage_valid"]
        feature_units["redeem_event_stage"] = "event_stage"
        resale_status = (
            str(latest_resale_event["event_status"] or "").strip().casefold()
            if latest_resale_event is not None else ""
        )
        feature_units["is_resale_active"] = "boolean"
        feature_units["resale_event_stage"] = "event_stage"
        if (latest_resale_event is not None and resale_status == "sellback_window"
                and latest_resale_event.get("effective_date") and latest_resale_event.get("sellback_end")):
            day = as_of_local.date().isoformat()
            first = latest_resale_event["effective_date"]
            last = latest_resale_event["sellback_end"]
            if first <= day <= last:
                resale_status = "sellback_active"
        if latest_resale_event is not None and resale_status in {
            "sellback_active", "resale_active", "回售中", "实施回售"
        }:
            features["is_resale_active"] = True
            feature_validity["is_resale_active"] = True
            features["resale_event_stage"] = "active"
            feature_validity["resale_event_stage"] = True
        else:
            features["is_resale_active"] = None
            feature_validity["is_resale_active"] = False
            features["resale_event_stage"] = "unknown"
            feature_validity["resale_event_stage"] = False

        tick_fresh = False
        if tick:
            tick_time = datetime.fromisoformat(str(tick["ts"]))
            if tick_time.tzinfo is None:
                tick_time = tick_time.replace(tzinfo=EXCHANGE_TZ)
            age = (as_of_local - tick_time.astimezone(EXCHANGE_TZ)).total_seconds()
            tick_fresh = 0 <= age <= self.max_tick_age_seconds
            status = str(tick["trading_status"] or "").strip()
            if status in _NORMAL_STATUS:
                features["is_suspended"] = False
                feature_validity["is_suspended"] = True
            elif status in _SUSPENDED_STATUS:
                features["is_suspended"] = True
                feature_validity["is_suspended"] = True
            else:
                features["is_suspended"] = None
                feature_validity["is_suspended"] = False
            amount = self._tick_number(tick["amount"], "amount", non_negative=True)
            bond_price = self._tick_number(tick["price"], "price", positive=True)
            premium = self._tick_number(tick["premium"], "premium")
            conversion_value = self._tick_number(tick["convert_value"], "convert_value")
            if conversion_value is not None and conversion_value <= 0:
                conversion_value = None
            stock_price = self._tick_number(tick["stock_price"], "stock_price", positive=True)
            stock_chg = self._tick_number(tick["stock_chg"], "stock_chg")
            best_bid = self._tick_number(tick["best_bid"], "best_bid")
            best_ask = self._tick_number(tick["best_ask"], "best_ask")
            if (best_bid is not None and best_ask is not None
                    and best_bid > 0 and best_ask > 0 and best_ask >= best_bid):
                midpoint = (best_ask + best_bid) / 2.0
                features["bid_ask_spread_bps"] = (best_ask - best_bid) / midpoint * 10000.0
                feature_validity["bid_ask_spread_bps"] = True
            else:
                features["bid_ask_spread_bps"] = None
                feature_validity["bid_ask_spread_bps"] = False
            feature_units["bid_ask_spread_bps"] = "bps"
            features["bond_amount"] = amount
            feature_validity["bond_amount"] = amount is not None
            feature_units["bond_amount"] = "CNY"
            features["bond_price"] = bond_price
            features["premium_rate"] = premium
            features["conversion_value"] = conversion_value
            feature_units["conversion_value"] = "CNY_per_100_face"
            for key in ("bond_price", "premium_rate", "conversion_value"):
                feature_validity[key] = features[key] is not None
            # EastMoney and fallback calculation both store premium in percentage points.
            feature_units["bond_price"] = "CNY_per_100_face"
            feature_units["premium_rate"] = "percentage_point"
            double_low = bond_price + premium if bond_price is not None and premium is not None else None
            features["double_low"] = double_low
            feature_validity["double_low"] = double_low is not None
            feature_units["double_low"] = "bond_price_plus_premium_points"
            features["stock_code"] = tick["stock_code"]
            features["stock_price"] = stock_price
            features["stock_chg"] = stock_chg
            feature_validity["stock_price"] = stock_price is not None
            feature_validity["stock_chg"] = stock_chg is not None
        else:
            for key in ("is_suspended", "bond_amount", "bond_price", "premium_rate", "stock_price", "stock_chg"):
                features[key] = None
                feature_validity[key] = False
            features.update({"bond_price": None, "premium_rate": None, "double_low": None,
                             "conversion_value": None, "stock_code": None, "stock_price": None, "stock_chg": None,
                             "bid_ask_spread_bps": None})
            feature_validity["bid_ask_spread_bps"] = False
            feature_units["bid_ask_spread_bps"] = "bps"
            feature_validity["double_low"] = False
            feature_validity["conversion_value"] = False
            feature_units["conversion_value"] = "CNY_per_100_face"
            feature_units["bond_price"] = "CNY_per_100_face"
            feature_units["premium_rate"] = "percentage_point"
            feature_units["double_low"] = "bond_price_plus_premium_points"

        revision_payload = {
            "profile": profile_revision,
            "indicator_source_revision": indicator_metadata.get("source_revision"),
            "events": [row["id"] for row in event_rows],
            "tick": str(tick["ts"]) if tick else None,
            "timeframe": timeframe, "bar_timestamp": bar_local.isoformat(),
        }
        source_revision = hashlib.sha256(json.dumps(
            revision_payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        required = {"bond_rating", "remaining_years", "is_redeem_risk",
                    "is_suspended", "bond_amount"}
        complete = all(feature_validity.get(key) is True for key in required)
        feature_fresh = dict(indicator_metadata.get("feature_fresh", {}))
        for key in indicator_metadata.get("feature_units", {}):
            if not key.startswith(("stock_", "index_", "sector_", "prev_stock_", "prev_index_", "prev_sector_")):
                # Technical indicators are derived from the completed bond Bar,
                # not from the independently sampled live/fundamental Tick.
                feature_fresh[key] = bool(indicator_metadata.get("fresh") is True)
        feature_fresh["days_to_maturity_calendar"] = bool(
            profile_ok and feature_validity.get("days_to_maturity_calendar") is True
        )
        for key in event_features["values"]:
            feature_fresh[key] = bool(
                latest_event is not None and feature_validity.get(key) is True
            )
        feature_fresh["redeem_event_stage"] = bool(
            latest_event is not None and event_features["stage_valid"]
        )
        feature_fresh["is_resale_active"] = bool(
            latest_resale_event is not None and feature_validity["is_resale_active"]
        )
        feature_fresh["resale_event_stage"] = feature_fresh["is_resale_active"]
        for key in ("bond_rating", "remaining_years", "is_redeem_risk", "is_suspended",
                    "bond_amount", "bond_price", "premium_rate", "double_low", "conversion_value", "stock_price", "stock_chg",
                    "bid_ask_spread_bps"):
            feature_fresh[key] = bool(tick_fresh and feature_validity.get(key) is True)
        metadata = {
            **dict(indicator_metadata),
            "feature_fresh": feature_fresh,
            "as_of": as_of_local.isoformat(),
            "bar_timestamp": bar_local.isoformat(),
            "timeframe": timeframe,
            "source": "v1_point_in_time_features",
            "source_revision": source_revision,
            "price_basis": indicator_metadata.get("price_basis", "raw"),
            "validity": (
                "valid" if complete and indicator_metadata.get("validity") == "valid"
                else "partial" if indicator_metadata.get("validity") == "valid"
                and indicator_metadata.get("fresh") is True
                else "degraded"
            ),
            "warmup_complete": indicator_metadata.get("warmup_complete") is True,
            "closed_bar": True,
            # Global freshness describes the decision Bar/indicator snapshot.
            # Tick-derived fundamentals and status are gated independently by
            # feature_fresh / feature_validity below.
            "fresh": bool(indicator_metadata.get("fresh") is True),
            "feature_units": feature_units,
            "feature_validity": feature_validity,
            "trading_calendar_version": self.trading_calendar_version,
            "profile_observed": profile_ok,
            "tick_observed": tick is not None,
            "tick_age_seconds": None if tick is None else age,
        }
        features["__meta__"] = metadata
        features["bar_timestamp"] = bar_local.isoformat()
        features["timeframe"] = timeframe
        return features
