from __future__ import annotations

from datetime import datetime, timedelta, timezone
import multiprocessing
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from infrastructure.repositories import fusion_paper_ledger as ledger_module
from infrastructure.repositories.fusion_paper_ledger import FusionPaperLedgerRepository
from stock_analysis import store


_VOLUME = {"source": "eastmoney_push2his", "unit": "手", "mode": "per_bar", "period": "1"}


def _install_memory_db(monkeypatch):
    connection = sqlite3.connect(":memory:", check_same_thread=False)
    connection.row_factory = sqlite3.Row
    monkeypatch.setattr(store, "connect", lambda: connection)
    monkeypatch.setattr(store, "validate_minute_volume_metadata",
                        lambda metadata, period: {"trusted": True, "reason": ""})
    repo = FusionPaperLedgerRepository()
    repo.ensure_schema()
    return repo, connection


def _approved_order(repo, *, strategy="ledger-test", version=1, code="123001",
                    quantity=20, signal=None, expiry=None, position_id=None):
    now = datetime.now(timezone.utc).replace(microsecond=0)
    signal = signal or now - timedelta(minutes=5)
    expiry = expiry or now + timedelta(hours=1)
    repo.approve_live_variant(
        strategy, version, "bull", "baseline", "balanced", {"test": True},
        True, force=True,
    )
    return repo.enqueue_paper_order(
        strategy, version, code, "bull", "baseline", signal.isoformat(),
        expiry.isoformat(), quantity, position_id,
    ), signal, expiry


def test_repository_partial_fills_sell_cost_allocation_and_cash_reconciliation(monkeypatch):
    repo, conn = _install_memory_db(monkeypatch)
    buy, signal, expiry = _approved_order(repo, quantity=20)
    first_at = signal + timedelta(minutes=1)
    second_at = signal + timedelta(minutes=2)
    first = repo.apply_paper_fill(
        buy["order_id"], first_at.isoformat(), 100, 10, fee=1, slippage=0.001,
        volume_metadata=_VOLUME, bar_volume=100,
    )
    second = repo.apply_paper_fill(
        buy["order_id"], second_at.isoformat(), 100, 10, fee=1, slippage=0.001,
        volume_metadata=_VOLUME, bar_volume=100,
    )
    assert first["status"] == "pending"
    assert second["status"] == "filled"
    assert second["filled_quantity"] == 20
    position_id = second["position_id"]

    sell = repo.enqueue_paper_exit_order(
        position_id, (signal + timedelta(minutes=3)).isoformat(),
        expiry.isoformat(), 10, "partial-exit",
    )
    exited = repo.apply_paper_exit_fill(
        sell["order_id"], (signal + timedelta(minutes=4)).isoformat(),
        105, 10, fee=0.5, slippage=0.001,
        volume_metadata=_VOLUME, bar_volume=100,
    )
    assert exited["position_status"] == "open"
    assert exited["remaining_position_quantity"] == 10

    fills = conn.execute(
        """SELECT o.side,f.price,f.quantity,f.fee,f.slippage
           FROM fusion_paper_fill f JOIN fusion_paper_order o ON o.order_id=f.order_id"""
    ).fetchall()
    buy_cost = sum(row[1] * row[2] * (1 + row[4]) + row[3] for row in fills if row[0] == "BUY")
    sell_proceeds = sum(row[1] * row[2] * (1 - row[4]) - row[3] for row in fills if row[0] == "SELL")
    cash = 100_000 - buy_cost + sell_proceeds
    position = conn.execute(
        "SELECT quantity,entry_fee,exit_quantity,realized_pnl,status "
        "FROM fusion_paper_position WHERE position_id=?", (position_id,),
    ).fetchone()
    order = conn.execute(
        "SELECT requested_quantity,filled_quantity,status FROM fusion_paper_order WHERE order_id=?",
        (buy["order_id"],),
    ).fetchone()
    assert cash == pytest.approx(99_044.45)
    assert tuple(position[:3]) == (10, pytest.approx(1), 10)
    assert position[3] == pytest.approx(46.45)
    assert position[4] == "open"
    assert tuple(order) == (20, 20, "filled")
    assert conn.execute(
        "SELECT COUNT(*) FROM fusion_paper_order_event WHERE order_id=?",
        (buy["order_id"],),
    ).fetchone()[0] == 3


