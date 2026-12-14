"""Point-in-time bond fundamentals/status feature provider over V1 history tables."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import sqlite3
from typing import Any, Mapping
from zoneinfo import ZoneInfo


EXCHANGE_TZ = ZoneInfo("Asia/Shanghai")
_NORMAL_STATUS = {"交易中", "正常", "交易"}
_SUSPENDED_STATUS = {"停牌", "暂停交易", "停牌中"}
_REDEEM_RISK_STATUS = {"强赎", "已触发", "实施", "待赎回", "triggered", "announced", "in_progress"}
_REDEEM_SAFE_STATUS = {"未触发", "已撤销", "终止", "cancelled", "none", "no_event"}


class V1BondFeatureProvider:
    """Reads only observed historical profile/event/tick records; no current-state backfill."""

    def __init__(self, database_path: str = "data_cache/store.db",
                 *, max_tick_age_seconds: int = 120) -> None:
        self.database_path = database_path
        self.max_tick_age_seconds = max_tick_age_seconds

    def _connect(self) -> sqlite3.Connection:
        from pathlib import Path
        path = Path(self.database_path).expanduser().resolve()
        if not path.is_file():
            raise FileNotFoundError(f"V1 market database not found: {path}")
        db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        return db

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
        event_rows: list[sqlite3.Row] = []
        tick = None
        with closing(self._connect()) as db:
            def parse_local(value: str) -> datetime:
                parsed = datetime.fromisoformat(str(value))
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=EXCHANGE_TZ)
                return parsed.astimezone(EXCHANGE_TZ)
            try:
                profile_rows = db.execute("""SELECT observed_at,profile_json,fingerprint
                    FROM bond_profile_history WHERE code=? AND substr(observed_at,1,10)<=?
                    ORDER BY observed_at DESC,id DESC LIMIT 1000""",
                    (str(code), as_of_local.date().isoformat())).fetchall()
                row = max((item for item in profile_rows
                           if parse_local(item["observed_at"]) <= as_of_local),
                          key=lambda item: parse_local(item["observed_at"]), default=None)
                if row:
                    decoded = json.loads(row["profile_json"])
                    if isinstance(decoded, Mapping):
                        profile = dict(decoded)
                        profile_revision = str(row["fingerprint"])
            except (sqlite3.OperationalError, json.JSONDecodeError):
                profile = {}
                profile_revision = ""
            try:
                all_events = db.execute("""SELECT id,event_type,event_status,announced_date,
                    effective_date,last_trade_date,redemption_date,observed_at,source,raw_json
                    FROM bond_profile_event_history WHERE code=? AND substr(observed_at,1,10)<=?
                    AND (event_type LIKE '%赎%' OR LOWER(event_type) LIKE '%redem%' OR LOWER(event_type) LIKE '%redeem%')
                    ORDER BY observed_at DESC,id DESC LIMIT 1000""",
                    (str(code), as_of_local.date().isoformat())).fetchall()
                event_rows = [item for item in all_events
                              if parse_local(item["observed_at"]) <= as_of_local]
                event_rows.sort(key=lambda item: parse_local(item["observed_at"]), reverse=True)
            except sqlite3.OperationalError:
                event_rows = []
            try:
                tick_rows = db.execute("""SELECT ts,price,amount,premium,stock_code,stock_price,
                    stock_chg,trading_status,market_phase,best_bid,best_ask
                    FROM market_tick WHERE code=? AND substr(ts,1,10)<=? ORDER BY ts DESC LIMIT 10000""",
                    (str(code), as_of_local.date().isoformat())).fetchall()
                tick = max((item for item in tick_rows if parse_local(item["ts"]) <= as_of_local),
                           key=lambda item: parse_local(item["ts"]), default=None)
            except sqlite3.OperationalError:
                tick = None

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
            except ValueError:
                features["remaining_years"] = None
                feature_validity["remaining_years"] = False
        else:
            features["remaining_years"] = None
            feature_validity["remaining_years"] = False

        if event_rows:
            latest_event = event_rows[0]
            status = str(latest_event["event_status"] or "").strip()
            normalized = status.casefold()
            if any(token in normalized for token in _REDEEM_SAFE_STATUS):
                features["is_redeem_risk"] = False
                feature_validity["is_redeem_risk"] = True
            elif any(token in normalized for token in _REDEEM_RISK_STATUS):
                features["is_redeem_risk"] = True
                feature_validity["is_redeem_risk"] = True
            else:
                features["is_redeem_risk"] = None
                feature_validity["is_redeem_risk"] = False
        else:
            features["is_redeem_risk"] = None
            feature_validity["is_redeem_risk"] = False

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
            amount = tick["amount"]
            features["bond_amount"] = float(amount) if amount is not None else None
            feature_validity["bond_amount"] = amount is not None and float(amount) >= 0
            feature_units["bond_amount"] = "CNY"
            features["bond_price"] = float(tick["price"]) if tick["price"] is not None else None
            features["premium_rate"] = float(tick["premium"]) if tick["premium"] is not None else None
            features["stock_code"] = tick["stock_code"]
            features["stock_price"] = float(tick["stock_price"]) if tick["stock_price"] is not None else None
            features["stock_chg"] = float(tick["stock_chg"]) if tick["stock_chg"] is not None else None
        else:
            for key in ("is_suspended", "bond_amount"):
                features[key] = None
                feature_validity[key] = False
            features.update({"bond_price": None, "premium_rate": None,
                             "stock_code": None, "stock_price": None, "stock_chg": None})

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
        metadata = {
            **dict(indicator_metadata),
            "as_of": as_of_local.isoformat(),
            "bar_timestamp": bar_local.isoformat(),
            "timeframe": timeframe,
            "source": "v1_point_in_time_features",
            "source_revision": source_revision,
            "price_basis": indicator_metadata.get("price_basis", "raw"),
            "validity": "valid" if complete and indicator_metadata.get("validity") == "valid" else "degraded",
            "warmup_complete": indicator_metadata.get("warmup_complete") is True,
            "closed_bar": True,
            "fresh": bool(tick_fresh and indicator_metadata.get("fresh") is True),
            "feature_units": feature_units,
            "feature_validity": feature_validity,
            "profile_observed": profile_ok,
            "tick_observed": tick is not None,
            "tick_age_seconds": None if tick is None else age,
        }
        features["__meta__"] = metadata
        features["bar_timestamp"] = bar_local.isoformat()
        features["timeframe"] = timeframe
        return features
