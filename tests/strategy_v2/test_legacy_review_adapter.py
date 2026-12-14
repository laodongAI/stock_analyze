from backend.strategy_v2.application.legacy_review_adapter import adapt_legacy_review
import json

import pytest

from backend.strategy_v2.domain.review import EvidenceScope


def test_legacy_review_import_preserves_post_hoc_boundary_and_no_fake_node_attribution():
    legacy = {
        "params": {
            "swing_pct": 0.008, "horizon_bars": 12,
            "sell_gap_pct": 0.005, "near_pct": 0.005, "near_bars": 6,
        },
        "losses": {"items": [{
            "trade_id": "trade-loss-1", "code": "123001", "causes": ["no_volume"],
            "cause_labels": ["未放量"], "pnl": -120.0,
        }]},
        "missed_buys": {"items": [{
            "code": "123001", "at": "2026-12-01 10:00:00",
            "status": "uncovered", "status_key": "uncovered", "gain": 0.012,
            "reason": "规则未覆盖",
        }]},
        "missed_sells": {"items": [{
            "trade_id": "trade-sell-1", "code": "123001",
            "peak_at": "2026-12-01 10:30:00", "gap": 0.01,
            "note": "顶部区域内没有满足卖出条件",
        }]},
    }
    report = adapt_legacy_review(
        legacy, run_id="run-v2-1", snapshot_id="snapshot-v2-1",
        strategy_version_refs={"sell": {"asset_id": "sell-1", "version": 2}},
        generated_at="2026-12-14T12:00:00+08:00",
    )

    assert report.source == "legacy_import"
    assert report.run_id == "run-v2-1"
    assert report.snapshot_id == "snapshot-v2-1"
    assert len(report.findings) == 3

    loss = next(item for item in report.findings if item.category == "loss_attribution")
    missed_buy = next(item for item in report.findings if item.category == "missed_buy")
    missed_sell = next(item for item in report.findings if item.category == "missed_sell")
    assert loss.attributed is False
    assert loss.node_id is None
    assert loss.evidence[0].scope is EvidenceScope.LEGACY_UNVERIFIED
    assert missed_buy.post_hoc is True
    assert missed_buy.evidence[0].scope is EvidenceScope.POST_HOC
    assert missed_sell.post_hoc is True
    assert missed_sell.evidence[0].scope is EvidenceScope.POST_HOC
    assert all(metric.uses_future_data for metric in report.metric_definitions)
    assert report.metric_definitions[0].parameters["merge_contiguous_episodes"] is True
    assert "same trading day" in report.metric_definitions[0].observation_window
    assert report.metric_definitions[1].parameters["too_fast"].startswith("no subsequent bar")
    assert report.metric_definitions[2].parameters["multi_cause"] is True
    metadata = json.loads(report.metadata_json)
    assert metadata["legacy_rules_digest"] is None
    assert json.loads(metadata["legacy_report_json"])["missed_buys"]["items"][0]["gain"] == 0.012
    raw_missed_buy = json.loads(missed_buy.evidence[0].payload_json)
    assert raw_missed_buy["gain"] == 0.012
    assert missed_buy.evidence[0].payload_hash
    assert len(missed_buy.evidence[0].payload_hash) == 64


def test_legacy_review_import_requires_explicit_v2_run_and_snapshot_mapping():
    try:
        adapt_legacy_review(
            {}, run_id="", snapshot_id="snapshot",
            strategy_version_refs={}, generated_at="2026-12-14T12:00:00+08:00",
        )
    except ValueError as exc:
        assert "run_id and snapshot_id" in str(exc)
    else:
        raise AssertionError("missing V2 provenance must be rejected")



def test_legacy_review_adapter_rejects_malformed_parameters_and_items():
    with pytest.raises(ValueError, match="horizon_bars"):
        adapt_legacy_review(
            {"params": {"horizon_bars": 0}},
            run_id="run-1", snapshot_id="snap-1",
            strategy_version_refs={}, generated_at="2026-12-14T12:00:00+08:00",
        )
    with pytest.raises(ValueError, match="missed_buys.items"):
        adapt_legacy_review(
            {"missed_buys": {"items": ["not-an-object"]}},
            run_id="run-1", snapshot_id="snap-1",
            strategy_version_refs={}, generated_at="2026-12-14T12:00:00+08:00",
        )
    with pytest.raises(ValueError, match="params must be an object"):
        adapt_legacy_review(
            {"params": []},
            run_id="run-1", snapshot_id="snap-1",
            strategy_version_refs={}, generated_at="2026-12-14T12:00:00+08:00",
        )
