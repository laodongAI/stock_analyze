from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from types import SimpleNamespace

import pandas as pd

import backend.strategy_v2.application.production_replay_adapters as adapters
from backend.strategy_v2.application.same_input_replay import SameInputReplayService, build_replay_fingerprint


def _inputs():
    start = datetime(2026, 12, 15, 2, 0, tzinfo=timezone.utc)
    scope = {
        "code": "123001", "timeframe": "5m",
        "start": start.isoformat(), "end": (start + timedelta(minutes=10)).isoformat(),
        "strategy_id": "strategy-a", "strategy_version": 2,
        "run_id": "replay-run-v2", "selection_mod": 600,
    }
    return {
        "market_snapshot": {"as_of": start.isoformat(), "close": 100},
        "strategy_parameters": {"strategy_id": "strategy-a", "version": 2},
        "bars": [
            {"timestamp": (start + timedelta(minutes=5 * i)).isoformat(),
             "open": 100, "high": 101, "low": 99, "close": 100.5, "volume": 1000}
            for i in range(3)
        ],
        "execution_parameters": {
            "fee_rate": 0.0005, "slippage_bps": 5, "participation_rate": 0.05,
            "cost_scale": 1.0, "v1_cost_model_id": "bond-cost-v1",
            "execution_model_id": "next-bar-v1",
        },
        "trade_inputs": {"starting_cash": 20000, "account_name": "same-input-test"},
        "event_inputs": {"events": []},
        "review_settings": {"mfe_mae": True, "review_builder_id": "review-v1-v2-v1"},
        "binding": {"snapshot_id": "suite-snapshot-v2"},
        "market_snapshot_id": "market-snapshot-1",
        "bar_components": [
            {name: {"suite_snapshot_id": "suite-snapshot-v2",
                    "snapshot_id": "market-snapshot-1", "bar_index": index}
             for name in ("selection", "buy", "sell", "risk", "execution")}
            for index in range(3)
        ],
        "replay_scope": scope,
        "feature_specs": {"close": {"unit": "price", "semantic_version": "1"}},
        "node_contracts": {"close@1": {"contract_hash": "a" * 64}},
        "provider_capabilities": {"provider_id": "fixture", "history_timeframes": ["5m"]},
        "cross_asset_alignment": {"policy": "exact_completed_bar_no_forward_fill"},
        "runtime_versions": {"strategy_engine": "test-v2"},
    }


def _fingerprint(inputs):
    return build_replay_fingerprint(**{
        key: inputs[key] for key in (
            "market_snapshot", "strategy_parameters", "bars", "execution_parameters",
            "trade_inputs", "event_inputs", "review_settings", "binding",
            "bar_components", "replay_scope", "feature_specs", "node_contracts",
            "provider_capabilities", "cross_asset_alignment", "runtime_versions",
        )
    })


def _candidate_rows():
    return [
        {
            "symbol": f"{123001 + index:06d}", "amount": 30_000_000 + index,
            "history_days": 120, "factor_values": {"momentum": float(index), "liquidity": float(20 - index)},
        }
        for index in range(10)
    ]


def _candidate_map(bars):
    return {item["timestamp"]: _candidate_rows() for item in bars}


