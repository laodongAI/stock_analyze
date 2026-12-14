from __future__ import annotations

import multiprocessing
import json
import sqlite3
import threading

import pytest

from stock_analysis import store, strategy_run_ledger
from stock_analysis.strategy_run_ledger_audit import audit_run


def _balanced_fixture():
    db = sqlite3.connect(":memory:")
    db.executescript(strategy_run_ledger.SCHEMA)
    db.execute(
        """INSERT INTO strategy_run_ledger_account
           (run_id,initial_cash,available_cash,frozen_cash,realized_pnl,peak_equity,
            max_drawdown_pct,updated_at)
           VALUES('audit-run',100000,94388,0,394,100000,8,'now')"""
    )
    db.executemany(
        """INSERT INTO strategy_run_ledger_order
           (run_id,order_id,code,side,status,quantity,filled,signal_at,updated_at,payload_json)
           VALUES('audit-run',?,'110001',?,?,?,?,'now','now','{}')""",
        [
            ("buy-order", "BUY", "filled", 100, 100),
            ("sell-order", "SELL", "partially_filled", 100, 40),
        ],
    )
    db.executemany(
        """INSERT INTO strategy_run_ledger_fill
           (run_id,fill_id,order_id,code,side,bar_end,price,quantity,fee,occurred_at,payload_json)
           VALUES('audit-run',? ,?,'110001',?,'now',?,?,?,'now',?)""",
        [
            ("buy-fill", "buy-order", "BUY", 100, 100, 10, '{"fill_id":"buy-fill"}'),
            ("sell-fill", "sell-order", "SELL", 110, 40, 2, '{"fill_id":"sell-fill"}'),
        ],
    )
    db.execute(
        """INSERT INTO strategy_run_ledger_position
           (run_id,code,trade_id,quantity,avg_price,amount,entry_fee,status,
            opened_at,updated_at,payload_json)
           VALUES('audit-run','110001','trade-1',60,100,6000,6,'open','now','now','{}')"""
    )
    db.executemany(
        """INSERT INTO strategy_run_ledger_event
           (event_id,run_id,occurred_at,event_type,code,payload_json)
           VALUES(?, 'audit-run','now','FILL_APPLIED','110001',?)""",
        [("event-buy", '{"fill_id":"buy-fill"}'), ("event-sell", '{"fill_id":"sell-fill"}')],
    )
    return db


def test_full_ledger_audit_reconciles_cash_position_cost_fees_and_realized_pnl():
    db = _balanced_fixture()
    result = audit_run(db, "audit-run")
    assert result["ready"] is True
    assert result["fill_count"] == 2
    assert result["expected_cash"] == 94388
    assert result["expected_realized_pnl"] == 394
    db.close()


def test_full_ledger_audit_detects_realized_pnl_and_cost_basis_drift():
    db = _balanced_fixture()
    db.execute(
        "UPDATE strategy_run_ledger_account SET realized_pnl=393 WHERE run_id='audit-run'"
    )
    db.execute(
        "UPDATE strategy_run_ledger_position SET amount=5900 WHERE run_id='audit-run'"
    )
    result = audit_run(db, "audit-run")
    assert result["ready"] is False
    assert any("已实现盈亏不平" in item for item in result["blockers"])
    assert any("amount" in item for item in result["blockers"])
    db.close()


def test_full_ledger_audit_detects_missing_fill_event():
    db = _balanced_fixture()
    db.execute("DELETE FROM strategy_run_ledger_event WHERE event_id='event-buy'")
    result = audit_run(db, "audit-run")
    assert result["ready"] is False
    assert any("FILL_APPLIED事件" in item for item in result["blockers"])
    db.close()


def _race_worker(db_path, action, result_queue):
    from stock_analysis import store as child_store
    from stock_analysis import strategy_run_execution as child_execution
    from stock_analysis import strategy_run_ledger as child_ledger

    child_store.DB_PATH = db_path
    child_store._local = threading.local()
    try:
        if action == "fill":
            result = child_ledger.record_fill("race-run", {
                "fill_id": "race-fill", "order_id": "race-sell",
                "code": "110001", "side": "SELL", "quantity": 100,
                "price": 110, "fee": 2, "bar_end": "2026-12-08 10:15:00",
            })
            result_queue.put(("fill", result.get("applied", False), ""))
        elif action == "expire":
            from types import SimpleNamespace
            from datetime import datetime
            from zoneinfo import ZoneInfo
            compiled = SimpleNamespace(
                strategy_set=SimpleNamespace(account=SimpleNamespace(order_valid_minutes=10))
            )
            child_execution._compiled = lambda _run: ({"state": "prepared"}, compiled)
            child_execution._risk_policy = lambda *_args: {}
            result = child_execution.process_pending_orders(
                "race-run", now=datetime(2026, 12, 9, 10, 30, tzinfo=ZoneInfo("Asia/Shanghai"))
            )
            # A terminal order is intentionally omitted from the executor's
            # active-order outcomes. Read persisted state instead of treating
            # an empty outcomes list as a worker failure.
            statuses = {item.get("status") for item in result.get("outcomes", [])}
            if "expired" in statuses:
                applied = True
            elif "cancelled" in statuses:
                applied = False
            else:
                with child_store.connect() as db:
                    row = db.execute(
                        "SELECT status FROM strategy_run_ledger_order "
                        "WHERE run_id=? AND order_id=?",
                        ("race-run", "race-sell"),
                    ).fetchone()
                applied = bool(row and row[0] == "expired")
                if not row or row[0] not in {"expired", "cancelled", "filled"}:
                    raise AssertionError(f"unexpected expiry observation: {statuses}, {row}")
            result_queue.put(("expire", applied, ""))
        else:
            result = child_execution.cancel_order("race-run", "race-sell", "same-intent")
            result_queue.put(("cancel", result.get("status") == "cancelled", ""))
    except Exception as exc:
        result_queue.put((action, False, type(exc).__name__))


