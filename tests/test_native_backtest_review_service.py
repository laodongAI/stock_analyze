from types import SimpleNamespace

import pytest

from backend.strategy_v2.application.native_backtest_review import (
    NativeBacktestReviewService,
    NativeReviewConflict,
)


class _Unavailable(Exception):
    pass


class _ReconstructionError(Exception):
    pass


class _Runs:
    def __init__(self, evidence):
        self.evidence = evidence

    def get_run(self, run_id):
        return {
            "status": "completed", "report_id": "report-1",
            "snapshot_id": "snap-1", "account_id": "acct-1",
            "finished_at": "2026-12-15T10:00:00+08:00",
        }

    def list_decision_evidence(self, run_id):
        return self.evidence

    def list_events(self, run_id):
        return []


class _Backtests:
    def __init__(self, evidence):
        self.report = {
            "run_id": "run-1", "snapshot_id": "snap-1",
            "decision_evidence_manifest": [{
                "evidence_id": "ev-1", "symbol": "123001",
                "timeframe": "5m", "bar_timestamp": "2026-12-15T09:35:00+08:00",
                "payload_hash": "hash-1",
            }],
            "fills": [], "orders": [],
            "trade_reconstruction": {"timeframe": "5m"},
            "market_bar_manifest": {
                "complete": False, "bar_count": 0, "expected_bar_count": len(evidence),
            },
            "window_end": "2026-12-15T15:00:00+08:00",
        }

    def get_report(self, report_id):
        return self.report


class _Accounts:
    def list_account_fills(self, account_id, *, run_id):
        return []

    def list_account_orders(self, account_id, *, run_id):
        return []

    def list_account_events(self, account_id, *, run_id):
        return []


class _ContextBuilder:
    def build(self, **kwargs):
        return SimpleNamespace(evidence_manifest_hash="evidence-hash")


class _Calculator:
    def calculate(self, context, *, report_id, generated_at):
        return {"report_id": report_id, "generated_at": generated_at}


class _Reviews:
    def save_report(self, report):
        return {**report, "saved": True}


def _service(*, evidence=None, differences=None):
    evidence = evidence or [{
        "evidence_id": "ev-1", "symbol": "123001", "timeframe": "5m",
        "bar_timestamp": "2026-12-15T09:35:00+08:00", "payload_hash": "hash-1",
        "payload": {"fills": []},
    }]
    calls = {}
    def rebuild(*args, **kwargs):
        calls["rebuild"] = kwargs
        return {"round_trips": []}
    def compare(*args, **kwargs):
        return differences or []
    service = NativeBacktestReviewService(
        run_repository=_Runs(evidence),
        backtest_report_repository=_Backtests(evidence),
        paper_account_repository=_Accounts(),
        context_builder=_ContextBuilder(), calculation_service=_Calculator(),
        review_repository=_Reviews(), strategy_repository=object(),
        rebuild_round_trips=rebuild,
        compare_round_trip_reconstructions=compare,
        unavailable_error=_Unavailable,
        reconstruction_error=_ReconstructionError,
    )
    return service, calls


def test_native_review_checks_evidence_and_persists_report():
    service, calls = _service()
    report = service.create("run-1")
    assert report["saved"] is True
    assert report["report_id"].startswith("v2-review-")
    assert calls["rebuild"]["timeframe"] == "5m"
    assert calls["rebuild"]["market_bars_complete"] is False


def test_native_review_rejects_manifest_mismatch():
    evidence = [{
        "evidence_id": "ev-other", "symbol": "123001", "timeframe": "5m",
        "bar_timestamp": "2026-12-15T09:35:00+08:00",
        "payload_hash": "wrong", "payload": {"fills": []},
    }]
    service, _ = _service(evidence=evidence)
    with pytest.raises(_Unavailable, match="manifest"):
        service.create("run-1")


def test_native_review_returns_structured_fifo_difference():
    service, _ = _service(differences=[{"fill_id": "f1", "field": "quantity"}])
    with pytest.raises(NativeReviewConflict) as error:
        service.create("run-1")
    assert error.value.detail["differences"][0]["fill_id"] == "f1"
