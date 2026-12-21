from datetime import datetime, timedelta, timezone
import sqlite3

import pytest

from backend.strategy_v2.application.errors import AccountError
from backend.strategy_v2.infrastructure.paper_account_repository import SQLitePaperAccountRepository

from backend.strategy_v2.infrastructure.paper_worker_repository import (
    PaperWorkerConflict, PaperWorkerRepository,
)
from backend.strategy_v2.infrastructure.v1_hard_filter_observations import (
    HardFilterObservationError, V1HardFilterObservationRepository,
)


def test_paper_worker_claim_heartbeat_fencing_and_unique_bar(tmp_path):
    repository = PaperWorkerRepository(str(tmp_path / "strategy.db"))
    task = repository.enqueue(
        account_id="acct-1", symbol="123001", bar_timestamp="2026-12-21T10:05:00+08:00",
        run_id="run-1", market_snapshot_id="market-1", strategy_snapshot_id="strategy-1",
        payload={"decision": "evaluate"},
    )
    duplicate = repository.enqueue(
        account_id="acct-1", symbol="123001", bar_timestamp="2026-12-21T10:05:00+08:00",
        run_id="run-1", market_snapshot_id="market-1", strategy_snapshot_id="strategy-1",
        payload={"decision": "evaluate"},
    )
    assert duplicate["task_id"] == task["task_id"]

    claimed = repository.claim_next(worker_id="worker-a", lease_seconds=5)
    assert claimed["fencing_token"] == 1
    repository.assert_lease(
        task["task_id"], worker_id="worker-a", fencing_token=1,
    )
    repository.heartbeat(
        task["task_id"], worker_id="worker-a", fencing_token=1, lease_seconds=5,
    )
    with pytest.raises(PaperWorkerConflict):
        repository.assert_lease(
            task["task_id"], worker_id="worker-b", fencing_token=1,
        )


def test_paper_worker_rejects_different_payload_for_same_account_symbol_bar(tmp_path):
    repository = PaperWorkerRepository(str(tmp_path / "strategy.db"))
    identity = dict(
        account_id="acct-1", symbol="123001",
        bar_timestamp="2026-12-21T10:05:00+08:00",
        run_id="run-1", market_snapshot_id="market-1",
        strategy_snapshot_id="strategy-1",
    )
    repository.enqueue(**identity, payload={"x": 1})
    with pytest.raises(PaperWorkerConflict):
        repository.enqueue(**identity, payload={"x": 2})


def test_hard_filter_observations_are_point_in_time_and_immutable(tmp_path):
    repository = V1HardFilterObservationRepository(str(tmp_path / "market.db"))
    repository.initialize()
    observed = datetime(2026, 12, 21, 2, 0, tzinfo=timezone.utc)
    effective = observed - timedelta(minutes=5)
    row = {
        "bond_code": "123001", "field_name": "remaining_size",
        "value": 250_000_000, "unit": "CNY",
        "observed_at": observed, "effective_at": effective,
        "source": "test-provider", "source_revision": "rev-1",
        "raw": {"field": "REMAIN_SIZE"},
    }
    assert repository.append([row])["inserted"] == 1
    before_observation = repository.latest_as_of("123001", observed - timedelta(seconds=1))
    assert "remaining_size" not in before_observation
    after_observation = repository.latest_as_of("123001", observed)
    assert after_observation["remaining_size"]["value"] == 250_000_000
    assert after_observation["remaining_size"]["source_revision"] == "rev-1"
    assert repository.append([row])["duplicates"] == 1


def test_hard_filter_observation_requires_explicit_unit_and_timezone(tmp_path):
    repository = V1HardFilterObservationRepository(str(tmp_path / "market.db"))
    repository.initialize()
    with pytest.raises(HardFilterObservationError):
        repository.append([{
            "bond_code": "123001", "field_name": "premium_pct", "value": 0.2,
            "unit": "ratio", "observed_at": datetime.now(),
            "effective_at": datetime.now(), "source": "provider",
            "source_revision": "rev-1",
        }])



def test_paper_ledger_rejects_stale_worker_fence_and_recovers_partial_order(tmp_path):
    database = str(tmp_path / "shared-strategy.db")
    workers = PaperWorkerRepository(database)
    accounts = SQLitePaperAccountRepository(database)
    account = accounts.create_account("fenced-paper", 10000)
    account_id = account["account_id"]
    signal_time = datetime(2026, 12, 21, 10, 0, tzinfo=timezone(timedelta(hours=8)))
    task = workers.enqueue(
        account_id=account_id, symbol="123001",
        bar_timestamp=signal_time.isoformat(), run_id="run-fence",
        market_snapshot_id="market-fence", strategy_snapshot_id="suite-fence",
        payload={"bar": {"timestamp": signal_time.isoformat()}},
    )
    first = workers.claim_next(worker_id="worker-old", lease_seconds=5)
    old_fence = {
        "task_id": task["task_id"], "worker_id": "worker-old",
        "fencing_token": first["fencing_token"],
    }
    order = accounts.submit_order(
        account_id=account_id, run_id="run-fence", snapshot_id="market-fence",
        symbol="123001", side="BUY", quantity=20, limit_price=100,
        fee_rate=0.0005, idempotency_key="fenced-order-1",
        signal_timestamp=signal_time, strategy_version="buy@v1",
        worker_fence=old_fence,
    )

    with sqlite3.connect(database) as db:
        db.execute(
            "UPDATE strategy_paper_worker_tasks SET lease_expires_at=? WHERE task_id=?",
            ("2000-01-01T00:00:00+00:00", task["task_id"]),
        )
    second = workers.claim_next(worker_id="worker-new", lease_seconds=30)
    new_fence = {
        "task_id": task["task_id"], "worker_id": "worker-new",
        "fencing_token": second["fencing_token"],
    }
    assert second["fencing_token"] > first["fencing_token"]

    with pytest.raises(AccountError, match="stale worker fencing|expired worker"):
        accounts.record_fill(
            order_id=order["order_id"],
            timestamp=signal_time + timedelta(minutes=5),
            quantity=10, price=99, fee=0.1,
            idempotency_key="stale-fill",
            worker_fence=old_fence,
        )

    accounts.record_fill(
        order_id=order["order_id"],
        timestamp=signal_time + timedelta(minutes=5),
        quantity=10, price=99, fee=0.1,
        idempotency_key="valid-fill",
        worker_fence=new_fence,
    )
    recovered = accounts.recover_open_orders(account_id)
    assert recovered["open_order_count"] == 1
    assert recovered["orders"][0]["status"] == "partial"
    assert recovered["orders"][0]["persisted_filled_quantity"] == 10
    cancelled = accounts.cancel_order(
        order["order_id"], idempotency_key="cancel-rest",
        worker_fence=new_fence,
    )
    assert cancelled["status"] == "cancelled"
    assert accounts.get_account(account_id)["positions"][0]["quantity"] == 10