@pytest.mark.parametrize("iteration", range(5))
def test_multiprocess_fill_cancel_race_keeps_one_terminal_outcome_and_balanced_ledger(tmp_path, monkeypatch, iteration):
    db_path = str(tmp_path / f"fill-cancel-race-{iteration}.sqlite")
    monkeypatch.setattr(store, "DB_PATH", db_path)
    monkeypatch.setattr(store, "_local", threading.local())
    strategy_run_ledger.ensure_schema()
    strategy_run_ledger.initialize_account("race-run", 100000, 8)
    with store.connect() as db:
        db.execute(
            "UPDATE strategy_run_ledger_account SET available_cash=90000 WHERE run_id='race-run'"
        )
        db.execute(
            """INSERT INTO strategy_run_ledger_order
               (run_id,order_id,code,side,status,quantity,filled,signal_at,updated_at,payload_json)
               VALUES('race-run','race-buy','110001','BUY','filled',100,100,'t0','t0','{}')"""
        )
        db.execute(
            """INSERT INTO strategy_run_ledger_fill
               (run_id,fill_id,order_id,code,side,bar_end,price,quantity,fee,occurred_at,payload_json)
               VALUES('race-run','seed-buy','race-buy','110001','BUY','t1',100,100,0,'t1','{}')"""
        )
        db.execute(
            """INSERT INTO strategy_run_ledger_event
               (event_id,run_id,occurred_at,event_type,code,payload_json)
               VALUES('seed-event','race-run','t1','FILL_APPLIED','110001','{\"fill_id\":\"seed-buy\"}')"""
        )
        db.execute(
            """INSERT INTO strategy_run_ledger_position
               (run_id,code,trade_id,quantity,avg_price,amount,entry_fee,status,
                opened_at,updated_at,payload_json)
               VALUES('race-run','110001','trade-1',100,100,10000,0,'open','t1','t1','{}')"""
        )
        db.execute(
            """INSERT INTO strategy_run_ledger_order
               (run_id,order_id,code,side,status,quantity,filled,signal_at,updated_at,payload_json)
               VALUES('race-run','race-sell','110001','SELL','pending',100,0,'t2','t2','{}')"""
        )
        db.commit()

    ctx = multiprocessing.get_context("spawn")
    queue = ctx.Queue()
    actions = ["fill"] * 4 + ["cancel"] * 4
    workers = [ctx.Process(target=_race_worker, args=(db_path, action, queue))
               for action in actions]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(30)
        assert not worker.is_alive(), "race worker timed out"
        assert worker.exitcode == 0
    outcomes = [queue.get(timeout=5) for _ in workers]

    with sqlite3.connect(db_path) as db:
        status, filled = db.execute(
            "SELECT status,filled FROM strategy_run_ledger_order "
            "WHERE run_id='race-run' AND order_id='race-sell'"
        ).fetchone()
        assert status in ("filled", "cancelled")
        assert (status == "filled" and filled == 100) or (status == "cancelled" and filled == 0)
        assert db.execute(
            "SELECT COUNT(*) FROM strategy_run_ledger_fill "
            "WHERE run_id='race-run' AND side='SELL'"
        ).fetchone()[0] == (1 if status == "filled" else 0)
    fill_winners = sum(1 for item in outcomes if item[0] == "fill" and item[1])
    cancel_winners = sum(1 for item in outcomes if item[0] == "cancel" and item[1])
    assert (
        (fill_winners == 1 and cancel_winners == 0)
        or (fill_winners == 0 and cancel_winners >= 1)
    ), outcomes

    # Reopen through the canonical audit path; the winner's state must reconcile.
    with store.connect() as db:
        report = audit_run(db, "race-run")
    assert report["ready"] is True, report["blockers"]


def _committed_fill_then_exit(db_path):
    import os
    from stock_analysis import store as child_store
    from stock_analysis import strategy_run_ledger as child_ledger
    child_store.DB_PATH = db_path
    child_store._local = threading.local()
    child_ledger.record_fill("after-commit-run", {
        "fill_id": "after-commit-fill", "order_id": "after-commit-sell",
        "code": "110001", "side": "SELL", "quantity": 100,
        "price": 110, "fee": 2, "bar_end": "2026-12-08 10:15:00",
    })
    # The ledger function has returned only after SQLite COMMIT completed.
    os._exit(74)


