from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from backend.strategy_v2.domain.bar_signal_state import BarSignalState
from backend.strategy_v2.infrastructure.bar_signal_state_repository import (
    SQLiteBarSignalStateRepository, SignalStateConflict,
)


def test_signal_state_repository_roundtrips_with_revision_cas(tmp_path):
    repository = SQLiteBarSignalStateRepository(str(tmp_path / "strategy_v2.db"))
    state = BarSignalState("buy.pullback", 2, "123001", "5m", "entry.long",
                           consecutive_true_bars=1,
                           last_bar_timestamp=datetime(2026, 12, 18, 9, 35, tzinfo=timezone.utc),
                           last_bar_index=5, last_truth=True)
    revision = repository.save(state, expected_revision=0)
    loaded, loaded_revision = repository.load(state)
    assert revision == loaded_revision == 1
    assert loaded == state
    with pytest.raises(SignalStateConflict):
        repository.save(state, expected_revision=0)

    other_run = BarSignalState(
        state.strategy_id, state.strategy_version, state.symbol, state.timeframe,
        state.signal_key, consecutive_true_bars=2, scope_id="run-2",
    )
    other_revision = repository.save(other_run, expected_revision=0)
    other_loaded, other_loaded_revision = repository.load(other_run)
    assert other_revision == other_loaded_revision == 1
    assert other_loaded == other_run
    original_loaded, original_revision = repository.load(state)
    assert original_revision == 1
    assert original_loaded == state


def test_two_repository_instances_recover_state_and_reject_stale_worker_write(tmp_path):
    path = str(tmp_path / "multi-worker-state.db")
    worker_a = SQLiteBarSignalStateRepository(path)
    worker_b = SQLiteBarSignalStateRepository(path)
    initial = BarSignalState("buy.pullback", 3, "123001", "5m", "entry.long",
                             scope_id="paper:account-1:run-1")
    revision = worker_a.save(initial, expected_revision=0)
    recovered, recovered_revision = SQLiteBarSignalStateRepository(path).load(initial)
    assert recovered == initial
    assert recovered_revision == revision == 1

    timestamp = datetime(2026, 12, 18, 9, 40, tzinfo=timezone.utc)
    winner = replace(
        initial, consecutive_true_bars=2,
        last_bar_timestamp=timestamp, last_bar_index=2, last_truth=True,
    )
    stale_worker_candidate = replace(
        initial, consecutive_true_bars=1,
        last_bar_timestamp=timestamp, last_bar_index=2, last_truth=False,
    )
    assert worker_a.save(winner, expected_revision=1) == 2
    with pytest.raises(SignalStateConflict):
        worker_b.save(stale_worker_candidate, expected_revision=1)
    after_restart, final_revision = SQLiteBarSignalStateRepository(path).load(initial)
    assert final_revision == 2
    assert after_restart == winner
