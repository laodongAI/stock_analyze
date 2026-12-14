from dataclasses import FrozenInstanceError

import pytest

from backend.strategy_v2.domain.review import (
    EvidenceReference,
    EvidenceScope,
    ReviewFinding,
    ReviewMetricDefinition,
    ReviewReport,
)


def test_decision_evidence_rejects_observation_after_as_of():
    with pytest.raises(ValueError, match="after data_as_of"):
        EvidenceReference(
            evidence_id="ev-1",
            source_kind="feature_snapshot",
            source_id="snapshot-1",
            scope=EvidenceScope.AS_OF_DECISION,
            observed_at="2026-12-14T10:01:00+08:00",
            data_as_of="2026-12-14T10:00:00+08:00",
        )


def test_decision_evidence_requires_timezone_and_as_of():
    with pytest.raises(ValueError, match="requires data_as_of"):
        EvidenceReference("ev-1", "feature", "f-1", EvidenceScope.AS_OF_DECISION)
    with pytest.raises(ValueError, match="include timezone"):
        EvidenceReference(
            "ev-2", "feature", "f-2", EvidenceScope.AS_OF_DECISION,
            observed_at="2026-12-14T10:00:00",
            data_as_of="2026-12-14T10:01:00",
        )


def test_node_attribution_requires_exact_node_version_ast_and_trace():
    evidence = EvidenceReference(
        "ev-node", "node_evaluation", "eval-1", EvidenceScope.AS_OF_DECISION,
        observed_at="2026-12-14T10:00:00+08:00",
        data_as_of="2026-12-14T10:00:00+08:00",
    )
    finding = ReviewFinding(
        finding_id="finding-1", category="missed_exit", severity="warning",
        summary="节点未满足卖出条件", evidence=(evidence,),
        node_id="indicator.macd_hist.gt", node_version=1, ast_path="$.args[0]",
        attributed=True,
    )
    assert finding.attributed is True


def test_legacy_finding_cannot_claim_node_attribution_without_trace():
    with pytest.raises(ValueError, match="node_evaluation"):
        ReviewFinding(
            finding_id="legacy-1", category="loss", severity="info",
            summary="旧版亏损归因", node_id="indicator.macd_hist.gt",
            node_version=1, ast_path="$.args[0]", attributed=True,
        )


def test_post_hoc_finding_requires_post_hoc_evidence():
    as_of = EvidenceReference(
        "ev-asof", "decision", "decision-1", EvidenceScope.AS_OF_DECISION,
        data_as_of="2026-12-14T10:00:00+08:00",
    )
    with pytest.raises(ValueError, match="post_hoc evidence"):
        ReviewFinding(
            finding_id="missed-1", category="missed_buy", severity="info",
            summary="事后发现上涨机会", evidence=(as_of,), post_hoc=True,
        )


def test_review_metric_records_future_data_and_formula_version():
    metric = ReviewMetricDefinition(
        metric_id="missed_buy.swing_capture", version=1,
        formula="forward_max_close / close - 1",
        observation_window="12 completed 5m bars",
        price_basis="unadjusted close", uses_future_data=True,
        includes_costs=False, parameters={"swing_pct": 0.008},
    )
    assert metric.uses_future_data is True
    with pytest.raises(FrozenInstanceError):
        metric.version = 2


def test_review_report_requires_run_and_snapshot_references():
    report = ReviewReport(
        report_id="review-1", run_id="run-1", snapshot_id="snapshot-1",
        strategy_version_refs={}, metric_definitions=(), findings=(),
        generated_at="2026-12-14T12:00:00+08:00",
    )
    assert report.source == "automatic"
