from datetime import datetime, timedelta, timezone

import pytest

from backend.strategy_v2.application.cb5m_shadow_execution import (
    evaluate_trigger_window,
    simulate_synthetic_execution,
)
from backend.strategy_v2.application.cb5m_feature_evaluator import evaluate_cb5m_features
from backend.strategy_v2.domain.cb5m_state_machine import (
    CB5MObservation, GateStatus, ObservationQuality,
)
from backend.strategy_v2.infrastructure.cb5m_shadow_ledger import CB5MShadowLedger


def test_synthetic_execution_uses_side_quote_and_is_only_a_simulation():
    buy = simulate_synthetic_execution(
        side="BUY", best_bid=99.9, best_ask=100.0, reference_price=99.95,
        extra_slippage_bps=8, fee_bps_per_side=2,
        available_notional=100000,
    )
    sell = simulate_synthetic_execution(
        side="SELL", best_bid=99.9, best_ask=100.0, reference_price=99.95,
        extra_slippage_bps=8, fee_bps_per_side=2,
        available_notional=100000,
    )
    assert buy.executable and sell.executable
    assert buy.synthetic_price > 100.0
    assert sell.synthetic_price < 99.9
    assert buy.all_in_cost_bps > buy.slippage_bps


def test_synthetic_execution_blocks_missing_quote_or_thin_liquidity():
    result = simulate_synthetic_execution(
        side="BUY", best_bid=None, best_ask=None, reference_price=100,
        extra_slippage_bps=10, fee_bps_per_side=2,
        available_notional=5000,
    )
    assert result.executable is False
    assert result.reason_code == "QUOTE_MISSING"


def test_fixed_window_evaluation_classifies_structural_failure():
    bars = [
        {"high": 101, "low": 99, "close": 100.5, "volume": 100, "completed": True},
        {"high": 101, "low": 98, "close": 99.5, "volume": 90, "completed": True},
        {"high": 100, "low": 97, "close": 98, "volume": 80, "completed": True},
    ]
    result = evaluate_trigger_window(
        signal_id="sig-1", entry_price=100, breakout_bar_low=98.5,
        bars_after_trigger=bars, required_bars=3,
    )
    assert result.completed is True
    assert result.false_breakout_type == "STRUCT"
    assert result.mae_15m_pct < 0
    assert result.mae_30m_pct is None


def test_fixed_window_waits_for_full_observation_window():
    result = evaluate_trigger_window(
        signal_id="sig-2", entry_price=100, breakout_bar_low=98,
        bars_after_trigger=[
            {"high": 101, "low": 99, "close": 100.5, "volume": 100, "completed": True}
        ],
        required_bars=3,
    )
    assert result.completed is False
    assert result.false_breakout_type == "PENDING"


def test_shadow_ledger_is_append_only_and_idempotent(tmp_path):
    ledger = CB5MShadowLedger(str(tmp_path / "strategy_v2.db"))
    payload = {
        "transition_reason": "SHADOW_TRIGGERED",
        "execution_authorized_snapshot": False,
        "ref_entry_price": 100.0,
    }
    assert ledger.append_event(
        event_id="signal:1", event_type="SIGNAL", signal_id="sig-1",
        pool_tier="LINKAGE_CORE", strategy_version="v1",
        payload=payload, source_batch_id="batch-1",
        exchange_ts=datetime.now(timezone.utc),
    ) is True
    assert ledger.append_event(
        event_id="signal:1", event_type="SIGNAL", signal_id="sig-1",
        pool_tier="LINKAGE_CORE", strategy_version="v1",
        payload=payload, source_batch_id="batch-1",
        exchange_ts=datetime.now(timezone.utc),
    ) is False
    events = ledger.list_events(signal_id="sig-1")
    assert len(events) == 1
    assert events[0]["execution_authorized_snapshot"] is False
    assert events[0]["payload"]["order_submission"] is False


def test_shadow_ledger_rejects_execution_authorized_true(tmp_path):
    ledger = CB5MShadowLedger(str(tmp_path / "strategy_v2.db"))
    with pytest.raises(ValueError, match="cannot_snapshot_execution_authorized_true"):
        ledger.append_event(
            event_id="signal:2", event_type="SIGNAL", signal_id="sig-2",
            pool_tier="LINKAGE_CORE", strategy_version="v1",
            payload={"execution_authorized_snapshot": True},
        )


def test_feature_evaluator_does_not_promote_legacy_timestamp_to_exchange_time():
    now = datetime(2026, 12, 28, 2, 0, tzinfo=timezone.utc)
    result = evaluate_cb5m_features(
        bond_bars=[], stock_bars=[], underlying_code="600000",
        session_state="MORNING_SESSION", calendar_verified=True,
        risk_assessment={"status": "PASS"}, now_utc=now,
        strategy_config=object(), pool_tier="LINKAGE_CORE",
    )
    assert result.observation.quality is ObservationQuality.UNKNOWN
    assert result.observation.risk_gate is GateStatus.UNKNOWN
    assert result.data_completeness == "UNKNOWN"
    assert "BOND_5M_WINDOW_INCOMPLETE" in result.blocked_reasons