def test_process_death_immediately_after_fill_commit_preserves_complete_ledger(tmp_path, monkeypatch):
    db_path = str(tmp_path / "after-commit.sqlite")
    monkeypatch.setattr(store, "DB_PATH", db_path)
    monkeypatch.setattr(store, "_local", threading.local())
    strategy_run_ledger.ensure_schema()
    strategy_run_ledger.initialize_account("after-commit-run", 100000, 8)
    with store.connect() as db:
        db.execute(
            "UPDATE strategy_run_ledger_account SET available_cash=90000 WHERE run_id='after-commit-run'"
        )
        db.execute(
            """INSERT INTO strategy_run_ledger_order
               (run_id,order_id,code,side,status,quantity,filled,signal_at,updated_at,payload_json)
               VALUES('after-commit-run','after-commit-buy','110001','BUY','filled',100,100,'t0','t0','{}')"""
        )
        db.execute(
            """INSERT INTO strategy_run_ledger_fill
               (run_id,fill_id,order_id,code,side,bar_end,price,quantity,fee,occurred_at,payload_json)
               VALUES('after-commit-run','after-commit-buy-fill','after-commit-buy','110001',
                      'BUY','t1',100,100,0,'t1','{"fill_id":"after-commit-buy-fill"}')"""
        )
        db.execute(
            """INSERT INTO strategy_run_ledger_event
               (event_id,run_id,occurred_at,event_type,code,payload_json)
               VALUES('after-commit-buy-event','after-commit-run','t1','FILL_APPLIED','110001',
                      '{"fill_id":"after-commit-buy-fill"}')"""
        )
        db.execute(
            """INSERT INTO strategy_run_ledger_position
               (run_id,code,trade_id,quantity,avg_price,amount,entry_fee,status,
                opened_at,updated_at,payload_json)
               VALUES('after-commit-run','110001','after-commit-trade',100,100,10000,0,
                      'open','t1','t1','{}')"""
        )
        db.execute(
            """INSERT INTO strategy_run_ledger_order
               (run_id,order_id,code,side,status,quantity,filled,signal_at,updated_at,payload_json)
               VALUES('after-commit-run','after-commit-sell','110001','SELL','pending',100,0,'t2','t2','{}')"""
        )
        db.commit()

    ctx = multiprocessing.get_context("spawn")
    process = ctx.Process(target=_committed_fill_then_exit, args=(db_path,))
    process.start()
    process.join(30)
    assert not process.is_alive(), "post-commit crash worker timed out"
    assert process.exitcode == 74
    with sqlite3.connect(db_path) as db:
        assert db.execute(
            "SELECT status,filled FROM strategy_run_ledger_order "
            "WHERE run_id='after-commit-run' AND order_id='after-commit-sell'"
        ).fetchone() == ("filled", 100)
        assert db.execute(
            "SELECT quantity,status FROM strategy_run_ledger_position "
            "WHERE run_id='after-commit-run' AND code='110001'"
        ).fetchone() == (0, "closed")
        assert db.execute(
            "SELECT COUNT(*) FROM strategy_run_ledger_fill "
            "WHERE run_id='after-commit-run' AND fill_id='after-commit-fill'"
        ).fetchone()[0] == 1
        assert db.execute(
            "SELECT available_cash,frozen_cash,realized_pnl FROM strategy_run_ledger_account "
            "WHERE run_id='after-commit-run'"
        ).fetchone() == (100998.0, 0.0, 998.0)
    with store.connect() as db:
        report = audit_run(db, "after-commit-run")
    assert report["ready"] is True, report["blockers"]


def test_full_ledger_audit_detects_equity_snapshot_arithmetic_drift():
    db = _balanced_fixture()
    db.execute(
        """INSERT INTO strategy_run_ledger_equity
           (run_id,snapshot_at,cash,market_value,equity,drawdown_pct,payload_json)
           VALUES('audit-run','2026-04-01T10:00:00+00:00',94388,6000,99999,0,'{}')"""
    )
    result = audit_run(db, "audit-run")
    assert result["ready"] is False
    assert any("equity 与 cash+market_value 不平" in item for item in result["blockers"])
    db.close()


def test_full_ledger_audit_detects_fill_without_parent_order_or_position():
    db = _balanced_fixture()
    db.execute(
        """INSERT INTO strategy_run_ledger_fill
           (run_id,fill_id,order_id,code,side,bar_end,price,quantity,fee,occurred_at,payload_json)
           VALUES('audit-run','orphan-fill','missing-order','110002','BUY','t2',100,10,0,'t2',
                  '{"fill_id":"orphan-fill"}')"""
    )
    result = audit_run(db, "audit-run")
    assert result["ready"] is False
    assert any("引用不存在的委托" in item for item in result["blockers"])
    assert any("缺少持仓账本记录" in item for item in result["blockers"])
    db.close()


def test_full_ledger_audit_fails_closed_on_malformed_persisted_numeric_fields():
    db = _balanced_fixture()
    db.execute(
        "UPDATE strategy_run_ledger_order SET filled='not-a-number' "
        "WHERE run_id='audit-run' AND order_id='buy-order'"
    )
    db.execute(
        "UPDATE strategy_run_ledger_position SET avg_price='not-a-number' "
        "WHERE run_id='audit-run' AND code='110001'"
    )
    result = audit_run(db, "audit-run")
    assert result["ready"] is False
    assert any("成交数量无法核算" in item for item in result["blockers"])
    assert any("avg_price无法核算" in item for item in result["blockers"])
    db.close()