def test_legacy_v1_adapter_captures_real_replay_sink_order_and_partial_fill_stream(monkeypatch):
    inputs = _inputs()
    strategy = SimpleNamespace(
        strategy_id="strategy-a", account=SimpleNamespace(initial_cash=20000),
        selection=SimpleNamespace(pool_size=10),
    )
    data = {"123001": SimpleNamespace(frame=pd.DataFrame({"close": [100.0, 101.0]}))}

    def fake_replay(data_by_code, sets, **kwargs):
        sink = kwargs["sink"]
        assert kwargs["decision_timestamps"] == [
            datetime(2026, 12, 15, 10, 0),
            datetime(2026, 12, 15, 10, 5),
            datetime(2026, 12, 15, 10, 10),
        ]
        sink("order", {
            "strategy_id": "strategy-a", "version": 2, "order_id": "o1",
            "code": "123001", "side": "BUY", "quantity": 100, "filled": 0,
            "status": "pending", "signal_at": "2026-12-15 10:00:00",
            "event_at": "2026-12-15 10:00:00", "reason": "entry",
        })
        for index, (qty, filled, bar_end) in enumerate([
            (40, 40, "2026-12-15 10:05:00"),
            (60, 100, "2026-12-15 10:10:00"),
        ]):
            sink("fill", {
                "strategy_id": "strategy-a", "version": 2, "side": "BUY",
                "detail": {"order_id": "o1"}, "bar_end": bar_end,
                "signal_at": "2026-12-15 10:00:00", "code": "123001",
                "price": 100 + index, "quantity": qty, "fee": 2.5,
                "fill_id": f"f{index + 1}",
            })
            sink("order", {
                "strategy_id": "strategy-a", "version": 2, "order_id": "o1",
                "code": "123001", "side": "BUY", "quantity": 100, "filled": filled,
                "status": "filled" if filled == 100 else "pending",
                "signal_at": "2026-12-15 10:00:00",
                "event_at": bar_end, "reason": "entry",
            })
        sink("event", {
            "strategy_id": "strategy-a", "version": 2, "event_type": "pool",
            "occurred_at": "2026-12-15 10:00:00",
            "detail": {"codes": [f"{123001 + index:06d}" for index in range(10)], "candidates": 318},
        })
        sink("account", {"strategy_id": "strategy-a", "version": 2, "cash": 8995})
        sink("position", {
            "strategy_id": "strategy-a", "version": 2, "position_id": "p1",
            "code": "123001", "quantity": 100, "status": "open",
        })
        return {"sets": [{"strategy_id": "strategy-a", "trades": [], "metrics": {"trades": 0}}]}

    monkeypatch.setattr(adapters, "replay_v1", fake_replay)
    common_review = lambda payload: {
        "fill_count": len(payload["fills"]),
        "bar_count": len(payload["bars"]),
        "settings": dict(payload["settings"]),
    }
    adapter = adapters.LegacyV1StrategySetReplayAdapter(
        data_builder=lambda payload: {
            "data_by_code": data, "input_fingerprint": _fingerprint(payload),
        },
        strategy_set_resolver=lambda _: [strategy],
        review_builder=common_review,
    )
    result = adapter(inputs)

    assert result["input_fingerprint"] == _fingerprint(inputs)
    assert [item["filled_quantity"] for item in result["order_events"]] == [0, 40, 100]
    assert [item["status"] for item in result["order_events"]] == ["open", "partial", "filled"]
    assert [item["event"] for item in result["order_events"]] == ["created", "partial", "filled"]
    assert result["order_events"][0]["order_key"] == adapters.canonical_order_key(
        "123001", "BUY", "2026-12-15T02:00:00+00:00"
    )
    assert result["fills"][0]["event_key"] == result["order_events"][0]["order_key"]
    assert [item["quantity"] for item in result["fills"]] == [40, 60]
    assert result["economic_ledger"]["position_quantity"] == 100
    assert result["economic_ledger"]["market_value"] == 10100
    assert result["review"]["fill_count"] == 2
    assert result["selection_events"][0]["candidate_count"] == 318
    assert len(result["selection_events"][0]["selected_codes"]) == 10