def test_legacy_market_data_probe_never_promotes_bar_label_to_exchange_time():
    from types import SimpleNamespace
    from backend.strategy_v2.infrastructure.cb5m_shadow_market_data_probe import (
        CB5MShadowMarketDataProbe,
    )

    class FakeAdapter:
        def load(self, **kwargs):
            return SimpleNamespace(
                asset="bond", code="123456", timeframe="5m",
                bars=(SimpleNamespace(timestamp=datetime(2026, 12, 28, 1, 30,
                    tzinfo=timezone.utc)),),
                source_revision="revision-1",
                volume_metadata={"volume_source": "legacy", "volume_unit": "unknown"},
                source="v1_sqlite_read_only",
            )

    probe = CB5MShadowMarketDataProbe(FakeAdapter()).inspect_bond(
        code="123456", as_of=datetime(2026, 12, 28, 2, 0, tzinfo=timezone.utc),
    )
    assert probe["bar_count"] == 1
    assert probe["time_semantics"] == "LEGACY_BAR_TIME_ONLY"
    assert probe["exchange_ts_available"] is False
    assert probe["source_batch_id_available"] is False
    assert probe["live_signal_eligible"] is False

def test_shadow_ledger_idempotency_includes_pool_and_batch_identity(tmp_path):
    ledger = CB5MShadowLedger(str(tmp_path / "strategy_v2.db"))
    ledger.append_event(
        event_id="same-event", event_type="SIGNAL", signal_id="sig-1",
        pool_tier="LINKAGE_CORE", strategy_version="v1",
        source_batch_id="batch-1", payload={"reason": "same"},
    )
    with pytest.raises(ValueError, match="shadow_event_idempotency_conflict"):
        ledger.append_event(
            event_id="same-event", event_type="SIGNAL", signal_id="sig-1",
            pool_tier="SPECULATIVE_GAMBLE", strategy_version="v1",
            source_batch_id="batch-1", payload={"reason": "same"},
        )


def _trusted_feature_inputs():
    from backend.strategy_v2.domain.cb5m_state_machine import CB5MConfig

    now = datetime(2026, 12, 28, 2, 0, 30, tzinfo=timezone.utc)
    bars = []
    for index in range(24):
        stamp = now.replace(second=0, microsecond=0) - timedelta(minutes=5 * (23 - index))
        bars.append({
            "exchange_ts": stamp.isoformat(),
            "ingested_ts": (stamp + timedelta(seconds=2)).isoformat(),
            "symbol": "123456",
            "source_provider": "eastmoney_push2his",
            "provider_contract_status": "VERIFIED",
            "provider_contract_version": "eastmoney-cb5m-v1",
            "provider_evidence_id": "provider-evidence-bond-1",
            "source_batch_id": "batch-cb5m-1",
            "time_semantics": "EXCHANGE_EVENT",
            "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0,
            "volume": 1000.0, "completed": True,
            "volume_source": "eastmoney_push2his", "volume_unit": "手",
            "volume_mode": "per_bar", "volume_period": "5",
        })
    stock = [{
        "exchange_ts": bars[-1]["exchange_ts"],
        "ingested_ts": bars[-1]["ingested_ts"],
        "symbol": "600000",
        "source_provider": "eastmoney_push2his",
        "provider_contract_status": "VERIFIED",
        "provider_contract_version": "eastmoney-stock-v1",
        "provider_evidence_id": "provider-evidence-stock-1",
        "source_batch_id": "stock-batch-1",
        "time_semantics": "EXCHANGE_EVENT",
        "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.5,
        "volume": 800.0, "completed": True,
        "volume_source": "eastmoney_push2his", "volume_unit": "手",
        "volume_mode": "per_bar", "volume_period": "5",
    }]
    config = CB5MConfig.from_mapping({
        "accumulation_window_bars": 24, "accumulation_max_bars": 48,
        "accumulation_max_range_pct": 0.06, "ma_compression_max_pct": 0.015,
        "volume_contraction_max_ratio": 0.80, "breakout_volume_min_ratio": 1.5,
        "breakout_max_bars": 3, "pullback_max_bars": 3,
        "pullback_tolerance_pct": 0.01, "trigger_max_bars": 3,
        "require_retest": True, "require_stock_confirmation": True,
        "stop_on_breakout_low": True, "opening_noise_bars": 1,
        "new_trigger_cutoff_local": "14:45",
    })
    return now, bars, stock, config


def test_feature_evaluator_blocks_near_call_threshold_even_in_speculative_pool():
    now, bars, stock, config = _trusted_feature_inputs()
    result = evaluate_cb5m_features(
        bond_bars=bars, stock_bars=stock, underlying_code="600000",
        session_state="MORNING_SESSION", calendar_verified=True,
        risk_assessment={"status": "PASS", "assessment_id": "risk-1",
                         "provider_contract_status": "VERIFIED",
                         "provider_contract_version": "risk-v1",
                         "provider_evidence_id": "risk-evidence-1",
                         "source_evidence_ids": ["call-1", "st-1", "liquidity-1"],
                         "as_of_exchange_ts": bars[-1]["exchange_ts"]},
        now_utc=now, strategy_config=config, pool_tier="SPECULATIVE_GAMBLE",
        premium_pct=75.0, st_or_delist_risk=False,
        call_status="CALL_NEAR_THRESHOLD", liquidity_gate="PASS",
    )
    assert result.observation.risk_gate is GateStatus.BLOCKED
    assert "CALL_RISK" in result.blocked_reasons


