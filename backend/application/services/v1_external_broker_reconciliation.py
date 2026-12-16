# -*- coding: utf-8 -*-
"""Unique, fail-closed reconciliation of V1 broker deals to run-ledger fills."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import math
from typing import Any, Callable, Mapping
import uuid


def _aware_utc(value: Any) -> datetime | None:
    try:
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if stamp.tzinfo is None or stamp.utcoffset() is None:
        return None
    return stamp.astimezone(timezone.utc)


def _exchange_trade_date(value: Any) -> str | None:
    try:
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if stamp.tzinfo is None or stamp.utcoffset() is None:
        return None
    return stamp.date().isoformat()


class V1ExternalBrokerReconciliationService:
    def __init__(
        self, *, evidence_repository: Any,
        internal_fill_reader: Callable[[str], list[Mapping[str, Any]]],
        time_tolerance_seconds: float = 90.0,
        price_tolerance: float = 0.0001,
        fee_tolerance: float = 0.02,
    ) -> None:
        self._evidence = evidence_repository
        self._internal_fills = internal_fill_reader
        self._time_tolerance = float(time_tolerance_seconds)
        self._price_tolerance = float(price_tolerance)
        self._fee_tolerance = float(fee_tolerance)
        if (not all(math.isfinite(value) and value >= 0 for value in (
            self._time_tolerance, self._price_tolerance, self._fee_tolerance,
        ))):
            raise ValueError("reconciliation tolerances must be finite and non-negative")

    def reconcile_run(
        self, *, run_id: str, source: str, external_account_id: str,
        batch_id: str | None = None,
    ) -> dict[str, Any]:
        run_key = str(run_id or "").strip()
        if not run_key:
            raise ValueError("run_id is required")
        batch = str(batch_id or uuid.uuid4().hex).strip()
        if not batch:
            raise ValueError("batch_id is required")
        external_rows = self._evidence.list_fills(
            source=source, external_account_id=external_account_id, run_id=run_key,
        )
        previous = self._evidence.list_reconciliations(run_id=run_key, batch_id=batch)
        if previous:
            current_deals = {
                (str(row.get("trade_date") or ""), str(row.get("external_deal_id") or ""))
                for row in external_rows
            }
            persisted_deals = {
                (str(row.get("trade_date") or ""), str(row.get("external_deal_id") or ""))
                for row in previous
            }
            if current_deals != persisted_deals:
                raise ValueError("reconciliation batch is immutable; use a new batch_id for changed deal evidence")
            return self._summary(run_key, batch, previous, replayed=True)

        internal_rows = self._internal_fills(run_key)
        used_fill_ids = {
            str(row.get("internal_fill_id"))
            for row in self._evidence.list_reconciliations(run_id=run_key)
            if row.get("status") == "matched" and row.get("internal_fill_id")
        }
        results = []
        for external in external_rows:
            result = {
                "source": source,
                "external_account_id": external_account_id,
                "trade_date": str(external.get("trade_date") or ""),
                "external_deal_id": str(external.get("external_deal_id") or ""),
                "batch_id": batch,
                "run_id": run_key,
                "internal_order_id": external.get("internal_order_id"),
                "internal_fill_id": None,
                "status": "unmatched",
                "blockers": [],
                "context_digest": str(external.get("context_digest") or ""),
                "comparison": {
                    "external": {
                        "order_id": external.get("external_order_id"),
                        "symbol": external.get("symbol"),
                        "side": external.get("side"),
                        "quantity": external.get("quantity"),
                        "price": external.get("price"),
                        "fee": external.get("fee"),
                        "gross_amount": external.get("gross_amount"),
                        "occurred_at": external.get("occurred_at"),
                    },
                    "candidates": [],
                    "matching_policy": {
                        "time_tolerance_seconds": self._time_tolerance,
                        "price_tolerance": self._price_tolerance,
                        "fee_tolerance": self._fee_tolerance,
                    },
                },
            }
            if not external.get("mapped") or not external.get("internal_order_id"):
                result["blockers"].append("UNMAPPED_EXTERNAL_ORDER")
                results.append(result)
                continue
            if not result["context_digest"]:
                result["blockers"].append("MISSING_PINNED_RUN_CONTEXT")
                result["status"] = "variance"
                results.append(result)
                continue
            context = external.get("run_context") or {}
            digest_payload = dict(context) if isinstance(context, Mapping) else {}
            digest_payload.pop("context_digest", None)
            context_order = digest_payload.pop("internal_order", None)
            order_context_digest = str(digest_payload.pop("order_context_digest", "") or "")
            canonical_context = json.dumps(
                digest_payload, ensure_ascii=False, sort_keys=True,
                separators=(",", ":"), allow_nan=False,
            )
            actual_context_digest = hashlib.sha256(canonical_context.encode("utf-8")).hexdigest()
            order_canonical = json.dumps(
                {"context_digest": result["context_digest"], "internal_order": context_order},
                ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False,
            )
            actual_order_digest = hashlib.sha256(order_canonical.encode("utf-8")).hexdigest()
            context_run = context.get("run") if isinstance(context, Mapping) else None
            if (not isinstance(context_run, Mapping) or not isinstance(context_order, Mapping)
                    or actual_context_digest != result["context_digest"]
                    or order_context_digest != actual_order_digest
                    or str(context_run.get("run_id") or "") != run_key
                    or str(context_order.get("order_id") or "") != str(external.get("internal_order_id") or "")
                    or str(context_order.get("code") or "") != str(external.get("internal_symbol") or "")
                    or str(context_order.get("side") or "").upper() != str(external.get("internal_side") or "").upper()
                    or int(context_order.get("quantity") or 0) != int(external.get("internal_order_quantity") or 0)
                    or int(context_order.get("filled_quantity") or 0) > int(external.get("internal_filled_quantity") or 0)
                    or str(context_order.get("signal_at") or "") != str(external.get("internal_order_signal_at") or "")):
                result["blockers"].append("PINNED_RUN_CONTEXT_DIGEST_OR_IDENTITY_MISMATCH")
                result["status"] = "variance"
                results.append(result)
                continue
            order_quantity = int(external.get("internal_order_quantity") or 0)
            filled_quantity = int(external.get("internal_filled_quantity") or 0)
            if (str(external.get("internal_symbol") or "") != str(external.get("symbol") or "")
                    or str(external.get("internal_side") or "").upper() != str(external.get("side") or "").upper()
                    or int(external.get("quantity") or 0) > order_quantity
                    or int(external.get("quantity") or 0) > filled_quantity):
                result["blockers"].append("EXTERNAL_DEAL_EXCEEDS_OR_CONFLICTS_WITH_INTERNAL_ORDER")
                result["status"] = "variance"
                results.append(result)
                continue
            normalized = external.get("raw_payload") or {}
            if (normalized.get("normalization_contract") != "v1-broker-fill/1"
                    or normalized.get("quantity_unit") != "bonds"
                    or normalized.get("price_unit") != "CNY_per_bond"
                    or normalized.get("fee_unit") != "CNY"):
                result["blockers"].append("BROKER_DEAL_NOT_NORMALIZED_TO_V1_CONTRACT")
                result["status"] = "variance"
                results.append(result)
                continue
            external_time = _aware_utc(external.get("occurred_at"))
            exchange_date = _exchange_trade_date(external.get("occurred_at"))
            if external_time is None or exchange_date is None:
                result["blockers"].append("EXTERNAL_TIMESTAMP_MISSING_TIMEZONE_OR_INVALID")
                result["status"] = "variance"
                results.append(result)
                continue
            if exchange_date != str(external.get("trade_date") or ""):
                result["blockers"].append("EXTERNAL_TRADE_DATE_MISMATCH")
                result["status"] = "variance"
                results.append(result)
                continue
            if external.get("fee") is None:
                result["blockers"].append("MISSING_VERIFIED_FEE")
                result["status"] = "variance"
                results.append(result)
                continue
            if external.get("gross_amount") is not None:
                raw = external.get("raw_payload") or {}
                if (raw.get("gross_amount_basis") != "price_times_quantity"
                        or raw.get("quantity_unit") != "bonds"):
                    result["blockers"].append("UNVERIFIED_GROSS_AMOUNT_BASIS")
                    result["status"] = "variance"
                    results.append(result)
                    continue
                expected_gross = float(external["price"]) * int(external["quantity"])
                if (not math.isfinite(expected_gross)
                        or abs(expected_gross - float(external["gross_amount"])) > max(0.02, expected_gross * 0.00001)):
                    result["blockers"].append("EXTERNAL_GROSS_AMOUNT_MISMATCH")
                    result["status"] = "variance"
                    results.append(result)
                    continue

            scoped = [
                fill for fill in internal_rows
                if str(fill.get("order_id")) == str(external.get("internal_order_id"))
                and str(fill.get("run_id")) == run_key
                and str(fill.get("fill_id")) not in used_fill_ids
            ]
            exact, near_miss = [], []
            for fill in scoped:
                fill_time = _aware_utc(fill.get("occurred_at"))
                if fill_time is None:
                    near_miss.append((fill, "INTERNAL_TIMESTAMP_MISSING_TIMEZONE_OR_INVALID"))
                    continue
                delta = abs((fill_time - external_time).total_seconds())
                same_identity = (
                    str(fill.get("code")) == str(external.get("symbol"))
                    and str(fill.get("side")).upper() == str(external.get("side")).upper()
                    and int(fill.get("quantity") or 0) == int(external.get("quantity") or 0)
                )
                same_economics = (
                    abs(float(fill.get("price") or 0) - float(external.get("price") or 0)) <= self._price_tolerance
                    and abs(float(fill.get("fee") or 0) - float(external.get("fee") or 0)) <= self._fee_tolerance
                )
                if same_identity and same_economics and delta <= self._time_tolerance:
                    exact.append((fill, delta))
                elif same_identity:
                    reasons = []
                    if not same_economics:
                        reasons.append("FILL_PRICE_OR_FEE_MISMATCH")
                    if delta > self._time_tolerance:
                        reasons.append("FILL_TIME_OUTSIDE_TOLERANCE")
                    near_miss.append((fill, ",".join(reasons)))
            result["comparison"]["candidates"] = [
                {"fill_id": str(fill.get("fill_id")), "time_delta_seconds": delta}
                for fill, delta in exact
            ]
            if len(exact) == 1:
                fill, delta = exact[0]
                result["status"] = "matched"
                result["internal_fill_id"] = str(fill["fill_id"])
                result["comparison"]["matched_fill"] = {
                    "fill_id": str(fill["fill_id"]),
                    "symbol": fill.get("code"), "side": fill.get("side"),
                    "quantity": fill.get("quantity"), "price": fill.get("price"),
                    "fee": fill.get("fee"), "occurred_at": fill.get("occurred_at"),
                    "time_delta_seconds": delta,
                }
                used_fill_ids.add(str(fill["fill_id"]))
            elif len(exact) > 1:
                result["status"] = "ambiguous"
                result["blockers"].append("MULTIPLE_EXACT_INTERNAL_FILL_CANDIDATES")
            else:
                result["status"] = "variance" if near_miss else "unmatched"
                if near_miss:
                    result["blockers"].append("NO_EXACT_INTERNAL_FILL_MATCH")
                    result["comparison"]["near_misses"] = [
                        {"fill_id": str(fill.get("fill_id")), "reason": reason}
                        for fill, reason in near_miss
                    ]
                else:
                    result["blockers"].append("NO_INTERNAL_FILL_FOR_MAPPED_ORDER")
            results.append(result)

        persisted = self._evidence.persist_reconciliations(results=results)
        return self._summary(run_key, batch, results, replayed=False, persistence=persisted)

    @staticmethod
    def _summary(run_id: str, batch_id: str, rows: list[Mapping[str, Any]],
                 replayed: bool, persistence: Mapping[str, Any] | None = None) -> dict[str, Any]:
        counts = {status: sum(row.get("status") == status for row in rows)
                  for status in ("matched", "unmatched", "ambiguous", "variance")}
        return {
            "run_id": run_id, "batch_id": batch_id, "counts": counts,
            "total": len(rows), "replayed": replayed,
            "persistence": dict(persistence or {}),
            "results": list(rows),
        }


__all__ = ["V1ExternalBrokerReconciliationService"]
