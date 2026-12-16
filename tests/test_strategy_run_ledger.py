from __future__ import annotations

import sqlite3

import pytest

from stock_analysis import strategy_run_ledger as ledger
from stock_analysis.strategy_combo_exit_runtime import evaluate_and_queue_macd_exit
from stock_analysis.strategy_sell_policy import MacdSellPolicy


@pytest.fixture
def memory_store(monkeypatch):
    conn = sqlite3.connect(":memory:")
    monkeypatch.setattr(ledger.store, "connect", lambda: conn)
    yield conn
    conn.close()


def test_run_accounts_are_isolated_and_initialization_is_idempotent(memory_store):
    first = ledger.initialize_account("run-a", 100_000, 8)
    again = ledger.initialize_account("run-a", 100_000, 8)
    second = ledger.initialize_account("run-b", 250_000, 6)

    assert first["available_cash"] == 100_000
    assert again["initial_cash"] == 100_000
    assert second["available_cash"] == 250_000
    assert ledger.get_account("run-a")["max_drawdown_pct"] == 8
    assert ledger.get_account("run-b")["max_drawdown_pct"] == 6


def test_events_are_scoped_to_run_and_deduplicated(memory_store):
    event_id = ledger.record_event("run-a", "BUY_SIGNAL", {"reason": "test"},
                                   code="110001", event_id="evt-1")
    ledger.record_event("run-a", "BUY_SIGNAL", {"reason": "duplicate"},
                        code="110001", event_id="evt-1")
    ledger.record_event("run-b", "BUY_SIGNAL", {"reason": "other"},
                        code="110001", event_id="evt-1")

    assert event_id == "evt-1"
    assert len(ledger.list_events("run-a")) == 1
    assert ledger.list_events("run-a")[0]["payload"]["reason"] == "test"
    assert len(ledger.list_events("run-b")) == 1
    assert ledger.list_events("run-b")[0]["payload"]["reason"] == "other"