def test_feature_evaluator_blocks_thin_liquidity_in_speculative_pool():
    now, bars, stock, config = _trusted_feature_inputs()
    result = evaluate_cb5m_features(
        bond_bars=bars, stock_bars=stock, underlying_code="600000",
        session_state="MORNING_SESSION", calendar_verified=True,
        risk_assessment={"status": "PASS", "assessment_id": "risk-1"},
        now_utc=now, strategy_config=config, pool_tier="SPECULATIVE_GAMBLE",
        premium_pct=75.0, st_or_delist_risk=False,
        call_status="CLEAR", liquidity_gate="WARN_THIN",
    )
    assert result.observation.risk_gate is GateStatus.BLOCKED
    assert "LIQUIDITY_BLOCKED" in result.blocked_reasons


def test_shadow_gate_keeps_pools_separate_and_never_passes_without_economics():
    from backend.strategy_v2.application.cb5m_shadow_gate_evaluator import (
        evaluate_cb5m_shadow_gate,
    )

    events = [
        {
            "event_type": "SIGNAL", "pool_tier": "LINKAGE_CORE",
            "exchange_ts": "2026-12-01T02:00:00+00:00",
            "source_batch_id": "batch-core",
            "payload": {"triggered": True, "freshness_status": "FRESH",
                        "hard_filter_coverage_pct": 100.0, "data_completeness": "FULL",
                        "risk_gate_result": "PASS"},
        },
        {
            "event_type": "SIGNAL", "pool_tier": "SPECULATIVE_GAMBLE",
            "exchange_ts": "2026-12-01T06:00:00+00:00",
            "source_batch_id": "batch-spec",
            "payload": {"triggered": True, "freshness_status": "FRESH",
                        "hard_filter_coverage_pct": 100.0, "data_completeness": "FULL", "risk_gate_result": "PASS"},
        },
    ]
    report = evaluate_cb5m_shadow_gate(events)
    core = report["pools"]["LINKAGE_CORE"]
    speculative = report["pools"]["SPECULATIVE_GAMBLE"]
    assert core["triggered_signal_count"] == 1
    assert speculative["triggered_signal_count"] == 1
    assert core["morning_window_covered"] is True
    assert speculative["morning_window_covered"] is False
    assert core["slippage_adjusted_economics_status"] == "NOT_EVALUABLE"
    assert report["overall_status"] == "PENDING_OR_BLOCKED"


def test_shadow_window_evaluation_requires_versioned_thresholds():
    from backend.strategy_v2.application.cb5m_shadow_pipeline import CB5MShadowPipeline
    from backend.strategy_v2.domain.cb5m_state_machine import CB5MConfig, CB5MState

    legacy_config = CB5MConfig.from_mapping({
        "accumulation_window_bars": 24, "accumulation_max_bars": 48,
        "accumulation_max_range_pct": 0.06, "ma_compression_max_pct": 0.015,
        "volume_contraction_max_ratio": 0.80, "breakout_volume_min_ratio": 1.5,
        "breakout_max_bars": 3, "pullback_max_bars": 3,
        "pullback_tolerance_pct": 0.01, "trigger_max_bars": 3,
        "require_retest": True, "require_stock_confirmation": True,
        "stop_on_breakout_low": True, "opening_noise_bars": 1,
        "new_trigger_cutoff_local": "14:45",
    })

    class FakeService:
        def get_strategy_config(self, identity):
            return legacy_config, "legacy-hash"

    class FakeLedger:
        def list_events(self, **kwargs):
            return [{"event_type": "SIGNAL", "pool_tier": "LINKAGE_CORE"}]

    pipeline = CB5MShadowPipeline(FakeService(), FakeLedger())
    with pytest.raises(ValueError, match="versioned_false_breakout_parameters_missing"):
        pipeline.append_window_evaluation(
            identity=CB5MState("strategy", 1, "123456"),
            signal_id="signal-1", pool_tier="LINKAGE_CORE",
            entry_price=100.0, breakout_bar_low=98.0,
            bars_after_trigger=[], source_batch_id="batch-1",
            trigger_exchange_ts=datetime(2026, 12, 28, 2, 0, tzinfo=timezone.utc),
        )