def test_repository_cancel_expiry_and_transaction_rollback(monkeypatch):
    repo, conn = _install_memory_db(monkeypatch)
    now = datetime.now(timezone.utc).replace(microsecond=0)
    cancel_order, _, _ = _approved_order(
        repo, strategy="cancel-case", quantity=20,
        signal=now - timedelta(minutes=2), expiry=now + timedelta(minutes=5),
    )
    cancelled = repo.cancel_paper_order(cancel_order["order_id"], "test-cancel")
    assert cancelled["status"] == "cancelled"
    assert repo.get_paper_order_trace(cancel_order["order_id"])["audit_complete"] is True

    expiring, _, _ = _approved_order(
        repo, strategy="expire-case", quantity=20,
        signal=now - timedelta(minutes=2), expiry=now + timedelta(minutes=1),
    )
    expired = repo.expire_pending_paper_orders(now + timedelta(minutes=2))
    assert expired["expired_count"] == 1
    assert conn.execute(
        "SELECT status FROM fusion_paper_order WHERE order_id=?", (expiring["order_id"],)
    ).fetchone()[0] == "expired"

    rollback_order, signal, _ = _approved_order(
        repo, strategy="rollback-case", quantity=10,
        signal=now - timedelta(minutes=2), expiry=now + timedelta(minutes=5),
    )
    def fail_event(*args, **kwargs):
        raise RuntimeError("forced ledger event failure")
    monkeypatch.setattr(ledger_module, "_record_paper_order_event", fail_event)
    with pytest.raises(RuntimeError, match="forced ledger event failure"):
        repo.apply_paper_fill(
            rollback_order["order_id"], (signal + timedelta(minutes=1)).isoformat(),
            100, 10, volume_metadata=_VOLUME, bar_volume=100,
        )
    assert conn.execute(
        "SELECT status,filled_quantity FROM fusion_paper_order WHERE order_id=?",
        (rollback_order["order_id"],),
    ).fetchone()[:] == ("pending", 0)
    assert conn.execute(
        "SELECT COUNT(*) FROM fusion_paper_fill WHERE order_id=?", (rollback_order["order_id"],)
    ).fetchone()[0] == 0
    assert conn.execute(
        "SELECT COUNT(*) FROM fusion_paper_position WHERE strategy_id='rollback-case'"
    ).fetchone()[0] == 0


class _BarrierConnection:
    def __init__(self, connection, barrier, earlier_committed, is_later):
        self._connection = connection
        self._barrier = barrier
        self._earlier_committed = earlier_committed
        self._is_later = is_later
        self._started = False

    def execute(self, sql, *args):
        if sql.strip().upper() == "BEGIN IMMEDIATE":
            self._barrier.wait(timeout=10)
            if self._is_later:
                self._earlier_committed.wait(timeout=10)
            self._started = True
        return self._connection.execute(sql, *args)

    def commit(self):
        result = self._connection.commit()
        if self._started and not self._is_later:
            self._earlier_committed.set()
        return result

    def __getattr__(self, name):
        return getattr(self._connection, name)


