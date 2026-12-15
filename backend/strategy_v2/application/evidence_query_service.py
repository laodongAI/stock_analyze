"""Application queries for immutable strategy execution and broker evidence."""
from __future__ import annotations

from typing import Any


class EvidenceQueryError(LookupError):
    """A requested run or evidence record does not exist or is inconsistent."""


class StrategyEvidenceQueryService:
    """Coordinate repository reads and enforce cross-record evidence invariants."""

    def __init__(
        self, *, runs: Any, reviews: Any, parity: Any, reports: Any,
        paper_accounts: Any, broker_evidence: Any, monitor_pools: Any,
    ) -> None:
        self.runs = runs
        self.reviews = reviews
        self.parity = parity
        self.reports = reports
        self.paper_accounts = paper_accounts
        self.broker_evidence = broker_evidence
        self.monitor_pools = monitor_pools

    def latest_review_for_run(self, run_id: str) -> dict[str, Any]:
        run = self.runs.get_run(run_id)
        review = self.reviews.get_latest_for_run(run_id)
        if review is None:
            raise EvidenceQueryError("该回测尚未生成 V2 复盘报告")
        if review.get("snapshot_id") != run.get("snapshot_id"):
            raise EvidenceQueryError("复盘报告与回测快照绑定不一致")
        return review

    def review_report(self, report_id: str) -> dict[str, Any]:
        report = self.reviews.get_report(report_id)
        if report is None:
            raise EvidenceQueryError("V2 复盘报告不存在")
        return report

    def parity_reports(self, *, run_id: str | None, limit: int) -> list[dict[str, Any]]:
        return self.parity.list_reports(run_id=run_id, limit=limit)

    def parity_report(self, report_id: str) -> dict[str, Any]:
        report = self.parity.get_report(report_id)
        if report is None:
            raise EvidenceQueryError("V1/V2 parity 报告不存在")
        return report

    def assess_parity(
        self, report_id: str, *, reviewer: str, explanations: list[Any], accept: bool,
    ) -> dict[str, Any]:
        return self.parity.assess(
            report_id, reviewer=reviewer, explanations=explanations, accept=accept,
        )

    def monitor_snapshots(self, pool_id: str, limit: int) -> list[dict[str, Any]]:
        return self.monitor_pools.list_snapshots(pool_id, limit)

    def monitor_snapshot(self, snapshot_id: str) -> dict[str, Any]:
        snapshot = self.monitor_pools.get_snapshot(snapshot_id)
        if snapshot is None:
            raise EvidenceQueryError("监控池快照不存在")
        return snapshot

    def backtest_report(self, report_id: str) -> dict[str, Any]:
        report = self.reports.get_report(report_id)
        if report is None:
            raise EvidenceQueryError("回测报告不存在")
        return report

    def paper_orders(self, run_id: str) -> dict[str, Any]:
        run = self.runs.get_run(run_id)
        account_id = str(run.get("account_id") or "")
        if not account_id:
            raise EvidenceQueryError("运行实例没有关联持久化模拟账户")
        return {
            "run_id": run_id,
            "snapshot_id": run.get("snapshot_id"),
            "account_id": account_id,
            "orders": self.paper_accounts.list_account_orders(account_id, run_id=run_id),
        }

    def external_order_mappings(
        self, *, external_account_id: str, run_id: str | None,
    ) -> list[dict[str, Any]]:
        return self.broker_evidence.list_order_mappings(
            source="eastmoney", external_account_id=external_account_id, run_id=run_id,
        )

    def external_deals(
        self, *, external_account_id: str, run_id: str | None,
    ) -> list[dict[str, Any]]:
        return self.broker_evidence.list_account_fills(
            source="eastmoney", external_account_id=external_account_id, run_id=run_id,
        )