def test_shadow_window_evaluation_uses_imported_thresholds_and_appends_event():
    from backend.strategy_v2.application.cb5m_shadow_pipeline import CB5MShadowPipeline
    from backend.strategy_v2.domain.cb5m_state_machine import CB5MConfig, CB5MState

    config = CB5MConfig.from_mapping({
        "accumulation_window_bars": 24, "accumulation_max_bars": 48,
        "accumulation_max_range_pct": 0.06, "ma_compression_max_pct": 0.015,
        "volume_contraction_max_ratio": 0.80, "breakout_volume_min_ratio": 1.5,
        "breakout_max_bars": 3, "pullback_max_bars": 3,
        "pullback_tolerance_pct": 0.01, "trigger_max_bars": 3,
        "require_retest": True, "require_stock_confirmation": True,
        "stop_on_breakout_low": True, "opening_noise_bars": 1,
        "new_trigger_cutoff_local": "14:45",
        "false_breakout_window_bars": 6, "false_breakout_min_mfe_pct": 1.0,
        "false_breakout_volume_contraction_ratio": 0.65,
        "false_breakout_price_stall_max_pct": 0.15,
        "false_breakout_underlying_weak_max_pct": 0.0,
    })

    class FakeService:
        def get_strategy_config(self, identity):
            return config, "version-hash"

    class FakeLedger:
        def __init__(self):
            self.appended = None

        def list_events(self, **kwargs):
            return [{"event_type": "SIGNAL", "pool_tier": "LINKAGE_CORE"}]

        def append_event(self, **kwargs):
            self.appended = kwargs
            return True

    ledger = FakeLedger()
    pipeline = CB5MShadowPipeline(FakeService(), ledger)
    bars = [
        {"high": 101, "low": 99, "close": 100, "volume": 100, "completed": True,
         "underlying_change_pct": 0.5},
        {"high": 101, "low": 97, "close": 99, "volume": 90, "completed": True,
         "underlying_change_pct": 0.5},
        {"high": 100, "low": 96, "close": 98, "volume": 80, "completed": True,
         "underlying_change_pct": -0.1},
        {"high": 100, "low": 97, "close": 98, "volume": 70, "completed": True,
         "underlying_change_pct": -0.1},
        {"high": 99, "low": 97, "close": 98, "volume": 60, "completed": True,
         "underlying_change_pct": -0.1},
        {"high": 99, "low": 97, "close": 98, "volume": 50, "completed": True,
         "underlying_change_pct": -0.1},
    ]
    result = pipeline.append_window_evaluation(
        identity=CB5MState("strategy", 2, "123456"),
        signal_id="signal-1", pool_tier="LINKAGE_CORE",
        entry_price=100, breakout_bar_low=98,
        bars_after_trigger=bars, source_batch_id="batch-1",
        trigger_exchange_ts=datetime(2026, 12, 28, 2, 0, tzinfo=timezone.utc),
    )
    assert result["event_written"] is True
    assert ledger.appended["event_type"] == "EVALUATION"
    assert ledger.appended["strategy_version"] == "2:version-hash"
    assert ledger.appended["payload"]["window_minutes"] == 30
    assert ledger.appended["payload"]["false_breakout_type"] == "STRUCT"


def test_provider_contract_rejects_legacy_ingest_timestamp_and_unverified_provider():
    from backend.strategy_v2.application.cb5m_provider_contract import TrustedCB5MBar

    row = {
        "symbol": "123456", "exchange_ts": "2026-12-28T02:00:00+00:00",
        "ingested_ts": "2026-12-28T02:00:02+00:00",
        "source_provider": "v1_sqlite", "source_batch_id": "legacy-1",
        "provider_contract_status": "UNKNOWN", "provider_contract_version": "legacy",
        "provider_evidence_id": "legacy-ts-only", "time_semantics": "LEGACY_INGEST_ONLY",
        "open": 100, "high": 101, "low": 99, "close": 100, "volume": 1000,
        "volume_source": "v1_sqlite", "volume_unit": "手",
        "volume_mode": "per_bar", "volume_period": "5", "completed": True,
    }
    with pytest.raises(ValueError, match="BAR_TIME_SEMANTICS_UNVERIFIED"):
        TrustedCB5MBar.from_mapping(row)


def test_feature_evaluator_blocks_unverified_provider_contract():
    now, bars, stock, config = _trusted_feature_inputs()
    bars[-1]["provider_contract_status"] = "UNKNOWN"
    result = evaluate_cb5m_features(
        bond_bars=bars, stock_bars=stock, underlying_code="600000",
        session_state="MORNING_SESSION", calendar_verified=True,
        risk_assessment={"status": "PASS", "assessment_id": "risk-1",
                         "provider_contract_status": "VERIFIED",
                         "provider_contract_version": "risk-v1",
                         "provider_evidence_id": "risk-evidence-1",
                         "source_evidence_ids": ["call-1", "st-1", "liquidity-1"],
                         "as_of_exchange_ts": bars[-1]["exchange_ts"]},
        now_utc=now, strategy_config=config, pool_tier="LINKAGE_CORE",
        premium_pct=10.0, st_or_delist_risk=False,
        call_status="CLEAR", liquidity_gate="PASS",
    )
    assert result.observation.risk_gate is GateStatus.UNKNOWN
    assert "PROVIDER_CONTRACT_NOT_VERIFIED" in result.blocked_reasons