def test_concurrent_partial_fills_re_read_order_and_position_inside_write_lock(monkeypatch, tmp_path):
    db_path = str(tmp_path / "concurrent-fills.sqlite")
    thread_local = threading.local()
    barrier = threading.Barrier(2)
    earlier_committed = threading.Event()

    def connect():
        if not hasattr(thread_local, "connection"):
            raw = sqlite3.connect(db_path, timeout=20)
            raw.row_factory = sqlite3.Row
            thread_local.connection = raw
            thread_local.proxy = _BarrierConnection(
                raw, barrier, earlier_committed,
                threading.current_thread().name.endswith("later"),
            )
        return thread_local.proxy

    monkeypatch.setattr(store, "DB_PATH", db_path)
    monkeypatch.setattr(store, "validate_minute_volume_metadata",
                        lambda metadata, period: {"trusted": True, "reason": ""})
    repo = FusionPaperLedgerRepository()
    repo.ensure_schema()
    now = datetime.now(timezone.utc).replace(microsecond=0)
    initial, signal, expiry = _approved_order(
        repo, strategy="concurrent-case", quantity=20,
        signal=now - timedelta(minutes=6), expiry=now + timedelta(hours=1),
    )
    first = repo.apply_paper_fill(
        initial["order_id"], (signal + timedelta(minutes=1)).isoformat(),
        100, 20, volume_metadata=_VOLUME, bar_volume=100,
    )
    position_id = first["position_id"]
    add_order = repo.enqueue_paper_order(
        "concurrent-case", 1, "123001", "bull", "baseline",
        (signal + timedelta(minutes=2)).isoformat(), expiry.isoformat(), 20, position_id,
    )
    monkeypatch.setattr(store, "connect", connect)

    def apply(bar_offset):
        threading.current_thread().name = (
            "fill-earlier" if bar_offset == 3 else "fill-later"
        )
        stamp = signal + timedelta(minutes=bar_offset)
        return repo.apply_paper_fill(
            add_order["order_id"], stamp.isoformat(), 101, 10,
            volume_metadata=_VOLUME, bar_volume=100,
        )

    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="fill") as pool:
        # Ensure both calls pass their optimistic reads before the earlier Bar
        # commits; the later worker must then re-read the updated quantity.
        earlier = pool.submit(apply, 3)
        later = pool.submit(apply, 4)
        results = [earlier.result(timeout=20), later.result(timeout=20)]

    order = repo.get_paper_order_trace(add_order["order_id"])["order"]
    conn = sqlite3.connect(db_path)
    row = conn.execute(
        "SELECT quantity FROM fusion_paper_position WHERE position_id=?", (position_id,)
    ).fetchone()
    fills = conn.execute(
        "SELECT COALESCE(SUM(quantity),0),COUNT(*) FROM fusion_paper_fill WHERE order_id=?",
        (add_order["order_id"],),
    ).fetchone()
    assert order["filled_quantity"] == 20
    assert order["status"] == "filled"
    assert fills == (20, 2)
    assert row[0] == 40
    conn.close()


def _cancel_or_fill_process(db_path, order_id, action, barrier, queue, bar_at):
    from stock_analysis import store as child_store
    from infrastructure.repositories.fusion_paper_ledger import FusionPaperLedgerRepository
    child_store.DB_PATH = db_path
    barrier.wait(timeout=15)
    repo = FusionPaperLedgerRepository()
    try:
        if action == "cancel":
            queue.put((action, "ok", repo.cancel_paper_order(order_id, "process-race")))
        else:
            result = repo.apply_paper_fill(
                order_id, bar_at, 100, 10, volume_metadata=_VOLUME, bar_volume=100,
            )
            queue.put((action, "ok", result))
    except Exception as exc:
        queue.put((action, "error", type(exc).__name__, str(exc)))


def _apply_duplicate_fill_process(db_path, order_id, action, bar_at, barrier, queue):
    from stock_analysis import store as child_store
    from infrastructure.repositories.fusion_paper_ledger import FusionPaperLedgerRepository
    child_store.DB_PATH = db_path
    repo = FusionPaperLedgerRepository()
    try:
        barrier.wait(timeout=15)
        if action == "BUY":
            result = repo.apply_paper_fill(
                order_id, bar_at, 100, 10, fee=1,
                volume_metadata=_VOLUME, bar_volume=100,
            )
        else:
            result = repo.apply_paper_exit_fill(
                order_id, bar_at, 105, 10, fee=0.5,
                volume_metadata=_VOLUME, bar_volume=100,
            )
        queue.put(("ok", bool(result.get("idempotent_replay")), result.get("fill_id")))
    except Exception as exc:
        queue.put(("error", type(exc).__name__, str(exc)))


