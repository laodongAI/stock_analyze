from __future__ import annotations

import json

from backend.strategy_v2.application.review_report_builder import build_review_report
from backend.strategy_v2.domain.review import EvidenceScope


def test_review_builder_keeps_post_hoc_evidence_and_never_invents_node_attribution():
    losses = {
        "trades": 1, "pnl": -100.0, "causes": [{"cause": "no_volume", "trades": 1}],
        "items": [{
            "trade_id": "trade-1", "code": "123001", "cause_labels": ["无放量反弹"],
            "causes": ["no_volume"], "pnl": -100.0, "ret": -0.01,
        }],
    }
    missed_buys = {
        "in_pool": 1, "items": [{
            "code": "123001", "at": "2026-10-05 10:00:00", "status": "uncovered",
            "reason": "规则未覆盖", "gain": 0.012, "missed": ["量能不足"],
        }], "marks": [],
    }
    missed_sells = {
        "count": 1, "items": [{
            "trade_id": "trade-2", "code": "123001", "zone_bars": 2,
            "blocking": ["kdj_top_turn"], "gap": 0.01,
        }], "marks": [],
    }
    report = build_review_report(
        report_id="review-1", run_id="run-1", snapshot_id="snapshot-1",
        strategy_version_refs={"trade": {"asset_id": "asset-1", "version": 2}},
        generated_at="2026-12-14T10:00:00+08:00",
        losses=losses, missed_buys=missed_buys, missed_sells=missed_sells,
    )
    assert report.run_id == "run-1" and report.snapshot_id == "snapshot-1"
    assert len(report.metric_definitions) == 3
    assert len(report.findings) == 3
    for finding in report.findings:
        assert finding.post_hoc is True
        assert finding.attributed is False
        assert finding.node_id is None and finding.ast_path is None
        assert len(finding.evidence) == 1
        assert finding.evidence[0].scope is EvidenceScope.POST_HOC
        assert finding.evidence[0].payload_hash
        assert json.loads(finding.evidence[0].payload_json)
    assert all(metric.uses_future_data for metric in report.metric_definitions)
    metadata = json.loads(report.metadata_json)
    assert metadata["finding_count"] == 3
    assert "node_evaluation" in metadata["attribution_policy"]