def test_v2_adapter_uses_real_backtest_runner_report_and_immutable_events():
    inputs = _inputs()
    signal_at = "2026-12-15T02:00:00+00:00"
    fill_at = "2026-12-15T02:05:00+00:00"

    class Runner:
        def __init__(self):
            self.kwargs = None

        def run(self, **kwargs):
            self.kwargs = kwargs
            return SimpleNamespace(
                report={
                    "orders": [{
                        "order_id": "v2-order", "symbol": "123001", "quantity": 100, "remaining_quantity": 0,
                        "side": "BUY", "signal_timestamp": signal_at, "status": "filled",
                    }],
                    "execution_events": [
                        {"event_type": "ORDER_SUBMITTED", "reference_id": "v2-order",
                         "payload": {"signal_timestamp": signal_at}},
                        {"event_type": "ORDER_BAR_PROCESSED", "reference_id": "v2-order",
                         "payload": {"bar_timestamp": fill_at}},
                        {"event_type": "FILL_RECORDED", "reference_id": "fill-v2",
                         "payload": {"order_id": "v2-order", "fill_timestamp": fill_at,
                                     "remaining_quantity": 0, "order_status": "filled"}},
                    ],
                    "fills": [{
                        "order_id": "v2-order", "fill_id": "fill-v2", "timestamp": fill_at,
                        "quantity": 100, "price": 100, "fee": 5, "symbol": "123001", "side": "BUY",
                    }],
                    "trade_reconstruction": {
                        "method": "FIFO", "run_id": "replay-run-v2",
                        "snapshot_id": "suite-snapshot-v2", "timeframe": "5m",
                        "closed_trade_lots": [],
                        "open_lots": [{
                            "run_id": "replay-run-v2", "snapshot_id": "suite-snapshot-v2",
                            "timeframe": "5m", "symbol": "123001",
                            "entry_fill_id": "fill-v2", "remaining_quantity": 100,
                            "remaining_cost": 10005.0,
                        }],
                        "summary": {
                            "buy_quantity": 100, "sell_quantity": 0,
                            "closed_quantity": 0, "open_quantity": 100,
                            "closed_trade_lots": 0, "open_lots": 1,
                        },
                    },
                    "decisions": [{
                        "bar_timestamp": signal_at,
                        "evidence": {"native_decision": {"selection": {
                            "snapshot_id": "market-snapshot-1", "candidate_count": 318,
                            "selected": [{"symbol": f"{123001 + index:06d}"} for index in range(10)],
                        }}},
                    }],
                    "metrics": {"fill_count": 1, "fees": 5},
                    "blockers": [],
                    "status": "blocked",
                    "report_id": "report-1", "report_hash": "hash-1",
                },
                account={
                    "cash": 9995,
                    "positions": [{"symbol": "123001", "quantity": 100}],
                },
            )

    runner = Runner()
    contexts = [
        SimpleNamespace(
            symbol="123001", timeframe="5m", run_id="replay-run-v2",
            snapshot_id="suite-snapshot-v2", bar_timestamp=datetime.fromisoformat(item["timestamp"]),
            as_of=datetime.fromisoformat(item["timestamp"]), closed_bar=True,
            execution_mode="backtest", features={"bond_price": 101.0},
        )
        for item in inputs["bars"]
    ]
    common_review = lambda payload: {
        "fill_count": len(payload["fills"]),
        "bar_count": len(payload["bars"]),
        "settings": dict(payload["settings"]),
    }
    adapter = adapters.V2BacktestReplayAdapter(
        runner=runner,
        context_builder=lambda payload: (
            contexts, {item.bar_timestamp: [] for item in contexts}, _fingerprint(payload),
        ),
        review_builder=common_review,
    )
    result = adapter(inputs)

    assert result["input_fingerprint"] == _fingerprint(inputs)
    assert runner.kwargs["run_id"] == "replay-run-v2"
    assert [item["status"] for item in result["order_events"]] == ["open", "filled"]
    assert result["order_events"][0]["order_key"] == adapters.canonical_order_key(
        "123001", "BUY", "2026-12-15T02:00:00+00:00"
    )
    assert result["fills"][0]["event_key"] == result["order_events"][0]["order_key"]
    assert result["fills"][0]["symbol"] == "123001"
    assert result["fills"][0]["execution_sequence"] == 0
    assert result["economic_ledger"]["market_value"] == 10100
    assert result["review"]["fill_count"] == 1
    assert result["fifo_reconstruction"]["method"] == "FIFO"
    assert result["selection_events"][0]["candidate_count"] == 318
    assert len(result["selection_events"][0]["selected_codes"]) == 10



