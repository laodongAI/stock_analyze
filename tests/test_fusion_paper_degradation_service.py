import json
from datetime import datetime, timedelta, timezone

import pytest

from application.services.fusion_paper_degradation import FusionPaperDegradationService


class _Repository:
    def __init__(self):
        self.rows = []
        self.alerts = {}
        now = datetime.now(timezone.utc)
        for index in range(20):
            self.rows.append((
                "strategy-a", 3, "123001", "bull", "baseline",
                100.0, 10, -10.0, (now - timedelta(days=index)).isoformat(),
            ))

    def list_closed_paper_positions_for_degradation(self):
        return self.rows

    def get_degradation_approval_evidence(self, strategy_id, version, regime, variant_key):
        return (json.dumps({
            "oos_baseline": {"oos_win_rate": 0.9, "oos_avg_return_pct": 0.2},
        }),)

    def insert_paper_degradation_alerts(self, values_list):
        inserted = []
        for values in values_list:
            key = (values[1], values[2], values[3], values[4], values[5], values[7], values[9])
            if key in self.alerts:
                inserted.append(False)
                continue
            self.alerts[key] = values
            inserted.append(True)
        return inserted

    def list_paper_degradation_alert_rows(self, strategy_id, limit):
        rows = list(self.alerts.values())
        if strategy_id:
            rows = [row for row in rows if row[1] == strategy_id]
        return sorted(rows, key=lambda row: row[15], reverse=True)[:limit]


def test_degradation_service_records_idempotent_win_rate_and_return_alerts():
    repository = _Repository()
    service = FusionPaperDegradationService(repository)

    first = service.evaluate_once(min_samples=20, window=20)
    second = service.evaluate_once(min_samples=20, window=20)

    assert first["evaluated_groups"] == 1
    assert first["alerts_count"] == 2
    assert second["alerts_count"] == 0
    assert {row["metric"] for row in first["alerts_created"]} == {
        "win_rate", "avg_return_pct",
    }
    listed = service.list_alerts("strategy-a", 10)
    assert len(listed["alerts"]) == 2


@pytest.mark.parametrize("kwargs", [
    {"min_samples": 4, "window": 20},
    {"min_samples": 20, "window": 10},
    {"min_samples": 20, "window": 501},
    {"min_samples": 20, "window": 20, "win_rate_tolerance": 1.1},
])
def test_degradation_service_rejects_invalid_monitoring_policy(kwargs):
    service = FusionPaperDegradationService(_Repository())
    with pytest.raises(ValueError):
        service.evaluate_once(**kwargs)
