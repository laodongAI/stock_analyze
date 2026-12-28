from datetime import datetime, timedelta, timezone

import pytest

from backend.strategy_v2.domain.cb5m_state_machine import (
    CB5MConfig, CB5MObservation, CB5MPhase, CB5MState, GateStatus,
    ObservationQuality, advance_cb5m_state as _advance_cb5m_state,
)
from backend.strategy_v2.infrastructure.cb5m_state_repository import (
    CB5MStateConflict, SQLiteCB5MStateRepository,
)
from backend.strategy_v2.application.cb5m_shadow_service import CB5MShadowService




def _config(**overrides):
    values = {
        "accumulation_window_bars": 24,
        "accumulation_max_bars": 48,
        "accumulation_max_range_pct": 0.06,
        "ma_compression_max_pct": 0.015,
        "volume_contraction_max_ratio": 0.80,
        "breakout_volume_min_ratio": 1.5,
        "breakout_max_bars": 3,
        "pullback_max_bars": 3,
        "pullback_tolerance_pct": 0.01,
        "trigger_max_bars": 3,
        "require_retest": True,
        "require_stock_confirmation": True,
        "stop_on_breakout_low": True,
        "opening_noise_bars": 1,
        "new_trigger_cutoff_local": "14:45",
    }
    values.update(overrides)
    return CB5MConfig.from_mapping(values)


def advance_cb5m_state(state, observation, config=None):
    return _advance_cb5m_state(state, observation, config or _config())


START = datetime(2026, 12, 28, 1, 35, tzinfo=timezone.utc)


def observation(index, **values):
    fields = {"close": 101.0, "high": 102.0, "low": 100.0}
    fields.update(values)
    return CB5MObservation(
        bar_timestamp=START + timedelta(minutes=5 * (index - 1)),
        bar_index=index, completed=True, quality=ObservationQuality.VALID,
        **fields,
    )


def test_accumulation_breakout_retest_trigger_and_exit_lifecycle():
    state = CB5MState("cb5m.accumulation_breakout", 1, "113712")
    config = _config()

    entered = advance_cb5m_state(state, observation(
        1, accumulation=True, platform_high=100.0, platform_low=96.0,
        invalidation_price=94.0,
    ), config)
    assert entered.state.phase is CB5MPhase.WATCH_ACCUMULATION

    breakout = advance_cb5m_state(entered.state, observation(
        2, breakout=True, stock_confirm=True, high=103.0, low=99.0,
    ), config)
    assert breakout.state.phase is CB5MPhase.BREAKOUT_CANDIDATE

    continuation = advance_cb5m_state(
        breakout.state, observation(3, continuation=True), config,
    )
    assert continuation.state.phase is CB5MPhase.PULLBACK_WAIT

    retest = advance_cb5m_state(
        continuation.state, observation(4, retest_confirm=True), config,
    )
    assert retest.state.phase is CB5MPhase.RETEST_CONFIRMED

    triggered = advance_cb5m_state(
        retest.state, observation(5, risk_gate=GateStatus.PASS), config,
    )
    assert triggered.state.phase is CB5MPhase.TRIGGERED
    assert triggered.triggered is True

    exit_watch = advance_cb5m_state(triggered.state, observation(6), config)
    assert exit_watch.state.phase is CB5MPhase.EXIT_WATCH

    closed = advance_cb5m_state(
        exit_watch.state, observation(7, exit_signal=True), config,
    )
    assert closed.state.phase is CB5MPhase.CLOSED_BY_RULE
    assert closed.reason_code == "EXIT_RULE_TRIGGERED"


def test_unknown_inputs_never_create_trigger_and_are_not_treated_as_false():
    state = CB5MState("cb5m.accumulation_breakout", 1, "113712")
    entered = advance_cb5m_state(state, observation(
        1, accumulation=True, platform_high=100.0, platform_low=96.0,
        invalidation_price=94.0,
    ))
    unknown = advance_cb5m_state(entered.state, observation(2, breakout=None))
    assert unknown.decision == "UNKNOWN"
    assert unknown.state.phase is CB5MPhase.WATCH_ACCUMULATION
    assert unknown.triggered is False

    breakout = advance_cb5m_state(unknown.state, observation(
        3, breakout=True, stock_confirm=True, high=103.0, low=99.0,
    ))
    continuation_unknown = advance_cb5m_state(
        breakout.state, observation(4, continuation=None),
    )
    assert continuation_unknown.decision == "UNKNOWN"
    assert continuation_unknown.state.phase is CB5MPhase.BREAKOUT_CANDIDATE