def _read_paper_trace_process(db_path, order_id, queue):
    from stock_analysis import store as child_store
    from infrastructure.repositories.fusion_paper_ledger import FusionPaperLedgerRepository
    child_store.DB_PATH = db_path
    try:
        trace = FusionPaperLedgerRepository().get_paper_order_trace(order_id)
        queue.put(("ok", trace))
    except Exception as exc:
        queue.put(("error", type(exc).__name__, str(exc)))


def test_multiprocess_fill_cancel_race_keeps_order_and_fill_ledger_consistent(monkeypatch, tmp_path):
    db_path = str(tmp_path / "process-race.sqlite")
    monkeypatch.setattr(store, "DB_PATH", db_path)
    monkeypatch.setattr(store, "validate_minute_volume_metadata",
                        lambda metadata, period: {"trusted": True, "reason": ""})
    repo = FusionPaperLedgerRepository()
    repo.ensure_schema()
    now = datetime.now(timezone.utc).replace(microsecond=0)
    order, signal, _ = _approved_order(
        repo, strategy="process-race", quantity=20,
        signal=now - timedelta(minutes=2), expiry=now + timedelta(minutes=10),
    )
    context = multiprocessing.get_context("spawn")
    barrier = context.Barrier(2)
    queue = context.Queue()
    workers = [
        context.Process(target=_cancel_or_fill_process, args=(
            db_path, order["order_id"], action, barrier, queue,
            (signal + timedelta(minutes=1)).isoformat(),
        ))
        for action in ("cancel", "fill")
    ]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(30)
        assert worker.exitcode == 0
    outcomes = [queue.get(timeout=5) for _ in workers]
    check = sqlite3.connect(db_path)
    state = check.execute(
        "SELECT status,requested_quantity,filled_quantity FROM fusion_paper_order WHERE order_id=?",
        (order["order_id"],),
    ).fetchone()
    fill_total, fill_count = check.execute(
        "SELECT COALESCE(SUM(quantity),0),COUNT(*) FROM fusion_paper_fill WHERE order_id=?",
        (order["order_id"],),
    ).fetchone()
    assert state[0] == "cancelled"
    assert state[2] == fill_total
    assert fill_total in (0, 10)
    assert fill_count in (0, 1)
    assert any(item[0] == "cancel" and item[1] == "ok" for item in outcomes)
    check.close()


def test_v1_paper_ledger_recovers_partial_fill_and_lifecycle_after_connection_restart(monkeypatch, tmp_path):
    db_path = str(tmp_path / "restart-recovery.sqlite")
    monkeypatch.setattr(store, "DB_PATH", db_path)
    monkeypatch.setattr(store, "validate_minute_volume_metadata",
                        lambda metadata, period: {"trusted": True, "reason": ""})
    repo = FusionPaperLedgerRepository()
    repo.ensure_schema()
    order, signal, _ = _approved_order(
        repo, strategy="restart-case", quantity=20,
        signal=datetime.now(timezone.utc) - timedelta(minutes=2),
    )
    fill = repo.apply_paper_fill(
        order["order_id"], (signal + timedelta(minutes=1)).isoformat(),
        100, 10, fee=1, volume_metadata=_VOLUME, bar_volume=100,
    )
    assert fill["status"] == "pending"

    current = getattr(store._local, "conn", None)
    if current is not None:
        current.close()
    for attribute in ("conn", "database_path"):
        if hasattr(store._local, attribute):
            delattr(store._local, attribute)

    recovered = FusionPaperLedgerRepository()
    trace = recovered.get_paper_order_trace(order["order_id"])
    assert trace["audit_complete"] is True
    assert trace["order"]["filled_quantity"] == 10
    assert trace["order"]["status"] == "pending"
    assert trace["fills"][0]["fill_id"] == fill["fill_id"]
    assert trace["position"]["quantity"] == 10
    assert [event["event_type"] for event in trace["lifecycle_events"]] == [
        "created", "partial_fill",
    ]


