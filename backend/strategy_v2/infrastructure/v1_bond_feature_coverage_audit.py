"""Read-only coverage and unit audit for point-in-time V1 convertible-bond features."""
from __future__ import annotations

from pathlib import Path
from contextlib import closing
import json
import math
import sqlite3
from statistics import median
from typing import Any, Sequence


class V1BondFeatureCoverageAuditor:
    """Inspect historical feature coverage without modifying either database."""

    def __init__(self, database_path: str = "data_cache/store.db") -> None:
        self.database_path = str(database_path)

    def _connect(self) -> sqlite3.Connection:
        path = Path(self.database_path).expanduser().resolve()
        if not path.is_file():
            raise FileNotFoundError("V1 market database not found: " + str(path))
        db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        return db

    @staticmethod
    def _table_exists(db: sqlite3.Connection, table: str) -> bool:
        return db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone() is not None

    @staticmethod
    def _columns(db: sqlite3.Connection, table: str) -> set[str]:
        return {row["name"] for row in db.execute("PRAGMA table_info(" + table + ")")}

    @staticmethod
    def _where(time_column: str | None, start: str | None, end: str | None,
               codes: Sequence[str] | None) -> tuple[str, list[Any]]:
        clauses: list[str] = []
        args: list[Any] = []
        if time_column and start:
            clauses.append(time_column + ">=?")
            args.append(start)
        if time_column and end:
            clauses.append(time_column + "<=?")
            args.append(end)
        if codes:
            normalized = sorted({str(code).strip().zfill(6) for code in codes if str(code).strip()})
            if normalized:
                clauses.append("code IN (" + ",".join("?" for _ in normalized) + ")")
                args.extend(normalized)
        return (" WHERE " + " AND ".join(clauses) if clauses else ""), args

    @staticmethod
    def _quantile(values: list[float], q: float) -> float | None:
        if not values:
            return None
        ordered = sorted(values)
        index = min(len(ordered) - 1, max(0, int(math.ceil(q * len(ordered))) - 1))
        return ordered[index]

    def audit(self, *, start: str | None = None, end: str | None = None,
              codes: Sequence[str] | None = None, sample_limit: int = 50000) -> dict[str, Any]:
        if not isinstance(sample_limit, int) or isinstance(sample_limit, bool) or not 1 <= sample_limit <= 200000:
            raise ValueError("sample_limit must be between 1 and 200000")
        with closing(self._connect()) as db:
            result: dict[str, Any] = {
                "database": str(Path(self.database_path).expanduser()),
                "read_only": True, "start": start, "end": end,
                "requested_codes": sorted({str(x).strip().zfill(6) for x in (codes or []) if str(x).strip()}),
                "tables": {},
            }
            for table in ("market_tick", "bond_profile_history", "bond_profile_event_history", "bond_announcements"):
                result["tables"][table] = self._table_exists(db, table)

            if self._table_exists(db, "market_tick"):
                columns = self._columns(db, "market_tick")
                where, args = self._where("ts" if "ts" in columns else None, start, end, codes)
                total = db.execute(
                    "SELECT COUNT(*) AS rows,COUNT(DISTINCT code) AS codes FROM market_tick" + where,
                    args,
                ).fetchone()
                fields = [name for name in ("premium", "convert_value", "best_bid", "best_ask", "price")
                          if name in columns]
                counts = {}
                for field in fields:
                    counts[field] = int(db.execute(
                        "SELECT COUNT(" + field + ") FROM market_tick" + where, args,
                    ).fetchone()[0])
                quote = {"rows": int(total["rows"]), "distinct_codes": int(total["codes"]),
                         "nonnull": counts}
                if "convert_value" in columns:
                    quote["positive_convert_value"] = int(db.execute(
                        "SELECT COUNT(*) FROM market_tick" + where
                        + (" AND " if where else " WHERE ") + "convert_value>0", args,
                    ).fetchone()[0])
                    quote["nonpositive_convert_value"] = int(db.execute(
                        "SELECT COUNT(*) FROM market_tick" + where
                        + (" AND " if where else " WHERE ")
                        + "convert_value IS NOT NULL AND convert_value<=0", args,
                    ).fetchone()[0])
                if {"best_bid", "best_ask"} <= columns:
                    quote["two_sided_quotes"] = int(db.execute(
                        "SELECT COUNT(*) FROM market_tick" + where
                        + (" AND " if where else " WHERE ")
                        + "best_bid IS NOT NULL AND best_ask IS NOT NULL", args,
                    ).fetchone()[0])
                    quote["valid_two_sided_quotes"] = int(db.execute(
                        "SELECT COUNT(*) FROM market_tick" + where
                        + (" AND " if where else " WHERE ")
                        + "best_bid>0 AND best_ask>0 AND best_ask>=best_bid", args,
                    ).fetchone()[0])
                    quote["crossed_quotes"] = int(db.execute(
                        "SELECT COUNT(*) FROM market_tick" + where
                        + (" AND " if where else " WHERE ")
                        + "best_bid>best_ask AND best_bid>0 AND best_ask>0", args,
                    ).fetchone()[0])
                    quote["nonpositive_quotes"] = int(db.execute(
                        "SELECT COUNT(*) FROM market_tick" + where
                        + (" AND " if where else " WHERE ")
                        + "((best_bid IS NOT NULL AND best_bid<=0) OR (best_ask IS NOT NULL AND best_ask<=0))",
                        args,
                    ).fetchone()[0])
                result["market_tick"] = quote

                if {"premium", "price", "convert_value"} <= columns:
                    sample_where = where + (" AND " if where else " WHERE ")
                    sample_where += "premium IS NOT NULL AND price>0 AND convert_value>0"
                    order = " ORDER BY ts DESC" if "ts" in columns else ""
                    rows = db.execute(
                        "SELECT premium,price,convert_value FROM market_tick" + sample_where
                        + order + " LIMIT ?", [*args, sample_limit],
                    ).fetchall()
                    observed: list[float] = []
                    point_errors: list[float] = []
                    fraction_errors: list[float] = []
                    for row in rows:
                        try:
                            premium = float(row["premium"])
                            price = float(row["price"])
                            conversion_value = float(row["convert_value"])
                        except (TypeError, ValueError, OverflowError):
                            continue
                        if not all(math.isfinite(x) for x in (premium, price, conversion_value)):
                            continue
                        expected_points = (price / conversion_value - 1.0) * 100.0
                        observed.append(premium)
                        point_errors.append(abs(premium - expected_points))
                        fraction_errors.append(abs(premium * 100.0 - expected_points))
                    tolerance = 0.05
                    point_matches = sum(error <= tolerance for error in point_errors)
                    fraction_matches = sum(error <= tolerance for error in fraction_errors)
                    if len(observed) < 5:
                        unit = "insufficient_sample"
                    elif point_matches >= len(observed) * 0.8 and point_matches > fraction_matches:
                        unit = "percentage_point"
                    elif fraction_matches >= len(observed) * 0.8 and fraction_matches > point_matches:
                        unit = "fraction"
                    else:
                        unit = "mixed_or_unverified"
                    result["premium_rate"] = {
                        "unit_inference": unit, "sample_count": len(observed),
                        "formula": "(bond_price / conversion_value - 1) * 100",
                        "tolerance_percentage_points": tolerance,
                        "percentage_point_formula_matches": point_matches,
                        "fraction_formula_matches": fraction_matches,
                        "min": min(observed) if observed else None,
                        "median": median(observed) if observed else None,
                        "p95": self._quantile(observed, 0.95),
                        "max": max(observed) if observed else None,
                        "warning": "Unit inference is diagnostic only; inspect provider/source revisions before enabling strategy nodes.",
                    }

            if self._table_exists(db, "bond_profile_event_history"):
                columns = self._columns(db, "bond_profile_event_history")
                code_column = "code" if "code" in columns else None
                observed_column = "observed_at" if "observed_at" in columns else None
                where, args = self._where(observed_column, start, end, codes if code_column else None)
                code_expr = "code" if code_column else "NULL"
                type_expr = "LOWER(TRIM(COALESCE(event_type,'')))" if "event_type" in columns else "''"
                status_expr = "LOWER(TRIM(COALESCE(event_status,'')))" if "event_status" in columns else "''"
                total = db.execute(
                    "SELECT COUNT(*) AS rows,COUNT(DISTINCT " + code_expr + ") AS codes,"
                    + ("MIN(observed_at)" if observed_column else "NULL") + " AS first_observed,"
                    + ("MAX(observed_at)" if observed_column else "NULL") + " AS last_observed "
                    "FROM bond_profile_event_history" + where, args,
                ).fetchone()
                date_columns = {
                    "announced_dates": "announced_date", "effective_dates": "effective_date",
                    "last_trade_dates": "last_trade_date", "redemption_dates": "redemption_date",
                }
                date_exprs = [
                    ("SUM(CASE WHEN " + column + " IS NOT NULL THEN 1 ELSE 0 END) AS " + label)
                    if column in columns else ("0 AS " + label)
                    for label, column in date_columns.items()
                ]
                group_rows = db.execute(
                    "SELECT " + type_expr + " AS event_type," + status_expr + " AS event_status,"
                    "COUNT(*) AS rows,COUNT(DISTINCT " + code_expr + ") AS codes,"
                    + ",".join(date_exprs) + " FROM bond_profile_event_history"
                    + where + " GROUP BY event_type,event_status ORDER BY event_type,event_status",
                    args,
                ).fetchall()
                revision_count = db.execute(
                    "SELECT COUNT(*) FROM (SELECT code,event_type FROM bond_profile_event_history"
                    + where + " GROUP BY code,event_type HAVING COUNT(*)>1)", args,
                ).fetchone()[0] if code_column and "event_type" in columns else 0
                candidate_identity_columns = [
                    name for name in ("issuer_event_id","source_event_id","event_uid","event_key",
                                      "announcement_id","notice_id","event_id") if name in columns
                ]
                raw_json_column = next(
                    (name for name in ("raw_json","payload_json","event_json") if name in columns), None,
                )
                result["bond_profile_event_history"] = {
                    "rows": int(total["rows"]), "distinct_codes": int(total["codes"]),
                    "first_observed": total["first_observed"], "last_observed": total["last_observed"],
                    "event_type_status": [dict(row) for row in group_rows],
                    "code_event_type_groups_with_multiple_rows": int(revision_count),
                    "schema_columns": sorted(columns),
                    "event_identity": {
                        "candidate_columns": candidate_identity_columns,
                        "row_primary_key_columns": ["id"] if "id" in columns else [],
                        "raw_json_column": raw_json_column,
                        "stable_identity_status": (
                            "candidate_requires_source_semantic_validation"
                            if candidate_identity_columns else "missing"
                        ),
                        "revision_chain_status": "not_proven",
                        "note": "A row primary key identifies a stored row, not an issuer event; candidate columns require source-contract validation.",
                    },
                    "code_event_type_groups_with_multiple_rows_note": "This count identifies groups requiring inspection; it does not identify revisions.",
                    "canonical_type_note": "Provider should recognize call/redemption and put/resale aliases explicitly.",
                }

            if self._table_exists(db, "bond_announcements"):
                columns = self._columns(db, "bond_announcements")
                clauses: list[str] = []
                ann_args: list[Any] = []
                if start and "notice_date" in columns:
                    clauses.append("notice_date>=?")
                    ann_args.append(start[:10])
                if end and "notice_date" in columns:
                    clauses.append("notice_date<=?")
                    ann_args.append(end[:10])
                if codes and "bond_code" in columns:
                    normalized = sorted({str(code).strip().zfill(6) for code in codes if str(code).strip()})
                    if normalized:
                        clauses.append("bond_code IN (" + ",".join("?" for _ in normalized) + ")")
                        ann_args.extend(normalized)
                ann_where = " WHERE " + " AND ".join(clauses) if clauses else ""
                ann_total = db.execute(
                    "SELECT COUNT(*) AS rows,COUNT(DISTINCT bond_code) AS codes FROM bond_announcements"
                    + ann_where, ann_args,
                ).fetchone()
                ann_groups = db.execute(
                    "SELECT COALESCE(event_type,'unclassified') AS event_type,"
                    "COALESCE(review_status,'unknown') AS review_status,COUNT(*) AS rows "
                    "FROM bond_announcements" + ann_where
                    + " GROUP BY event_type,review_status ORDER BY event_type,review_status",
                    ann_args,
                ).fetchall()
                result["bond_announcements"] = {
                    "rows": int(ann_total["rows"]), "distinct_bonds": int(ann_total["codes"]),
                    "event_type_review_status": [dict(row) for row in ann_groups],
                }

            if self._table_exists(db, "bond_profile_history"):
                columns = self._columns(db, "bond_profile_history")
                where, args = self._where("observed_at" if "observed_at" in columns else None, start, end, codes)
                rows = db.execute(
                    "SELECT code,profile_json FROM bond_profile_history" + where
                    + (" ORDER BY observed_at DESC,id DESC" if {"observed_at","id"} <= columns else "")
                    + " LIMIT ?", [*args, sample_limit],
                ).fetchall()
                expiry_count = 0
                valid_json = 0
                for row in rows:
                    try:
                        profile = json.loads(row["profile_json"] or "{}")
                    except (TypeError, ValueError):
                        continue
                    if isinstance(profile, dict):
                        valid_json += 1
                        if profile.get("expire_date") or profile.get("expireDate"):
                            expiry_count += 1
                result["bond_profile_history"] = {
                    "sample_rows": len(rows), "valid_json_rows": valid_json,
                    "rows_with_expire_date": expiry_count,
                    "expire_date_coverage_sample": (
                        expiry_count / valid_json if valid_json else None
                    ),
                }
            return result


__all__ = ["V1BondFeatureCoverageAuditor"]