def test_production_factory_wires_both_engine_adapters_into_one_same_input_service():
    service = adapters.create_production_same_input_replay_service(
        v1_data_builder=lambda _: {},
        v1_strategy_set_resolver=lambda _: [],
        v2_backtest_runner=SimpleNamespace(),
        v2_context_builder=lambda _: ([], {}),
    )

    assert isinstance(service, SameInputReplayService)
    assert isinstance(service._v1_runner, adapters.LegacyV1StrategySetReplayAdapter)
    assert isinstance(service._v2_runner, adapters.V2BacktestReplayAdapter)



def test_v1_adapter_rejects_builder_that_does_not_attest_to_shared_input():
    inputs = _inputs()
    adapter = adapters.LegacyV1StrategySetReplayAdapter(
        data_builder=lambda _: {"data_by_code": {}, "input_fingerprint": "0" * 64},
        strategy_set_resolver=lambda _: [],
    )
    try:
        adapter(inputs)
    except ValueError as exc:
        assert "V1 data builder must attest" in str(exc)
    else:
        raise AssertionError("V1 builder fingerprint mismatch was accepted")


def test_v2_adapter_rejects_context_builder_fingerprint_mismatch():
    inputs = _inputs()
    adapter = adapters.V2BacktestReplayAdapter(
        runner=SimpleNamespace(),
        context_builder=lambda _: ([], {}, "0" * 64),
    )
    try:
        adapter(inputs)
    except ValueError as exc:
        assert "V2 context builder must return" in str(exc)
    else:
        raise AssertionError("V2 context builder fingerprint mismatch was accepted")



def test_frozen_market_snapshot_v1_builder_preserves_warmup_but_bounds_future_data():
    from backend.strategy_v2.application.production_replay_adapters import FrozenMarketSnapshotV1DataBuilder

    stamps = [
        *[datetime(2026, 12, 15, 9, 35, tzinfo=ZoneInfo("Asia/Shanghai")) + timedelta(minutes=5 * i)
          for i in range(24)],
        *[datetime(2026, 12, 15, 13, 5, tzinfo=ZoneInfo("Asia/Shanghai")) + timedelta(minutes=5 * i)
          for i in range(6)],
    ]
    def rows(values):
        return [{
            "datetime": stamp.isoformat(), "open": 100 + i * 0.01,
            "high": 100.5 + i * 0.01, "low": 99.5 + i * 0.01,
            "close": 100.1 + i * 0.01, "volume": 10000 + i,
        } for i, stamp in enumerate(values)]

    window = stamps[-2:]
    payload = _inputs()
    payload["bars"] = [
        {"timestamp": item.astimezone(timezone.utc).isoformat(),
         **{k: v for k, v in row.items() if k != "datetime"}}
        for item, row in zip(window, rows(stamps)[-2:])
    ]
    payload["bar_components"] = payload["bar_components"][:2]
    payload["market_snapshot"] = {
        "code": "123001", "bar_minutes": 5, "stock_code": "600000",
        "index_code": "399006", "candidate_universe_by_timestamp": _candidate_map(payload["bars"]),
        "asset_source_revisions": {"bond": "bond-rev", "stock": "stock-rev", "index": "index-rev"},
        "bond_bars": rows(stamps), "stock_bars": rows(stamps),
        "index_bars": rows(stamps), "execution_bars": rows(stamps),
    }
    payload["replay_scope"]["code"] = "123001"
    result = FrozenMarketSnapshotV1DataBuilder()(payload)
    data = result["data_by_code"]["123001"]

    assert result["input_fingerprint"] == _fingerprint(payload)
    assert len(data.frame) == 30
    assert data.frame["dt"].iloc[0] == datetime(2026, 12, 15, 9, 35)
    assert data.frame["dt"].iloc[-1] == datetime(2026, 12, 15, 13, 30)
    assert set(data.frame["dt"].tail(2)) == {
        datetime(2026, 12, 15, 13, 25), datetime(2026, 12, 15, 13, 30),
    }
    assert data.exec_bars["datetime"].max() == datetime(2026, 12, 15, 13, 30)