def test_window_evaluation_pairs_executable_entry_and_exit_and_deducts_both_fees():
    from backend.strategy_v2.application.cb5m_shadow_pipeline import CB5MShadowPipeline
    from backend.strategy_v2.domain.cb5m_state_machine import CB5MConfig, CB5MState

    config = CB5MConfig.from_mapping({
        "accumulation_window_bars": 24, "accumulation_max_bars": 48,
        "accumulation_max_range_pct": 0.06, "ma_compression_max_pct": 0.015,
        "volume_contraction_max_ratio": 0.80, "breakout_volume_min_ratio": 1.5,
        "breakout_max_bars": 3, "pullback_max_bars": 3,
        "pullback_tolerance_pct": 0.01, "trigger_max_bars": 3,
        "require_retest": True, "require_stock_confirmation": True,
        "stop_on_breakout_low": True, "opening_noise_bars": 1,
        "new_trigger_cutoff_local": "14:45",
        "false_breakout_window_bars": 6, "false_breakout_min_mfe_pct": 1.0,
        "false_breakout_volume_contraction_ratio": 0.65,
        "false_breakout_price_stall_max_pct": 0.15,
        "false_breakout_underlying_weak_max_pct": 0.0,
    })

    class FakeService:
        def get_strategy_config(self, identity):
            return config, "version-hash"

    class FakeLedger:
        def __init__(self):
            self.events = [
                {"event_id": "signal-evt", "event_type": "SIGNAL", "pool_tier": "LINKAGE_CORE", "payload": {}},
                {"event_id": "entry-evt", "event_type": "SYNTHETIC_EXECUTION", "pool_tier": "LINKAGE_CORE",
                 "payload": {"side": "BUY", "synthetic_price": 100.2, "fee_bps": 2.0,
                             "slippage_bps": 8.0, "minimum_notional": 10000.0, "executable": True}},
            ]
            self.appended = []

        def list_events(self, **kwargs):
            return self.events

        def append_event(self, **kwargs):
            self.appended.append(kwargs)
            return True

    ledger = FakeLedger()
    pipeline = CB5MShadowPipeline(FakeService(), ledger)
    bars = []
    for index in range(6):
        bars.append({
            "high": 101.0, "low": 100.0, "close": 100.8, "volume": 100.0,
            "completed": True, "underlying_change_pct": 0.2,
            "best_bid": 100.7, "best_ask": 100.8, "available_notional": 50000.0,
            "exchange_ts": (datetime(2026, 12, 28, 2, 5, tzinfo=timezone.utc)
                            + timedelta(minutes=5 * index)).isoformat(),
            "source_batch_id": "exit-batch",
        })
    result = pipeline.append_window_evaluation(
        identity=CB5MState("strategy", 2, "123456"),
        signal_id="signal-1", pool_tier="LINKAGE_CORE",
        entry_price=100.0, breakout_bar_low=99.0,
        bars_after_trigger=bars, source_batch_id="entry-batch",
        trigger_exchange_ts=datetime(2026, 12, 28, 2, 0, tzinfo=timezone.utc),
    )
    assert result["round_trip_executable"] is True
    assert result["round_trip_reason"] == "PAIRED_SYNTHETIC_ENTRY_EXIT"
    assert result["net_return_after_costs_pct"] is not None
    exit_event = next(row for row in ledger.appended if row["event_type"] == "SYNTHETIC_EXECUTION")
    assert exit_event["payload"]["execution_leg"] == "EXIT"
    evaluation = next(row for row in ledger.appended if row["event_type"] == "EVALUATION")
    assert evaluation["payload"]["round_trip_fee_bps"] == 4.0

