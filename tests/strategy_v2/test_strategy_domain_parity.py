from backend.strategy_v2.application.strategy_domain_parity import (
    STRATEGY_PARITY_DOMAINS,
    build_strategy_parity_matrix,
    compare_strategy_domain,
)


def test_domain_runner_uses_identical_frozen_inputs_and_isolated_copies():
    seen = []
    inputs = {"bars": [{"close": 10.0}], "parameters": {"threshold": 2}}

    def v1(payload):
        seen.append(("v1", payload["bars"][0]["close"]))
        payload["bars"][0]["close"] = -1
        return {"signal": "buy", "score": 0.8}

    def v2(payload):
        seen.append(("v2", payload["bars"][0]["close"]))
        return {"signal": "buy", "score": 0.8}

    result = compare_strategy_domain(
        "buy", inputs=inputs, v1_runner=v1, v2_runner=v2,
    )
    assert result["status"] == "parity"
    assert result["same_input"] is True
    assert result["input_sha256"]
    assert seen == [("v1", 10.0), ("v2", 10.0)]
    assert inputs["bars"][0]["close"] == 10.0


def test_matrix_never_marks_missing_domains_as_passed():
    matrix = build_strategy_parity_matrix({
        "selection": {
            "inputs": {"candidate": "same"},
            "v1_runner": lambda value: value,
            "v2_runner": lambda value: value,
        },
    })
    assert tuple(matrix["domains"]) == STRATEGY_PARITY_DOMAINS
    assert matrix["domains"]["selection"]["status"] == "parity"
    assert matrix["domains"]["buy"]["status"] == "not_run"
    assert matrix["status"] == "not_proven"
    assert matrix["accepted"] is False
    assert matrix["summary"]["not_run"] == 6


def test_matrix_reports_divergence_and_runner_errors_without_false_acceptance():
    matrix = build_strategy_parity_matrix({
        "sell": {
            "inputs": {"bar": 1},
            "v1_runner": lambda value: {"signal": "sell"},
            "v2_runner": lambda value: {"signal": "hold"},
        },
        "risk": {
            "inputs": {"position": 1},
            "v1_runner": lambda value: value,
            "v2_runner": lambda value: (_ for _ in ()).throw(RuntimeError("missing evidence")),
        },
    })
    assert matrix["domains"]["sell"]["status"] == "diverged"
    assert matrix["domains"]["risk"]["status"] == "execution_error"
    assert matrix["accepted"] is False


def test_domain_input_fingerprint_normalizes_non_finite_market_values():
    import math

    result = compare_strategy_domain(
        "selection", inputs={"warmup_indicator": float("nan")},
        v1_runner=lambda value: {"value": math.isnan(value["warmup_indicator"])},
        v2_runner=lambda value: {"value": math.isnan(value["warmup_indicator"])},
    )
    assert result["status"] == "parity"
    assert result["input_sha256"]
