"""Read-only adapter for observed V1 bond-profile mapping history.

This adapter never creates tables or writes data. It exposes observed-at
snapshots to the CB5M resolver as PARTIAL evidence because V1 has no
business-valid-from/to interval for the bond-underlying relationship.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any


class V1BondProfileMappingHistoryAdapter:
    def __init__(self, database_path: str) -> None:
        self._database_path = str(database_path)

    def get_history(self, *, bond_code: str) -> list[dict[str, Any]]:
        code = str(bond_code).strip()
        if len(code) != 6 or not code.isdigit():
            raise ValueError("BOND_CODE_INVALID")
        uri = Path(self._database_path).resolve().as_uri() + "?mode=ro"
        with sqlite3.connect(uri, uri=True) as connection:
            rows = connection.execute(
                """SELECT observed_at, source, profile_json,
                          change_fields_json, fingerprint
                   FROM bond_profile_history
                   WHERE code=?
                   ORDER BY observed_at DESC, id DESC
                   LIMIT 500""",
                (code,),
            ).fetchall()
        result = []
        for observed_at, source, profile_json, change_fields_json, fingerprint in rows:
            profile = json.loads(profile_json)
            try:
                parsed_observed = __import__("datetime").datetime.fromisoformat(str(observed_at).replace("Z", "+00:00"))
                has_timezone = parsed_observed.tzinfo is not None and parsed_observed.utcoffset() is not None
            except ValueError:
                has_timezone = False
            result.append({
                "bond_code": code,
                "underlying_code": profile.get("stock_code"),
                "observed_at": observed_at,
                "source_id": source,
                "mapping_fingerprint": fingerprint,
                "change_fields": json.loads(change_fields_json or "[]"),
                "temporal_quality": "OBSERVED_AT_ONLY" if has_timezone else "OBSERVED_AT_ONLY_TIMEZONE_UNKNOWN",
            })
        return result


__all__ = ["V1BondProfileMappingHistoryAdapter"]