def test_risk_gate_unknown_or_blocked_does_not_trigger():
    state = CB5MState("cb5m.accumulation_breakout", 1, "113712",
                      phase=CB5MPhase.RETEST_CONFIRMED,
                      entered_bar_index=4, last_bar_index=4,
                      last_bar_timestamp=START + timedelta(minutes=15))
    unknown = advance_cb5m_state(state, observation(5, risk_gate=GateStatus.UNKNOWN))
    assert unknown.decision == "UNKNOWN"
    assert unknown.state.phase is CB5MPhase.RETEST_CONFIRMED
    blocked = advance_cb5m_state(unknown.state, observation(6, risk_gate=GateStatus.BLOCKED))
    assert blocked.decision == "BLOCKED"
    assert blocked.state.phase is CB5MPhase.RETEST_CONFIRMED


def test_non_completed_duplicate_and_out_of_order_bars_are_rejected():
    state = CB5MState("cb5m.accumulation_breakout", 1, "113712")
    forming = CB5MObservation(START, 1, False, ObservationQuality.VALID)
    assert advance_cb5m_state(state, forming).decision == "BLOCKED"

    first = advance_cb5m_state(state, observation(1, accumulation=False))
    duplicate = advance_cb5m_state(first.state, observation(1, accumulation=True))
    assert duplicate.reason_code == "DUPLICATE_BAR"
    assert duplicate.state == first.state

    older = CB5MObservation(START - timedelta(minutes=5), 0, True, ObservationQuality.VALID)
    assert advance_cb5m_state(first.state, older).reason_code == "OUT_OF_ORDER_BAR"


def test_accumulation_and_pullback_timeouts_expire_candidate():
    state = CB5MState("cb5m.accumulation_breakout", 1, "113712")
    entered = advance_cb5m_state(state, observation(
        1, accumulation=True, platform_high=100.0, platform_low=96.0,
        invalidation_price=94.0,
    ))
    expired = advance_cb5m_state(
        entered.state, observation(50, breakout=False),
        _config(accumulation_max_bars=24),
    )
    assert expired.state.phase is CB5MPhase.EXPIRED
    assert expired.reason_code == "ACCUMULATION_TIMEOUT"


def test_invalid_structure_invalidates_candidate():
    state = CB5MState("cb5m.accumulation_breakout", 1, "113712",
                      phase=CB5MPhase.WATCH_ACCUMULATION,
                      entered_bar_index=1, last_bar_index=1,
                      last_bar_timestamp=START, invalidation_price=95.0)
    invalid = advance_cb5m_state(state, observation(2, close=94.0))
    assert invalid.state.phase is CB5MPhase.INVALIDATED


def test_repository_commits_state_and_event_atomically_with_idempotency(tmp_path):
    repository = SQLiteCB5MStateRepository(str(tmp_path / "strategy_v2.db"))
    initial = CB5MState("cb5m.accumulation_breakout", 1, "113712", scope_id="shadow:run-1")
    transition = advance_cb5m_state(initial, observation(
        1, accumulation=True, platform_high=100.0, platform_low=96.0,
        invalidation_price=94.0,
    ))
    event_id = "shadow-run-1:cb5m:113712:5m:1"
    revision = repository.commit_transition(
        initial, transition, expected_revision=0, event_id=event_id,
        bar_index=1, bar_timestamp=START,
        event_metadata={"source": "test-fixture", "mode": "shadow"},
    )
    assert revision == 1
    recovered, recovered_revision = repository.load(initial)
    assert recovered == transition.state
    assert recovered_revision == 1

    # Retrying the same event is idempotent and does not increment the revision.
    assert repository.commit_transition(
        initial, transition, expected_revision=0, event_id=event_id,
        bar_index=1, bar_timestamp=START,
        event_metadata={"source": "test-fixture", "mode": "shadow"},
    ) == 1
    events = repository.list_events(initial)
    assert len(events) == 1
    assert events[0]["reason_code"] == "ACCUMULATION_ACCEPTED"


