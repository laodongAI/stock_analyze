# -*- coding: utf-8 -*-
"""Application orchestration for immutable V1 run-scoped review reports."""
from __future__ import annotations

from typing import Any, Callable, Mapping, Sequence


class V1StrategyRunReviewService:
    def __init__(
        self, *, review_repository: Any,
        internal_fill_reader: Callable[[str], list[Mapping[str, Any]]],
        reconciliation_reader: Callable[[str, str], list[Mapping[str, Any]]] | None = None,
        context_resolver: Any,
    ) -> None:
        self._reviews = review_repository
        self._fills = internal_fill_reader
        self._reconciliations = reconciliation_reader
        self._contexts = context_resolver

    def persist_review(
        self, *, run_context: Mapping[str, Any], report: Mapping[str, Any],
        source_fill_ids: Sequence[str] | None = None,
        reconciliation_batch_id: str | None = None,
    ) -> dict[str, Any]:
        run = run_context.get("run") if isinstance(run_context, Mapping) else None
        run_id = str((run or {}).get("run_id") or "").strip()
        if not run_id:
            raise ValueError("validated V1 run context is required")
        order_context = run_context.get("internal_order")
        if isinstance(order_context, Mapping):
            order_id = str(order_context.get("order_id") or "").strip()
            if not order_id:
                raise ValueError("review order context is missing its internal order ID")
            resolved_context = self._contexts.resolve(run_id=run_id, internal_order_id=order_id)
        else:
            resolved_context = self._contexts.resolve_run(run_id=run_id)
        if dict(resolved_context) != dict(run_context):
            raise ValueError("review context no longer matches the persisted V1 run lineage")
        # Review artifacts are run-scoped, not tied to whichever order happened
        # to be used to revalidate the run context.
        review_context = {
            key: value for key, value in dict(run_context).items()
            if key not in {"internal_order", "order_context_digest"}
        }
        available = self._fills(run_id)
        available_ids = {str(item.get("fill_id")) for item in available}
        selected_ids = sorted(available_ids if source_fill_ids is None
                              else {str(value) for value in source_fill_ids})
        if not set(selected_ids).issubset(available_ids):
            raise ValueError("review references a fill outside the validated V1 run")
        # A report linked to broker reconciliation must embed the exact persisted batch,
        # not merely store an unchecked batch identifier.
        reconciliations = []
        if reconciliation_batch_id:
            if self._reconciliations is None:
                raise ValueError("reconciliation reader is required when linking a broker batch")
            reconciliations = self._reconciliations(run_id, reconciliation_batch_id)
            if not reconciliations:
                raise ValueError("reconciliation batch does not exist for this V1 run")
            context_digest = str(run_context.get("context_digest") or "")
            if any(str(item.get("context_digest") or "") != context_digest
                   for item in reconciliations):
                raise ValueError("reconciliation batch run-context digest does not match this review")
        # The report is copied and enriched; the legacy pure calculator remains unchanged.
        payload = dict(report)
        if reconciliation_batch_id:
            payload["external_broker_reconciliation"] = {
                "batch_id": reconciliation_batch_id,
                "results": [dict(item) for item in reconciliations],
            }
        payload["provenance"] = {
            "run_id": run_id,
            "context_digest": str(run_context.get("context_digest") or ""),
            "source_fill_ids": selected_ids,
            "reconciliation_batch_id": reconciliation_batch_id,
            "report_contract": "v1-run-review/1",
        }
        return self._reviews.create_report(
            run_context=review_context, report=payload,
            source_fill_ids=selected_ids,
            reconciliation_batch_id=reconciliation_batch_id,
        )


__all__ = ["V1StrategyRunReviewService"]
