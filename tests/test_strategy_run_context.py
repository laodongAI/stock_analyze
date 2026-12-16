from __future__ import annotations

import pytest

from application.services.strategy_run_context import (
    StrategyRunContextError,
    StrategyRunContextResolver,
    V1ExternalBrokerMappingService,
)


def _fixture():
    refs = {
        "selection": {"strategy_id": "sel.v1", "version": 2},
        "buy": {"strategy_id": "buy.v1", "version": 3},
        "sell": {"strategy_id": "sell.v1", "version": 4},
        "risk": {"strategy_id": "risk.v1", "version": 1},
    }
    versions = {
        "combo.v1": {
            "strategy_id": "combo.v1", "version": 5, "kind": "combination",
            "digest": "combo-digest-5", "lifecycle": "approved",
            "snapshot": {"definition": {"refs": refs}},
        },
        "sel.v1": {
            "strategy_id": "sel.v1", "version": 2, "kind": "selection",
            "digest": "selection-digest-2", "lifecycle": "approved",
            "snapshot": {"definition": {}},
        },
        "buy.v1": {
            "strategy_id": "buy.v1", "version": 3, "kind": "buy",
            "digest": "buy-digest-3", "lifecycle": "approved",
            "snapshot": {"definition": {}},
        },
        "sell.v1": {
            "strategy_id": "sell.v1", "version": 4, "kind": "sell",
            "digest": "sell-digest-4", "lifecycle": "approved",
            "snapshot": {"definition": {}},
        },
        "risk.v1": {
            "strategy_id": "risk.v1", "version": 1, "kind": "risk",
            "digest": "risk-digest-1", "lifecycle": "approved",
            "snapshot": {"definition": {}},
        },
    }
    codes = [f"110{i:03d}" for i in range(10)]
    run = {
        "run_id": "run-1", "state": "prepared",
        "combination_id": "combo.v1", "combination_version": 5,
        "selection_run_id": "selection-run-1",
    }
    selection = {
        "header": {
            "run_id": "selection-run-1", "combination_id": "combo.v1",
            "combination_version": 5, "selection_strategy_id": "sel.v1",
            "selection_version": 2, "rule_version": "selection-digest-2",
            "selected_count": 10, "state": "ready",
        },
        "items": [
            {"code": code, "rank_order": index + 1, "selected": 1,
             "score": 100 - index, "reason": ["ranked"]}
            for index, code in enumerate(codes)
        ],
    }
    order = {
        "run_id": "run-1", "order_id": "order-1", "code": codes[0],
        "side": "BUY", "quantity": 100, "filled": 20, "status": "partial",
    }
    resolver = StrategyRunContextResolver(
        run_reader=lambda run_id: run if run_id == "run-1" else None,
        strategy_reader=lambda strategy_id, version: versions.get(strategy_id)
        if versions.get(strategy_id, {}).get("version") == version else None,
        selection_reader=lambda selection_run_id: selection if selection_run_id == "selection-run-1" else None,
        order_reader=lambda run_id, order_id: order if (run_id, order_id) == ("run-1", "order-1") else None,
    )
    return resolver, run, versions, selection, order


def test_resolves_full_four_part_run_context_and_stable_digest():
    resolver, *_ = _fixture()
    first = resolver.resolve(run_id="run-1", internal_order_id="order-1")
    second = resolver.resolve(run_id="run-1", internal_order_id="order-1")
    assert first == second
    assert set(first["strategy_refs"]) == {"selection", "buy", "sell", "risk"}
    assert first["strategy_refs"]["sell"] == {
        "strategy_id": "sell.v1", "version": 4, "digest": "sell-digest-4",
    }
    assert len(first["selection_snapshot"]["items"]) == 10
    assert len(first["context_digest"]) == 64


def test_resolve_run_context_does_not_require_an_internal_order():
    resolver, *_ = _fixture()
    run_context = resolver.resolve_run(run_id="run-1")
    order_context = resolver.resolve(run_id="run-1", internal_order_id="order-1")
    assert "internal_order" not in run_context
    assert "order_context_digest" not in run_context
    assert run_context["context_digest"] == order_context["context_digest"]


def test_run_context_digest_is_stable_across_orders_but_order_attestations_differ():
    resolver, run, versions, selection, first_order = _fixture()
    first = resolver.resolve(run_id="run-1", internal_order_id="order-1")
    second_order = {
        "run_id": "run-1", "order_id": "order-2", "code": "110001",
        "side": "SELL", "quantity": 50, "filled": 10,
        "status": "partial", "signal_at": "2026-12-16T10:00:00",
    }
    second_resolver = StrategyRunContextResolver(
        run_reader=lambda run_id: run,
        strategy_reader=lambda strategy_id, version: versions.get(strategy_id),
        selection_reader=lambda selection_run_id: selection,
        order_reader=lambda run_id, order_id: second_order if order_id == "order-2" else first_order,
    )
    second = second_resolver.resolve(run_id="run-1", internal_order_id="order-2")
    assert first["context_digest"] == second["context_digest"]
    assert first["order_context_digest"] != second["order_context_digest"]


@pytest.mark.parametrize("mutation,match", [
    ("wrong_combo_kind", "combination version"),
    ("wrong_buy_kind", "buy strategy version"),
    ("selection_digest", "selection snapshot"),
    ("selection_count", "selection snapshot"),
    ("duplicate_code", "ten unique"),
    ("order_outside_universe", "outside"),
])
def test_context_resolver_fails_closed_on_mismatched_lineage(mutation, match):
    resolver, run, versions, selection, order = _fixture()
    if mutation == "wrong_combo_kind":
        versions["combo.v1"]["kind"] = "selection"
    elif mutation == "wrong_buy_kind":
        versions["buy.v1"]["kind"] = "sell"
    elif mutation == "selection_digest":
        selection["header"]["rule_version"] = "stale-digest"
    elif mutation == "selection_count":
        selection["header"]["selected_count"] = 9
    elif mutation == "duplicate_code":
        selection["items"][1]["code"] = selection["items"][0]["code"]
    elif mutation == "order_outside_universe":
        order["code"] = "999999"
    with pytest.raises(StrategyRunContextError, match=match):
        resolver.resolve(run_id="run-1", internal_order_id="order-1")


def test_historical_run_context_survives_later_strategy_disable():
    resolver, run, versions, selection, order = _fixture()
    before = resolver.resolve_run(run_id="run-1")
    run["state"] = "completed"
    versions["risk.v1"]["lifecycle"] = "disabled"
    after = resolver.resolve_run(run_id="run-1")
    assert after["context_digest"] == before["context_digest"]


def test_mapping_application_service_persists_resolved_context_without_mutating_mapping():
    resolver, *_ = _fixture()
    class Repository:
        def __init__(self):
            self.mapping = None
        def create_order_mapping(self, mapping):
            self.mapping = mapping
            return mapping

    repository = Repository()
    service = V1ExternalBrokerMappingService(
        context_resolver=resolver, repository=repository,
    )
    request = {
        "source": "eastmoney", "external_account_id": "account-1",
        "external_order_id": "external-1", "run_id": "run-1",
        "internal_order_id": "order-1",
    }
    result = service.create_mapping(request)
    assert "run_context" in result
    assert "run_context" not in request
    assert result["run_context"]["run"]["combination_version"] == 5
    assert repository.mapping == result