def test_v1_run_ledger_fill_rows_are_append_only(memory_store):
    ledger.initialize_account("run-a", 100_000, 8)
    memory_store.execute(
        """INSERT INTO strategy_run_ledger_fill
           (run_id,fill_id,order_id,code,side,bar_end,price,quantity,fee,occurred_at,payload_json)
           VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
        ("run-a", "fill-immutable", "order-1", "110001", "BUY",
         "2026-12-16T09:35:00", 100, 10, 1, "2026-12-16T09:35:00", "{}"),
    )
    memory_store.commit()
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        memory_store.execute(
            "UPDATE strategy_run_ledger_fill SET price=101 WHERE run_id='run-a' AND fill_id='fill-immutable'"
        )
    memory_store.rollback()
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        memory_store.execute(
            "DELETE FROM strategy_run_ledger_fill WHERE run_id='run-a' AND fill_id='fill-immutable'"
        )
    memory_store.rollback()


def test_buy_risk_preflight_fails_closed_on_limits_and_stale_quotes():
    # 根因修复（测试数据边界问题）：原 fixture current_exposure=40_000 +
    # proposed_notional=20_000 = 权益的恰好 60%，而实现按“超过上限”用严格大于
    # （达到上限不算超过），因此“组合总仓位超过上限”永远不会触发，断言失败。
    # 行情过期与仓位超限是并列收集 reasons、不存在短路阻断，故只需把现有仓位
    # 提高到真正超限（45_000+20_000=65% > 60%），保留 quote_age_seconds=120
    # 以同时验证行情新鲜度闸门。
    result = ledger.evaluate_order_risk(
        equity=100_000, available_cash=50_000, current_exposure=45_000,
        proposed_notional=20_000, stop_loss_pct=2,
        max_single_position_pct=25, max_total_exposure_pct=60,
        max_trade_loss_pct=2, current_drawdown_pct=1, max_drawdown_pct=8,
        quote_age_seconds=120, max_quote_age_seconds=90,
    )

    assert result["allowed"] is False
    assert "行情数据过期，禁止新开仓" in result["reasons"]
    assert "组合总仓位超过上限" in result["reasons"]


def test_buy_risk_preflight_accepts_within_limits():
    result = ledger.evaluate_order_risk(
        equity=100_000, available_cash=50_000, current_exposure=20_000,
        proposed_notional=10_000, stop_loss_pct=2,
        max_single_position_pct=15, max_total_exposure_pct=60,
        max_trade_loss_pct=2, current_drawdown_pct=1, max_drawdown_pct=8,
        quote_age_seconds=10, max_quote_age_seconds=90,
    )

    assert result["allowed"] is True
    assert result["estimated_trade_loss_pct"] == pytest.approx(0.2)
    assert result["paper_only"] is True


def test_equity_snapshots_track_peak_and_drawdown_per_run(memory_store):
    ledger.initialize_account("run-a", 100_000, 8)
    ledger.initialize_account("run-b", 50_000, 5)

    first = ledger.record_equity("run-a", 100_000, 10_000, "2026-12-08T10:00:00")
    second = ledger.record_equity("run-a", 95_000, 5_000, "2026-12-08T10:05:00")
    other = ledger.record_equity("run-b", 50_000, 0, "2026-12-08T10:05:00")

    assert first["equity"] == 110_000
    assert second["peak_equity"] == 110_000
    assert second["drawdown_pct"] == pytest.approx(9.090909, rel=1e-5)
    assert second["drawdown_breached"] is True
    assert other["peak_equity"] == 50_000



def test_run_scoped_sell_order_and_fill_are_atomic_idempotent_and_isolated(memory_store):
    ledger.initialize_account("run-a", 100_000, 8)
    ledger.initialize_account("run-b", 100_000, 8)
    memory_store.execute(
        """INSERT INTO strategy_run_ledger_position
           (run_id,code,trade_id,quantity,avg_price,amount,entry_fee,status,opened_at,updated_at,payload_json)
           VALUES('run-a','110001','trade-a',100,100,10000,10,'open',
                  '2026-12-08T09:35:00','2026-12-08T09:35:00','{}')"""
    )
    memory_store.commit()
    order = {
        "order_id": "sell-a-1", "code": "110001", "side": "SELL",
        "quantity": 40, "signal_at": "2026-12-08T10:00:00",
        "reason": "MACD 5m dead cross first tranche",
    }
    queued = ledger.queue_sell_order("run-a", order)
    assert queued["queued"] is True
    duplicate_queue = ledger.queue_sell_order("run-a", {**order, "order_id": "sell-a-2"})
    assert duplicate_queue["queued"] is False
    assert duplicate_queue["reason"] == "已有未完成SELL委托"

    with pytest.raises(ValueError, match="没有可卖出的持仓"):
        ledger.queue_sell_order("run-b", {**order, "order_id": "sell-b-1"})

    fill = {
        "fill_id": "fill-a-1", "order_id": "sell-a-1", "code": "110001",
        "side": "SELL", "quantity": 40, "price": 110, "fee": 5,
        "bar_end": "2026-12-08T10:05:00",
    }
    applied = ledger.record_fill("run-a", fill)
    assert applied["applied"] is True
    assert applied["position_quantity"] == 60
    assert applied["cash"] == pytest.approx(104_395)
    assert applied["realized_pnl_delta"] == pytest.approx(391)
    duplicate_fill = ledger.record_fill("run-a", fill)
    assert duplicate_fill["duplicate"] is True

    position = ledger.get_position("run-a", "110001")
    assert position["quantity"] == 60
    assert position["amount"] == pytest.approx(6000)
    assert position["entry_fee"] == pytest.approx(6)
    assert ledger.get_account("run-a")["realized_pnl"] == pytest.approx(391)
    assert ledger.get_account("run-b")["available_cash"] == pytest.approx(100_000)
    assert ledger.list_orders("run-a")[0]["status"] == "filled"



def test_run_scoped_macd_exit_queues_and_advances_state_only_after_full_fill(memory_store):
    ledger.initialize_account("run-macd", 100_000, 8)
    memory_store.execute(
        """INSERT INTO strategy_run_ledger_position
           (run_id,code,trade_id,quantity,avg_price,amount,entry_fee,status,opened_at,updated_at,payload_json)
           VALUES('run-macd','110002','trade-macd',100,120,12000,10,'open',
                  '2026-12-08T09:35:00','2026-12-08T09:35:00','{}')"""
    )
    memory_store.commit()
    snapshot = {
        "ready": True, "dif5": -0.02, "dea5": -0.01,
        "prev_dif5": 0.01, "prev_dea5": 0.0, "hist5": -0.02, "j": 90,
        "trend_ready": True, "dif30": 0.1, "dea30": 0.05,
        "prev_dif30": 0.12, "prev_dea30": 0.04,
        "hist30": 0.02, "prev_hist30": 0.03,
    }
    policy = MacdSellPolicy(profit_protection="none")
    result = evaluate_and_queue_macd_exit(
        "run-macd", "110002", policy, snapshot,
        price=130, occurred_at="2026-12-08T10:00:00",
    )
    assert result["action"] == "sell_order_queued"
    assert result["quantity"] == 50
    order = ledger.list_orders("run-macd")[0]
    assert order["payload"]["macd_exit_stage"] == "first_partial"

    # A partial fill does not mark the first tranche complete.
    partial = ledger.record_fill("run-macd", {
        "fill_id": "macd-fill-1", "order_id": result["order_id"], "code": "110002",
        "side": "SELL", "quantity": 20, "price": 130, "fee": 2,
        "bar_end": "2026-12-08T10:05:00",
    })
    assert partial["position_quantity"] == 80
    assert ledger.get_position("run-macd", "110002")["payload"].get("macd_exit_state") is None

    # Complete the remaining 30 of the first tranche.
    complete = ledger.record_fill("run-macd", {
        "fill_id": "macd-fill-2", "order_id": result["order_id"], "code": "110002",
        "side": "SELL", "quantity": 30, "price": 130, "fee": 2,
        "bar_end": "2026-12-08T10:10:00",
    })
    assert complete["position_quantity"] == 50
    exit_state = ledger.get_position("run-macd", "110002")["payload"]["macd_exit_state"]
    assert exit_state["first_exit_done"] is True
    assert exit_state["peak_after_first_exit"] == 130

def test_run_ledger_base_schema_and_migrations_roll_back_as_one_unit(tmp_path, monkeypatch):
    path = tmp_path / "legacy-duplicate-signal.sqlite"
    conn = sqlite3.connect(path)
    conn.execute("""CREATE TABLE strategy_run_ledger_order(
        run_id TEXT, signal_id TEXT, status TEXT, side TEXT, signal_at TEXT)""")
    conn.executemany(
        "INSERT INTO strategy_run_ledger_order VALUES(?,?,?,?,?)",
        [("run-a", "duplicate", "pending", "BUY", "t0"),
         ("run-b", "duplicate", "pending", "BUY", "t1")],
    )
    conn.commit()
    monkeypatch.setattr(ledger.store, "connect", lambda: conn)

    with pytest.raises(sqlite3.IntegrityError):
        ledger.ensure_schema()

    assert conn.in_transaction is False
    tables = {
        row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
    }
    assert "strategy_run_ledger_order" in tables
    assert "strategy_run_ledger_account" not in tables
    assert "strategy_run_ledger_fill" not in tables
    assert conn.execute(
        "SELECT COUNT(*) FROM strategy_run_ledger_order"
    ).fetchone()[0] == 2
    conn.close()

