"""Append-only point-in-time hard-filter observations in the V1 market database."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import math
import sqlite3
from typing import Any, Iterable, Mapping

from infrastructure.persistence.sqlite import connect_sqlite

FIELD_UNITS = {
    "remaining_size": {"CNY"},
    "premium_pct": {"pct"},
    "is_stock_st": {"bool"},
    "delisting_risk": {"bool"},
    "is_suspended": {"bool"},
    "failed_repricing_consecutive_limit_down": {"count"},
}


class HardFilterObservationError(ValueError):
    pass


class V1HardFilterObservationRepository:
    """Persist source observations without converting them into fabricated history.

    Source adapters must provide both observed_at and effective_at. A missing
    historical observation is never backfilled from the current quote/profile.
    """

    def __init__(self, database_path: str) -> None:
        self.database_path = str(database_path)

    def _connect(self):
        return connect_sqlite(self.database_path, timeout=15, busy_timeout_ms=15000)

    @staticmethod
    def _aware(value: Any, field: str) -> datetime:
        if isinstance(value, str):
            try:
                value = datetime.fromisoformat(value.replace("Z", "+00:00"))
            except ValueError as exc:
                raise HardFilterObservationError(f"{field} must be ISO-8601") from exc
        if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
            raise HardFilterObservationError(f"{field} must be timezone-aware")
        return value.astimezone(timezone.utc)

    @staticmethod
    def _validate_value(field: str, value: Any, unit: str) -> Any:
        if field not in FIELD_UNITS or unit not in FIELD_UNITS[field]:
            raise HardFilterObservationError(f"unsupported field/unit: {field}/{unit}")
        if unit == "bool":
            if not isinstance(value, bool):
                raise HardFilterObservationError(f"{field} must be boolean")
            return value
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise HardFilterObservationError(f"{field} must be numeric")
        number = float(value)
        if not math.isfinite(number) or number < 0:
            raise HardFilterObservationError(f"{field} must be finite and non-negative")
        if field == "premium_pct" and number > 10000:
            raise HardFilterObservationError("premium_pct outside supported percentage range")
        if field == "failed_repricing_consecutive_limit_down" and not number.is_integer():
            raise HardFilterObservationError("repricing failure count must be an integer")
        return int(number) if number.is_integer() else number

    def initialize(self) -> None:
        with closing(self._connect()) as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS bond_hard_filter_observation_history(
              observation_id TEXT PRIMARY KEY,
              bond_code TEXT NOT NULL,
              field_name TEXT NOT NULL,
              value_json TEXT NOT NULL,
              unit TEXT NOT NULL,
              effective_at TEXT NOT NULL,
              observed_at TEXT NOT NULL,
              source TEXT NOT NULL,
              source_revision TEXT NOT NULL,
              raw_json TEXT NOT NULL,
              fingerprint TEXT NOT NULL UNIQUE
            );
            CREATE INDEX IF NOT EXISTS idx_bond_hard_filter_observation_asof
              ON bond_hard_filter_observation_history
                (bond_code,field_name,observed_at,effective_at);
            CREATE TRIGGER IF NOT EXISTS bond_hard_filter_observation_no_update
              BEFORE UPDATE ON bond_hard_filter_observation_history
              BEGIN SELECT RAISE(ABORT,'hard-filter observations are immutable'); END;
            CREATE TRIGGER IF NOT EXISTS bond_hard_filter_observation_no_delete
              BEFORE DELETE ON bond_hard_filter_observation_history
              BEGIN SELECT RAISE(ABORT,'hard-filter observations are immutable'); END;
            """)

    def append(self, rows: Iterable[Mapping[str, Any]]) -> dict[str, int]:
        normalized = []
        for row in rows:
            code = str(row.get("bond_code") or "").strip()
            if len(code) != 6 or not code.isdigit():
                raise HardFilterObservationError("bond_code must be six digits")
            field = str(row.get("field_name") or "")
            unit = str(row.get("unit") or "")
            value = self._validate_value(field, row.get("value"), unit)
            observed = self._aware(row.get("observed_at"), "observed_at")
            effective = self._aware(row.get("effective_at"), "effective_at")
            if effective > observed:
                # A source can announce a future effective date, but it cannot
                # claim that future state is effective at the observation time.
                pass
            source = str(row.get("source") or "").strip()
            revision = str(row.get("source_revision") or "").strip()
            if not source or not revision:
                raise HardFilterObservationError("source and source_revision are required")
            raw = row.get("raw") or {}
            if not isinstance(raw, Mapping):
                raise HardFilterObservationError("raw source evidence must be a mapping")
            payload = {
                "bond_code": code, "field_name": field, "value": value, "unit": unit,
                "effective_at": effective.isoformat(), "observed_at": observed.isoformat(),
                "source": source, "source_revision": revision, "raw": dict(raw),
            }
            fingerprint = hashlib.sha256(json.dumps(
                payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                allow_nan=False,
            ).encode("utf-8")).hexdigest()
            normalized.append((fingerprint, payload))
        inserted = 0
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            for fingerprint, item in normalized:
                cursor = db.execute(
                    """INSERT OR IGNORE INTO bond_hard_filter_observation_history
                       (observation_id,bond_code,field_name,value_json,unit,effective_at,
                        observed_at,source,source_revision,raw_json,fingerprint)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                    ("hfo:" + fingerprint, item["bond_code"], item["field_name"],
                     json.dumps(item["value"], ensure_ascii=False, allow_nan=False),
                     item["unit"], item["effective_at"], item["observed_at"],
                     item["source"], item["source_revision"],
                     json.dumps(item["raw"], ensure_ascii=False, sort_keys=True),
                     fingerprint),
                )
                inserted += max(0, cursor.rowcount)
            db.execute("COMMIT")
        return {"received": len(normalized), "inserted": inserted,
                "duplicates": len(normalized) - inserted}

    def latest_as_of(self, bond_code: str, as_of: datetime) -> dict[str, dict[str, Any]]:
        code = str(bond_code).strip()
        if len(code) != 6 or not code.isdigit():
            raise HardFilterObservationError("bond_code must be six digits")
        cutoff = self._aware(as_of, "as_of").isoformat()
        with closing(self._connect()) as db:
            rows = db.execute(
                """SELECT field_name,value_json,unit,effective_at,observed_at,
                          source,source_revision,raw_json
                   FROM bond_hard_filter_observation_history
                   WHERE bond_code=? AND observed_at<=? AND effective_at<=?
                   ORDER BY field_name,observed_at DESC,observation_id DESC""",
                (code, cutoff, cutoff),
            ).fetchall()
        result = {}
        for row in rows:
            if row["field_name"] in result:
                continue
            result[row["field_name"]] = {
                "value": json.loads(row["value_json"]), "unit": row["unit"],
                "effective_at": row["effective_at"], "observed_at": row["observed_at"],
                "source": row["source"], "source_revision": row["source_revision"],
                "raw": json.loads(row["raw_json"]), "status": "observed",
            }
        return result


__all__ = [
    "FIELD_UNITS", "HardFilterObservationError",
    "V1HardFilterObservationRepository",
]