def test_repository_rejects_stale_writer_and_event_id_payload_reuse(tmp_path):
    repository = SQLiteCB5MStateRepository(str(tmp_path / "strategy_v2.db"))
    initial = CB5MState("cb5m.accumulation_breakout", 1, "113712")
    transition = advance_cb5m_state(initial, observation(
        1, accumulation=True, platform_high=100.0, platform_low=96.0,
        invalidation_price=94.0,
    ))
    repository.commit_transition(
        initial, transition, expected_revision=0, event_id="event-1",
        bar_index=1, bar_timestamp=START,
    )
    with pytest.raises(CB5MStateConflict):
        repository.commit_transition(
            initial, transition, expected_revision=0, event_id="event-2",
            bar_index=1, bar_timestamp=START,
        )
    with pytest.raises(CB5MStateConflict):
        repository.commit_transition(
            initial, transition, expected_revision=1, event_id="event-1",
            bar_index=1, bar_timestamp=START,
            event_metadata={"different": True},
        )



def test_missing_accumulation_input_is_unknown_not_no_candidate():
    state = CB5MState("cb5m.accumulation_breakout", 1, "113712")
    result = advance_cb5m_state(state, observation(1, accumulation=None))
    assert result.decision == "UNKNOWN"
    assert result.reason_code == "ACCUMULATION_CONDITION_UNKNOWN"
    assert result.state.phase is CB5MPhase.NONE


def test_retest_confirmation_expires_while_risk_gate_is_unavailable():
    state = CB5MState(
        "cb5m.accumulation_breakout", 1, "113712",
        phase=CB5MPhase.RETEST_CONFIRMED, entered_bar_index=4,
        last_bar_index=4, last_bar_timestamp=START + timedelta(minutes=15),
    )
    result = advance_cb5m_state(
        state, observation(9, risk_gate=GateStatus.PASS),
        _config(trigger_max_bars=3),
    )
    assert result.state.phase is CB5MPhase.EXPIRED
    assert result.reason_code == "RISK_GATE_WAIT_TIMEOUT"



def test_terminal_candidate_can_only_reenter_with_a_new_valid_accumulation():
    terminal = CB5MState(
        "cb5m.accumulation_breakout", 1, "113712",
        phase=CB5MPhase.INVALIDATED, entered_bar_index=2,
        last_bar_index=2, last_bar_timestamp=START + timedelta(minutes=5),
        invalidation_price=94.0,
    )
    no_reentry = advance_cb5m_state(terminal, observation(3, accumulation=False))
    assert no_reentry.state.phase is CB5MPhase.INVALIDATED

    reentry = advance_cb5m_state(terminal, observation(
        3, accumulation=True, close=90.0, platform_high=99.0, platform_low=89.0,
        invalidation_price=85.0,
    ))
    assert reentry.state.phase is CB5MPhase.WATCH_ACCUMULATION
    assert reentry.reason_code == "NEW_ACCUMULATION_CYCLE"
    assert reentry.state.breakout_low is None
    assert reentry.state.trigger_bar_index is None



def test_shadow_service_requires_and_uses_imported_strategy_version(tmp_path):
    config = _config()
    config_values = {
        field: getattr(config, field)
        for field in config.__dataclass_fields__
    }

    class FakeStrategyRepository:
        def find_asset_by_import_identity(self, namespace, strategy_id):
            assert namespace == "stock_analyze.native"
            assert strategy_id == "cb5m.accumulation_breakout"
            return {"asset_id": "asset-1", "status": "active", "strategy_type": "buy"}

        def get_version(self, asset_id, version):
            assert asset_id == "asset-1"
            assert version == 1
            return {"metadata": {"cb5m_config": config_values}, "content_hash": "strategy-hash-v1"}

    repository = SQLiteCB5MStateRepository(str(tmp_path / "strategy_v2.db"))
    service = CB5MShadowService(repository, FakeStrategyRepository())
    identity = CB5MState("cb5m.accumulation_breakout", 1, "113712")
    result = service.advance(identity, observation(
        1, accumulation=True, platform_high=100.0, platform_low=96.0,
        invalidation_price=94.0,
    ))
    assert result.state.phase is CB5MPhase.WATCH_ACCUMULATION
    assert result.strategy_content_hash == "strategy-hash-v1"
    assert result.persisted is True
