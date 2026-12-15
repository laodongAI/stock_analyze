import pytest

from backend.strategy_v2.application.backtest_review_parity import BacktestReviewParityService


class _Unavailable(ValueError):
    pass


class _Runs:
    def get_run(self, run_id):
        return {
            "run_id": run_id, "report_id": "report-1", "snapshot_id": "snap-1",
            "result": {"report_hash": "hash-1"},
        }

    def list_decision_evidence(self, run_id):
        return [{"evidence_id": "ev-1"}]


class _Reports:
    def get_report(self, report_id):
        return {
            "run_id": "run-1", "snapshot_id": "snap-1",
            "report_hash": "hash-1", "trade_reconstruction": {"closed_trades": []},
        }


class _Parity:
    def run_for_backtest(self, **kwargs):
        self.kwargs = kwargs
        return {"status": "matched"}


def test_backtest_review_parity_uses_same_run_evidence_and_pinned_v1_version():
    parity = _Parity()
    repository = object()
    service = BacktestReviewParityService(
        run_repository=_Runs(), report_repository=_Reports(),
        parity_service=parity, parity_repository=repository,
        unavailable_error=_Unavailable,
    )
    result = service.run("run-1", {"v1_strategy_id": "legacy", "v1_strategy_version": 3})
    assert result["status"] == "matched"
    assert parity.kwargs["v1_strategy_id"] == "legacy"
    assert parity.kwargs["v1_strategy_version"] == 3
    assert parity.kwargs["evidence_records"] == [{"evidence_id": "ev-1"}]
    assert parity.kwargs["repository"] is repository


def test_backtest_review_parity_rejects_report_hash_mismatch():
    class _BadReports(_Reports):
        def get_report(self, report_id):
            return {**super().get_report(report_id), "report_hash": "wrong"}
    service = BacktestReviewParityService(
        run_repository=_Runs(), report_repository=_BadReports(),
        parity_service=_Parity(), parity_repository=object(),
        unavailable_error=_Unavailable,
    )
    with pytest.raises(_Unavailable, match="report_hash"):
        service.run("run-1", {})