def test_frozen_market_snapshot_v1_builder_rejects_missing_frozen_bar():
    from backend.strategy_v2.application.production_replay_adapters import FrozenMarketSnapshotV1DataBuilder

    stamps = [
        *[datetime(2026, 12, 15, 9, 35, tzinfo=ZoneInfo("Asia/Shanghai")) + timedelta(minutes=5 * i)
          for i in range(24)],
        *[datetime(2026, 12, 15, 13, 5, tzinfo=ZoneInfo("Asia/Shanghai")) + timedelta(minutes=5 * i)
          for i in range(6)],
    ]
    rows = [{
        "datetime": stamp.isoformat(), "open": 100, "high": 101,
        "low": 99, "close": 100.5, "volume": 10000,
    } for stamp in stamps if stamp != stamps[-1]]
    payload = _inputs()
    payload["bars"] = [{"timestamp": stamps[-2].astimezone(timezone.utc).isoformat()},
                       {"timestamp": stamps[-1].astimezone(timezone.utc).isoformat()}]
    payload["market_snapshot"] = {
        "code": "123001", "bar_minutes": 5, "stock_code": "600000",
        "index_code": "399006", "candidate_universe_by_timestamp": _candidate_map(payload["bars"]),
        "asset_source_revisions": {"bond": "bond-rev", "stock": "stock-rev", "index": "index-rev"},
        "bond_bars": rows, "stock_bars": rows, "index_bars": rows,
        "execution_bars": rows,
    }
    try:
        FrozenMarketSnapshotV1DataBuilder()(payload)
    except ValueError as exc:
        assert "every exact timestamp" in str(exc)
    else:
        raise AssertionError("missing frozen V1 decision Bar was accepted")



def test_v1_sqlite_context_builder_attests_each_bar_against_frozen_ohlcv():
    start = datetime(2026, 12, 15, 2, 0, tzinfo=timezone.utc)
    end = start + timedelta(minutes=5)
    payload = _inputs()
    payload["bars"] = [{"timestamp": start.isoformat()}, {"timestamp": end.isoformat()}]
    payload["market_snapshot"] = {
        "code": "123001",
        "stock_code": "600000", "index_code": "399006",
        "candidate_universe_by_timestamp": _candidate_map(payload["bars"]),
        "asset_source_revisions": {"bond": "bond-rev-1", "stock": "stock-rev-1", "index": "index-rev-1"},
        "bond_source_revision": "bond-rev-1",
        "bond_bars": [
            {"datetime": start.isoformat(), "open": 100, "high": 101, "low": 99, "close": 100.5, "volume": 1000},
            {"datetime": end.isoformat(), "open": 100.5, "high": 102, "low": 100, "close": 101, "volume": 1200},
        ],
    }
    for bar, row in zip(payload["bars"], payload["market_snapshot"]["bond_bars"]):
        bar.update({k: row[k] for k in ("open", "high", "low", "close", "volume")})
    payload["bar_components"] = payload["bar_components"][:len(payload["bars"])]
    payload["replay_scope"].update({"code": "123001", "timeframe": "5m"})
    from backend.strategy_v2.application.decision_runtime import DecisionContext
    contexts = []
    for stamp, row in zip((start, end), payload["market_snapshot"]["bond_bars"]):
        contexts.append(DecisionContext(
            run_id="replay-run-v2", snapshot_id="suite-snapshot-v2",
            symbol="123001", timeframe="5m", as_of=stamp,
            bar_timestamp=stamp, closed_bar=True, execution_mode="backtest",
            features={
                "__market_bar__": {
                    "timestamp": stamp.isoformat(), "source_revision": "bond-rev-1",
                    **{key: row[key] for key in ("open", "high", "low", "close", "volume")},
                },
                "__meta__": {
                    "asset_source_revisions": {
                        "bond": "bond-rev-1", "stock": "stock-rev-1", "index": "index-rev-1",
                    },
                    "asset_codes": {"stock": "600000", "index": "399006"},
                },
            },
        ))

    class ContextBuilder:
        def build(self, **kwargs):
            assert kwargs["bond_code"] == "123001"
            assert kwargs["timeframe"] == "5m"
            return SimpleNamespace(contexts=tuple(contexts), future_bars_by_timestamp={})

    builder = adapters.V1SQLiteFrozenReplayContextBuilder(ContextBuilder())
    built_contexts, future, fingerprint = builder(payload)

    assert len(built_contexts) == 2
    assert all(item.market_snapshot_id == "market-snapshot-1" for item in built_contexts)
    assert all(item.candidate_universe_snapshot_id == "market-snapshot-1" for item in built_contexts)
    assert all(len(item.candidate_universe) == 10 for item in built_contexts)
    assert future == {}
    assert fingerprint == _fingerprint(payload)


