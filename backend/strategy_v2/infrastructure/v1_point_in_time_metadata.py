"""Point-in-time convertible-bond metadata resolver for candidate hard filters.

Only values backed by rows observed no later than the requested as_of are emitted.
Unsupported fields remain None with an explicit provenance status; this adapter
never substitutes current profile values, issue scale for remaining size, or
unknown flags with False.
"""
from __future__ import annotations

from contextlib import closing
from datetime import datetime
import json
import math
from pathlib import Path
import sqlite3
from typing import Any, Mapping
from zoneinfo import ZoneInfo

from infrastructure.persistence.sqlite import connect_sqlite
from backend.strategy_v2.infrastructure.v1_hard_filter_observations import (
    V1HardFilterObservationRepository,
)

EXCHANGE_TZ = ZoneInfo("Asia/Shanghai")

# These fields are intentionally unavailable until the source pipeline persists
# historical observations with effective/observed timestamps and units.
UNSUPPORTED_FIELDS = {
    "remaining_size": "NO_POINT_IN_TIME_REMAINING_SIZE_SOURCE",
    "is_stock_st": "NO_POINT_IN_TIME_ST_STATUS_SOURCE",
    "delisting_risk": "NO_POINT_IN_TIME_STOCK_DELISTING_SOURCE",
    "is_suspended": "NO_POINT_IN_TIME_SUSPENSION_SOURCE",
    "failed_repricing_consecutive_limit_down": "NO_POINT_IN_TIME_REPRICING_FAILURE_SOURCE",
    "premium_pct": "MARKET_TICK_PREMIUM_UNIT_NOT_CONTRACTED",
}