def test_concurrent_partial_exit_fills_reallocate_cost_from_locked_position(monkeypatch, tmp_path):
    db_path = str(tmp_path / "concurrent-exits.sqlite")
    thread_local = threading.local()
    barrier = threading.Barrier(2)
    earlier_committed = threading.Event()

    def connect():
        if not hasattr(thread_local, "connection"):
            raw = sqlite3.connect(db_path, timeout=20)
            raw.row_factory = sqlite3.Row
            thread_local.connection = raw
            thread_local.proxy = _BarrierConnection(
                raw, barrier, earlier_committed,
                threading.current_thread().name.endswith("later"),
            )
        return thread_local.proxy

    monkeypatch.setattr(store, "DB_PATH", db_path)
    monkeypatch.setattr(store, "validate_minute_volume_metadata",
                        lambda metadata, period: {"trusted": True, "reason": ""})
    repo = FusionPaperLedgerRepository()
    repo.ensure_schema()
    now = datetime.now(timezone.utc).replace(microsecond=0)
    buy, signal, expiry = _approved_order(
        repo, strategy="concurrent-exit-case", quantity=20,
        signal=now - timedelta(minutes=10), expiry=now + timedelta(hours=1),
    )
    entry = repo.apply_paper_fill(
        buy["order_id"], (signal + timedelta(minutes=1)).isoformat(),
        100, 20, fee=2, volume_metadata=_VOLUME, bar_volume=100,
    )
    exit_order = repo.enqueue_paper_exit_order(
        entry["position_id"], (signal + timedelta(minutes=2)).isoformat(),
        expiry.isoformat(), 20, "concurrent-partial-exit",
    )
    monkeypatch.setattr(store, "connect", connect)

    def apply(bar_offset):
        threading.current_thread().name = (
            "exit-earlier" if bar_offset == 3 else "exit-later"
        )
        stamp = signal + timedelta(minutes=bar_offset)
        return repo.apply_paper_exit_fill(
            exit_order["order_id"], stamp.isoformat(), 105, 10, fee=0.5,
            volume_metadata=_VOLUME, bar_volume=100,
        )

    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="exit") as pool:
        earlier = pool.submit(apply, 3)
        later = pool.submit(apply, 4)
        results = [earlier.result(timeout=20), later.result(timeout=20)]

    order = repo.get_paper_order_trace(exit_order["order_id"])["order"]
    conn = sqlite3.connect(db_path)
    position = conn.execute(
        "SELECT quantity,exit_quantity,realized_pnl,status FROM fusion_paper_position WHERE position_id=?",
        (entry["position_id"],),
    ).fetchone()
    fill_total, fill_count = conn.execute(
        "SELECT COALESCE(SUM(quantity),0),COUNT(*) FROM fusion_paper_fill WHERE order_id=?",
        (exit_order["order_id"],),
    ).fetchone()
    assert order["filled_quantity"] == 20
    assert order["status"] == "filled"
    assert position[0] == 0
    assert position[1] == 20
    assert position[3] == "closed"
    assert fill_total == 20
    assert fill_count == 2
    assert position[2] == pytest.approx(sum(item["realized_pnl"] for item in results))
    conn.close()


def test_degradation_alert_batch_is_atomic_and_idempotent(monkeypatch):
    repo, conn = _install_memory_db(monkeypatch)
    values = (
        "alert-1", "strategy-alert", 1, "bull", "baseline", "123001",
        "2026-12-01", "2026-12-15", 20, "win_rate", 0.2, 0.8,
        0.05, 0.4, "regression", "2026-12-15T10:00:00+00:00",
    )
    duplicate = ("alert-2",) + values[1:]
    assert repo.insert_paper_degradation_alerts([values, duplicate]) == [True, False]
    assert conn.execute(
        "SELECT COUNT(*) FROM fusion_paper_degradation_alert WHERE strategy_id='strategy-alert'"
    ).fetchone()[0] == 1

