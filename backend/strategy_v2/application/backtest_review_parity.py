"""Application use case for V1/V2 review parity on the same persisted run evidence."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any


class BacktestReviewParityService:
    def __init__(self, *, run_repository: Any, report_repository: Any,
                 parity_service: Any, parity_repository: Any,
                 unavailable_error: type[BaseException]) -> None:
        self._runs = run_repository
        self._reports = report_repository
        self._parity = parity_service
        self._parity_repository = parity_repository
        self._unavailable = unavailable_error

    def run(self, run_id: str, payload: Mapping[str, Any]) -> dict[str, Any]:
        run = self._runs.get_run(run_id)
        evidence = self._runs.list_decision_evidence(run_id)
        report_id = run.get("report_id")
        report = self._reports.get_report(report_id) if report_id else None
        run_result = run.get("result") if isinstance(run.get("result"), Mapping) else {}
        if (
            not isinstance(report, Mapping)
            or report.get("run_id") != run.get("run_id")
            or report.get("snapshot_id") != run.get("snapshot_id")
            or not run_result.get("report_hash")
            or run_result.get("report_hash") != report.get("report_hash")
        ):
            raise self._unavailable(
                "回测原始报告缺失或与当前 run/snapshot/report_hash 不一致"
            )
        return self._parity.run_for_backtest(
            run=run, evidence_records=evidence,
            v2_trade_reconstruction=report.get("trade_reconstruction"),
            v1_strategy_id=str(payload.get("v1_strategy_id") or ""),
            v1_strategy_version=payload.get("v1_strategy_version"),
            repository=self._parity_repository,
        )


__all__ = ["BacktestReviewParityService"]