class V1PointInTimeBondMetadataResolver:
    """Resolve the subset of hard-filter evidence with defensible V1 provenance.

    bond_profile_history and bond_profile_event_history are append-only observed
    versions. market_tick.amount is treated as cumulative turnover only when a
    row exists for the requested instant/day; it is never inferred from OHLCV.
    """

    def __init__(self, database_path: str) -> None:
        self.database_path = str(Path(database_path).expanduser().resolve())
        self.hard_filter_observations = V1HardFilterObservationRepository(
            self.database_path
        )
        self.hard_filter_observations.initialize()

    def _connect(self) -> sqlite3.Connection:
        if not Path(self.database_path).is_file():
            raise FileNotFoundError("V1 market database is unavailable")
        uri = Path(self.database_path).as_uri() + "?mode=ro"
        return connect_sqlite(uri, uri=True, timeout=10, query_only=True)

    @staticmethod
    def _as_of(value: datetime) -> tuple[datetime, str]:
        if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("metadata as_of must be timezone-aware")
        local = value.astimezone(EXCHANGE_TZ)
        # Legacy V1 profile/tick timestamps are stored as local wall-clock strings.
        return local, local.strftime("%Y-%m-%d %H:%M:%S")

    @staticmethod
    def _months_to_maturity(expire_date: Any, as_of_date) -> float | None:
        if not expire_date:
            return None
        try:
            expiry = datetime.fromisoformat(str(expire_date)[:10]).date()
        except ValueError:
            return None
        days = (expiry - as_of_date).days
        return max(0.0, days / 30.4375)

    def __call__(self, member: Mapping[str, Any], as_of: datetime) -> dict[str, Any]:
        code = str(member.get("code") or "").strip()
        if len(code) != 6 or not code.isdigit():
            raise ValueError("candidate bond code must be six digits")
        local, cutoff = self._as_of(as_of)
        date_key = local.date().isoformat()
        with closing(self._connect()) as db:
            profile_row = db.execute(
                """SELECT observed_at,source,profile_json FROM bond_profile_history
                   WHERE code=? AND observed_at<=?
                   ORDER BY observed_at DESC,id DESC LIMIT 1""",
                (code, cutoff),
            ).fetchone()
            event_rows = db.execute(
                """SELECT event_type,event_status,announced_date,effective_date,
                          last_trade_date,redemption_date,observed_at,source
                   FROM bond_profile_event_history
                   WHERE code=? AND observed_at<=?
                   ORDER BY observed_at,id""",
                (code, cutoff),
            ).fetchall()
            tick_rows = db.execute(
                """SELECT ts,amount,trading_status FROM market_tick
                   WHERE code=? AND ts<=? ORDER BY ts DESC LIMIT 1""",
                (code, cutoff),
            ).fetchall()
            daily_amount_rows = db.execute(
                """SELECT t.ts,t.amount FROM market_tick t
                   JOIN (SELECT substr(ts,1,10) AS d,MAX(ts) AS last_ts
                         FROM market_tick WHERE code=? AND ts<=?
                         GROUP BY substr(ts,1,10)
                         ORDER BY d DESC LIMIT 5) x ON x.last_ts=t.ts AND t.code=?
                   ORDER BY t.ts DESC""",
                (code, cutoff, code),
            ).fetchall()

        profile = json.loads(profile_row["profile_json"]) if profile_row else {}
        provenance: dict[str, Any] = {}

        def evidence(field: str, value: Any, source: str, observed_at: str | None,
                     status: str = "observed") -> Any:
            provenance[field] = {
                "status": status, "source": source if observed_at else None,
                "observed_at": observed_at, "as_of": local.isoformat(),
                "point_in_time": bool(observed_at and observed_at <= cutoff),
            }
            return value

        profile_observed = profile_row["observed_at"] if profile_row else None
        rating = str(profile.get("rating") or "").strip().upper() or None
        lifecycle = "UNKNOWN"
        listing = profile.get("listing_date")
        delist = profile.get("delist_date")
        if profile_observed:
            if listing and str(listing) > date_key:
                lifecycle = "NOT_LISTED"
            elif delist and str(delist) <= date_key:
                lifecycle = "DELISTED"
            elif profile.get("status") == "active":
                lifecycle = "ACTIVE"
            else:
                lifecycle = "UNKNOWN"

        amount = None
        amount_observed = None
        if tick_rows:
            raw_amount = tick_rows[0]["amount"]
            try:
                amount = float(raw_amount)
                if not math.isfinite(amount) or amount < 0:
                    amount = None
                else:
                    amount_observed = tick_rows[0]["ts"]
            except (TypeError, ValueError, OverflowError):
                amount = None
        daily_amounts = []
        for row in daily_amount_rows:
            try:
                value = float(row["amount"])
                if math.isfinite(value) and value >= 0:
                    daily_amounts.append(value)
            except (TypeError, ValueError, OverflowError):
                continue
        avg_amount_5d = (
            sum(daily_amounts) / len(daily_amounts)
            if len(daily_amounts) == 5 else None
        )
        amount_status = "observed" if amount_observed else "missing_or_stale"
        evidence("amount", amount, "market_tick.amount", amount_observed, amount_status)
        evidence(
            "avg_amount_5d", avg_amount_5d, "market_tick.amount:last_tick_per_day",
            daily_amount_rows[-1]["ts"] if len(daily_amounts) == 5 else None,
            "observed" if len(daily_amounts) == 5 else "INCOMPLETE_FIVE_SESSION_HISTORY",
        )

        history_days = None
        if listing:
            try:
                listed = datetime.fromisoformat(str(listing)[:10]).date()
                history_days = max(0, (local.date() - listed).days)
            except ValueError:
                history_days = None
        evidence(
            "history_days", history_days, "bond_profile_history.listing_date",
            profile_observed, "observed" if history_days is not None else "missing",
        )

        lifecycle = evidence(
            "lifecycle_status", lifecycle, "bond_profile_history.status_and_dates",
            profile_observed, "observed" if lifecycle != "UNKNOWN" else "unknown",
        )
        evidence("credit_rating", rating, "bond_profile_history.rating",
                 profile_observed, "observed" if rating else "missing")
        evidence("months_to_maturity", self._months_to_maturity(
            profile.get("expire_date"), local.date()
        ), "bond_profile_history.expire_date", profile_observed,
            "observed" if profile.get("expire_date") else "missing")

        announced_events = [
            row for row in event_rows
            if row["event_type"] in {"call", "redemption"}
            and row["announced_date"] and str(row["announced_date"]) <= date_key
        ]
        has_call_event_observation = any(
            row["event_type"] in {"call", "redemption"} for row in event_rows
        )
        is_redeem_announced = (
            bool(announced_events) if has_call_event_observation else None
        )
        evidence(
            "is_redeem_announced", is_redeem_announced,
            "bond_profile_event_history.announced_date",
            event_rows[-1]["observed_at"] if event_rows else None,
            "observed" if event_rows else "NO_EVENT_OBSERVATION",
        )
        future_dates = []
        for row in announced_events:
            for key in ("last_trade_date", "effective_date", "redemption_date"):
                raw = row[key]
                if raw:
                    try:
                        d = datetime.fromisoformat(str(raw)[:10]).date()
                    except ValueError:
                        continue
                    if d >= local.date():
                        future_dates.append(d)
        redeem_days = min((d - local.date()).days for d in future_dates) if future_dates else (
            9999 if is_redeem_announced is False else None
        )
        evidence(
            "redeem_days_remaining", redeem_days,
            "bond_profile_event_history.effective_dates",
            event_rows[-1]["observed_at"] if event_rows else None,
            "observed" if redeem_days is not None else "unknown",
        )

        result: dict[str, Any] = {
            "amount": amount,
            "history_days": history_days,
            "lifecycle_status": lifecycle,
            "credit_rating": rating,
            "avg_amount_5d": avg_amount_5d,
            "is_redeem_announced": is_redeem_announced,
            "redeem_days_remaining": redeem_days,
            "months_to_maturity": self._months_to_maturity(
                profile.get("expire_date"), local.date()
            ),
            "remaining_size": None,
            "premium_pct": None,
            "is_stock_st": None,
            "delisting_risk": None,
            "is_suspended": None,
            "failed_repricing_consecutive_limit_down": None,
            "metadata_provenance": provenance,
            "metadata_unavailable_reasons": dict(UNSUPPORTED_FIELDS),
            "profile_observed_at": profile_observed,
            "event_observation_count": len(event_rows),
            "market_tick_observed_at": amount_observed,
        }
        for field, reason in UNSUPPORTED_FIELDS.items():
            evidence(field, None, "", None, reason)
        # Normalized source adapters append observations into the immutable
        # history table. Only observations both seen and effective by as_of
        # override the explicit UNKNOWN values above.
        observed_hard_filters = self.hard_filter_observations.latest_as_of(
            code, as_of,
        )
        for field, observation in observed_hard_filters.items():
            result[field] = observation["value"]
            result["metadata_provenance"][field] = {
                "status": "observed",
                "source": observation["source"],
                "source_revision": observation["source_revision"],
                "unit": observation["unit"],
                "effective_at": observation["effective_at"],
                "observed_at": observation["observed_at"],
                "as_of": local.isoformat(),
                "point_in_time": True,
            }
            result["metadata_unavailable_reasons"].pop(field, None)
        return result


__all__ = ["V1PointInTimeBondMetadataResolver", "UNSUPPORTED_FIELDS"]
