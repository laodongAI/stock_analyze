"""Read-only V1 mapping evidence adapter.

Combines immutable daily universe membership snapshots with observed bond-profile
history. It never writes, migrates, or upgrades observed timestamps into business
validity intervals. Cross-source disagreement is surfaced as an explicit
conflict marker for the fail-closed resolver.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any


def _aware(value: Any) -> bool:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed.tzinfo is not None and parsed.utcoffset() is not None
    except (TypeError, ValueError):
        return False


def _local_day(value: Any) -> str | None:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            return None
        from zoneinfo import ZoneInfo
        return parsed.astimezone(ZoneInfo("Asia/Shanghai")).date().isoformat()
    except (TypeError, ValueError):
        return None


class V1BondProfileMappingHistoryAdapter:
    """Read-only adapter for bond_profile_history observed snapshots."""

    def __init__(self, database_path: str) -> None:
        self._database_path = str(database_path)

    def _connect(self):
        uri = Path(self._database_path).resolve().as_uri() + "?mode=ro"
        return sqlite3.connect(uri, uri=True)

    def get_history(self, *, bond_code: str) -> list[dict[str, Any]]:
        code = str(bond_code).strip()
        if len(code) != 6 or not code.isdigit():
            raise ValueError("BOND_CODE_INVALID")
        with self._connect() as connection:
            rows = connection.execute(
                """SELECT observed_at, source, profile_json,
                          change_fields_json, fingerprint
                   FROM bond_profile_history WHERE code=?
                   ORDER BY observed_at DESC, id DESC LIMIT 500""", (code,),
            ).fetchall()
        return [{
            "bond_code": code,
            "underlying_code": (json.loads(row[2]) or {}).get("stock_code"),
            "observed_at": row[0], "source_id": row[1],
            "mapping_fingerprint": row[4],
            "change_fields": json.loads(row[3] or "[]"),
            "evidence_source": "bond_profile_history",
            "temporal_quality": "OBSERVED_AT_ONLY" if _aware(row[0])
                                else "OBSERVED_AT_ONLY_TIMEZONE_UNKNOWN",
        } for row in rows]


class V1BondUniverseSnapshotMappingHistoryAdapter(V1BondProfileMappingHistoryAdapter):
    """Read-only cross-check over universe snapshots and bond profile history."""

    def get_history(self, *, bond_code: str) -> list[dict[str, Any]]:
        code = str(bond_code).strip()
        if len(code) != 6 or not code.isdigit():
            raise ValueError("BOND_CODE_INVALID")
        profile_rows = super().get_history(bond_code=code)
        with self._connect() as connection:
            snapshot_rows = connection.execute(
                """SELECT h.snapshot_date, h.snapshot_id, h.captured_at,
                          h.content_sha256, m.stock_code, m.observed_at
                   FROM universe_snapshot_history h
                   JOIN universe_member_snapshot m
                     ON m.snapshot_date=h.snapshot_date
                   WHERE m.code=?
                   ORDER BY h.snapshot_date DESC LIMIT 500""", (code,),
            ).fetchall()

        combined = list(profile_rows)
        for snapshot_date, snapshot_id, captured_at, digest, underlying, observed_at in snapshot_rows:
            stamp = observed_at or captured_at
            combined.append({
                "bond_code": code, "underlying_code": underlying,
                "observed_at": stamp, "source_id": "v1_universe_snapshot",
                "mapping_fingerprint": digest, "snapshot_id": snapshot_id,
                "snapshot_date": snapshot_date,
                "evidence_source": "universe_member_snapshot",
                "temporal_quality": "OBSERVED_AT_ONLY" if _aware(stamp)
                                    else "OBSERVED_AT_ONLY_TIMEZONE_UNKNOWN",
            })

        # Compare only records whose timestamps can be interpreted as Shanghai
        # instants. Same-day disagreement is a conflict; never pick one source.
        by_day: dict[str, set[str]] = {}
        for row in combined:
            day = _local_day(row.get("observed_at"))
            underlying = str(row.get("underlying_code") or "")
            if day and len(underlying) == 6 and underlying.isdigit():
                by_day.setdefault(day, set()).add(underlying)
        conflict_days = {day for day, codes in by_day.items() if len(codes) > 1}
        if conflict_days:
            combined.append({
                "bond_code": code, "underlying_code": None,
                "observed_at": max(conflict_days) + "T00:00:00+08:00",
                "source_id": "v1_cross_source_reconciliation",
                "evidence_source": "cross_source_check",
                "temporal_quality": "OBSERVATION_CONFLICT",
                "conflict_days": sorted(conflict_days),
            })
        return combined


__all__ = [
    "V1BondProfileMappingHistoryAdapter",
    "V1BondUniverseSnapshotMappingHistoryAdapter",
]