@pytest.mark.parametrize("iteration", range(5))
def test_multiprocess_cancel_expire_race_releases_reservation_once(tmp_path, monkeypatch, iteration):
    db_path = str(tmp_path / f"cancel-expire-race-{iteration}.sqlite")
    monkeypatch.setattr(store, "DB_PATH", db_path)
    monkeypatch.setattr(store, "_local", threading.local())
    strategy_run_ledger.ensure_schema()
    strategy_run_ledger.initialize_account("race-run", 100000, 8)
    with store.connect() as db:
        db.execute(
            "UPDATE strategy_run_ledger_account SET available_cash=90000,frozen_cash=10000 "
            "WHERE run_id='race-run'"
        )
        db.execute(
            """INSERT INTO strategy_run_ledger_order
               (run_id,order_id,code,side,status,quantity,filled,signal_at,updated_at,payload_json)
               VALUES('race-run','race-sell','110001','BUY','pending',100,0,
                      '2026-12-08T10:00:00+08:00','t0',
                      '{"reserved_cash":10000,"target_notional":10000}')"""
        )
        db.commit()
    ctx = multiprocessing.get_context("spawn")
    queue = ctx.Queue()
    workers = [
        ctx.Process(target=_race_worker, args=(db_path, action, queue))
        for action in ["cancel", "expire", "cancel", "expire"]
    ]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(30)
        assert not worker.is_alive(), "cancel/expire worker timed out"
        assert worker.exitcode == 0
    outcomes = [queue.get(timeout=5) for _ in workers]
    with sqlite3.connect(db_path) as db:
        status, filled = db.execute(
            "SELECT status,filled FROM strategy_run_ledger_order "
            "WHERE run_id='race-run' AND order_id='race-sell'"
        ).fetchone()
        assert status in ("cancelled", "expired")
        assert filled == 0
        event_types = [
            row[0] for row in db.execute(
                "SELECT event_type FROM strategy_run_ledger_event WHERE run_id='race-run'"
            )
        ]
        assert len(event_types) == 1
        assert event_types[0] in ("ORDER_CANCELLED", "ORDER_EXPIRED")
        account = db.execute(
            "SELECT available_cash,frozen_cash FROM strategy_run_ledger_account "
            "WHERE run_id='race-run'"
        ).fetchone()
        assert account == (100000.0, 0.0)
        payload = db.execute(
            "SELECT payload_json FROM strategy_run_ledger_order "
            "WHERE run_id='race-run' AND order_id='race-sell'"
        ).fetchone()[0]
        assert json.loads(payload)["released_cash"] == 10000.0
    # The terminal winner must agree with every worker's observed result.
    # A cancel that loses to expiry is expected to raise ValueError; expiry
    # workers that lose to cancellation must report the already-terminal state.
    assert len(outcomes) == 4, outcomes
    assert all(action in {"cancel", "expire"} for action, _, _ in outcomes), outcomes
    if status == "cancelled":
        assert all(error == "" for _, _, error in outcomes), outcomes
        assert sum(1 for action, applied, _ in outcomes if action == "cancel" and applied) >= 1
        assert all(not applied for action, applied, _ in outcomes if action == "expire"), outcomes
    else:
        assert sum(1 for action, applied, _ in outcomes if action == "expire" and applied) >= 1
        assert all(not applied for action, applied, _ in outcomes if action == "cancel"), outcomes
        assert all(
            error in ({"", "ValueError"} if action == "cancel" else {""})
            for action, _, error in outcomes
        ), outcomes
    assert event_types[0] == ("ORDER_CANCELLED" if status == "cancelled" else "ORDER_EXPIRED")
    with store.connect() as db:
        report = audit_run(db, "race-run")
    assert report["ready"] is True, report["blockers"]

@pytest.mark.parametrize("iteration", range(5))
def test_multiprocess_fill_expire_race_keeps_one_terminal_outcome_and_balanced_ledger(
    tmp_path, monkeypatch, iteration
):
    db_path = str(tmp_path / f"fill-expire-race-{iteration}.sqlite")
    monkeypatch.setattr(store, "DB_PATH", db_path)
    monkeypatch.setattr(store, "_local", threading.local())
    strategy_run_ledger.ensure_schema()
    strategy_run_ledger.initialize_account("race-run", 100000, 8)
    with store.connect() as db:
        db.execute(
            "UPDATE strategy_run_ledger_account SET available_cash=90000 WHERE run_id='race-run'"
        )
        db.execute(
            """INSERT INTO strategy_run_ledger_order
               (run_id,order_id,code,side,status,quantity,filled,signal_at,updated_at,payload_json)
               VALUES('race-run','race-buy','110001','BUY','filled',100,100,'t0','t0','{}')"""
        )
        db.execute(
            """INSERT INTO strategy_run_ledger_fill
               (run_id,fill_id,order_id,code,side,bar_end,price,quantity,fee,occurred_at,payload_json)
               VALUES('race-run','seed-buy','race-buy','110001','BUY','t1',100,100,0,'t1',
                      '{"fill_id":"seed-buy"}')"""
        )
        db.execute(
            """INSERT INTO strategy_run_ledger_event
               (event_id,run_id,occurred_at,event_type,code,payload_json)
               VALUES('seed-event','race-run','t1','FILL_APPLIED','110001',
                      '{"fill_id":"seed-buy"}')"""
        )
        db.execute(
            """INSERT INTO strategy_run_ledger_position
               (run_id,code,trade_id,quantity,avg_price,amount,entry_fee,status,
                opened_at,updated_at,payload_json)
               VALUES('race-run','110001','trade-1',100,100,10000,0,'open','t1','t1','{}')"""
        )
        db.execute(
            """INSERT INTO strategy_run_ledger_order
               (run_id,order_id,code,side,status,quantity,filled,signal_at,updated_at,payload_json)
               VALUES('race-run','race-sell','110001','SELL','pending',100,0,
                      '2026-12-08T10:00:00+08:00','t2','{}')"""
        )
        db.commit()

    ctx = multiprocessing.get_context("spawn")
    queue = ctx.Queue()
    actions = ["fill"] * 4 + ["expire"] * 4
    workers = [
        ctx.Process(target=_race_worker, args=(db_path, action, queue))
        for action in actions
    ]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(30)
        assert not worker.is_alive(), "fill/expire worker timed out"
        assert worker.exitcode == 0
    outcomes = [queue.get(timeout=5) for _ in workers]

    with sqlite3.connect(db_path) as db:
        status, filled = db.execute(
            "SELECT status,filled FROM strategy_run_ledger_order "
            "WHERE run_id='race-run' AND order_id='race-sell'"
        ).fetchone()
        assert status in {"filled", "expired"}
        assert filled == (100 if status == "filled" else 0)
        sell_fills = db.execute(
            "SELECT COUNT(*) FROM strategy_run_ledger_fill "
            "WHERE run_id='race-run' AND side='SELL'"
        ).fetchone()[0]
        assert sell_fills == (1 if status == "filled" else 0)
        terminal_events = db.execute(
            "SELECT event_type FROM strategy_run_ledger_event "
            "WHERE run_id='race-run' AND event_type IN ('FILL_APPLIED','ORDER_EXPIRED') "
            "AND (event_type='ORDER_EXPIRED' OR payload_json LIKE '%race-sell%')"
        ).fetchall()
        assert len(terminal_events) == 1

    fill_winners = sum(1 for action, applied, error in outcomes
                       if action == "fill" and applied and not error)
    fill_errors = [error for action, _applied, error in outcomes if action == "fill" and error]
    expire_winners = sum(1 for action, applied, error in outcomes
                         if action == "expire" and applied and not error)
    expire_errors = [error for action, _applied, error in outcomes if action == "expire" and error]
    if status == "filled":
        assert fill_winners == 1, outcomes
        assert all(error == "ValueError" for error in fill_errors), outcomes
        assert expire_winners == 0 and not expire_errors, outcomes
    else:
        assert fill_winners == 0 and all(error == "ValueError" for error in fill_errors), outcomes
        assert expire_winners == 1 and not expire_errors, outcomes

    with store.connect() as db:
        report = audit_run(db, "race-run")
    assert report["ready"] is True, report["blockers"]

