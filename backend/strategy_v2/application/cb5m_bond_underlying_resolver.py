"""Point-in-time bond-to-underlying resolver with bitemporal evidence checks.

The legacy bond_stock_map.json cache is a current-value cache, not a history
ledger. It is intentionally not accepted by this resolver.
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Any, Mapping
from zoneinfo import ZoneInfo


class CB5MBondUnderlyingResolver:
    def __init__(self, history_repository: Any | None = None) -> None:
        self._repository = history_repository

    @staticmethod
    def _date(value: Any, field: str) -> date:
        if isinstance(value, datetime):
            return value.date()
        if isinstance(value, date):
            return value
        if isinstance(value, str):
            try:
                return date.fromisoformat(value[:10])
            except ValueError as exc:
                raise ValueError(f"MAPPING_{field}_INVALID") from exc
        raise ValueError(f"MAPPING_{field}_MISSING")

    @staticmethod
    def _datetime(value: Any, field: str) -> datetime:
        if isinstance(value, datetime):
            parsed = value
        elif isinstance(value, str):
            try:
                parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            except ValueError as exc:
                raise ValueError(f"MAPPING_{field}_INVALID") from exc
        else:
            raise ValueError(f"MAPPING_{field}_MISSING")
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError(f"MAPPING_{field}_TIMEZONE_MISSING")
        return parsed

    def resolve_underlying(self, *, bond_code: str, as_of: datetime) -> dict[str, Any]:
        if as_of.tzinfo is None or as_of.utcoffset() is None:
            return {"status": "UNKNOWN", "reason_code": "MAPPING_AS_OF_TIMEZONE_MISSING"}
        if self._repository is None:
            return {"status": "UNKNOWN", "reason_code": "BOND_MAPPING_HISTORY_SOURCE_NOT_CONFIGURED"}
        try:
            rows = self._repository.get_history(bond_code=bond_code)
            if not isinstance(rows, (list, tuple)) or not rows:
                raise ValueError("BOND_MAPPING_HISTORY_NOT_FOUND")
            conflict_rows = [row for row in rows if isinstance(row, Mapping)
                             and row.get("temporal_quality") == "OBSERVATION_CONFLICT"]
            if conflict_rows:
                return {
                    "status": "UNKNOWN",
                    "reason_code": "BOND_MAPPING_CROSS_SOURCE_CONFLICT",
                    "bond_code": bond_code,
                    "conflict_days": sorted({
                        day for row in conflict_rows
                        for day in (row.get("conflict_days") or [])
                    }),
                }
            # V1 bond_profile_history and universe membership snapshots are
            # observed-at evidence only. Neither establishes business validity.
            # does not record business-valid-from/to. Reuse it as historical
            # knowledge evidence without upgrading it to a fully PIT-valid map.
            timezone_unknown_rows = [row for row in rows if isinstance(row, Mapping)
                                      and row.get("temporal_quality") == "OBSERVED_AT_ONLY_TIMEZONE_UNKNOWN"]
            if timezone_unknown_rows:
                return {
                    "status": "PARTIAL",
                    "reason_code": "BOND_MAPPING_OBSERVED_AT_TIMEZONE_UNKNOWN",
                    "bond_code": bond_code,
                    "history_row_count": len(timezone_unknown_rows),
                    "temporal_quality": "OBSERVED_AT_ONLY_TIMEZONE_UNKNOWN",
                }
            observed_rows = [row for row in rows if isinstance(row, Mapping)
                             and row.get("temporal_quality") == "OBSERVED_AT_ONLY"]
            if observed_rows:
                visible = []
                for row in observed_rows:
                    observed_at = self._datetime(row.get("observed_at"), "OBSERVED_AT")
                    if observed_at <= as_of:
                        visible.append((observed_at, row))
                if not visible:
                    raise ValueError("BOND_MAPPING_NOT_OBSERVED_AT_AS_OF")
                visible.sort(key=lambda item: item[0], reverse=True)
                latest_at = visible[0][0]
                latest = [row for observed_at, row in visible if observed_at == latest_at]
                codes = {str(row.get("underlying_code") or "") for row in latest}
                if len(codes) != 1 or not next(iter(codes)).isdigit() or len(next(iter(codes))) != 6:
                    raise ValueError("BOND_MAPPING_OBSERVATION_CONFLICT_OR_INVALID")
                row = latest[0]
                return {
                    "status": "PARTIAL",
                    "reason_code": "BOND_MAPPING_VALID_TIME_NOT_ESTABLISHED",
                    "bond_code": bond_code,
                    "observed_underlying_code": next(iter(codes)),
                    "observed_at": row["observed_at"].isoformat() if isinstance(row["observed_at"], datetime) else str(row["observed_at"]),
                    "source_id": str(row.get("source_id") or ""),
                    "mapping_fingerprint": str(row.get("mapping_fingerprint") or ""),
                    "change_fields": list(row.get("change_fields") or []),
                    "temporal_quality": "OBSERVED_AT_ONLY",
                }

            candidates = []
            for row in rows:
                if not isinstance(row, Mapping):
                    raise ValueError("BOND_MAPPING_HISTORY_ROW_INVALID")
                required = ("bond_code", "underlying_code", "valid_from", "valid_to",
                            "recorded_at", "source_id", "source_version",
                            "mapping_id", "change_id")
                if any(key not in row for key in required):
                    raise ValueError("BOND_MAPPING_PROVENANCE_INCOMPLETE")
                if row["bond_code"] != bond_code:
                    raise ValueError("BOND_MAPPING_BOND_CODE_MISMATCH")
                start = self._date(row["valid_from"], "VALID_FROM")
                end = self._date(row["valid_to"], "VALID_TO") if row["valid_to"] else None
                recorded = self._datetime(row["recorded_at"], "RECORDED_AT")
                if recorded > as_of:
                    continue
                local_day = as_of.astimezone(ZoneInfo("Asia/Shanghai")).date()
                if start <= local_day and (end is None or local_day < end):
                    candidates.append((recorded, row))
            if not candidates:
                raise ValueError("BOND_MAPPING_NOT_VALID_AT_AS_OF")
            candidates.sort(key=lambda item: item[0], reverse=True)
            latest_recorded = candidates[0][0]
            latest = [row for recorded, row in candidates if recorded == latest_recorded]
            codes = {str(row["underlying_code"]) for row in latest}
            if len(codes) != 1:
                raise ValueError("BOND_MAPPING_CONFLICT_AT_AS_OF")
            row = latest[0]
            underlying = row["underlying_code"]
            if not isinstance(underlying, str) or len(underlying) != 6 or not underlying.isdigit():
                raise ValueError("BOND_UNDERLYING_CODE_INVALID")
            if any(not str(row[key]).strip() for key in ("source_id", "source_version", "mapping_id", "change_id")):
                raise ValueError("BOND_MAPPING_PROVENANCE_INCOMPLETE")
            return {
                "status": "VERIFIED", "bond_code": bond_code,
                "underlying_code": underlying,
                "mapping_version": str(row["source_version"]),
                "evidence_id": str(row["mapping_id"]),
                "source_id": str(row["source_id"]),
                "change_id": str(row["change_id"]),
                "valid_from": str(row["valid_from"]),
                "valid_to": str(row["valid_to"]) if row["valid_to"] else None,
                "recorded_at": row["recorded_at"].isoformat() if isinstance(row["recorded_at"], datetime) else str(row["recorded_at"]),
            }
        except Exception as exc:
            return {"status": "UNKNOWN", "reason_code": str(exc) or "BOND_MAPPING_RESOLUTION_FAILED"}


__all__ = ["CB5MBondUnderlyingResolver"]