def test_repository_instance_uses_injected_v1_connection_without_touching_default_store(monkeypatch):
    default_connection = sqlite3.connect(":memory:", check_same_thread=False)
    injected_connection = sqlite3.connect(":memory:", check_same_thread=False)
    default_connection.row_factory = sqlite3.Row
    injected_connection.row_factory = sqlite3.Row
    monkeypatch.setattr(store, "connect", lambda: default_connection)

    repo = FusionPaperLedgerRepository(
        connection_factory=lambda: injected_connection
    )
    repo.ensure_schema()
    injected_connection.execute(
        """INSERT INTO fusion_manual_account
           (account_id,account_name,initial_cash,available_cash,frozen_cash,
            realized_pnl,status,created_at,updated_at)
           VALUES ('injected-only','injected-only',1000,1000,0,0,'active','now','now')"""
    )
    injected_connection.commit()

    assert injected_connection.execute(
        "SELECT account_id FROM fusion_manual_account"
    ).fetchone()[0] == "injected-only"
    with pytest.raises(sqlite3.OperationalError, match="no such table"):
        default_connection.execute("SELECT account_id FROM fusion_manual_account").fetchone()

    default_connection.close()
    injected_connection.close()

def test_duplicate_buy_fill_retry_does_not_mutate_ledger(monkeypatch):
    repo, conn = _install_memory_db(monkeypatch)
    order, signal, _ = _approved_order(repo, strategy="duplicate-buy", quantity=20)
    bar_at = (signal + timedelta(minutes=1)).isoformat()
    first = repo.apply_paper_fill(
        order["order_id"], bar_at, 100, 10, fee=1,
        volume_metadata=_VOLUME, bar_volume=100,
    )
    before_events = conn.execute(
        "SELECT COUNT(*) FROM fusion_paper_order_event WHERE order_id=?",
        (order["order_id"],),
    ).fetchone()[0]

    replay = repo.apply_paper_fill(
        order["order_id"], bar_at, 100, 10, fee=1,
        volume_metadata=_VOLUME, bar_volume=100,
    )
    assert replay["idempotent_replay"] is True
    assert replay["fill_id"] == first["fill_id"]
    assert {k:v for k,v in replay.items() if k != "idempotent_replay"} == first

    trace = repo.get_paper_order_trace(order["order_id"])
    assert first["filled_quantity"] == 10
    assert trace["order"]["filled_quantity"] == 10
    assert len(trace["fills"]) == 1
    assert trace["position"]["quantity"] == 10
    assert len(trace["lifecycle_events"]) == before_events


def test_duplicate_sell_fill_retry_does_not_double_realized_pnl(monkeypatch):
    repo, conn = _install_memory_db(monkeypatch)
    buy, signal, expiry = _approved_order(
        repo, strategy="duplicate-sell", quantity=20,
    )
    entry = repo.apply_paper_fill(
        buy["order_id"], (signal + timedelta(minutes=1)).isoformat(),
        100, 20, fee=2, volume_metadata=_VOLUME, bar_volume=100,
    )
    sell = repo.enqueue_paper_exit_order(
        entry["position_id"], (signal + timedelta(minutes=2)).isoformat(),
        expiry.isoformat(), 20, "duplicate-sell-retry",
    )
    bar_at = (signal + timedelta(minutes=3)).isoformat()
    first = repo.apply_paper_exit_fill(
        sell["order_id"], bar_at, 105, 10, fee=0.5,
        volume_metadata=_VOLUME, bar_volume=100,
    )
    before = conn.execute(
        "SELECT quantity,entry_fee,exit_quantity,realized_pnl FROM fusion_paper_position WHERE position_id=?",
        (entry["position_id"],),
    ).fetchone()
    replay = repo.apply_paper_exit_fill(
        sell["order_id"], bar_at, 105, 10, fee=0.5,
        volume_metadata=_VOLUME, bar_volume=100,
    )
    assert replay["idempotent_replay"] is True
    assert replay["fill_id"] == first["fill_id"]
    assert {k:v for k,v in replay.items() if k != "idempotent_replay"} == first
    after = conn.execute(
        "SELECT quantity,entry_fee,exit_quantity,realized_pnl FROM fusion_paper_position WHERE position_id=?",
        (entry["position_id"],),
    ).fetchone()
    assert tuple(after) == tuple(before)
    assert conn.execute(
        "SELECT COUNT(*) FROM fusion_paper_fill WHERE order_id=?",
        (sell["order_id"],),
    ).fetchone()[0] == 1
    assert repo.get_paper_order_trace(sell["order_id"])["order"]["filled_quantity"] == 10
    assert first["realized_pnl"] == pytest.approx(48.5)