class _CrashAfterSqliteOperation:
    def __init__(self, connection, *, action, stage):
        self.connection = connection
        self.action = action
        self.stage = stage
        self.armed = False

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return self.connection.__exit__(exc_type, exc, traceback)

    def __getattr__(self, name):
        return getattr(self.connection, name)

    def execute(self, sql, parameters=()):
        result = self.connection.execute(sql, parameters)
        normalized = " ".join(str(sql).lower().split())
        terminal = "cancelled" if self.action == "cancel" else "expired"
        if self.action in {"cancel", "expire"} and f"set status='{terminal}'" in normalized:
            self.armed = True
            if self.stage == "after_terminal_update":
                import os
                os._exit(81)
        if self.action in {"cancel", "expire"} and self.stage == "after_terminal_event" and (
            ("insert into strategy_run_ledger_event" in normalized
             or "insert or ignore into strategy_run_ledger_event" in normalized)
            and ("order_cancelled" in normalized or "order_expired" in normalized)
        ):
            import os
            os._exit(82)
        if self.action == "fill" and (
            "insert or ignore into strategy_run_ledger_fill" in normalized
        ):
            self.armed = True
            if self.stage == "after_fill_insert":
                import os
                os._exit(84)
        if self.action == "fill" and self.stage == "after_fill_event" and (
            ("insert into strategy_run_ledger_event" in normalized
             or "insert or ignore into strategy_run_ledger_event" in normalized)
            and len(parameters) > 3
            and str(parameters[3]).upper() == "FILL_APPLIED"
        ):
            # event_type is a bound SQL parameter in record_fill(); matching
            # only the SQL text silently misses this real transaction boundary.
            import os
            os._exit(85)
        return result

    def commit(self):
        self.connection.commit()
        if self.stage == "after_commit" and self.armed:
            import os
            os._exit(86 if self.action == "fill" else 83)


