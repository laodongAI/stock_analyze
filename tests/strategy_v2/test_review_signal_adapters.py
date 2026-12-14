from __future__ import annotations

import pandas as pd
import pytest

from backend.strategy_v2.application.review_signal_adapters import (
    ReviewSignalAdapterError,
    V1IndicatorReviewSignalAdapter,
    V2NativeReviewSignalAdapter,
)


def test_v2_native_adapter_preserves_unknown_and_never_coerces_to_legacy_booleans():
    evidence = {
        "strategy_bindings": {
            kind: {"asset_id": f"{kind}-asset", "version": 2, "content_hash": f"{kind}-hash"}
            for kind in ("selection", "buy", "sell", "risk")
        },
        "v2_native_decision": {
            "semantics": "v2_expression_truth",
            "signal": "BLOCKED",
            "reason_code": "RISK_RULE_BLOCKED",
            "reason": "risk input unavailable",
            "truth": {
                "selection": "true", "buy": "true",
                "sell": "unknown", "risk": "unknown",
            },
            "reasons": {
                "selection": "selected", "buy": "buy matched",
                "sell": "sell data missing", "risk": "risk data missing",
            },
            "position_quantity_before_decision": 0,
        },
    }
    adapted = V2NativeReviewSignalAdapter().adapt(evidence)
    assert adapted["semantics"] == "v2_expression_truth"
    assert adapted["truth"]["sell"] == "unknown"
    assert adapted["truth"]["risk"] == "unknown"
    assert "kdj_at_bottom" not in adapted
    assert adapted["adapter_version"] == "1.0.0"


def test_v2_native_adapter_rejects_missing_or_booleanized_legacy_semantics():
    adapter = V2NativeReviewSignalAdapter()
    with pytest.raises(ReviewSignalAdapterError, match="V2 原生"):
        adapter.adapt({"decision": {"signal": "BUY"}})
    evidence = {
        "strategy_bindings": {
            kind: {"asset_id": f"{kind}-asset", "version": 1, "content_hash": f"{kind}-hash"}
            for kind in ("selection", "buy", "sell", "risk")
        },
        "v2_native_decision": {
            "semantics": "v2_expression_truth",
            "truth": {"selection": True, "buy": False, "sell": False, "risk": True},
            "reasons": {},
        },
    }
    with pytest.raises(ReviewSignalAdapterError, match="TRUE/FALSE/UNKNOWN"):
        adapter.adapt(evidence)


def test_v1_indicator_adapter_requires_explicit_legacy_feature_frame():
    with pytest.raises(ReviewSignalAdapterError, match="非空"):
        V1IndicatorReviewSignalAdapter().adapt(pd.DataFrame())


def test_v2_native_adapter_rejects_missing_immutable_strategy_content_hash():
    evidence = {
        "strategy_bindings": {
            kind: {"asset_id": f"{kind}-asset", "version": 1}
            for kind in ("selection", "buy", "sell", "risk")
        },
        "v2_native_decision": {
            "semantics": "v2_expression_truth",
            "truth": {"selection": "true", "buy": "true", "sell": "false", "risk": "true"},
            "reasons": {},
        },
    }
    with pytest.raises(ReviewSignalAdapterError, match="content_hash"):
        V2NativeReviewSignalAdapter().adapt(evidence)