def test_shadow_gate_calculates_net_economics_from_linked_synthetic_fills():
    from backend.strategy_v2.application.cb5m_shadow_gate_evaluator import (
        evaluate_cb5m_shadow_gate,
    )

    events = [
        {
            "event_id": "signal-event-1", "event_type": "SIGNAL",
            "signal_id": "signal-1", "pool_tier": "LINKAGE_CORE",
            "exchange_ts": "2026-12-01T02:00:00+00:00",
            "source_batch_id": "batch-1",
            "payload": {
                "triggered": True, "freshness_status": "FRESH",
                "data_completeness": "FULL", "risk_gate_result": "PASS",
                "hard_filter_coverage_pct": 100.0,
            },
        },
        {
            "event_id": "entry-1", "event_type": "SYNTHETIC_EXECUTION",
            "signal_id": "signal-1", "pool_tier": "LINKAGE_CORE",
            "strategy_version": "v1", "source_batch_id": "entry-batch",
            "exchange_ts": "2026-12-01T02:00:00+00:00",
            "payload": {
                "side": "BUY", "execution_leg": "ENTRY",
                "executable": True, "synthetic_price": 100.0,
                "fee_bps": 2.0, "spread_bps": 10.0, "slippage_bps": 8.0,
            },
        },
        {
            "event_id": "exit-1", "event_type": "SYNTHETIC_EXECUTION",
            "signal_id": "signal-1", "pool_tier": "LINKAGE_CORE",
            "strategy_version": "v1", "source_batch_id": "exit-batch",
            "exchange_ts": "2026-12-01T02:30:00+00:00",
            "payload": {
                "side": "SELL", "execution_leg": "EXIT",
                "paired_entry_event_id": "entry-1",
                "executable": True, "synthetic_price": 101.0,
                "fee_bps": 2.0, "spread_bps": 10.0, "slippage_bps": 8.0,
            },
        },
        {
            "event_id": "evaluation-1", "event_type": "EVALUATION",
            "strategy_version": "v1",
            "signal_id": "signal-1", "pool_tier": "LINKAGE_CORE",
            "payload": {
                "completed": True, "round_trip_executable": True,
                "paired_entry_event_id": "entry-1",
                "paired_exit_event_id": "exit-1",
                "net_return_after_costs_pct": 0.96,
            },
        },
    ]

    report = evaluate_cb5m_shadow_gate(events)
    core = report["pools"]["LINKAGE_CORE"]
    assert core["round_trip_sample_count"] == 1
    assert core["round_trip_win_count"] == 1
    assert core["slippage_adjusted_win_rate_pct"] == 100.0
    assert core["expectancy_after_costs_pct"] == pytest.approx(0.96)
    assert core["gross_expectancy_after_spread_slippage_pct"] == pytest.approx(1.0)
    assert core["average_round_trip_fee_bps"] == pytest.approx(4.0)
    assert core["average_round_trip_spread_bps"] == pytest.approx(20.0)
    assert core["average_round_trip_slippage_bps"] == pytest.approx(16.0)
    assert core["gate_checks"]["slippage_adjusted_economics_calculated"] is True
    # Reporting is enabled, but acceptance stays closed until versioned
    # profitability thresholds are supplied by the imported strategy asset.
    assert core["gate_checks"]["slippage_adjusted_economics"] is False
    assert core["slippage_adjusted_economics_status"] == "CALCULATED_PENDING_VERSIONED_THRESHOLDS"


def test_shadow_gate_ignores_unpaired_or_cross_pool_synthetic_exit():
    from backend.strategy_v2.application.cb5m_shadow_gate_evaluator import (
        evaluate_cb5m_shadow_gate,
    )

    events = [
        {
            "event_id": "entry-2", "event_type": "SYNTHETIC_EXECUTION",
            "signal_id": "signal-2", "pool_tier": "LINKAGE_CORE",
            "strategy_version": "v1", "source_batch_id": "entry-batch",
            "exchange_ts": "2026-12-01T02:00:00+00:00",
            "payload": {"side": "BUY", "executable": True, "synthetic_price": 100.0,
                       "fee_bps": 2.0, "spread_bps": 10.0, "slippage_bps": 8.0},
        },
        {
            "event_id": "exit-2", "event_type": "SYNTHETIC_EXECUTION",
            "signal_id": "signal-2", "pool_tier": "SPECULATIVE_GAMBLE",
            "strategy_version": "v1", "source_batch_id": "exit-batch",
            "exchange_ts": "2026-12-01T02:30:00+00:00",
            "payload": {"side": "SELL", "execution_leg": "EXIT",
                       "paired_entry_event_id": "entry-2", "executable": True,
                       "synthetic_price": 102.0, "fee_bps": 2.0,
                       "spread_bps": 10.0, "slippage_bps": 8.0},
        },
        {
            "event_id": "evaluation-2", "event_type": "EVALUATION",
            "strategy_version": "v1",
            "signal_id": "signal-2", "pool_tier": "LINKAGE_CORE",
            "payload": {"completed": True, "round_trip_executable": True,
                       "paired_entry_event_id": "entry-2", "paired_exit_event_id": "exit-2",
                       "net_return_after_costs_pct": 1.92},
        },
    ]

    report = evaluate_cb5m_shadow_gate(events)
    core = report["pools"]["LINKAGE_CORE"]
    assert core["round_trip_sample_count"] == 0
    assert core["slippage_adjusted_win_rate_pct"] is None
    assert core["expectancy_after_costs_pct"] is None
    assert core["gate_checks"]["slippage_adjusted_economics"] is False

