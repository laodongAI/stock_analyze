from __future__ import annotations

import pytest

from backend.strategy_v2.application.review_parity import build_parity_report


FINGERPRINT = {
    "market_snapshot_hash": "market-1",
    "strategy_parameters_hash": "params-1",
    "trade_input_hash": "trades-1",
    "event_input_hash": "events-1",
}


def _outputs():
    return {
        "losses": {"trades": 1, "items": [{"trade_id": "t1", "causes": ["no_volume"]}]},
        "missed_buys": {"episodes": 2, "items": [{"code": "123001", "at": "10:00"}]},
        "missed_sells": {"count": 1, "too_fast": 0, "items": [{"trade_id": "t2"}]},
    }


def test_parity_report_marks_identical_outputs_and_hashes_same_inputs():
    outputs = _outputs()
    report = build_parity_report(
        v1_outputs=outputs, v2_outputs=outputs, input_fingerprint=FINGERPRINT,
    )
    assert report["status"] == "parity"
    assert report["same_input"] is True
    assert report["summary"] == {
        "equal_metrics": 3, "total_metrics": 3, "difference_count": 0,
    }
    assert all(item["v1_sha256"] == item["v2_sha256"] for item in report["metrics"].values())


def test_parity_report_exposes_path_level_differences():
    v1 = _outputs()
    v2 = _outputs()
    v2["missed_buys"]["items"][0]["gain"] = 0.012
    report = build_parity_report(v1_outputs=v1, v2_outputs=v2, input_fingerprint=FINGERPRINT)
    assert report["status"] == "diverged"
    assert report["metrics"]["missed_buys"]["difference_count"] == 1
    assert report["metrics"]["missed_buys"]["differences"][0]["path"].endswith(".gain")


def test_parity_report_refuses_comparison_without_shared_input_provenance():
    with pytest.raises(ValueError, match="fingerprints"):
        build_parity_report(
            v1_outputs=_outputs(), v2_outputs=_outputs(),
            input_fingerprint={"market_snapshot_hash": "market-1"},
        )