def test_multiprocess_duplicate_buy_sell_fills_replay_and_recover_after_restart(monkeypatch, tmp_path):
    db_path = str(tmp_path / "multiprocess-idempotent-replay.sqlite")
    monkeypatch.setattr(store, "DB_PATH", db_path)
    monkeypatch.setattr(store, "validate_minute_volume_metadata",
                        lambda metadata, period: {"trusted": True, "reason": ""})
    repo = FusionPaperLedgerRepository()
    repo.ensure_schema()
    buy, signal, expiry = _approved_order(
        repo, strategy="multiprocess-replay", quantity=20,
        signal=datetime.now(timezone.utc) - timedelta(minutes=5),
        expiry=datetime.now(timezone.utc) + timedelta(hours=1),
    )
    buy_bar = (signal + timedelta(minutes=1)).isoformat()

    def race_duplicate(action, order_id, bar_at):
        context = multiprocessing.get_context("spawn")
        barrier = context.Barrier(2)
        queue = context.Queue()
        workers = [
            context.Process(
                target=_apply_duplicate_fill_process,
                args=(db_path, order_id, action, bar_at, barrier, queue),
            )
            for _ in range(2)
        ]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(30)
            assert not worker.is_alive(), "duplicate fill process timed out"
            assert worker.exitcode == 0
        outcomes = [queue.get(timeout=5) for _ in workers]
        assert all(item[0] == "ok" for item in outcomes), outcomes
        assert sorted(item[1] for item in outcomes) == [False, True]
        assert len({item[2] for item in outcomes}) == 1

    race_duplicate("BUY", buy["order_id"], buy_bar)
    repo.apply_paper_fill(
        buy["order_id"], (signal + timedelta(minutes=2)).isoformat(),
        100, 10, fee=1, volume_metadata=_VOLUME, bar_volume=100,
    )
    buy_trace = repo.get_paper_order_trace(buy["order_id"])
    assert buy_trace["order"]["filled_quantity"] == 20
    assert len(buy_trace["fills"]) == 2
    assert [e["event_type"] for e in buy_trace["lifecycle_events"]] == [
        "created", "partial_fill", "filled",
    ]

    sell = repo.enqueue_paper_exit_order(
        buy_trace["position"]["position_id"],
        (signal + timedelta(minutes=2)).isoformat(), expiry.isoformat(),
        20, "multiprocess-duplicate-sell",
    )
    sell_bar = (signal + timedelta(minutes=3)).isoformat()
    race_duplicate("SELL", sell["order_id"], sell_bar)

    recovered_context = multiprocessing.get_context("spawn")
    recovered_queue = recovered_context.Queue()
    reader = recovered_context.Process(
        target=_read_paper_trace_process,
        args=(db_path, sell["order_id"], recovered_queue),
    )
    reader.start()
    reader.join(30)
    assert not reader.is_alive(), "restart recovery reader timed out"
    assert reader.exitcode == 0
    recovered = recovered_queue.get(timeout=5)
    assert recovered[0] == "ok", recovered
    trace = recovered[1]
    assert trace["audit_complete"] is True
    assert trace["order"]["filled_quantity"] == 10
    assert trace["order"]["status"] == "pending"
    assert len(trace["fills"]) == 1
    assert trace["position"]["quantity"] == 10
    assert trace["position"]["status"] == "open"
    assert trace["position"]["exit_quantity"] == 10
    assert trace["position"]["realized_pnl"] == pytest.approx(48.5)
    assert [event["event_type"] for event in trace["lifecycle_events"]] == [
        "created", "partial_fill",
    ]


