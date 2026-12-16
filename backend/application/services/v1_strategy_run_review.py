# -*- coding: utf-8 -*-
"""Application orchestration for immutable V1 run-scoped review reports."""
from __future__ import annotations

from typing import Any, Callable, Mapping, Sequence


class V1StrategyRunReviewService:
    def __init__(
        self, *, review_repository: Any,
        internal_fill_reader: Callable[[str], list[Mapping[str, Any]]],
    ) -> None:
        self._reviews = review_repository
        self._fills = internal_fill_reader

    def persist_review(
        self, *, run_context: Mapping[str, Any], report: Mapping[str, Any],
        source_fill_ids: Sequence[str] | None = None,
        reconciliation_batch_id: str | None = None,
    ) -> dict[str, Any]:
        run = run_context.get("run") if isinstance(run_context, Mapping) else None
        run_id = str((run or {}).get("run_id") or "").strip()
        if not run_id:
            raise ValueError("validated V1 run context is required")
        available = self._fills(run_id)
        available_ids = {str(item.get("fill_id")) for item in available}
        selected_ids = sorted(available_ids if source_fill_ids is None
                              else {str(value) for value in source_fill_ids})
        if not set(selected_ids).issubset(available_ids):
            raise ValueError("review references a fill outside the validated V1 run")
        # The report is copied and enriched; the legacy pure calculator remains unchanged.
        payload = dict(report)
        payload["provenance"] = {
            "run_id": run_id,
            "context_digest": str(run_context.get("context_digest") or ""),
            "source_fill_ids": selected_ids,
            "reconciliation_batch_id": reconciliation_batch_id,
            "report_contract": "v1-run-review/1",
        }
        return self._reviews.create_report(
            run_context=run_context, report=payload,
            source_fill_ids=selected_ids,
            reconciliation_batch_id=reconciliation_batch_id,
        )


__all__ = ["V1StrategyRunReviewService"]