def test_window_evaluation_links_existing_idempotent_synthetic_exit():
    from backend.strategy_v2.application.cb5m_shadow_pipeline import CB5MShadowPipeline
    from backend.strategy_v2.domain.cb5m_state_machine import CB5MConfig, CB5MState

    config = CB5MConfig.from_mapping({
        "accumulation_window_bars": 24, "accumulation_max_bars": 48,
        "accumulation_max_range_pct": 0.06, "ma_compression_max_pct": 0.015,
        "volume_contraction_max_ratio": 0.80, "breakout_volume_min_ratio": 1.5,
        "breakout_max_bars": 3, "pullback_max_bars": 3,
        "pullback_tolerance_pct": 0.01, "trigger_max_bars": 3,
        "require_retest": True, "require_stock_confirmation": True,
        "stop_on_breakout_low": True, "opening_noise_bars": 1,
        "new_trigger_cutoff_local": "14:45",
        "false_breakout_window_bars": 6, "false_breakout_min_mfe_pct": 1.0,
        "false_breakout_volume_contraction_ratio": 0.65,
        "false_breakout_price_stall_max_pct": 0.15,
        "false_breakout_underlying_weak_max_pct": 0.0,
        "shadow_extra_slippage_bps": 8.0, "shadow_fee_bps_per_side": 2.0,
        "shadow_minimum_notional": 10000.0,
    })

    class FakeService:
        def get_strategy_config(self, identity):
            return config, "version-hash"

    class FakeLedger:
        def __init__(self):
            self.events = [
                {"event_id": "signal-event", "event_type": "SIGNAL",
                 "signal_id": "signal-3", "pool_tier": "LINKAGE_CORE"},
                {"event_id": "entry-event", "event_type": "SYNTHETIC_EXECUTION",
                 "signal_id": "signal-3", "pool_tier": "LINKAGE_CORE",
                 "payload": {"side": "BUY", "executable": True,
                             "synthetic_price": 100.1, "slippage_bps": 8.0,
                             "fee_bps": 2.0, "minimum_notional": 10000.0}},
                {"event_id": "synthetic-exit:signal-3:6bars",
                 "event_type": "SYNTHETIC_EXECUTION", "signal_id": "signal-3",
                 "pool_tier": "LINKAGE_CORE",
                 "payload": {"side": "SELL", "execution_leg": "EXIT",
                             "paired_entry_event_id": "entry-event",
                             "executable": True, "synthetic_price": 100.8}},
            ]
            self.appended = []

        def list_events(self, **kwargs):
            return list(self.events)

        def append_event(self, **kwargs):
            event_id = kwargs["event_id"]
            if any(row.get("event_id") == event_id for row in self.events):
                return False
            row = {**kwargs, "payload": dict(kwargs["payload"])}
            self.events.append(row)
            self.appended.append(row)
            return True

    ledger = FakeLedger()
    pipeline = CB5MShadowPipeline(FakeService(), ledger)
    trigger_ts = datetime(2026, 12, 28, 2, 0, tzinfo=timezone.utc)
    bars = [
        {"high": 101.0, "low": 99.0, "close": 100.2, "volume": 100.0,
         "completed": True, "best_bid": 100.7, "best_ask": 100.8,
         "available_notional": 100000.0,
         "exchange_ts": (trigger_ts + timedelta(minutes=5 * (i + 1))).isoformat(),
         "source_batch_id": "exit-batch"}
        for i in range(6)
    ]
    result = pipeline.append_window_evaluation(
        identity=CB5MState("strategy", 3, "123456"),
        signal_id="signal-3", pool_tier="LINKAGE_CORE",
        entry_price=100.0, breakout_bar_low=98.0,
        bars_after_trigger=bars, source_batch_id="entry-batch",
        trigger_exchange_ts=trigger_ts,
    )

    evaluation = next(row for row in ledger.appended if row["event_type"] == "EVALUATION")
    assert result["round_trip_executable"] is True
    assert result["exit_event_written"] is False
    assert result["exit_event_persisted"] is True
    assert evaluation["payload"]["paired_entry_event_id"] == "entry-event"
    assert evaluation["payload"]["paired_exit_event_id"] == "synthetic-exit:signal-3:6bars"


def test_shadow_gate_does_not_count_naive_exchange_time_or_missing_filter_coverage():
    from backend.strategy_v2.application.cb5m_shadow_gate_evaluator import (
        evaluate_cb5m_shadow_gate,
    )

    events = [
        {
            "event_type": "SIGNAL", "pool_tier": "LINKAGE_CORE",
            "exchange_ts": "2026-12-01T02:00:00+00:00",
            "source_batch_id": "batch-valid",
            "payload": {"triggered": True, "freshness_status": "FRESH",
                        "data_completeness": "FULL", "risk_gate_result": "PASS",
                        "hard_filter_coverage_pct": 100.0},
        },
        {
            "event_type": "SIGNAL", "pool_tier": "LINKAGE_CORE",
            "exchange_ts": "2026-12-01T02:05:00",
            "source_batch_id": "batch-naive",
            "payload": {"triggered": True, "freshness_status": "FRESH",
                        "data_completeness": "FULL", "risk_gate_result": "PASS"},
        },
    ]
    pool = evaluate_cb5m_shadow_gate(events)["pools"]["LINKAGE_CORE"]
    assert pool["triggered_signal_count"] == 2
    assert pool["valid_triggered_signal_count"] == 1
    assert pool["audit_traceability_pct"] == 50.0
    assert pool["hard_filter_coverage_pct"] is None
    assert "hard_filter_coverage_ge_99pct" in pool["missing_evidence"]


