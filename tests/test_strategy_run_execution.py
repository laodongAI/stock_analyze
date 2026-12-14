from __future__ import annotations

import json
import multiprocessing
import os
import sqlite3
import threading
import pytest
from datetime import datetime
from zoneinfo import ZoneInfo

from types import SimpleNamespace

from stock_analysis import store, strategy_run_execution as execution, strategy_run_ledger


def _run_ledger_schema_init_worker(db_path, result_queue):
    from stock_analysis import store as child_store, strategy_run_ledger as child_ledger

    child_store.DB_PATH = db_path
    child_store._local = threading.local()
    try:
        child_ledger.ensure_schema()
        connection = child_store.connect()
        columns = {
            row[1] for row in connection.execute(
                "PRAGMA table_info(strategy_run_ledger_order)"
            ).fetchall()
        }
        indexes = {
            row[1] for row in connection.execute(
                "PRAGMA index_list(strategy_run_ledger_order)"
            ).fetchall()
        }
        result_queue.put(("ok", "signal_id" in columns,
                          "uq_run_order_signal" in indexes,
                          "idx_run_order_queue" in indexes))
    except Exception as exc:
        result_queue.put(("error", type(exc).__name__, str(exc)[:300]))


def _crash_process_before_fill_event_commit(db_path, crash_stage="event"):
    from stock_analysis import store as child_store, strategy_run_ledger as child_ledger

    child_store.DB_PATH = db_path
    child_store._local = threading.local()
    original_connect = child_store.connect

    def connect_with_crash_hook():
        connection = original_connect()

        fill_insert_seen = False

        def crash_before_event(sql):
            nonlocal fill_insert_seen
            normalized = sql.lstrip().upper()
            if normalized.startswith("INSERT OR IGNORE INTO STRATEGY_RUN_LEDGER_FILL"):
                fill_insert_seen = True
            event_boundary = (
                crash_stage == "event"
                and normalized.startswith("INSERT OR IGNORE INTO STRATEGY_RUN_LEDGER_EVENT")
                and "'FILL_APPLIED'" in normalized
            )
            # ensure_schema() also commits. Arm the COMMIT hook only after the
            # target fill row has been inserted in record_fill's transaction.
            commit_boundary = (
                crash_stage == "commit" and fill_insert_seen and normalized == "COMMIT"
            )
            if event_boundary or commit_boundary:
                os._exit(73 if crash_stage == "event" else 75)

        connection.set_trace_callback(crash_before_event)
        return connection

    child_store.connect = connect_with_crash_hook
    child_ledger.record_fill("run-process-crash", {
        "fill_id": "process-crash-fill", "order_id": "run-process-crash-sell",
        "code": "110001", "side": "SELL", "quantity": 40, "price": 110,
        "fee": 2, "bar_end": "2026-12-08 10:15:00",
    })


def test_next_bar_is_strictly_after_signal_and_normalizes_timestamps():
    conn = sqlite3.connect(":memory:")
    conn.execute("""CREATE TABLE minute_bar(
        asset TEXT,code TEXT,period TEXT,dt TEXT,open REAL,high REAL,low REAL,
        close REAL,volume REAL,volume_source TEXT,volume_unit TEXT,
        volume_mode TEXT,volume_period TEXT)""")
    conn.executemany(
        "INSERT INTO minute_bar VALUES('bond','110001','5m',?,?,?,?,?,?,?,?,?,?)",
        [
            ("2026-12-08 10:05:00", 100, 101, 99, 100, 1000, "feed", "手", "bar", "5m"),
            ("2026-12-08 10:10:00", 101, 102, 100, 101, 1200, "feed", "手", "bar", "5m"),
        ],
    )
    row = execution._next_bar(conn, "110001", "2026-12-08T10:05:00+08:00")
    assert row is not None
    assert row[0] == "2026-12-08 10:10:00"
    conn.close()


def test_next_bar_never_returns_signal_bar_when_no_later_bar():
    conn = sqlite3.connect(":memory:")
    conn.execute("""CREATE TABLE minute_bar(
        asset TEXT,code TEXT,period TEXT,dt TEXT,open REAL,high REAL,low REAL,
        close REAL,volume REAL,volume_source TEXT,volume_unit TEXT,
        volume_mode TEXT,volume_period TEXT)""")
    conn.execute(
        "INSERT INTO minute_bar VALUES('bond','110001','5m',?,?,?,?,?,?,?,?,?,?)",
        ("2026-12-08 10:05:00", 100, 101, 99, 100, 1000, "feed", "手", "bar", "5m"),
    )
    assert execution._next_bar(conn, "110001", "2026-12-08T10:05:00+08:00") is None
    conn.close()


