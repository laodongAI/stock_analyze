import pytest

from backend.strategy_v2.application.suite_service import StrategySuiteService


class _Repository:
    def create_suite(self, name, bindings):
        return {"suite_id": "suite-1", "name": name, "bindings": dict(bindings)}

    def create_version(self, suite_id, bindings):
        return {"suite_id": suite_id, "version": 2, "bindings": dict(bindings)}

    def approve(self, suite_id, version, report_id, actor):
        return {"approval_id": "approval-1", "report_id": report_id, "actor": actor}

    def create_snapshot(self, suite_id, version, approval_id):
        return {"snapshot_id": "snapshot-1", "approval_id": approval_id}

    def list_suites(self, limit):
        return [{"suite_id": "suite-1"}][:limit]

    def get_version(self, suite_id, version):
        return {"suite_id": suite_id, "version": version}

    def get_snapshot(self, snapshot_id):
        return {"snapshot_id": snapshot_id}

    def list_events(self, suite_id):
        return [{"suite_id": suite_id}]


class _RiskReview:
    def review(self, suite_id, version, *, backtest_report_id=None):
        return {"suite_id": suite_id, "version": version, "report_id": backtest_report_id}


def _service():
    return StrategySuiteService(_Repository(), _RiskReview())


def test_suite_creation_requires_exact_version_bindings_object():
    service = _service()
    with pytest.raises(ValueError, match="bindings"):
        service.create_suite({"name": "demo", "bindings": []})
    result = service.create_suite({"name": "demo", "bindings": {
        "selection": {"strategy_id": "s1", "version": 1},
    }})
    assert result["suite_id"] == "suite-1"


def test_suite_approval_requires_actor_and_report():
    service = _service()
    with pytest.raises(ValueError, match="report_id"):
        service.approve("suite-1", 1, {"actor": "reviewer"})
    result = service.approve("suite-1", 1, {"report_id": "r1", "actor": "reviewer"})
    assert result["approval_id"] == "approval-1"


def test_suite_snapshot_and_risk_review_are_application_use_cases():
    service = _service()
    review = service.risk_review("suite-1", 1, {"backtest_report_id": "bt-1"})
    snapshot = service.create_snapshot("suite-1", 1, {"approval_id": "approval-1"})
    assert review["report_id"] == "bt-1"
    assert snapshot["approval_id"] == "approval-1"