def test_shadow_gate_uses_only_completed_evaluations_for_mfe_mae():
    from backend.strategy_v2.application.cb5m_shadow_gate_evaluator import (
        evaluate_cb5m_shadow_gate,
    )

    events = [
        {
            "event_type": "SIGNAL", "pool_tier": "LINKAGE_CORE",
            "exchange_ts": "2026-12-01T02:00:00+00:00",
            "source_batch_id": "batch-1",
            "payload": {"triggered": True, "freshness_status": "FRESH",
                        "data_completeness": "FULL", "risk_gate_result": "PASS",
                        "hard_filter_coverage_pct": 100.0},
        },
        {
            "event_type": "EVALUATION", "pool_tier": "LINKAGE_CORE",
            "payload": {"completed": False, "mfe_30m_pct": 99.0, "mae_30m_pct": -99.0},
        },
        {
            "event_type": "EVALUATION", "pool_tier": "LINKAGE_CORE",
            "payload": {"completed": True, "mfe_30m_pct": 2.0, "mae_30m_pct": -1.0},
        },
    ]
    pool = evaluate_cb5m_shadow_gate(events)["pools"]["LINKAGE_CORE"]
    assert pool["mfe_30m_p50_pct"] == 2.0
    assert pool["mae_30m_p50_pct"] == -1.0


def test_shadow_gate_reconstructs_paired_synthetic_round_trip_cost_breakdown():
    from backend.strategy_v2.application.cb5m_shadow_gate_evaluator import (
        evaluate_cb5m_shadow_gate,
    )

    events = [
        {
            "event_id": "signal-1", "event_type": "SIGNAL", "signal_id": "sig-1",
            "pool_tier": "LINKAGE_CORE", "strategy_version": "v1",
            "exchange_ts": "2026-12-01T02:00:00+00:00", "source_batch_id": "batch-1",
            "payload": {"triggered": True, "freshness_status": "FRESH",
                        "data_completeness": "FULL", "risk_gate_result": "PASS",
                        "hard_filter_coverage_pct": 100.0},
        },
        {
            "event_id": "entry-1", "event_type": "SYNTHETIC_EXECUTION", "signal_id": "sig-1",
            "pool_tier": "LINKAGE_CORE", "strategy_version": "v1",
            "exchange_ts": "2026-12-01T02:00:00+00:00", "source_batch_id": "batch-1",
            "payload": {"side": "BUY", "executable": True, "synthetic_price": 100.0,
                        "fee_bps": 2.0, "spread_bps": 10.0, "slippage_bps": 5.0},
        },
        {
            "event_id": "exit-1", "event_type": "SYNTHETIC_EXECUTION", "signal_id": "sig-1",
            "pool_tier": "LINKAGE_CORE", "strategy_version": "v1",
            "exchange_ts": "2026-12-01T02:30:00+00:00", "source_batch_id": "batch-1",
            "payload": {"side": "SELL", "execution_leg": "EXIT", "executable": True,
                        "paired_entry_event_id": "entry-1", "synthetic_price": 101.0,
                        "fee_bps": 2.0, "spread_bps": 10.0, "slippage_bps": 5.0},
        },
        {
            "event_id": "eval-1", "event_type": "EVALUATION", "signal_id": "sig-1",
            "pool_tier": "LINKAGE_CORE", "strategy_version": "v1",
            "payload": {"completed": True, "round_trip_executable": True,
                        "paired_entry_event_id": "entry-1", "paired_exit_event_id": "exit-1",
                        "net_return_after_costs_pct": 0.96},
        },
    ]
    pool = evaluate_cb5m_shadow_gate(events)["pools"]["LINKAGE_CORE"]
    assert pool["round_trip_sample_count"] == 1
    assert pool["expectancy_before_fees_after_spread_slippage_pct"] == pytest.approx(1.0, abs=1e-9)
    assert pool["expectancy_after_costs_pct"] == pytest.approx(0.96, abs=1e-9)
    assert pool["average_round_trip_spread_bps"] == pytest.approx(20.0, abs=1e-9)
    assert pool["average_round_trip_slippage_bps"] == pytest.approx(10.0, abs=1e-9)
    assert pool["average_round_trip_fee_bps"] == pytest.approx(4.0, abs=1e-9)


def test_shadow_gate_does_not_hide_unclassified_completed_false_breakouts():
    from backend.strategy_v2.application.cb5m_shadow_gate_evaluator import (
        evaluate_cb5m_shadow_gate,
    )

    events = [
        {
            "event_type": "SIGNAL", "pool_tier": "LINKAGE_CORE",
            "exchange_ts": "2026-12-01T02:00:00+00:00", "source_batch_id": "batch-1",
            "payload": {"triggered": True, "freshness_status": "FRESH",
                        "data_completeness": "FULL", "risk_gate_result": "PASS",
                        "hard_filter_coverage_pct": 100.0},
        },
        {
            "event_type": "EVALUATION", "pool_tier": "LINKAGE_CORE",
            "payload": {"completed": True, "false_breakout_type": "STRUCT"},
        },
        {
            "event_type": "EVALUATION", "pool_tier": "LINKAGE_CORE",
            "payload": {"completed": True, "false_breakout_type": None},
        },
    ]
    pool = evaluate_cb5m_shadow_gate(events)["pools"]["LINKAGE_CORE"]
    assert pool["false_breakout_rate_pct"] is None
    assert pool["false_breakout_unclassified_count"] == 1
    assert pool["gate_checks"]["false_breakout_classification_complete"] is False
