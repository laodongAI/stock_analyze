from datetime import datetime, timedelta, timezone

from backend.strategy_v2.domain.bar_signal_state import (
    BarSignalState, advance_bar_signal_state,
)


def _state():
    return BarSignalState("buy.pullback", 3, "123001", "5m", "entry.long")


def test_consecutive_confirmation_and_cooldown_count_completed_bars():
    state = _state()
    start = datetime(2026, 12, 18, 9, 35, tzinfo=timezone(timedelta(hours=8)))
    first = advance_bar_signal_state(state, bar_timestamp=start, bar_index=1,
                                     truth=True, confirm_bars=2, cooldown_bars=2)
    assert first.triggered is False
    second = advance_bar_signal_state(first.state, bar_timestamp=start + timedelta(minutes=5),
                                      bar_index=2, truth=True, confirm_bars=2, cooldown_bars=2)
    assert second.triggered is True
    assert second.state.cooldown_remaining_bars == 2
    third = advance_bar_signal_state(second.state, bar_timestamp=start + timedelta(minutes=10),
                                     bar_index=3, truth=True, confirm_bars=2, cooldown_bars=2)
    assert third.triggered is False and third.reason == "cooldown"
    fourth = advance_bar_signal_state(third.state, bar_timestamp=start + timedelta(minutes=15),
                                      bar_index=4, truth=True, confirm_bars=2, cooldown_bars=2)
    assert fourth.triggered is False and fourth.reason == "cooldown"
    fifth = advance_bar_signal_state(fourth.state, bar_timestamp=start + timedelta(minutes=20),
                                     bar_index=5, truth=True, confirm_bars=2, cooldown_bars=2)
    assert fifth.triggered is False and fifth.state.consecutive_true_bars == 1


def test_unknown_or_false_breaks_confirmation_and_missing_bar_index_resets_streak():
    start = datetime(2026, 12, 18, 9, 35, tzinfo=timezone.utc)
    state = _state()
    first = advance_bar_signal_state(state, bar_timestamp=start, bar_index=10,
                                     truth=True, confirm_bars=3, cooldown_bars=0)
    unknown = advance_bar_signal_state(first.state, bar_timestamp=start + timedelta(minutes=5),
                                       bar_index=11, truth=None, confirm_bars=3, cooldown_bars=0)
    assert unknown.state.consecutive_true_bars == 0
    next_bar = advance_bar_signal_state(unknown.state, bar_timestamp=start + timedelta(minutes=10),
                                        bar_index=13, truth=True, confirm_bars=3, cooldown_bars=0)
    assert next_bar.state.consecutive_true_bars == 1


def test_duplicate_bar_is_idempotent_and_does_not_retrigger():
    start = datetime(2026, 12, 18, 9, 35, tzinfo=timezone.utc)
    state = _state()
    first = advance_bar_signal_state(state, bar_timestamp=start, bar_index=1,
                                     truth=True, confirm_bars=1, cooldown_bars=1)
    duplicate = advance_bar_signal_state(first.state, bar_timestamp=start, bar_index=1,
                                         truth=True, confirm_bars=1, cooldown_bars=1)
    assert duplicate.triggered is False
    assert duplicate.reason == "duplicate_bar"
    assert duplicate.state == first.state


def test_same_completed_bar_history_replays_to_identical_state():
    start = datetime(2026, 12, 18, 9, 35, tzinfo=timezone.utc)
    observations = [
        (True, 1), (True, 2), (True, 3), (False, 4),
        (True, 5), (True, 6), (True, 7),
    ]

    def replay():
        current = _state()
        transitions = []
        for offset, (truth, bar_index) in enumerate(observations):
            transition = advance_bar_signal_state(
                current, bar_timestamp=start + timedelta(minutes=5 * offset),
                bar_index=bar_index, truth=truth, confirm_bars=2, cooldown_bars=2,
            )
            current = transition.state
            transitions.append((transition.triggered, transition.reason))
        return current, transitions

    first_state, first_transitions = replay()
    second_state, second_transitions = replay()
    assert first_state == second_state
    assert first_transitions == second_transitions