def test_v1_paper_ledger_recovers_partial_sell_fill_after_connection_restart(monkeypatch, tmp_path):
    db_path = str(tmp_path / "restart-partial-sell.sqlite")
    monkeypatch.setattr(store, "DB_PATH", db_path)
    monkeypatch.setattr(store, "validate_minute_volume_metadata",
                        lambda metadata, period: {"trusted": True, "reason": ""})
    repo = FusionPaperLedgerRepository()
    repo.ensure_schema()
    now = datetime.now(timezone.utc).replace(microsecond=0)
    buy, signal, expiry = _approved_order(
        repo, strategy="restart-sell-case", quantity=20,
        signal=now - timedelta(minutes=10), expiry=now + timedelta(hours=1),
    )
    entry = repo.apply_paper_fill(
        buy["order_id"], (signal + timedelta(minutes=1)).isoformat(),
        100, 20, fee=2, volume_metadata=_VOLUME, bar_volume=100,
    )
    sell = repo.enqueue_paper_exit_order(
        entry["position_id"], (signal + timedelta(minutes=2)).isoformat(),
        expiry.isoformat(), 20, "restart-partial-sell",
    )
    fill_at = (signal + timedelta(minutes=3)).isoformat()
    fill = repo.apply_paper_exit_fill(
        sell["order_id"], fill_at, 105, 10, fee=0.5,
        volume_metadata=_VOLUME, bar_volume=100,
    )
    assert fill["position_status"] == "open"

    current = getattr(store._local, "conn", None)
    if current is not None:
        current.close()
    for attribute in ("conn", "database_path"):
        if hasattr(store._local, attribute):
            delattr(store._local, attribute)

    recovered = FusionPaperLedgerRepository()
    trace = recovered.get_paper_order_trace(sell["order_id"])
    assert trace["audit_complete"] is True
    assert trace["order"]["filled_quantity"] == 10
    assert trace["order"]["status"] == "pending"
    assert trace["fills"][0]["fill_id"] == fill["fill_id"]
    assert trace["position"]["quantity"] == 10
    assert trace["position"]["exit_quantity"] == 10
    assert trace["position"]["realized_pnl"] == pytest.approx(48.5)
    assert [event["event_type"] for event in trace["lifecycle_events"]] == [
        "created", "partial_fill",
    ]



def test_duplicate_fill_key_with_different_economic_inputs_is_rejected(monkeypatch):
    repo, conn = _install_memory_db(monkeypatch)
    order, signal, _ = _approved_order(repo, strategy="duplicate-conflict", quantity=20)
    bar_at = (signal + timedelta(minutes=1)).isoformat()
    first = repo.apply_paper_fill(
        order["order_id"], bar_at, 100, 10, fee=1,
        volume_metadata=_VOLUME, bar_volume=100,
    )
    with pytest.raises(ValueError, match="不同成交参数"):
        repo.apply_paper_fill(
            order["order_id"], bar_at, 101, 10, fee=1,
            volume_metadata=_VOLUME, bar_volume=100,
        )
    assert conn.execute(
        "SELECT COUNT(*) FROM fusion_paper_fill WHERE order_id=?", (order["order_id"],)
    ).fetchone()[0] == 1
    assert repo.get_paper_order_trace(order["order_id"])["fills"][0]["fill_id"] == first["fill_id"]
