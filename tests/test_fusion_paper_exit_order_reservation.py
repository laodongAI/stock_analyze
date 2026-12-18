from __future__ import annotations

import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest

from infrastructure.repositories.fusion_paper_ledger import FusionPaperLedgerRepository
from stock_analysis import store


_VOLUME = {"source": "eastmoney_push2his", "unit": "手", "mode": "per_bar", "period": "1"}


class _ReservationConnection:
    def __init__(self, connection, barrier, first_committed, is_later):
        self.connection = connection
        self.barrier = barrier
        self.first_committed = first_committed
        self.is_later = is_later

    def execute(self, sql, *args):
        if sql.strip().upper() == "BEGIN IMMEDIATE":
            self.barrier.wait(timeout=10)
            if self.is_later:
                self.first_committed.wait(timeout=10)
        return self.connection.execute(sql, *args)

    def __getattr__(self, name):
        return getattr(self.connection, name)


def test_concurrent_exit_order_creation_cannot_over_reserve_position(monkeypatch, tmp_path):
    db_path = str(tmp_path / "exit-reservation-race.sqlite")
    monkeypatch.setattr(store, "DB_PATH", db_path)
    monkeypatch.setattr(
        store, "validate_minute_volume_metadata",
        lambda metadata, period: {"trusted": True, "reason": ""},
    )
    repo = FusionPaperLedgerRepository()
    repo.ensure_schema()

    now = datetime.now(timezone.utc).replace(microsecond=0)
    signal = now - timedelta(minutes=10)
    expiry = now + timedelta(hours=1)
    repo.approve_live_variant(
        "exit-reservation-race", 1, "bull", "baseline", "balanced",
        {"test": True}, True, force=True,
    )
    buy = repo.enqueue_paper_order(
        "exit-reservation-race", 1, "123001", "bull", "baseline",
        signal.isoformat(), expiry.isoformat(), 20,
    )
    entry = repo.apply_paper_fill(
        buy["order_id"], (signal + timedelta(minutes=1)).isoformat(),
        100, 20, fee=2, volume_metadata=_VOLUME, bar_volume=100,
    )
    position_id = entry["position_id"]

    thread_local = threading.local()
    barrier = threading.Barrier(2)
    first_committed = threading.Event()
    opened = []
    opened_lock = threading.Lock()

    def connect():
        if not hasattr(thread_local, "connection"):
            raw = sqlite3.connect(db_path, timeout=20, check_same_thread=False)
            raw.row_factory = sqlite3.Row
            raw.execute("PRAGMA busy_timeout=20000")
            is_later = threading.current_thread().name.endswith("later")
            proxy = _ReservationConnection(raw, barrier, first_committed, is_later)
            thread_local.connection = raw
            thread_local.proxy = proxy
            with opened_lock:
                opened.append(raw)
        return thread_local.proxy

    # Signal the waiting writer only after the first writer has committed.
    original_connect = connect

    class CommitSignalConnection(_ReservationConnection):
        def commit(self):
            result = self.connection.commit()
            if not self.is_later:
                first_committed.set()
            return result

    def connected():
        proxy = original_connect()
        if not isinstance(proxy, CommitSignalConnection):
            wrapped = CommitSignalConnection(
                proxy.connection, barrier, first_committed, proxy.is_later,
            )
            thread_local.proxy = wrapped
            return wrapped
        return proxy

    monkeypatch.setattr(store, "connect", connected)

    def reserve(offset: int):
        threading.current_thread().name = "reserve-earlier" if offset == 2 else "reserve-later"
        return repo.enqueue_paper_exit_order(
            position_id,
            (signal + timedelta(minutes=offset)).isoformat(),
            expiry.isoformat(),
            20,
            f"concurrent-exit-{offset}",
        )

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(reserve, 2)
            second = pool.submit(reserve, 3)
            outcomes = []
            for future in (first, second):
                try:
                    outcomes.append(("ok", future.result(timeout=20)))
                except ValueError as exc:
                    outcomes.append(("rejected", str(exc)))

        assert sum(item[0] == "ok" for item in outcomes) == 1
        with sqlite3.connect(db_path) as check:
            orders = check.execute(
                """SELECT requested_quantity,filled_quantity,status
                   FROM fusion_paper_order
                   WHERE position_id=? AND side='SELL' AND status='pending'""",
                (position_id,),
            ).fetchall()
            reserved = check.execute(
                """SELECT COALESCE(SUM(requested_quantity-filled_quantity),0)
                   FROM fusion_paper_order
                   WHERE position_id=? AND side='SELL' AND status='pending'""",
                (position_id,),
            ).fetchone()[0]
            assert len(orders) == 1
            assert reserved == 20
            assert reserved <= 20
    finally:
        for connection in opened:
            connection.close()


def test_fusion_paper_order_creation_rolls_back_when_lifecycle_event_fails(monkeypatch):
    from infrastructure.repositories import fusion_paper_ledger as ledger_module

    connection = sqlite3.connect(":memory:", check_same_thread=False)
    connection.row_factory = sqlite3.Row
    monkeypatch.setattr(store, "connect", lambda: connection)
    repo = FusionPaperLedgerRepository()
    repo.ensure_schema()
    repo.approve_live_variant(
        "enqueue-rollback", 1, "bull", "baseline", "balanced",
        {"test": True}, True, force=True,
    )

    def fail_event(*args, **kwargs):
        raise RuntimeError("forced lifecycle event failure")

    monkeypatch.setattr(ledger_module, "_record_paper_order_event", fail_event)
    now = datetime.now(timezone.utc)
    with pytest.raises(RuntimeError, match="forced lifecycle event failure"):
        repo.enqueue_paper_order(
            "enqueue-rollback", 1, "123001", "bull", "baseline",
            (now - timedelta(minutes=1)).isoformat(),
            (now + timedelta(hours=1)).isoformat(),
            10,
        )

    assert connection.execute(
        "SELECT COUNT(*) FROM fusion_paper_order WHERE strategy_id='enqueue-rollback'"
    ).fetchone()[0] == 0
    assert connection.in_transaction is False
    connection.close()