def test_mark_bar_attempt_advances_order_cursor(monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.execute("""CREATE TABLE strategy_run_ledger_order(
        run_id TEXT,order_id TEXT,payload_json TEXT,updated_at TEXT)""")
    conn.execute("INSERT INTO strategy_run_ledger_order VALUES('r','o','{}','')")
    monkeypatch.setattr(execution.store, "connect", lambda: conn)
    payload = {"eligible_after_bar": "2026-12-08T10:05:00+08:00"}
    execution._mark_bar_attempt("r", "o", payload, "2026-12-08 10:10:00")
    saved = conn.execute(
        "SELECT payload_json FROM strategy_run_ledger_order WHERE run_id='r' AND order_id='o'"
    ).fetchone()[0]
    assert '"last_processed_bar":"2026-12-08 10:10:00"' in saved
    conn.close()


def test_execution_schema_delegates_ddl_ownership_to_ledger_and_signals(monkeypatch):
    from stock_analysis import strategy_run_signals

    calls = []
    monkeypatch.setattr(
        execution.strategy_run_ledger, "ensure_schema",
        lambda: calls.append("ledger"),
    )
    monkeypatch.setattr(
        strategy_run_signals, "ensure_schema",
        lambda: calls.append("signals"),
    )
    execution.ensure_schema()
    assert calls == ["ledger", "signals"]


def test_volume_metadata_requires_trusted_source_unit_mode_and_5m_period():
    trusted = {
        "volume_source": "eastmoney_push2his",
        "volume_unit": "手",
        "volume_mode": "per_bar",
        "volume_period": "5",
    }
    assert store.validate_minute_volume_metadata(trusted, expected_period="5")["trusted"] is True
    assert store.validate_minute_volume_metadata(
        {**trusted, "volume_unit": "股"}, expected_period="5")["trusted"] is False
    assert store.validate_minute_volume_metadata(
        {**trusted, "volume_mode": "cumulative"}, expected_period="5")["trusted"] is False
    assert store.validate_minute_volume_metadata(
        {**trusted, "volume_period": "15"}, expected_period="5")["trusted"] is False


def test_risk_policy_converts_rule_stop_ratio_to_percentage_points(monkeypatch):
    monkeypatch.setattr(
        execution.strategy_repository, "get_version",
        lambda *_: {"snapshot": {"definition": {"account": {}}}},
    )
    compiled = SimpleNamespace(
        runtime_guards={
            "max_trade_loss_pct": 2,
            "max_single_position_pct": 15,
            "max_total_exposure_pct": 60,
            "max_drawdown_pct": 8,
        },
        strategy_set=SimpleNamespace(
            rules=SimpleNamespace(stop_loss_pct=0.012),
            account=SimpleNamespace(max_participation=0.10, lot_size=10),
        ),
    )
    policy = execution._risk_policy(
        {"combination_id": "combo", "combination_version": 1}, compiled)
    assert policy["stop_loss_pct"] == 1.2
    assert policy["max_volume_participation_pct"] == 10
    assert policy["lot_size"] == 10


def test_two_percent_trade_risk_gate_rejects_over_budget():
    result = strategy_run_ledger.evaluate_order_risk(
        equity=100_000, available_cash=100_000, current_exposure=0,
        proposed_notional=20_000, stop_loss_pct=15,
        max_single_position_pct=30, max_total_exposure_pct=60,
        max_trade_loss_pct=2,
    )
    assert result["allowed"] is False
    assert "该笔交易的止损风险预算超过上限" in result["reasons"]



def test_cancel_or_expiry_releases_only_unfilled_buy_reservation(monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.execute("""CREATE TABLE strategy_run_ledger_account(
        run_id TEXT PRIMARY KEY,available_cash REAL,frozen_cash REAL,updated_at TEXT)""")
    conn.execute("INSERT INTO strategy_run_ledger_account VALUES('r',94000,600,'')")
    monkeypatch.setattr(execution, "_now", lambda: datetime(2026, 12, 8, 10, 30,
                                                            tzinfo=ZoneInfo("Asia/Shanghai")))
    released = execution._release_reserved_cash(
        conn, "r", quantity=100, filled=40, payload={"reserved_cash": 1000})
    account = conn.execute(
        "SELECT available_cash,frozen_cash FROM strategy_run_ledger_account WHERE run_id='r'"
    ).fetchone()
    assert released == 600
    assert account == (94600.0, 0.0)
    conn.close()



def test_partial_buy_fill_consumes_frozen_cash_and_cancel_releases_remainder(monkeypatch):
    conn = sqlite3.connect(":memory:")
    monkeypatch.setattr(store, "connect", lambda: conn)
    strategy_run_ledger.ensure_schema()
    conn.execute(
        """INSERT INTO strategy_run_ledger_account
           (run_id,initial_cash,available_cash,frozen_cash,realized_pnl,peak_equity,
            max_drawdown_pct,updated_at)
           VALUES('run-x',100000,90000,10000,0,100000,8,'')""")
    conn.execute(
        """INSERT INTO strategy_run_ledger_order
           (run_id,order_id,code,side,status,quantity,filled,signal_at,updated_at,payload_json)
           VALUES('run-x','order-x','110001','BUY','pending',100,0,'2026-12-08 10:05:00','',
                  '{"reserved_cash":10000,"target_notional":10000}')""")
    conn.commit()
    result = strategy_run_ledger.record_fill("run-x", {
        "fill_id": "fill-x", "order_id": "order-x", "code": "110001",
        "side": "BUY", "quantity": 50, "price": 100, "fee": 25,
        "bar_end": "2026-12-08 10:10:00",
        "_risk_context": {
            "policy": {"max_single_position_pct": 20, "max_total_exposure_pct": 60,
                       "max_trade_loss_pct": 2, "max_drawdown_pct": 8,
                       "max_quote_age_seconds": 90},
            "stop_loss_pct": 1.2, "position_prices": {}, "quote_age_seconds": 1,
        },
    })
    assert result["order_status"] == "partially_filled"
    order_payload = json.loads(conn.execute(
        "SELECT payload_json FROM strategy_run_ledger_order WHERE run_id='run-x' AND order_id='order-x'"
    ).fetchone()[0])
    assert order_payload["last_processed_bar"] == "2026-12-08 10:10:00"
    assert order_payload["reserved_cash_remaining"] == 5000
    account = conn.execute(
        "SELECT available_cash,frozen_cash FROM strategy_run_ledger_account WHERE run_id='run-x'"
    ).fetchone()
    assert account == (89975.0, 5000.0)

    cancelled = execution.cancel_order("run-x", "order-x", "test_cancel")
    assert cancelled["status"] == "cancelled"
    account = conn.execute(
        "SELECT available_cash,frozen_cash FROM strategy_run_ledger_account WHERE run_id='run-x'"
    ).fetchone()
    assert account == (94975.0, 0.0)
    conn.close()



def test_bar_market_blockers_rejects_one_price_and_limit_locked_bars():
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE daily_bar(asset TEXT,code TEXT,date TEXT,close REAL)")
    conn.execute("CREATE TABLE bond_profile(code TEXT,listing_date TEXT)")
    conn.execute("INSERT INTO daily_bar VALUES('bond','110001','2026-12-07',100)")
    conn.execute("INSERT INTO bond_profile VALUES('110001','2020-01-01')")
    policy = {"daily_price_limit_pct": 20, "max_bar_range_pct": 20}
    locked = execution._bar_market_blockers(
        conn, "110001", "2026-12-08 10:05:00",
        120, 120, 120, 120, policy)
    assert any("单一价格" in reason for reason in locked)
    assert any("涨跌停" in reason for reason in locked)
    conn.close()


def test_bar_market_blockers_fails_closed_without_previous_close():
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE daily_bar(asset TEXT,code TEXT,date TEXT,close REAL)")
    conn.execute("CREATE TABLE bond_profile(code TEXT,listing_date TEXT)")
    reasons = execution._bar_market_blockers(
        conn, "110001", "2026-12-08 10:05:00",
        100, 101, 99, 100, {"daily_price_limit_pct": 20, "max_bar_range_pct": 20})
    assert any("前一交易日收盘价" in reason for reason in reasons)
    conn.close()


def test_atomic_buy_fill_risk_recheck_rejects_drawdown_and_rolls_back(monkeypatch):
    conn = sqlite3.connect(":memory:")
    monkeypatch.setattr(store, "connect", lambda: conn)
    strategy_run_ledger.ensure_schema()
    conn.execute(
        """INSERT INTO strategy_run_ledger_account
           (run_id,initial_cash,available_cash,frozen_cash,realized_pnl,peak_equity,
            max_drawdown_pct,updated_at)
           VALUES('run-risk',100000,80000,10000,0,100000,8,'')""")
    conn.execute(
        """INSERT INTO strategy_run_ledger_order
           (run_id,order_id,code,side,status,quantity,filled,signal_at,updated_at,payload_json)
           VALUES('run-risk','order-risk','110001','BUY','pending',100,0,'2026-12-08 10:05:00','',
                  '{"reserved_cash":10000,"target_notional":10000}')""")
    conn.commit()
    try:
        strategy_run_ledger.record_fill("run-risk", {
            "fill_id": "fill-risk", "order_id": "order-risk", "code": "110001",
            "side": "BUY", "quantity": 10, "price": 100, "fee": 5,
            "bar_end": "2026-12-08 10:10:00",
            "_risk_context": {
                "policy": {"max_single_position_pct": 20, "max_total_exposure_pct": 60,
                           "max_trade_loss_pct": 2, "max_drawdown_pct": 8,
                           "max_quote_age_seconds": 90},
                "stop_loss_pct": 1.2, "position_prices": {},
                "quote_age_seconds": 1,
            },
        })
        assert False, "max drawdown breach should reject the fill"
    except ValueError as exc:
        assert "成交前风险复评拒绝买入" in str(exc)
    assert conn.execute(
        "SELECT COUNT(*) FROM strategy_run_ledger_fill WHERE run_id='run-risk'"
    ).fetchone()[0] == 0
    account = conn.execute(
        "SELECT available_cash,frozen_cash FROM strategy_run_ledger_account WHERE run_id='run-risk'"
    ).fetchone()
    assert account == (80000.0, 10000.0)
    conn.close()



def test_restart_audit_matches_frozen_cash_to_active_buy_orders(monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.execute("""CREATE TABLE strategy_run_ledger_account(
        run_id TEXT PRIMARY KEY,initial_cash REAL,available_cash REAL,frozen_cash REAL)""")
    conn.execute("""CREATE TABLE strategy_run_ledger_order(
        run_id TEXT,order_id TEXT,quantity INTEGER,filled INTEGER,side TEXT,
        payload_json TEXT,status TEXT)""")
    conn.execute("""CREATE TABLE strategy_run_ledger_fill(
        run_id TEXT,order_id TEXT,quantity INTEGER,side TEXT,price REAL,fee REAL,code TEXT)""")
    conn.execute("""CREATE TABLE strategy_run_ledger_position(
        run_id TEXT,code TEXT,quantity INTEGER)""")
    conn.execute("INSERT INTO strategy_run_ledger_account VALUES('r',10000,9000,1000)")
    conn.execute("""INSERT INTO strategy_run_ledger_order
        VALUES('r','o',100,0,'BUY','{"reserved_cash":1000}','pending')""")
    conn.commit()
    monkeypatch.setattr(execution, "ensure_schema", lambda: None)
    monkeypatch.setattr(execution.store, "connect", lambda: conn)
    audit = execution.audit_run_execution_state("r")
    assert audit["ready"] is True
    conn.execute("UPDATE strategy_run_ledger_account SET frozen_cash=900")
    conn.commit()
    audit = execution.audit_run_execution_state("r")
    assert audit["ready"] is False
    assert any("冻结资金" in reason for reason in audit["blockers"])
    conn.close()



def test_market_data_audit_checks_all_frozen_codes_and_trusted_volume(monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.execute("""CREATE TABLE minute_bar(
        asset TEXT,code TEXT,period TEXT,dt TEXT,open REAL,high REAL,low REAL,close REAL,
        volume REAL,volume_source TEXT,volume_unit TEXT,volume_mode TEXT,volume_period TEXT)""")
    conn.execute("CREATE TABLE daily_bar(asset TEXT,code TEXT,date TEXT,close REAL)")
    conn.execute("""CREATE TABLE market_tick(
        ts TEXT,code TEXT,price REAL,amount REAL,volume REAL,
        trading_status TEXT,market_phase TEXT,best_bid REAL,best_ask REAL)""")
    conn.execute("CREATE TABLE bond_profile(code TEXT,listing_date TEXT)")
    codes = [f"1100{i:02d}" for i in range(10)]
    for index, code in enumerate(codes):
        period_key = "5" if index % 2 else "5m"
        conn.execute(
            "INSERT INTO minute_bar VALUES('bond',?,?, '2026-12-08 10:10:00',100,101,99,100,100,'eastmoney_push2his','手','per_bar','5')",
            (code, period_key))
        conn.execute(
            "INSERT INTO daily_bar VALUES('bond',?,'2026-12-07',100)", (code,))
        conn.execute(
            "INSERT INTO market_tick VALUES('2026-12-08 10:14:30',?,100,1000000,10000,'normal','continuous',99.999,100.001)",
            (code,))
        conn.execute("INSERT INTO bond_profile VALUES(?,'2020-01-01')", (code,))
    conn.commit()
    monkeypatch.setattr(execution, "ensure_schema", lambda: None)
    monkeypatch.setattr(execution, "_compiled", lambda _run: (
        {"universe": [{"code": code} for code in codes]}, None))
    monkeypatch.setattr(execution.store, "connect", lambda: conn)
    audit = execution.audit_market_data(
        "run-market", now=datetime(2026, 12, 8, 10, 15, tzinfo=ZoneInfo("Asia/Shanghai")))
    assert audit["market_data_ready"] is True
    assert audit["ready_count"] == 10
    assert all(item["bar_volume_metadata"]["trusted"] for item in audit["items"])
    conn.close()



def test_next_bar_accepts_numeric_five_minute_period_key():
    conn = sqlite3.connect(":memory:")
    conn.execute("""CREATE TABLE minute_bar(
        asset TEXT,code TEXT,period TEXT,dt TEXT,open REAL,high REAL,low REAL,
        close REAL,volume REAL,volume_source TEXT,volume_unit TEXT,
        volume_mode TEXT,volume_period TEXT)""")
    conn.execute(
        "INSERT INTO minute_bar VALUES('bond','110001','5',?,?,?,?,?,?,?,?,?,?)",
        ("2026-12-08 10:10:00", 100, 101, 99, 100, 1000,
         "eastmoney_push2his", "手", "per_bar", "5"),
    )
    row = execution._next_bar(conn, "110001", "2026-12-08T10:05:00+08:00")
    assert row is not None and row[0] == "2026-12-08 10:10:00"
    assert row[8] == "per_bar" and row[9] == "5"
    conn.close()



def test_exchange_trading_rules_require_live_status_and_enforce_daily_price_range():
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE bond_profile(code TEXT,listing_date TEXT)")
    conn.execute("CREATE TABLE daily_bar(asset TEXT,code TEXT,date TEXT,close REAL)")
    conn.execute("INSERT INTO bond_profile VALUES('110001','2020-01-01')")
    conn.execute("INSERT INTO daily_bar VALUES('bond','110001','2026-12-07',100)")
    bar_at = datetime(2026, 12, 8, 10, 10, tzinfo=ZoneInfo("Asia/Shanghai"))
    unknown = execution._trading_rule_blockers(
        conn, "run", "110001", "BUY", bar_at, 100, 10,
        {"trading_status": None, "market_phase": "continuous", "price": 100})
    assert any("交易所实时停复牌状态" in reason for reason in unknown)
    normal = execution._trading_rule_blockers(
        conn, "run", "110001", "BUY", bar_at, 100, 10,
        {"trading_status": "normal", "market_phase": "continuous", "price": 100})
    assert normal == []
    limit = execution._trading_rule_blockers(
        conn, "run", "110001", "BUY", bar_at, 120.5, 10,
        {"trading_status": "normal", "market_phase": "continuous", "price": 100})
    assert any("当日涨跌幅范围" in reason for reason in limit)
    halted = execution._trading_rule_blockers(
        conn, "run", "110001", "BUY", bar_at, 100, 10,
        {"trading_status": "halted", "market_phase": "continuous", "price": 100})
    assert any("停牌/临时停牌" in reason for reason in halted)
    conn.close()



def test_cancel_transaction_rolls_back_cash_and_order_when_audit_event_fails(monkeypatch):
    conn = sqlite3.connect(":memory:")
    monkeypatch.setattr(store, "connect", lambda: conn)
    execution.ensure_schema()
    strategy_run_ledger.initialize_account("run-cancel-rollback", 100000, 8)
    conn.execute(
        "UPDATE strategy_run_ledger_account SET available_cash=90000,frozen_cash=10000 WHERE run_id=?",
        ("run-cancel-rollback",))
    conn.execute(
        """INSERT INTO strategy_run_ledger_order
           (run_id,order_id,code,side,status,quantity,filled,signal_at,updated_at,payload_json)
           VALUES('run-cancel-rollback','order-cancel','110001','BUY','pending',100,0,
                  '2026-12-08 10:00:00','','{"reserved_cash":10000,"target_notional":10000}')""")
    conn.execute(
        """CREATE TRIGGER fail_cancel_event BEFORE INSERT ON strategy_run_ledger_event
           WHEN NEW.event_type='ORDER_CANCELLED'
           BEGIN SELECT RAISE(ABORT,'forced event failure'); END""")
    conn.commit()
    with pytest.raises(sqlite3.IntegrityError):
        execution.cancel_order("run-cancel-rollback", "order-cancel")
    account = conn.execute(
        "SELECT available_cash,frozen_cash FROM strategy_run_ledger_account WHERE run_id='run-cancel-rollback'"
    ).fetchone()
    status = conn.execute(
        "SELECT status FROM strategy_run_ledger_order WHERE run_id='run-cancel-rollback' AND order_id='order-cancel'"
    ).fetchone()[0]
    assert account == (90000.0, 10000.0)
    assert status == "pending"
    conn.close()


def test_expired_buy_order_releases_remaining_cash_reservation(monkeypatch):
    conn = sqlite3.connect(":memory:")
    monkeypatch.setattr(store, "connect", lambda: conn)
    execution.ensure_schema()
    strategy_run_ledger.initialize_account("run-expire", 100000, 8)
    conn.execute(
        "UPDATE strategy_run_ledger_account SET available_cash=90000,frozen_cash=10000 WHERE run_id='run-expire'")
    conn.execute(
        """INSERT INTO strategy_run_ledger_order
           (run_id,order_id,code,side,status,quantity,filled,signal_at,updated_at,payload_json)
           VALUES('run-expire','order-expire','110001','BUY','pending',100,0,
                  '2026-12-08 10:00:00','','{"reserved_cash":10000,"target_notional":10000}')""")
    conn.commit()
    compiled = SimpleNamespace(
        strategy_set=SimpleNamespace(account=SimpleNamespace(order_valid_minutes=10)))
    monkeypatch.setattr(execution, "_compiled", lambda _run: ({"state": "prepared"}, compiled))
    monkeypatch.setattr(execution, "_risk_policy", lambda *_: {})
    result = execution.process_pending_orders(
        "run-expire", now=datetime(2026, 12, 8, 10, 20, tzinfo=ZoneInfo("Asia/Shanghai")))
    assert result["outcomes"][0]["status"] == "expired"
    account = conn.execute(
        "SELECT available_cash,frozen_cash FROM strategy_run_ledger_account WHERE run_id='run-expire'"
    ).fetchone()
    assert account == (100000.0, 0.0)
    conn.close()

def test_cancel_order_same_intent_is_idempotent_and_conflicting_retry_is_rejected(monkeypatch):
    conn = sqlite3.connect(":memory:")
    monkeypatch.setattr(store, "connect", lambda: conn)
    execution.ensure_schema()
    strategy_run_ledger.initialize_account("run-cancel-idempotent", 100000, 8)
    conn.execute(
        """UPDATE strategy_run_ledger_account
           SET available_cash=90000,frozen_cash=10000 WHERE run_id=?""",
        ("run-cancel-idempotent",))
    conn.execute(
        """INSERT INTO strategy_run_ledger_order
           (run_id,order_id,code,side,status,quantity,filled,signal_at,updated_at,payload_json)
           VALUES('run-cancel-idempotent','order-cancel-idempotent','110001',
                  'BUY','pending',100,0,'2026-12-08 10:00:00','',
                  '{"reserved_cash":10000,"target_notional":10000}')""")
    conn.commit()

    first = execution.cancel_order(
        "run-cancel-idempotent", "order-cancel-idempotent", "operator_cancel")
    events_after_first = conn.execute(
        """SELECT COUNT(*) FROM strategy_run_ledger_event
           WHERE run_id=? AND event_type='ORDER_CANCELLED'""",
        ("run-cancel-idempotent",)).fetchone()[0]
    second = execution.cancel_order(
        "run-cancel-idempotent", "order-cancel-idempotent", "operator_cancel")
    events_after_second = conn.execute(
        """SELECT COUNT(*) FROM strategy_run_ledger_event
           WHERE run_id=? AND event_type='ORDER_CANCELLED'""",
        ("run-cancel-idempotent",)).fetchone()[0]

    assert first["status"] == second["status"] == "cancelled"
    assert events_after_first == events_after_second == 1
    assert conn.execute(
        """SELECT available_cash,frozen_cash FROM strategy_run_ledger_account
           WHERE run_id='run-cancel-idempotent'""").fetchone() == (100000.0, 0.0)
    with pytest.raises(ValueError, match="撤单幂等冲突"):
        execution.cancel_order(
            "run-cancel-idempotent", "order-cancel-idempotent", "different_reason")
    conn.close()

def test_stale_bar_cursor_cannot_overwrite_cancelled_order_terminal_payload(monkeypatch):
    conn = sqlite3.connect(":memory:")
    monkeypatch.setattr(store, "connect", lambda: conn)
    execution.ensure_schema()
    strategy_run_ledger.initialize_account("run-stale-cursor", 100000, 8)
    conn.execute(
        """UPDATE strategy_run_ledger_account
           SET available_cash=90000,frozen_cash=10000 WHERE run_id=?""",
        ("run-stale-cursor",))
    original = {"reserved_cash": 10000, "target_notional": 10000,
                "eligible_after_bar": "2026-12-08 10:00:00"}
    conn.execute(
        """INSERT INTO strategy_run_ledger_order
           (run_id,order_id,code,side,status,quantity,filled,signal_at,updated_at,payload_json)
           VALUES(?,?,'110001','BUY','pending',100,0,?,?,?)""",
        ("run-stale-cursor", "order-stale-cursor", "2026-12-08 10:00:00",
         "", execution._json(original)))
    conn.commit()

    execution.cancel_order("run-stale-cursor", "order-stale-cursor", "operator_cancel")
    terminal_before = conn.execute(
        """SELECT payload_json FROM strategy_run_ledger_order
           WHERE run_id=? AND order_id=?""",
        ("run-stale-cursor", "order-stale-cursor")).fetchone()[0]
    stale_worker_payload = dict(original)
    execution._mark_bar_attempt(
        "run-stale-cursor", "order-stale-cursor", stale_worker_payload,
        "2026-12-08 10:05:00")
    terminal_after = conn.execute(
        """SELECT status,payload_json FROM strategy_run_ledger_order
           WHERE run_id=? AND order_id=?""",
        ("run-stale-cursor", "order-stale-cursor")).fetchone()

    assert terminal_after[0] == "cancelled"
    assert terminal_after[1] == terminal_before
    assert json.loads(terminal_after[1])["cancel_reason"] == "operator_cancel"
    assert json.loads(terminal_after[1])["reserved_cash_remaining"] == 0.0
    conn.close()

def test_record_fill_replay_requires_identical_payload_for_same_fill_id(monkeypatch):
    conn = sqlite3.connect(":memory:")
    monkeypatch.setattr(store, "connect", lambda: conn)
    strategy_run_ledger.initialize_account("run-fill-replay", 100000, 8)
    conn.execute(
        """INSERT INTO strategy_run_ledger_fill
           (run_id,fill_id,order_id,code,side,bar_end,price,quantity,fee,occurred_at,payload_json)
           VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
        ("run-fill-replay", "fill-stable", "order-stable", "110001", "BUY",
         "2026-12-08 10:10:00", 100.0, 50, 25.0, "2026-12-08 10:10:00", "{}"))
    conn.commit()
    original = {
        "fill_id": "fill-stable", "order_id": "order-stable", "code": "110001",
        "side": "BUY", "quantity": 50, "price": 100.0, "fee": 25.0,
        "bar_end": "2026-12-08 10:10:00",
    }
    replay = strategy_run_ledger.record_fill("run-fill-replay", original)
    assert replay["duplicate"] is True
    assert replay["applied"] is False

    conflicting = {**original, "quantity": 100}
    with pytest.raises(ValueError, match="成交幂等冲突"):
        strategy_run_ledger.record_fill("run-fill-replay", conflicting)
    assert conn.execute(
        "SELECT COUNT(*) FROM strategy_run_ledger_fill WHERE run_id=? AND fill_id=?",
        ("run-fill-replay", "fill-stable")).fetchone()[0] == 1
    conn.close()

def test_record_event_replay_rejects_conflicting_payload_for_same_event_id(monkeypatch):
    conn = sqlite3.connect(":memory:")
    monkeypatch.setattr(store, "connect", lambda: conn)
    strategy_run_ledger.ensure_schema()
    event_id = "event-stable"
    first = strategy_run_ledger.record_event(
        "run-event-replay", "ORDER_CANCELLED",
        {"order_id": "order-1", "reason": "operator_cancel"},
        code="110001", occurred_at="2026-12-08T10:10:00+08:00",
        event_id=event_id)
    replay = strategy_run_ledger.record_event(
        "run-event-replay", "ORDER_CANCELLED",
        {"order_id": "order-1", "reason": "operator_cancel"},
        code="110001", occurred_at="2026-12-08T10:10:00+08:00",
        event_id=event_id)
    assert first == replay
    with pytest.raises(ValueError, match="事件幂等冲突"):
        strategy_run_ledger.record_event(
            "run-event-replay", "ORDER_CANCELLED",
            {"order_id": "order-1", "reason": "different_reason"},
            code="110001", occurred_at="2026-12-08T10:10:00+08:00",
            event_id=event_id)
    assert conn.execute(
        "SELECT COUNT(*) FROM strategy_run_ledger_event WHERE run_id=? AND event_id=?",
        ("run-event-replay", event_id)).fetchone()[0] == 1
    conn.close()

def test_run_ledger_repository_owns_repeatable_signal_id_migration(monkeypatch):
    conn = sqlite3.connect(":memory:")
    monkeypatch.setattr(store, "connect", lambda: conn)
    # Simulate the pre-migration V1 database: the order table exists but has
    # no signal_id column or its supporting uniqueness/index definitions.
    conn.execute(
        """CREATE TABLE strategy_run_ledger_order(
             run_id TEXT NOT NULL, order_id TEXT NOT NULL, code TEXT NOT NULL,
             side TEXT NOT NULL, status TEXT NOT NULL, quantity INTEGER NOT NULL,
             filled INTEGER NOT NULL DEFAULT 0, signal_at TEXT NOT NULL,
             updated_at TEXT NOT NULL, payload_json TEXT NOT NULL DEFAULT '{}',
             PRIMARY KEY(run_id,order_id))""")
    conn.commit()

    strategy_run_ledger.ensure_schema()
    columns = {row[1] for row in conn.execute(
        "PRAGMA table_info(strategy_run_ledger_order)").fetchall()}
    indexes = {row[1] for row in conn.execute(
        "PRAGMA index_list(strategy_run_ledger_order)").fetchall()}
    assert "signal_id" in columns
    assert "uq_run_order_signal" in indexes
    assert "idx_run_order_queue" in indexes

    # Repeated initialization must be safe and must not attempt duplicate ALTERs.
    strategy_run_ledger.ensure_schema()
    assert "signal_id" in {
        row[1] for row in conn.execute(
            "PRAGMA table_info(strategy_run_ledger_order)").fetchall()
    }
    conn.close()

def _seed_pending_sell_for_recovery(monkeypatch, run_id, sell_quantity=100):
    conn = sqlite3.connect(":memory:")
    monkeypatch.setattr(store, "connect", lambda: conn)
    strategy_run_ledger.ensure_schema()
    strategy_run_ledger.initialize_account(run_id, 100000, 8)
    conn.execute(
        """INSERT INTO strategy_run_ledger_order
           (run_id,order_id,code,side,status,quantity,filled,signal_at,updated_at,payload_json)
           VALUES(?,?,'110001','BUY','filled',100,100,'2026-12-08 10:00:00','','{}')""",
        (run_id, f"{run_id}-buy"),
    )
    conn.execute(
        """INSERT INTO strategy_run_ledger_fill
           (run_id,fill_id,order_id,code,side,bar_end,price,quantity,fee,occurred_at,payload_json)
           VALUES(?,?,?,'110001','BUY','2026-12-08 10:05:00',100,100,0,
                  '2026-12-08 10:05:00','{}')""",
        (run_id, f"{run_id}-buy-fill", f"{run_id}-buy"),
    )
    conn.execute(
        """INSERT INTO strategy_run_ledger_position
           (run_id,code,trade_id,quantity,avg_price,amount,entry_fee,status,
            opened_at,updated_at,payload_json)
           VALUES(?,'110001',?,100,100,10000,0,'open','2026-12-08 10:05:00',
                  '2026-12-08 10:05:00','{}')""",
        (run_id, f"{run_id}-trade"),
    )
    conn.execute(
        """INSERT INTO strategy_run_ledger_order
           (run_id,order_id,code,side,status,quantity,filled,signal_at,updated_at,payload_json)
           VALUES(?,?,'110001','SELL','pending',?,0,'2026-12-08 10:10:00','','{}')""",
        (run_id, f"{run_id}-sell", sell_quantity),
    )
    conn.commit()
    return conn


def _apply_sell_fill(run_id, quantity, fill_id="sell-fill"):
    return strategy_run_ledger.record_fill(run_id, {
        "fill_id": fill_id, "order_id": f"{run_id}-sell", "code": "110001",
        "side": "SELL", "quantity": quantity, "price": 110, "fee": 2,
        "bar_end": "2026-12-08 10:15:00",
    })


def test_fill_after_cancel_is_rejected_without_ledger_mutation(monkeypatch):
    run_id = "run-fill-after-cancel"
    conn = _seed_pending_sell_for_recovery(monkeypatch, run_id)
    execution.cancel_order(run_id, f"{run_id}-sell", "operator_cancel")

    with pytest.raises(ValueError, match="状态不匹配"):
        _apply_sell_fill(run_id, 10)

    order = conn.execute(
        "SELECT status,filled FROM strategy_run_ledger_order WHERE run_id=? AND order_id=?",
        (run_id, f"{run_id}-sell"),
    ).fetchone()
    position = conn.execute(
        "SELECT quantity FROM strategy_run_ledger_position WHERE run_id=? AND code='110001'",
        (run_id,),
    ).fetchone()
    assert order == ("cancelled", 0)
    assert position == (100,)
    assert conn.execute(
        "SELECT COUNT(*) FROM strategy_run_ledger_fill WHERE run_id=? AND side='SELL'",
        (run_id,),
    ).fetchone()[0] == 0
    assert execution.audit_run_execution_state(run_id)["ready"] is True
    conn.close()


def test_partial_fill_then_cancel_preserves_fill_and_remaining_position(monkeypatch):
    run_id = "run-partial-then-cancel"
    conn = _seed_pending_sell_for_recovery(monkeypatch, run_id)
    _apply_sell_fill(run_id, 40)

    result = execution.cancel_order(run_id, f"{run_id}-sell", "operator_cancel")
    order = conn.execute(
        "SELECT status,quantity,filled FROM strategy_run_ledger_order WHERE run_id=? AND order_id=?",
        (run_id, f"{run_id}-sell"),
    ).fetchone()
    position = conn.execute(
        "SELECT quantity,status FROM strategy_run_ledger_position WHERE run_id=? AND code='110001'",
        (run_id,),
    ).fetchone()
    account = conn.execute(
        "SELECT available_cash,frozen_cash,realized_pnl FROM strategy_run_ledger_account WHERE run_id=?",
        (run_id,),
    ).fetchone()

    assert result["status"] == "cancelled"
    assert order == ("cancelled", 100, 40)
    assert position == (60, "open")
    assert account == (94398.0, 0.0, 398.0)
    assert execution.audit_run_execution_state(run_id)["ready"] is True
    conn.close()


def test_partial_fill_then_expire_preserves_fill_and_ledger_balances(monkeypatch):
    run_id = "run-partial-then-expire"
    conn = _seed_pending_sell_for_recovery(monkeypatch, run_id)
    _apply_sell_fill(run_id, 40)
    compiled = SimpleNamespace(
        strategy_set=SimpleNamespace(account=SimpleNamespace(order_valid_minutes=10)))
    monkeypatch.setattr(execution, "_compiled", lambda _run: ({"state": "prepared"}, compiled))
    monkeypatch.setattr(execution, "_risk_policy", lambda *_: {})
    result = execution.process_pending_orders(
        run_id, now=datetime(2026, 12, 8, 10, 30, tzinfo=ZoneInfo("Asia/Shanghai")))

    order = conn.execute(
        "SELECT status,quantity,filled FROM strategy_run_ledger_order WHERE run_id=? AND order_id=?",
        (run_id, f"{run_id}-sell"),
    ).fetchone()
    position = conn.execute(
        "SELECT quantity,status FROM strategy_run_ledger_position WHERE run_id=? AND code='110001'",
        (run_id,),
    ).fetchone()
    assert result["outcomes"][0]["status"] == "expired"
    assert order == ("expired", 100, 40)
    assert position == (60, "open")
    assert execution.audit_run_execution_state(run_id)["ready"] is True
    event_types = [item["event_type"] for item in strategy_run_ledger.list_events(run_id)]
    assert "FILL_APPLIED" in event_types and "ORDER_EXPIRED" in event_types
    conn.close()


def test_expiration_after_full_fill_does_not_override_filled_terminal_state(monkeypatch):
    run_id = "run-expire-after-fill"
    conn = _seed_pending_sell_for_recovery(monkeypatch, run_id, sell_quantity=40)
    _apply_sell_fill(run_id, 40)
    compiled = SimpleNamespace(
        strategy_set=SimpleNamespace(account=SimpleNamespace(order_valid_minutes=10)))
    monkeypatch.setattr(execution, "_compiled", lambda _run: ({"state": "prepared"}, compiled))
    monkeypatch.setattr(execution, "_risk_policy", lambda *_: {})
    result = execution.process_pending_orders(
        run_id, now=datetime(2026, 12, 8, 10, 30, tzinfo=ZoneInfo("Asia/Shanghai")))

    order = conn.execute(
        "SELECT status,filled FROM strategy_run_ledger_order WHERE run_id=? AND order_id=?",
        (run_id, f"{run_id}-sell"),
    ).fetchone()
    assert result["outcomes"] == []
    assert order == ("filled", 40)
    assert "ORDER_EXPIRED" not in [
        item["event_type"] for item in strategy_run_ledger.list_events(run_id)
    ]
    assert execution.audit_run_execution_state(run_id)["ready"] is True
    conn.close()


def test_fill_transaction_failure_rolls_back_fill_position_order_account_and_event(monkeypatch):
    run_id = "run-fill-crash-rollback"
    conn = _seed_pending_sell_for_recovery(monkeypatch, run_id)
    conn.execute(
        """CREATE TRIGGER reject_fill_event BEFORE INSERT ON strategy_run_ledger_event
           WHEN NEW.event_type='FILL_APPLIED'
           BEGIN SELECT RAISE(ABORT,'simulated process failure at fill event'); END"""
    )
    conn.commit()

    with pytest.raises(sqlite3.IntegrityError, match="simulated process failure"):
        _apply_sell_fill(run_id, 40, fill_id="crash-fill")

    assert conn.execute(
        "SELECT COUNT(*) FROM strategy_run_ledger_fill WHERE run_id=? AND fill_id='crash-fill'",
        (run_id,),
    ).fetchone()[0] == 0
    assert conn.execute(
        "SELECT quantity,status FROM strategy_run_ledger_position WHERE run_id=? AND code='110001'",
        (run_id,),
    ).fetchone() == (100, "open")
    assert conn.execute(
        "SELECT status,filled FROM strategy_run_ledger_order WHERE run_id=? AND order_id=?",
        (run_id, f"{run_id}-sell"),
    ).fetchone() == ("pending", 0)
    assert conn.execute(
        "SELECT available_cash,frozen_cash,realized_pnl FROM strategy_run_ledger_account WHERE run_id=?",
        (run_id,),
    ).fetchone() == (90000.0, 0.0, 0.0)
    assert conn.execute(
        "SELECT COUNT(*) FROM strategy_run_ledger_event WHERE run_id=? AND event_type='FILL_APPLIED'",
        (run_id,),
    ).fetchone()[0] == 0
    assert execution.audit_run_execution_state(run_id)["ready"] is True
    conn.close()

def test_expiry_worker_reports_concurrent_fill_instead_of_false_expired(monkeypatch):
    run_id = "run-expiry-race-filled"
    conn = _seed_pending_sell_for_recovery(monkeypatch, run_id, sell_quantity=100)
    compiled = SimpleNamespace(
        strategy_set=SimpleNamespace(account=SimpleNamespace(order_valid_minutes=10)))
    monkeypatch.setattr(execution, "_compiled", lambda _run: ({"state": "prepared"}, compiled))
    monkeypatch.setattr(execution, "_risk_policy", lambda *_: {})
    original_list_orders = strategy_run_ledger.list_orders

    def list_orders_then_fill(run, *, limit=500):
        stale_orders = original_list_orders(run, limit=limit)
        # Simulate another worker completing the SELL after this worker read
        # its stale pending snapshot but before it enters the expiry transaction.
        _apply_sell_fill(run_id, 100, fill_id="concurrent-full-fill")
        return stale_orders

    monkeypatch.setattr(strategy_run_ledger, "list_orders", list_orders_then_fill)
    result = execution.process_pending_orders(
        run_id, now=datetime(2026, 12, 8, 10, 30, tzinfo=ZoneInfo("Asia/Shanghai")))

    assert result["outcomes"][0]["status"] == "filled"
    assert conn.execute(
        "SELECT status,filled FROM strategy_run_ledger_order WHERE run_id=? AND order_id=?",
        (run_id, f"{run_id}-sell"),
    ).fetchone() == ("filled", 100)
    assert "ORDER_EXPIRED" not in [
        item["event_type"] for item in strategy_run_ledger.list_events(run_id)
    ]
    assert execution.audit_run_execution_state(run_id)["ready"] is True
    conn.close()

def _seed_pending_buy_with_reservation(monkeypatch, run_id):
    conn = sqlite3.connect(":memory:")
    monkeypatch.setattr(store, "connect", lambda: conn)
    strategy_run_ledger.ensure_schema()
    strategy_run_ledger.initialize_account(run_id, 100000, 8)
    conn.execute(
        """UPDATE strategy_run_ledger_account
           SET available_cash=90000,frozen_cash=10000 WHERE run_id=?""",
        (run_id,),
    )
    conn.execute(
        """INSERT INTO strategy_run_ledger_order
           (run_id,order_id,code,side,status,quantity,filled,signal_at,updated_at,payload_json)
           VALUES(?,?,'110001','BUY','pending',100,0,'2026-12-08 10:00:00','',
                  '{"reserved_cash":10000,"target_notional":10000}')""",
        (run_id, f"{run_id}-buy"),
    )
    conn.commit()
    return conn


def _apply_partial_buy_fill(run_id, fill_id="partial-buy-fill"):
    return strategy_run_ledger.record_fill(run_id, {
        "fill_id": fill_id, "order_id": f"{run_id}-buy", "code": "110001",
        "side": "BUY", "quantity": 40, "price": 100, "fee": 20,
        "bar_end": "2026-12-08 10:05:00",
        "_risk_context": {
            "policy": {
                "max_single_position_pct": 20, "max_total_exposure_pct": 60,
                "max_trade_loss_pct": 2, "max_drawdown_pct": 8,
                "max_quote_age_seconds": 90,
            },
            "stop_loss_pct": 1.2, "position_prices": {},
            "quote_age_seconds": 1,
        },
    })


def test_partial_buy_then_cancel_releases_only_remaining_reservation(monkeypatch):
    run_id = "run-partial-buy-cancel"
    conn = _seed_pending_buy_with_reservation(monkeypatch, run_id)
    _apply_partial_buy_fill(run_id)

    execution.cancel_order(run_id, f"{run_id}-buy", "operator_cancel")
    account = conn.execute(
        "SELECT available_cash,frozen_cash FROM strategy_run_ledger_account WHERE run_id=?",
        (run_id,),
    ).fetchone()
    order = conn.execute(
        "SELECT status,quantity,filled,payload_json FROM strategy_run_ledger_order WHERE run_id=? AND order_id=?",
        (run_id, f"{run_id}-buy"),
    ).fetchone()
    position = conn.execute(
        "SELECT quantity,status FROM strategy_run_ledger_position WHERE run_id=? AND code='110001'",
        (run_id,),
    ).fetchone()

    assert account == (95980.0, 0.0)
    assert order[0:3] == ("cancelled", 100, 40)
    assert json.loads(order[3])["released_cash"] == 6000.0
    assert position == (40, "open")
    # A same-intent retry must not release the remaining reservation twice.
    execution.cancel_order(run_id, f"{run_id}-buy", "operator_cancel")
    assert conn.execute(
        "SELECT available_cash,frozen_cash FROM strategy_run_ledger_account WHERE run_id=?",
        (run_id,),
    ).fetchone() == (95980.0, 0.0)
    assert execution.audit_run_execution_state(run_id)["ready"] is True
    conn.close()


def test_partial_buy_then_expire_releases_only_remaining_reservation(monkeypatch):
    run_id = "run-partial-buy-expire"
    conn = _seed_pending_buy_with_reservation(monkeypatch, run_id)
    _apply_partial_buy_fill(run_id)
    compiled = SimpleNamespace(
        strategy_set=SimpleNamespace(account=SimpleNamespace(order_valid_minutes=10)))
    monkeypatch.setattr(execution, "_compiled", lambda _run: ({"state": "prepared"}, compiled))
    monkeypatch.setattr(execution, "_risk_policy", lambda *_: {})
    result = execution.process_pending_orders(
        run_id, now=datetime(2026, 12, 8, 10, 30, tzinfo=ZoneInfo("Asia/Shanghai")))

    assert result["outcomes"][0]["status"] == "expired"
    assert conn.execute(
        "SELECT available_cash,frozen_cash FROM strategy_run_ledger_account WHERE run_id=?",
        (run_id,),
    ).fetchone() == (95980.0, 0.0)
    order = conn.execute(
        "SELECT status,filled,payload_json FROM strategy_run_ledger_order WHERE run_id=? AND order_id=?",
        (run_id, f"{run_id}-buy"),
    ).fetchone()
    assert order[0:2] == ("expired", 40)
    assert json.loads(order[2])["released_cash"] == 6000.0
    assert conn.execute(
        "SELECT quantity,status FROM strategy_run_ledger_position WHERE run_id=? AND code='110001'",
        (run_id,),
    ).fetchone() == (40, "open")
    assert execution.audit_run_execution_state(run_id)["ready"] is True
    conn.close()

@pytest.mark.parametrize(("crash_stage", "expected_exit_code"), [
    ("event", 73),
    ("commit", 75),
])
def test_process_death_before_fill_commit_recovers_all_ledger_rows_atomically(
    tmp_path, monkeypatch, crash_stage, expected_exit_code,
):
    db_path = str(tmp_path / "process-crash-ledger.db")
    monkeypatch.setattr(store, "DB_PATH", db_path)
    monkeypatch.setattr(store, "_local", threading.local())
    strategy_run_ledger.ensure_schema()
    strategy_run_ledger.initialize_account("run-process-crash", 100000, 8)
    with store.connect() as conn:
        conn.execute(
            """INSERT INTO strategy_run_ledger_order
               (run_id,order_id,code,side,status,quantity,filled,signal_at,updated_at,payload_json)
               VALUES('run-process-crash','run-process-crash-buy','110001','BUY','filled',
                      100,100,'2026-12-08 10:00:00','','{}')"""
        )
        conn.execute(
            """INSERT INTO strategy_run_ledger_fill
               (run_id,fill_id,order_id,code,side,bar_end,price,quantity,fee,occurred_at,payload_json)
               VALUES('run-process-crash','seed-buy-fill','run-process-crash-buy','110001','BUY',
                      '2026-12-08 10:05:00',100,100,0,'2026-12-08 10:05:00','{}')"""
        )
        conn.execute(
            """INSERT INTO strategy_run_ledger_position
               (run_id,code,trade_id,quantity,avg_price,amount,entry_fee,status,
                opened_at,updated_at,payload_json)
               VALUES('run-process-crash','110001','seed-trade',100,100,10000,0,'open',
                      '2026-12-08 10:05:00','2026-12-08 10:05:00','{}')"""
        )
        conn.execute(
            """INSERT INTO strategy_run_ledger_order
               (run_id,order_id,code,side,status,quantity,filled,signal_at,updated_at,payload_json)
               VALUES('run-process-crash','run-process-crash-sell','110001','SELL','pending',
                      100,0,'2026-12-08 10:10:00','','{}')"""
        )
        conn.commit()

    context = multiprocessing.get_context("spawn")
    process = context.Process(
        target=_crash_process_before_fill_event_commit, args=(db_path, crash_stage),
    )
    process.start()
    process.join(timeout=20)
    if process.is_alive():
        process.terminate()
        process.join()
        pytest.fail("crash worker did not reach the injected transaction boundary")
    assert process.exitcode == expected_exit_code

    # Reopen from a fresh connection after SQLite performs hot-journal/WAL recovery.
    with sqlite3.connect(db_path) as recovered:
        assert recovered.execute(
            "SELECT COUNT(*) FROM strategy_run_ledger_fill "
            "WHERE run_id='run-process-crash' AND fill_id='process-crash-fill'"
        ).fetchone()[0] == 0
        assert recovered.execute(
            "SELECT quantity,status FROM strategy_run_ledger_position "
            "WHERE run_id='run-process-crash' AND code='110001'"
        ).fetchone() == (100, "open")
        assert recovered.execute(
            "SELECT status,filled FROM strategy_run_ledger_order "
            "WHERE run_id='run-process-crash' AND order_id='run-process-crash-sell'"
        ).fetchone() == ("pending", 0)
        assert recovered.execute(
            "SELECT available_cash,frozen_cash,realized_pnl "
            "FROM strategy_run_ledger_account WHERE run_id='run-process-crash'"
        ).fetchone() == (100000.0, 0.0, 0.0)
        assert recovered.execute(
            "SELECT COUNT(*) FROM strategy_run_ledger_event "
            "WHERE run_id='run-process-crash' AND event_type='FILL_APPLIED'"
        ).fetchone()[0] == 0


def test_run_ledger_legacy_signal_migration_is_safe_across_workers(tmp_path):
    db_path = str(tmp_path / "run-ledger-workers.sqlite")
    with sqlite3.connect(db_path) as connection:
        connection.execute(
            """CREATE TABLE strategy_run_ledger_order(
                 run_id TEXT NOT NULL, order_id TEXT NOT NULL, code TEXT NOT NULL,
                 side TEXT NOT NULL, status TEXT NOT NULL, quantity INTEGER NOT NULL,
                 filled INTEGER NOT NULL DEFAULT 0, signal_at TEXT NOT NULL,
                 updated_at TEXT NOT NULL, payload_json TEXT NOT NULL DEFAULT '{}',
                 PRIMARY KEY(run_id,order_id))"""
        )
        connection.execute(
            """INSERT INTO strategy_run_ledger_order
               (run_id,order_id,code,side,status,quantity,filled,signal_at,updated_at,payload_json)
               VALUES('legacy-run','legacy-order','110001','BUY','pending',10,0,'t0','t0','{}')"""
        )

    context = multiprocessing.get_context("spawn")
    result_queue = context.Queue()
    workers = [
        context.Process(target=_run_ledger_schema_init_worker, args=(db_path, result_queue))
        for _ in range(6)
    ]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(60)
        assert not worker.is_alive(), "run ledger schema worker timed out"
        assert worker.exitcode == 0
    results = [result_queue.get(timeout=5) for _ in workers]
    assert all(result == ("ok", True, True, True) for result in results), results
    with sqlite3.connect(db_path) as connection:
        row = connection.execute(
            "SELECT run_id,order_id,quantity,filled FROM strategy_run_ledger_order"
        ).fetchone()
        assert row == ("legacy-run", "legacy-order", 10, 0)
        assert "signal_id" in {
            item[1] for item in connection.execute(
                "PRAGMA table_info(strategy_run_ledger_order)"
            ).fetchall()
        }