def test_v1_sqlite_context_builder_rejects_ohlcv_mismatch():
    start = datetime(2026, 12, 15, 2, 0, tzinfo=timezone.utc)
    payload = _inputs()
    payload["bars"] = [{"timestamp": start.isoformat()}]
    payload["market_snapshot"] = {
        "code": "123001",
        "stock_code": "600000", "index_code": "399006",
        "candidate_universe_by_timestamp": _candidate_map(payload["bars"]),
        "asset_source_revisions": {"bond": "bond-rev", "stock": "stock-rev", "index": "index-rev"},
        "bond_bars": [{
            "datetime": start.isoformat(), "open": 100, "high": 101,
            "low": 99, "close": 100.5, "volume": 1000,
        }],
    }
    payload["replay_scope"].update({"code": "123001", "timeframe": "5m"})
    from backend.strategy_v2.application.decision_runtime import DecisionContext
    context = DecisionContext(
        run_id="replay-run-v2", snapshot_id="suite-snapshot-v2",
        symbol="123001", timeframe="5m", as_of=start,
        bar_timestamp=start, closed_bar=True, execution_mode="backtest",
        features={"__market_bar__": {
            "timestamp": start.isoformat(), "open": 100, "high": 101,
            "low": 99, "close": 100.6, "volume": 1000,
        }},
    )

    class ContextBuilder:
        def build(self, **kwargs):
            return SimpleNamespace(contexts=(context,), future_bars_by_timestamp={})

    try:
        adapters.V1SQLiteFrozenReplayContextBuilder(ContextBuilder())(payload)
    except ValueError as exc:
        assert "differs from frozen" in str(exc)
    else:
        raise AssertionError("V2 context with different close was accepted")


def test_production_factory_uses_sqlite_context_builder_by_default():
    service = adapters.create_production_same_input_replay_service(
        v1_strategy_set_resolver=lambda _: [],
        v2_backtest_runner=SimpleNamespace(),
    )

    assert isinstance(
        service._v2_runner._context_builder,
        adapters.V1SQLiteFrozenReplayContextBuilder,
    )



def test_frozen_market_snapshot_v1_builder_rejects_naive_bar_timestamps():
    from backend.strategy_v2.application.production_replay_adapters import FrozenMarketSnapshotV1DataBuilder

    payload = _inputs()
    row = {
        "datetime": "2026-12-15 10:00:00", "open": 100, "high": 101,
        "low": 99, "close": 100.5, "volume": 1000,
    }
    payload["market_snapshot"] = {
        "code": "123001", "stock_code": "600000", "index_code": "399006",
        "candidate_universe_by_timestamp": _candidate_map(payload["bars"]),
        "asset_source_revisions": {"bond": "b", "stock": "s", "index": "i"},
        "bond_bars": [row], "stock_bars": [row], "index_bars": [row],
        "execution_bars": [row],
    }
    try:
        FrozenMarketSnapshotV1DataBuilder()(payload)
    except ValueError as exc:
        assert "timezone-aware" in str(exc)
    else:
        raise AssertionError("naive market Bar timestamp was accepted")