def _terminal_transition_crash_worker(db_path, action, stage):
    import sqlite3
    from datetime import datetime
    from types import SimpleNamespace
    from zoneinfo import ZoneInfo
    from stock_analysis import store as child_store
    from stock_analysis import strategy_run_execution as child_execution

    def connect():
        connection = sqlite3.connect(db_path, timeout=10, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout=10000")
        return _CrashAfterSqliteOperation(connection, action=action, stage=stage)

    child_store.connect = connect
    if action == "expire":
        compiled = SimpleNamespace(
            strategy_set=SimpleNamespace(account=SimpleNamespace(order_valid_minutes=10))
        )
        child_execution._compiled = lambda _run: ({"state": "prepared"}, compiled)
        child_execution._risk_policy = lambda *_args: {}
        child_execution.process_pending_orders(
            "crash-run",
            now=datetime(2026, 12, 9, 10, 30, tzinfo=ZoneInfo("Asia/Shanghai")),
        )
    else:
        child_execution.cancel_order("crash-run", "crash-order", "crash-test")


@pytest.mark.parametrize("action", ["cancel", "expire"])
@pytest.mark.parametrize("stage", [
    "after_terminal_update", "after_terminal_event", "after_commit",
])
def test_cancel_expire_process_crash_recovery_matrix(tmp_path, monkeypatch, action, stage):
    db_path = str(tmp_path / f"{action}-{stage}.sqlite")
    monkeypatch.setattr(store, "DB_PATH", db_path)
    monkeypatch.setattr(store, "_local", threading.local())
    strategy_run_ledger.ensure_schema()
    strategy_run_ledger.initialize_account("crash-run", 100000, 8)
    with store.connect() as db:
        db.execute(
            "UPDATE strategy_run_ledger_account SET available_cash=90000,frozen_cash=10000 "
            "WHERE run_id='crash-run'"
        )
        db.execute(
            """INSERT INTO strategy_run_ledger_order
               (run_id,order_id,code,side,status,quantity,filled,signal_at,updated_at,payload_json)
               VALUES('crash-run','crash-order','110001','BUY','pending',100,0,
                      '2026-12-08T10:00:00+08:00','t0',
                      '{"reserved_cash":10000,"target_notional":10000}')"""
        )
        db.commit()

    process = multiprocessing.get_context("spawn").Process(
        target=_terminal_transition_crash_worker,
        args=(db_path, action, stage),
    )
    process.start()
    process.join(30)
    assert not process.is_alive(), "cancel/expire crash worker timed out"
    expected_exit = 83 if stage == "after_commit" else 81 if stage == "after_terminal_update" else 82
    assert process.exitcode == expected_exit

    with sqlite3.connect(db_path) as db:
        status, payload = db.execute(
            "SELECT status,payload_json FROM strategy_run_ledger_order "
            "WHERE run_id='crash-run' AND order_id='crash-order'"
        ).fetchone()
        events = db.execute(
            "SELECT event_type FROM strategy_run_ledger_event WHERE run_id='crash-run'"
        ).fetchall()
        account = db.execute(
            "SELECT available_cash,frozen_cash FROM strategy_run_ledger_account "
            "WHERE run_id='crash-run'"
        ).fetchone()
    if stage == "after_commit":
        assert status == ("cancelled" if action == "cancel" else "expired")
        assert [row[0] for row in events] == [
            "ORDER_CANCELLED" if action == "cancel" else "ORDER_EXPIRED"
        ]
        assert account == (100000.0, 0.0)
        assert json.loads(payload)["released_cash"] == 10000.0
    else:
        assert status == "pending"
        assert events == []
        assert account == (90000.0, 10000.0)
        assert "released_cash" not in json.loads(payload)
    with store.connect() as db:
        report = audit_run(db, "crash-run")
    assert report["ready"] is True, report["blockers"]



def _partial_buy_fill_crash_worker(db_path, stage):
    import sqlite3
    import threading as child_threading
    from stock_analysis import store as child_store
    from stock_analysis import strategy_run_ledger as child_ledger

    def connect():
        connection = sqlite3.connect(db_path, timeout=10, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout=10000")
        return _CrashAfterSqliteOperation(connection, action="fill", stage=stage)

    child_store.connect = connect
    child_store.DB_PATH = db_path
    child_store._local = child_threading.local()
    child_ledger.record_fill("partial-recovery-run", {
        "fill_id": "partial-buy-fill", "order_id": "partial-buy-order",
        "code": "110001", "side": "BUY", "quantity": 40,
        "price": 90, "fee": 3.6, "bar_end": "2026-12-08T10:05:00+08:00",
        "_risk_context": {
            "policy": {
                "max_single_position_pct": 100,
                "max_total_exposure_pct": 100,
                "max_trade_loss_pct": 2,
                "max_drawdown_pct": 100,
                "max_quote_age_seconds": 120,
            },
            "position_prices": {}, "stop_loss_pct": 2,
            "quote_age_seconds": 0,
        },
    })


@pytest.mark.parametrize("stage", ["after_fill_insert", "after_fill_event", "after_commit"])
@pytest.mark.parametrize("terminal_action", ["cancel", "expire"])
def test_partial_buy_fill_crash_recovery_preserves_remaining_reservation_and_idempotency(
    tmp_path, monkeypatch, stage, terminal_action,
):
    db_path = str(tmp_path / f"partial-fill-{stage}-{terminal_action}.sqlite")
    monkeypatch.setattr(store, "DB_PATH", db_path)
    monkeypatch.setattr(store, "_local", threading.local())
    strategy_run_ledger.ensure_schema()
    strategy_run_ledger.initialize_account("partial-recovery-run", 100000, 8)
    with store.connect() as db:
        db.execute(
            "UPDATE strategy_run_ledger_account SET available_cash=90000,frozen_cash=10000 "
            "WHERE run_id='partial-recovery-run'"
        )
        db.execute(
            """INSERT INTO strategy_run_ledger_order
               (run_id,order_id,code,side,status,quantity,filled,signal_at,updated_at,payload_json)
               VALUES('partial-recovery-run','partial-buy-order','110001','BUY','pending',100,0,
                      '2026-12-08T10:00:00+08:00','t0',
                      '{"reserved_cash":10000,"reserved_cash_remaining":10000,"target_notional":10000}')"""
        )
        db.commit()

    process = multiprocessing.get_context("spawn").Process(
        target=_partial_buy_fill_crash_worker, args=(db_path, stage),
    )
    process.start()
    process.join(30)
    assert not process.is_alive(), "partial-buy fill crash worker timed out"
    assert process.exitcode == (86 if stage == "after_commit" else 84 if stage == "after_fill_insert" else 85)

    with sqlite3.connect(db_path) as db:
        order = db.execute(
            "SELECT status,filled,payload_json FROM strategy_run_ledger_order "
            "WHERE run_id='partial-recovery-run' AND order_id='partial-buy-order'"
        ).fetchone()
        fill_count = db.execute(
            "SELECT COUNT(*) FROM strategy_run_ledger_fill WHERE run_id='partial-recovery-run'"
        ).fetchone()[0]
        event_count = db.execute(
            "SELECT COUNT(*) FROM strategy_run_ledger_event "
            "WHERE run_id='partial-recovery-run' AND event_type='FILL_APPLIED'"
        ).fetchone()[0]
        account = db.execute(
            "SELECT available_cash,frozen_cash FROM strategy_run_ledger_account "
            "WHERE run_id='partial-recovery-run'"
        ).fetchone()

    if stage == "after_commit":
        assert order[0:2] == ("partially_filled", 40)
        assert fill_count == event_count == 1
        assert account == (90396.4, 6000.0)
        assert json.loads(order[2])["reserved_cash_remaining"] == 6000.0
    else:
        assert order[0:2] == ("pending", 0)
        assert fill_count == event_count == 0
        assert account == (90000.0, 10000.0)
        assert json.loads(order[2])["reserved_cash_remaining"] == 10000.0

    # Replaying the same fill after restart applies it once (or recognizes the
    # already committed fill) before any terminal transition is attempted.
    replay = strategy_run_ledger.record_fill("partial-recovery-run", {
        "fill_id": "partial-buy-fill", "order_id": "partial-buy-order",
        "code": "110001", "side": "BUY", "quantity": 40,
        "price": 90, "fee": 3.6, "bar_end": "2026-12-08T10:05:00+08:00",
        "_risk_context": {
            "policy": {
                "max_single_position_pct": 100,
                "max_total_exposure_pct": 100,
                "max_trade_loss_pct": 2,
                "max_drawdown_pct": 100,
                "max_quote_age_seconds": 120,
            },
            "position_prices": {}, "stop_loss_pct": 2,
            "quote_age_seconds": 0,
        },
    })
    assert replay["duplicate"] is (stage == "after_commit")

    if terminal_action == "cancel":
        from stock_analysis import strategy_run_execution
        terminal = strategy_run_execution.cancel_order(
            "partial-recovery-run", "partial-buy-order", "recovery-cancel",
        )
        # Same-intent retry must not release the remaining reservation twice.
        strategy_run_execution.cancel_order(
            "partial-recovery-run", "partial-buy-order", "recovery-cancel",
        )
    else:
        from datetime import datetime
        from types import SimpleNamespace
        from zoneinfo import ZoneInfo
        from stock_analysis import strategy_run_execution
        compiled = SimpleNamespace(
            strategy_set=SimpleNamespace(account=SimpleNamespace(order_valid_minutes=10))
        )
        strategy_run_execution._compiled = lambda _run: ({"state": "prepared"}, compiled)
        strategy_run_execution._risk_policy = lambda *_args: {}
        terminal = strategy_run_execution.process_pending_orders(
            "partial-recovery-run",
            now=datetime(2026, 12, 9, 10, 30, tzinfo=ZoneInfo("Asia/Shanghai")),
        )

    with sqlite3.connect(db_path) as db:
        status, filled, payload = db.execute(
            "SELECT status,filled,payload_json FROM strategy_run_ledger_order "
            "WHERE run_id='partial-recovery-run' AND order_id='partial-buy-order'"
        ).fetchone()
        account = db.execute(
            "SELECT available_cash,frozen_cash FROM strategy_run_ledger_account "
            "WHERE run_id='partial-recovery-run'"
        ).fetchone()
        terminal_events = db.execute(
            "SELECT event_type FROM strategy_run_ledger_event "
            "WHERE run_id='partial-recovery-run' AND event_type IN ('ORDER_CANCELLED','ORDER_EXPIRED')"
        ).fetchall()
    assert status == ("cancelled" if terminal_action == "cancel" else "expired")
    assert filled == 40
    assert account == (96396.4, 0.0)
    assert json.loads(payload)["released_cash"] == 6000.0
    assert [row[0] for row in terminal_events] == [
        "ORDER_CANCELLED" if terminal_action == "cancel" else "ORDER_EXPIRED"
    ]
    with store.connect() as db:
        audit = audit_run(db, "partial-recovery-run")
    assert audit["ready"] is True, audit["blockers"]


def _partial_terminal_crash_worker(db_path, action, stage):
    import sqlite3
    import threading as child_threading
    from datetime import datetime
    from types import SimpleNamespace
    from zoneinfo import ZoneInfo
    from stock_analysis import store as child_store
    from stock_analysis import strategy_run_execution as child_execution

    def connect():
        connection = sqlite3.connect(db_path, timeout=10, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout=10000")
        return _CrashAfterSqliteOperation(connection, action=action, stage=stage)

    child_store.connect = connect
    if action == "expire":
        compiled = SimpleNamespace(
            strategy_set=SimpleNamespace(account=SimpleNamespace(order_valid_minutes=10))
        )
        child_execution._compiled = lambda _run: ({"state": "prepared"}, compiled)
        child_execution._risk_policy = lambda *_args: {}
        child_execution.process_pending_orders(
            "partial-terminal-run",
            now=datetime(2026, 12, 9, 10, 30, tzinfo=ZoneInfo("Asia/Shanghai")),
        )
    else:
        child_execution.cancel_order(
            "partial-terminal-run", "partial-terminal-order", "partial-crash-cancel",
        )


@pytest.mark.parametrize("action", ["cancel", "expire"])
@pytest.mark.parametrize("stage", [
    "after_terminal_update", "after_terminal_event", "after_commit",
])
def test_partial_fill_terminal_crash_recovery_releases_remaining_reservation_once(
    tmp_path, monkeypatch, action, stage,
):
    db_path = str(tmp_path / f"partial-terminal-{action}-{stage}.sqlite")
    monkeypatch.setattr(store, "DB_PATH", db_path)
    monkeypatch.setattr(store, "_local", threading.local())
    strategy_run_ledger.ensure_schema()
    strategy_run_ledger.initialize_account("partial-terminal-run", 100000, 8)
    with store.connect() as db:
        db.execute(
            "UPDATE strategy_run_ledger_account SET available_cash=90000,frozen_cash=10000 "
            "WHERE run_id='partial-terminal-run'"
        )
        db.execute(
            """INSERT INTO strategy_run_ledger_order
               (run_id,order_id,code,side,status,quantity,filled,signal_at,updated_at,payload_json)
               VALUES('partial-terminal-run','partial-terminal-order','110001','BUY','pending',100,0,
                      '2026-12-08T10:00:00+08:00','t0',
                      '{"reserved_cash":10000,"reserved_cash_remaining":10000,"target_notional":10000}')"""
        )
        db.commit()

    strategy_run_ledger.record_fill("partial-terminal-run", {
        "fill_id": "partial-terminal-fill", "order_id": "partial-terminal-order",
        "code": "110001", "side": "BUY", "quantity": 40, "price": 90,
        "fee": 3.6, "bar_end": "2026-12-08T10:05:00+08:00",
        "_risk_context": {
            "policy": {
                "max_single_position_pct": 100, "max_total_exposure_pct": 100,
                "max_trade_loss_pct": 2, "max_drawdown_pct": 100,
                "max_quote_age_seconds": 120,
            },
            "position_prices": {}, "stop_loss_pct": 2, "quote_age_seconds": 0,
        },
    })
    process = multiprocessing.get_context("spawn").Process(
        target=_partial_terminal_crash_worker, args=(db_path, action, stage),
    )
    process.start()
    process.join(30)
    assert not process.is_alive(), "partial terminal crash worker timed out"
    expected_exit = 86 if stage == "after_commit" else 81 if stage == "after_terminal_update" else 82
    assert process.exitcode == expected_exit

    with sqlite3.connect(db_path) as db:
        status, filled, payload = db.execute(
            "SELECT status,filled,payload_json FROM strategy_run_ledger_order "
            "WHERE run_id='partial-terminal-run' AND order_id='partial-terminal-order'"
        ).fetchone()
        account = db.execute(
            "SELECT available_cash,frozen_cash FROM strategy_run_ledger_account "
            "WHERE run_id='partial-terminal-run'"
        ).fetchone()
        terminal_count = db.execute(
            "SELECT COUNT(*) FROM strategy_run_ledger_event "
            "WHERE run_id='partial-terminal-run' AND event_type IN ('ORDER_CANCELLED','ORDER_EXPIRED')"
        ).fetchone()[0]
    if stage == "after_commit":
        assert status == ("cancelled" if action == "cancel" else "expired")
        assert account == (96396.4, 0.0)
        assert json.loads(payload)["released_cash"] == 6000.0
        assert terminal_count == 1
    else:
        assert status == "partially_filled"
        assert account == (90396.4, 6000.0)
        assert json.loads(payload)["reserved_cash_remaining"] == 6000.0
        assert terminal_count == 0

    if action == "cancel":
        from stock_analysis import strategy_run_execution
        strategy_run_execution.cancel_order(
            "partial-terminal-run", "partial-terminal-order", "partial-crash-cancel",
        )
        strategy_run_execution.cancel_order(
            "partial-terminal-run", "partial-terminal-order", "partial-crash-cancel",
        )
    else:
        from datetime import datetime
        from types import SimpleNamespace
        from zoneinfo import ZoneInfo
        from stock_analysis import strategy_run_execution
        compiled = SimpleNamespace(
            strategy_set=SimpleNamespace(account=SimpleNamespace(order_valid_minutes=10))
        )
        strategy_run_execution._compiled = lambda _run: ({"state": "prepared"}, compiled)
        strategy_run_execution._risk_policy = lambda *_args: {}
        strategy_run_execution.process_pending_orders(
            "partial-terminal-run",
            now=datetime(2026, 12, 9, 10, 30, tzinfo=ZoneInfo("Asia/Shanghai")),
        )

    with sqlite3.connect(db_path) as db:
        status, filled, payload = db.execute(
            "SELECT status,filled,payload_json FROM strategy_run_ledger_order "
            "WHERE run_id='partial-terminal-run' AND order_id='partial-terminal-order'"
        ).fetchone()
        account = db.execute(
            "SELECT available_cash,frozen_cash FROM strategy_run_ledger_account "
            "WHERE run_id='partial-terminal-run'"
        ).fetchone()
        terminal_events = db.execute(
            "SELECT event_type FROM strategy_run_ledger_event "
            "WHERE run_id='partial-terminal-run' AND event_type IN ('ORDER_CANCELLED','ORDER_EXPIRED')"
        ).fetchall()
    assert status == ("cancelled" if action == "cancel" else "expired")
    assert filled == 40
    assert account == (96396.4, 0.0)
    assert json.loads(payload)["released_cash"] == 6000.0
    assert [row[0] for row in terminal_events] == [
        "ORDER_CANCELLED" if action == "cancel" else "ORDER_EXPIRED"
    ]
    with store.connect() as db:
        audit = audit_run(db, "partial-terminal-run")
    assert audit["ready"] is True, audit["blockers"]
