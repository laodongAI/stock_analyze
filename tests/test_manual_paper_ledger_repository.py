import multiprocessing
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest

from infrastructure.repositories.fusion_paper_ledger import FusionPaperLedgerRepository
from infrastructure.repositories.manual_paper_ledger import ManualPaperLedgerRepository
from application.services.manual_paper_matching import ManualPaperMatchingService
from stock_analysis.config import BOND_COST
from stock_analysis import store




def _buy_fill_plan(order, position, max_quantity=50, price=99.0, fee=1.0, slippage=0.001):
    remaining = int(order["requested_quantity"]) - int(order["filled_quantity"])
    quantity = min(int(max_quantity), remaining) // 10 * 10
    if quantity < 10:
        return {"filled": False, "reason": "no_remaining_quantity"}
    reserve_part = float(order["reserved_cash"]) * quantity / max(remaining, 1)
    cash_cost = price * quantity + fee
    if cash_cost > reserve_part + 0.02:
        return {"filled": False, "reason": "reserved_cash_insufficient"}
    if position:
        old_qty = int(position["quantity"])
        new_qty = old_qty + quantity
        average_cost = (float(position["average_cost"]) * old_qty + price * quantity) / new_qty
        entry_fee = float(position["entry_fee"]) + fee
    else:
        new_qty, average_cost, entry_fee = quantity, price, fee
    return {
        "filled": True, "quantity": quantity, "price": price, "fee": fee,
        "slippage": slippage, "reserve_part": reserve_part, "cash_cost": cash_cost,
        "position_quantity": new_qty, "average_cost": average_cost, "entry_fee": entry_fee,
    }




def _sell_fill_plan(order, position, max_quantity=20, price=105.0, fee=1.0, slippage=0.001):
    quantity = min(
        int(max_quantity),
        int(order["requested_quantity"]) - int(order["filled_quantity"]),
        int(order["reserved_quantity"]),
        int(position["quantity"]),
    ) // 10 * 10
    allocated = float(position["entry_fee"]) * quantity / int(position["quantity"])
    gross = price * quantity
    pnl = gross - fee - float(position["average_cost"]) * quantity - allocated
    return {
        "filled": True, "quantity": quantity, "price": price, "fee": fee,
        "slippage": slippage, "position_quantity": int(position["quantity"]) - quantity,
        "entry_fee": float(position["entry_fee"]) - allocated,
        "realized_pnl": pnl, "cash_proceeds": gross - fee,
    }


def _stop_fill_plan(stop, position, cap=50, open_price=94.0, slippage=0.001):
    quantity = min(
        int(stop["requested_quantity"]) - int(stop["filled_quantity"]),
        int(cap), int(position["quantity"]),
    ) // 10 * 10
    if quantity < 10:
        return {"filled": False, "reason": "below_lot"}
    price = max(0.001, min(open_price, float(stop["stop_price"])) * (1 - slippage))
    gross = price * quantity
    fee = max(gross * 0.0001, 1.0) + gross * 0.0005
    allocated = float(position["entry_fee"]) * quantity / int(position["quantity"])
    pnl = gross - fee - float(position["average_cost"]) * quantity - allocated
    return {
        "filled": True, "quantity": quantity, "price": price, "fee": fee,
        "slippage": slippage, "position_quantity": int(position["quantity"]) - quantity,
        "entry_fee": float(position["entry_fee"]) - allocated,
        "realized_pnl": pnl, "cash_proceeds": gross - fee,
    }


def _manual_memory_db(monkeypatch):
    connection = sqlite3.connect(":memory:", check_same_thread=False)
    connection.row_factory = sqlite3.Row
    monkeypatch.setattr(store, "connect", lambda: connection)
    repo = FusionPaperLedgerRepository()
    repo.ensure_schema()
    account = repo.create_manual_paper_account("manual-repository-test", 100_000)
    return ManualPaperLedgerRepository(), connection, account


def test_manual_repository_create_cancel_and_order_query_preserve_cash_reservations(monkeypatch):
    repo, conn, account = _manual_memory_db(monkeypatch)
    now = datetime.now(timezone.utc)
    order = repo.create_order(
        account["account_id"], "123001", "BUY", 100, 100,
        (now - timedelta(minutes=1)).isoformat(),
        (now + timedelta(minutes=30)).isoformat(),
        "risk-bounded-buy", stop_price=99,
    )
    assert order["status"] == "pending"
    assert order["reserved_cash"] > 0
    before = conn.execute(
        "SELECT available_cash,frozen_cash FROM fusion_manual_account WHERE account_id=?",
        (account["account_id"],),
    ).fetchone()
    assert before[0] == pytest.approx(100_000 - order["reserved_cash"])
    assert before[1] == pytest.approx(order["reserved_cash"])

    listed = repo.list_orders(account["account_id"])["orders"]
    assert listed[0]["order_id"] == order["order_id"]
    assert listed[0]["stop_status"] == "waiting_buy_fill"
    assert listed[0]["stop_requested_quantity"] == 0

    cancelled = repo.cancel_order(order["order_id"])
    assert cancelled["status"] == "cancelled"
    assert cancelled["released_cash"] == pytest.approx(order["reserved_cash"])
    after = conn.execute(
        "SELECT available_cash,frozen_cash FROM fusion_manual_account WHERE account_id=?",
        (account["account_id"],),
    ).fetchone()
    assert after[0] == pytest.approx(100_000)
    assert after[1] == pytest.approx(0)


def test_manual_repository_sell_order_reserves_position_and_fill_query_includes_stop_fills(monkeypatch):
    repo, conn, account = _manual_memory_db(monkeypatch)
    now = datetime.now(timezone.utc)
    conn.execute(
        """INSERT INTO fusion_manual_position
           (position_id,account_id,code,quantity,average_cost,entry_fee,last_price,
            realized_pnl,opened_at,updated_at)
           VALUES('manual-pos',?,'123001',30,100,3,101,0,?,?)""",
        (account["account_id"], now.isoformat(), now.isoformat()),
    )
    conn.commit()
    sell = repo.create_order(
        account["account_id"], "123001", "SELL", 105, 20,
        (now - timedelta(minutes=1)).isoformat(),
        (now + timedelta(minutes=30)).isoformat(),
    )
    assert sell["reserved_quantity"] == 20
    conn.execute(
        """INSERT INTO fusion_manual_order
           (order_id,account_id,code,side,order_type,limit_price,requested_quantity,
            filled_quantity,reserved_cash,reserved_quantity,status,signal_at,expires_at,
            reason,created_at,updated_at)
           VALUES('parent-stop',?,'123001','BUY','LIMIT',100,10,10,0,0,'filled',?,?,?, ?,?)""",
        (account["account_id"], now.isoformat(), now.isoformat(), "stop", now.isoformat(), now.isoformat()),
    )
    conn.execute(
        """INSERT INTO fusion_manual_stop
           (stop_id,parent_order_id,account_id,code,stop_price,requested_quantity,
            filled_quantity,status,created_at,updated_at)
           VALUES('stop-1','parent-stop',?,'123001',98,10,10,'filled',?,?)""",
        (account["account_id"], now.isoformat(), now.isoformat()),
    )
    conn.execute(
        """INSERT INTO fusion_manual_stop_fill
           (fill_id,stop_id,bar_at,price,quantity,fee,slippage,created_at)
           VALUES('stop-fill-1','stop-1',?,97,10,1,0.001,?)""",
        (now.isoformat(), now.isoformat()),
    )
    conn.commit()

    fills = repo.list_fills(account["account_id"])["fills"]
    assert len(fills) == 1
    assert fills[0]["fill_id"] == "stop-fill-1"
    assert fills[0]["stop_loss"] is True

    cancelled = repo.cancel_order(sell["order_id"])
    assert cancelled["released_quantity"] == 20
    assert cancelled["released_cash"] == 0
    assert conn.execute(
        "SELECT reserved_quantity,status FROM fusion_manual_order WHERE order_id=?",
        (sell["order_id"],),
    ).fetchone()[:] == (0, "cancelled")


def test_manual_repository_rejects_risk_over_budget_without_reserving_cash(monkeypatch):
    repo, conn, account = _manual_memory_db(monkeypatch)
    now = datetime.now(timezone.utc)
    with pytest.raises(ValueError, match="2%上限"):
        repo.create_order(
            account["account_id"], "123001", "BUY", 100, 10_000,
            (now - timedelta(minutes=1)).isoformat(),
            (now + timedelta(minutes=30)).isoformat(),
            "too-large", stop_price=99,
        )
    cash = conn.execute(
        "SELECT available_cash,frozen_cash FROM fusion_manual_account WHERE account_id=?",
        (account["account_id"],),
    ).fetchone()
    assert tuple(cash) == (100_000, 0)
    assert conn.execute("SELECT COUNT(*) FROM fusion_manual_order").fetchone()[0] == 0


def test_manual_repository_matching_expires_orders_and_releases_frozen_cash(monkeypatch):
    repo, conn, account = _manual_memory_db(monkeypatch)
    now = datetime.now(timezone.utc)
    order = repo.create_order(
        account["account_id"], "123001", "BUY", 100, 100,
        (now - timedelta(minutes=10)).isoformat(),
        (now - timedelta(minutes=1)).isoformat(),
        "expired-buy", stop_price=99,
    )
    service = ManualPaperMatchingService(
        ledger_repository=repo,
        market_bar_reader=lambda code, period: None,
        volume_validator=lambda metadata, period: {"trusted": True},
        cost_model=BOND_COST,
        clock=lambda: now,
    )
    result = service.match_pending(period="1")
    assert result["expired"] == [order["order_id"]]
    state = conn.execute(
        "SELECT status,reserved_cash FROM fusion_manual_order WHERE order_id=?",
        (order["order_id"],),
    ).fetchone()
    assert state[0] == "expired"
    assert state[1] == 0
    cash = conn.execute(
        "SELECT available_cash,frozen_cash FROM fusion_manual_account WHERE account_id=?",
        (account["account_id"],),
    ).fetchone()
    assert tuple(cash) == (100_000, 0)

def test_manual_repository_expiry_is_atomic_and_idempotent(monkeypatch):
    repo, conn, account = _manual_memory_db(monkeypatch)
    now = datetime.now(timezone.utc)
    order = repo.create_order(
        account["account_id"], "123001", "BUY", 100, 100,
        (now - timedelta(minutes=10)).isoformat(),
        (now + timedelta(minutes=30)).isoformat(),
        "atomic-expiry", stop_price=99,
    )

    first = repo.expire_order(order["order_id"])
    second = repo.expire_order(order["order_id"])

    assert first["status"] == "expired"
    assert first["released_cash"] == pytest.approx(order["reserved_cash"])
    assert second["released_cash"] == 0
    state = conn.execute(
        "SELECT status,reserved_cash,reserved_quantity FROM fusion_manual_order WHERE order_id=?",
        (order["order_id"],),
    ).fetchone()
    assert tuple(state) == ("expired", 0, 0)
    cash = conn.execute(
        "SELECT available_cash,frozen_cash FROM fusion_manual_account WHERE account_id=?",
        (account["account_id"],),
    ).fetchone()
    assert tuple(cash) == pytest.approx((100_000, 0))




def test_manual_repository_atomic_buy_fill_and_stop_fill_share_authoritative_state(monkeypatch):
    repo, conn, account = _manual_memory_db(monkeypatch)
    now = datetime.now(timezone.utc)
    order = repo.create_order(
        account["account_id"], "123001", "BUY", 100, 100,
        (now - timedelta(minutes=1)).isoformat(),
        (now + timedelta(minutes=30)).isoformat(),
        "atomic-fill", stop_price=95,
    )

    buy = repo.apply_manual_order_fill(
        order_id=order["order_id"], bar_at=now.isoformat(),
        fill_calculator=lambda current, position: _buy_fill_plan(current, position, 50),
    )
    assert buy["filled"] is True
    assert buy["status"] == "partial"
    position = conn.execute(
        "SELECT quantity,average_cost,entry_fee FROM fusion_manual_position WHERE account_id=? AND code='123001'",
        (account["account_id"],),
    ).fetchone()
    assert int(position[0]) == 50
    stop = conn.execute(
        "SELECT stop_id,requested_quantity,status FROM fusion_manual_stop WHERE parent_order_id=?",
        (order["order_id"],),
    ).fetchone()
    assert tuple(stop[1:]) == (50, "active")

    # A conflicting discretionary sell reserves part of the same position.
    sell = repo.create_order(
        account["account_id"], "123001", "SELL", 110, 20,
        (now - timedelta(minutes=1)).isoformat(),
        (now + timedelta(minutes=30)).isoformat(),
        "conflicts-with-protective-stop",
    )
    assert sell["reserved_quantity"] == 20

    trigger_at = (now + timedelta(minutes=1)).isoformat()
    triggered = repo.trigger_manual_stop(stop[0], trigger_at)
    assert triggered["triggered"] is True
    parent_state = conn.execute(
        "SELECT status,reserved_cash FROM fusion_manual_order WHERE order_id=?",
        (order["order_id"],),
    ).fetchone()
    assert tuple(parent_state) == ("cancelled", 0)
    sell_state = conn.execute(
        "SELECT status,reserved_quantity FROM fusion_manual_order WHERE order_id=?",
        (sell["order_id"],),
    ).fetchone()
    assert tuple(sell_state) == ("cancelled", 0)
    assert conn.execute(
        "SELECT frozen_cash FROM fusion_manual_account WHERE account_id=?",
        (account["account_id"],),
    ).fetchone()[0] == pytest.approx(0)
    # Trigger state is durable, but its Bar remains replayable until fill/no-fill commits.
    assert conn.execute(
        "SELECT last_checked_at FROM fusion_manual_stop WHERE stop_id=?", (stop[0],)
    ).fetchone()[0] == now.isoformat()
    stop_fill = repo.apply_manual_stop_fill(
        stop_id=stop[0], bar_at=trigger_at,
        fill_calculator=lambda current, position: _stop_fill_plan(current, position, 20),
    )
    assert stop_fill["filled"] is True
    assert stop_fill["quantity"] == 20
    assert stop_fill["status"] == "triggered"

    duplicate = repo.apply_manual_stop_fill(
        stop_id=stop[0], bar_at=trigger_at,
        fill_calculator=lambda current, position: _stop_fill_plan(current, position, 50),
    )
    assert duplicate == {**stop_fill, "idempotent_replay": True}
    assert conn.execute(
        "SELECT COUNT(*) FROM fusion_manual_stop_fill WHERE stop_id=?", (stop[0],)
    ).fetchone()[0] == 1

    second_bar = (now + timedelta(minutes=2)).isoformat()
    final_fill = repo.apply_manual_stop_fill(
        stop_id=stop[0], bar_at=second_bar,
        fill_calculator=lambda current, position: _stop_fill_plan(current, position, 50),
    )
    assert final_fill["filled"] is True
    assert final_fill["quantity"] == 30
    assert final_fill["status"] == "filled"
    assert conn.execute(
        "SELECT quantity FROM fusion_manual_position WHERE account_id=? AND code='123001'",
        (account["account_id"],),
    ).fetchone()[0] == 0
    assert conn.execute(
        "SELECT status,filled_quantity FROM fusion_manual_stop WHERE stop_id=?",
        (stop[0],),
    ).fetchone()[:] == ("filled", 50)
    assert conn.execute(
        "SELECT COUNT(*) FROM fusion_manual_stop_fill WHERE stop_id=?", (stop[0],)
    ).fetchone()[0] == 2



def test_manual_repository_calculator_uses_latest_locked_remaining_quantity(monkeypatch):
    repo, conn, account = _manual_memory_db(monkeypatch)
    now = datetime.now(timezone.utc)
    order = repo.create_order(
        account["account_id"], "123001", "BUY", 100, 100,
        (now - timedelta(minutes=1)).isoformat(),
        (now + timedelta(minutes=30)).isoformat(),
        "stale-snapshot", stop_price=95,
    )
    first = repo.apply_manual_order_fill(
        order_id=order["order_id"], bar_at=now.isoformat(),
        fill_calculator=lambda current, position: _buy_fill_plan(current, position, 60),
    )
    assert first["filled"] is True
    assert first["quantity"] == 60

    second = repo.apply_manual_order_fill(
        order_id=order["order_id"], bar_at=(now + timedelta(minutes=1)).isoformat(),
        fill_calculator=lambda current, position: _buy_fill_plan(current, position, 60),
    )
    assert second["filled"] is True
    # The Application calculator receives the current locked order snapshot,
    # so a stale 60-lot candidate is correctly recalculated to the remaining 40.
    assert second["quantity"] == 40
    state = conn.execute(
        "SELECT filled_quantity,status FROM fusion_manual_order WHERE order_id=?",
        (order["order_id"],),
    ).fetchone()
    assert tuple(state) == (100, "filled")
    assert conn.execute(
        "SELECT COUNT(*) FROM fusion_manual_fill WHERE order_id=?",
        (order["order_id"],),
    ).fetchone()[0] == 2



def test_manual_repository_sell_fill_calculation_and_fifo_protection_are_atomic(monkeypatch):
    repo, conn, account = _manual_memory_db(monkeypatch)
    now = datetime.now(timezone.utc)
    conn.execute(
        """INSERT INTO fusion_manual_position
           (position_id,account_id,code,quantity,average_cost,entry_fee,last_price,
            realized_pnl,opened_at,updated_at)
           VALUES('sell-fill-pos',?,'123001',30,100,3,101,0,?,?)""",
        (account["account_id"], now.isoformat(), now.isoformat()),
    )
    conn.execute(
        """INSERT INTO fusion_manual_order
           (order_id,account_id,code,side,order_type,limit_price,requested_quantity,
            filled_quantity,reserved_cash,reserved_quantity,stop_price,risk_amount,risk_pct,
            status,signal_at,expires_at,reason,created_at,updated_at)
           VALUES('sell-parent',?,'123001','BUY','LIMIT',100,20,20,0,0,95,NULL,NULL,
                  'filled',?,?, 'parent',?,?)""",
        (account["account_id"], now.isoformat(), now.isoformat(), now.isoformat(), now.isoformat()),
    )
    conn.execute(
        """INSERT INTO fusion_manual_stop
           (stop_id,parent_order_id,account_id,code,stop_price,requested_quantity,
            filled_quantity,status,created_at,updated_at)
           VALUES('sell-stop','sell-parent',?,'123001',95,20,0,'active',?,?)""",
        (account["account_id"], now.isoformat(), now.isoformat()),
    )
    conn.commit()
    sell = repo.create_order(
        account["account_id"], "123001", "SELL", 105, 20,
        (now - timedelta(minutes=1)).isoformat(),
        (now + timedelta(minutes=30)).isoformat(),
    )

    result = repo.apply_manual_order_fill(
        order_id=sell["order_id"], bar_at=(now + timedelta(minutes=1)).isoformat(),
        fill_calculator=lambda current, position: _sell_fill_plan(current, position),
    )

    assert result["filled"] is True
    assert result["quantity"] == 20
    position = conn.execute(
        "SELECT quantity,entry_fee,realized_pnl FROM fusion_manual_position WHERE position_id='sell-fill-pos'"
    ).fetchone()
    assert tuple(position) == pytest.approx((10, 1, 97))
    stop = conn.execute(
        "SELECT requested_quantity,filled_quantity,status FROM fusion_manual_stop WHERE stop_id='sell-stop'"
    ).fetchone()
    assert tuple(stop) == (0, 0, "cancelled")
    account_cash = conn.execute(
        "SELECT available_cash,realized_pnl FROM fusion_manual_account WHERE account_id=?",
        (account["account_id"],),
    ).fetchone()
    assert tuple(account_cash) == pytest.approx((100_000 + 2_099, 97))



def test_locked_order_snapshot_contains_protective_stop_for_partial_buy_guard(monkeypatch):
    repo, conn, account = _manual_memory_db(monkeypatch)
    now = datetime.now(timezone.utc)
    order = repo.create_order(
        account["account_id"], "123001", "BUY", 100, 100,
        (now - timedelta(minutes=1)).isoformat(),
        (now + timedelta(minutes=30)).isoformat(),
        "partial-stop-guard", stop_price=95,
    )
    first = repo.apply_manual_order_fill(
        order_id=order["order_id"], bar_at=now.isoformat(),
        fill_calculator=lambda current, position: _buy_fill_plan(current, position, 50),
    )
    assert first["filled"] is True

    def reject_if_stop_touched(current, position):
        assert current["stop_price"] == pytest.approx(95)
        if int(current["filled_quantity"]) > 0 and 94.0 <= current["stop_price"]:
            return {"filled": False, "reason": "protective_stop_touched"}
        return _buy_fill_plan(current, position, 50)

    second = repo.apply_manual_order_fill(
        order_id=order["order_id"], bar_at=(now + timedelta(minutes=1)).isoformat(),
        fill_calculator=reject_if_stop_touched,
    )
    assert second == {"filled": False, "reason": "protective_stop_touched"}
    state = conn.execute(
        "SELECT filled_quantity,status FROM fusion_manual_order WHERE order_id=?",
        (order["order_id"],),
    ).fetchone()
    assert tuple(state) == (50, "partial")
    assert conn.execute(
        "SELECT COUNT(*) FROM fusion_manual_fill WHERE order_id=?", (order["order_id"],)
    ).fetchone()[0] == 1



def test_manual_repository_rolls_back_inconsistent_application_position_plan(monkeypatch):
    repo, conn, account = _manual_memory_db(monkeypatch)
    now = datetime.now(timezone.utc)
    order = repo.create_order(
        account["account_id"], "123001", "BUY", 100, 100,
        (now - timedelta(minutes=1)).isoformat(),
        (now + timedelta(minutes=30)).isoformat(),
        "invalid-position-plan", stop_price=95,
    )
    before = tuple(conn.execute(
        "SELECT available_cash,frozen_cash FROM fusion_manual_account WHERE account_id=?",
        (account["account_id"],),
    ).fetchone())

    def inconsistent(current, position):
        plan = _buy_fill_plan(current, position, 50)
        plan["position_quantity"] += 10
        return plan

    with pytest.raises(ValueError, match="position quantity does not reconcile"):
        repo.apply_manual_order_fill(
            order_id=order["order_id"], bar_at=now.isoformat(),
            fill_calculator=inconsistent,
        )

    after = tuple(conn.execute(
        "SELECT available_cash,frozen_cash FROM fusion_manual_account WHERE account_id=?",
        (account["account_id"],),
    ).fetchone())
    assert after == before
    assert conn.execute(
        "SELECT COUNT(*) FROM fusion_manual_fill WHERE order_id=?", (order["order_id"],)
    ).fetchone()[0] == 0
    assert conn.execute(
        "SELECT COUNT(*) FROM fusion_manual_position WHERE account_id=? AND code='123001'",
        (account["account_id"],),
    ).fetchone()[0] == 0



def test_stop_fill_reduces_other_active_protection_fifo_in_same_transaction(monkeypatch):
    repo, conn, account = _manual_memory_db(monkeypatch)
    now = datetime.now(timezone.utc)
    conn.execute(
        """INSERT INTO fusion_manual_position
           (position_id,account_id,code,quantity,average_cost,entry_fee,last_price,
            realized_pnl,opened_at,updated_at)
           VALUES('fifo-position',?,'123001',100,100,10,100,0,?,?)""",
        (account["account_id"], now.isoformat(), now.isoformat()),
    )
    for order_id in ("parent-current", "parent-other"):
        conn.execute(
            """INSERT INTO fusion_manual_order
               (order_id,account_id,code,side,order_type,limit_price,requested_quantity,
                filled_quantity,reserved_cash,reserved_quantity,status,signal_at,expires_at,
                reason,created_at,updated_at)
               VALUES(?,?,'123001','BUY','LIMIT',100,50,50,0,0,'filled',?,?,?, ?,?)""",
            (order_id, account["account_id"], now.isoformat(), now.isoformat(),
             "fifo-test", now.isoformat(), now.isoformat()),
        )
    conn.execute(
        """INSERT INTO fusion_manual_stop
           (stop_id,parent_order_id,account_id,code,stop_price,requested_quantity,
            filled_quantity,status,created_at,updated_at)
           VALUES('stop-current','parent-current',?,'123001',95,50,0,'triggered',?,?)""",
        (account["account_id"], now.isoformat(), now.isoformat()),
    )
    conn.execute(
        """INSERT INTO fusion_manual_stop
           (stop_id,parent_order_id,account_id,code,stop_price,requested_quantity,
            filled_quantity,status,created_at,updated_at)
           VALUES('stop-other','parent-other',?,'123001',94,50,0,'active',?,?)""",
        (account["account_id"], now.isoformat(), now.isoformat()),
    )
    conn.commit()

    result = repo.apply_manual_stop_fill(
        stop_id="stop-current", bar_at=(now + timedelta(minutes=1)).isoformat(),
        fill_calculator=lambda stop, position: _stop_fill_plan(stop, position, cap=20),
    )

    assert result["filled"] is True
    assert result["quantity"] == 20
    other = conn.execute(
        "SELECT requested_quantity,filled_quantity,status FROM fusion_manual_stop WHERE stop_id='stop-other'"
    ).fetchone()
    assert tuple(other) == (30, 0, "active")
    assert conn.execute(
        "SELECT quantity FROM fusion_manual_position WHERE account_id=? AND code='123001'",
        (account["account_id"],),
    ).fetchone()[0] == 80


def test_stop_trigger_event_is_durable_stable_and_acknowledgeable(monkeypatch):
    repo, conn, account = _manual_memory_db(monkeypatch)
    now = datetime.now(timezone.utc)
    conn.execute(
        """INSERT INTO fusion_manual_position
           (position_id,account_id,code,quantity,average_cost,entry_fee,last_price,
            realized_pnl,opened_at,updated_at)
           VALUES('event-position',?,'123001',30,100,3,100,0,?,?)""",
        (account["account_id"], now.isoformat(), now.isoformat()),
    )
    conn.execute(
        """INSERT INTO fusion_manual_order
           (order_id,account_id,code,side,order_type,limit_price,requested_quantity,
            filled_quantity,reserved_cash,reserved_quantity,status,signal_at,expires_at,
            reason,created_at,updated_at)
           VALUES('event-parent',?,'123001','BUY','LIMIT',100,30,30,0,0,'filled',?,?,?, ?,?)""",
        (account["account_id"], now.isoformat(), now.isoformat(), "event-test",
         now.isoformat(), now.isoformat()),
    )
    conn.execute(
        """INSERT INTO fusion_manual_stop
           (stop_id,parent_order_id,account_id,code,stop_price,requested_quantity,
            filled_quantity,status,created_at,updated_at)
           VALUES('event-stop','event-parent',?,'123001',95,30,0,'active',?,?)""",
        (account["account_id"], now.isoformat(), now.isoformat()),
    )
    conn.commit()

    trigger_at = (now + timedelta(minutes=1)).isoformat()
    first = repo.trigger_manual_stop("event-stop", trigger_at)
    assert first["triggered"] is True
    pending = repo.list_pending_manual_stop_events()
    assert len(pending) == 1
    event_id = pending[0]["event_id"]
    assert pending[0]["payload"]["triggered_at"] == trigger_at
    assert pending[0]["account_id"] == account["account_id"]

    # Simulate a lost response/restart: the event remains queryable with the
    # same id and a repeated trigger cannot create another outbox row.
    replay = repo.trigger_manual_stop("event-stop", trigger_at)
    assert replay == {**first, "triggered": False}
    recovered = repo.list_pending_manual_stop_events()
    assert len(recovered) == 1
    assert recovered[0]["event_id"] == event_id

    assert repo.acknowledge_manual_stop_event(event_id, account_id="wrong-account") is False
    assert repo.list_pending_manual_stop_events() == [recovered[0]]
    assert repo.acknowledge_manual_stop_event(event_id, account_id=account["account_id"]) is True
    assert repo.acknowledge_manual_stop_event(event_id, account_id=account["account_id"]) is False
    assert repo.list_pending_manual_stop_events() == []


def test_manual_partial_buy_cancel_releases_only_unfilled_reservation(monkeypatch):
    repo, conn, account = _manual_memory_db(monkeypatch)
    now = datetime.now(timezone.utc)
    order = repo.create_order(
        account["account_id"], "123001", "BUY", 100, 100,
        (now - timedelta(minutes=1)).isoformat(),
        (now + timedelta(minutes=30)).isoformat(),
        "partial-buy-cancel", stop_price=99,
    )
    fill = repo.apply_manual_order_fill(
        order_id=order["order_id"], bar_at=now.isoformat(),
        fill_calculator=lambda current, position: _buy_fill_plan(
            current, position, max_quantity=50, price=99, fee=1,
        ),
    )
    assert fill["filled"] is True
    assert fill["status"] == "partial"

    before_cancel = conn.execute(
        "SELECT available_cash,frozen_cash FROM fusion_manual_account WHERE account_id=?",
        (account["account_id"],),
    ).fetchone()
    assert before_cancel[1] > 0
    assert before_cancel[1] == pytest.approx(
        conn.execute(
            "SELECT reserved_cash FROM fusion_manual_order WHERE order_id=?",
            (order["order_id"],),
        ).fetchone()[0]
    )

    cancelled = repo.cancel_order(order["order_id"])
    account_after = conn.execute(
        "SELECT available_cash,frozen_cash FROM fusion_manual_account WHERE account_id=?",
        (account["account_id"],),
    ).fetchone()
    order_after = conn.execute(
        "SELECT status,filled_quantity,reserved_cash,reserved_quantity "
        "FROM fusion_manual_order WHERE order_id=?",
        (order["order_id"],),
    ).fetchone()
    position = conn.execute(
        "SELECT quantity FROM fusion_manual_position WHERE account_id=? AND code='123001'",
        (account["account_id"],),
    ).fetchone()

    assert cancelled["status"] == "cancelled"
    assert cancelled["released_cash"] == pytest.approx(before_cancel[1])
    assert tuple(order_after) == ("cancelled", 50, 0, 0)
    assert tuple(account_after) == pytest.approx((100_000 - 99 * 50 - 1, 0))
    assert position[0] == 50



def _manual_file_repositories(tmp_path):
    db_path = str(tmp_path / "manual-paper-restart.sqlite")

    def connect():
        connection = sqlite3.connect(db_path, timeout=20)
        connection.row_factory = sqlite3.Row
        return connection

    fusion = FusionPaperLedgerRepository(connection_factory=connect)
    fusion.ensure_schema()
    account = fusion.create_manual_paper_account("manual-restart-account", 100_000)
    return ManualPaperLedgerRepository(connection_factory=connect), account


def test_manual_cancel_and_expiry_reservations_survive_repository_restart(tmp_path):
    repo, account = _manual_file_repositories(tmp_path)
    now = datetime.now(timezone.utc)
    partial = repo.create_order(
        account["account_id"], "123001", "BUY", 100, 100,
        (now - timedelta(minutes=2)).isoformat(),
        (now + timedelta(minutes=30)).isoformat(), "restart-cancel", stop_price=95,
    )
    filled = repo.apply_manual_order_fill(
        order_id=partial["order_id"], bar_at=(now - timedelta(minutes=1)).isoformat(),
        fill_calculator=lambda order, position: _buy_fill_plan(order, position, 50),
    )
    assert filled["filled"] is True
    cancelled = repo.cancel_order(partial["order_id"])
    assert cancelled["status"] == "cancelled"

    expiring = repo.create_order(
        account["account_id"], "123002", "BUY", 100, 100,
        (now - timedelta(minutes=10)).isoformat(),
        (now - timedelta(minutes=1)).isoformat(), "restart-expiry", stop_price=95,
    )
    expired = repo.expire_order(expiring["order_id"])
    assert expired["status"] == "expired"

    # A new repository instance simulates process restart; persisted reservations
    # and the already-filled position must remain mutually consistent.
    recovered, _ = _manual_file_repositories_existing(tmp_path)
    connection = recovered._connection_factory()
    cancel_state = connection.execute(
        "SELECT status,filled_quantity,reserved_cash FROM fusion_manual_order WHERE order_id=?",
        (partial["order_id"],),
    ).fetchone()
    expiry_state = connection.execute(
        "SELECT status,reserved_cash FROM fusion_manual_order WHERE order_id=?",
        (expiring["order_id"],),
    ).fetchone()
    cash = connection.execute(
        "SELECT available_cash,frozen_cash FROM fusion_manual_account WHERE account_id=?",
        (account["account_id"],),
    ).fetchone()
    position = connection.execute(
        "SELECT quantity FROM fusion_manual_position WHERE account_id=? AND code='123001'",
        (account["account_id"],),
    ).fetchone()
    assert tuple(cancel_state) == ("cancelled", 50, 0)
    assert tuple(expiry_state) == ("expired", 0)
    assert tuple(cash) == pytest.approx((100_000 - 50 * 99 - 1, 0))
    assert position[0] == 50


def _manual_file_repositories_existing(tmp_path):
    db_path = str(tmp_path / "manual-paper-restart.sqlite")

    def connect():
        connection = sqlite3.connect(db_path, timeout=20)
        connection.row_factory = sqlite3.Row
        return connection

    return ManualPaperLedgerRepository(connection_factory=connect), None


def test_manual_triggered_stop_partial_fill_recovers_after_repository_restart(tmp_path):
    repo, account = _manual_file_repositories(tmp_path)
    now = datetime.now(timezone.utc)
    order = repo.create_order(
        account["account_id"], "123001", "BUY", 100, 100,
        (now - timedelta(minutes=2)).isoformat(),
        (now + timedelta(minutes=30)).isoformat(), "restart-stop", stop_price=95,
    )
    buy = repo.apply_manual_order_fill(
        order_id=order["order_id"], bar_at=(now - timedelta(minutes=1)).isoformat(),
        fill_calculator=lambda current, position: _buy_fill_plan(current, position, 50),
    )
    assert buy["filled"] is True
    connection = repo._connection_factory()
    stop_id = connection.execute(
        "SELECT stop_id FROM fusion_manual_stop WHERE parent_order_id=?",
        (order["order_id"],),
    ).fetchone()[0]

    trigger_at = now.isoformat()
    assert repo.trigger_manual_stop(stop_id, trigger_at)["triggered"] is True
    first = repo.apply_manual_stop_fill(
        stop_id=stop_id, bar_at=trigger_at,
        fill_calculator=lambda stop, position: _stop_fill_plan(stop, position, cap=20),
    )
    assert first["filled"] is True
    assert first["quantity"] == 20
    replay = repo.apply_manual_stop_fill(
        stop_id=stop_id, bar_at=trigger_at,
        fill_calculator=lambda stop, position: (_ for _ in ()).throw(
            AssertionError("duplicate stop fill must replay without recalculation")
        ),
    )
    assert replay == {**first, "idempotent_replay": True}

    recovered, _ = _manual_file_repositories_existing(tmp_path)
    recovered_connection = recovered._connection_factory()
    stop_state = recovered_connection.execute(
        "SELECT requested_quantity,filled_quantity,status FROM fusion_manual_stop WHERE stop_id=?",
        (stop_id,),
    ).fetchone()
    position_state = recovered_connection.execute(
        "SELECT quantity FROM fusion_manual_position WHERE account_id=? AND code='123001'",
        (account["account_id"],),
    ).fetchone()
    fills = recovered_connection.execute(
        "SELECT fill_id,quantity FROM fusion_manual_stop_fill WHERE stop_id=?",
        (stop_id,),
    ).fetchall()
    assert tuple(stop_state) == (50, 20, "triggered")
    assert position_state[0] == 30
    assert len(fills) == 1 and fills[0][1] == 20

    final = recovered.apply_manual_stop_fill(
        stop_id=stop_id, bar_at=(now + timedelta(minutes=1)).isoformat(),
        fill_calculator=lambda stop, position: _stop_fill_plan(stop, position, cap=50),
    )
    assert final["filled"] is True
    assert final["quantity"] == 30
    assert final["status"] == "filled"
    final_position = recovered._connection_factory().execute(
        "SELECT quantity FROM fusion_manual_position WHERE account_id=? AND code='123001'",
        (account["account_id"],),
    ).fetchone()
    assert final_position[0] == 0



def test_manual_cancel_and_partial_fill_race_is_serialized_across_connections(tmp_path):
    repo, account = _manual_file_repositories(tmp_path)
    now = datetime.now(timezone.utc)
    order = repo.create_order(
        account["account_id"], "123001", "BUY", 100, 100,
        (now - timedelta(minutes=1)).isoformat(),
        (now + timedelta(minutes=30)).isoformat(), "cancel-fill-race", stop_price=95,
    )
    db_path = str(tmp_path / "manual-paper-restart.sqlite")

    def connect():
        connection = sqlite3.connect(db_path, timeout=20)
        connection.row_factory = sqlite3.Row
        return connection

    barrier = threading.Barrier(2)

    def cancel_worker():
        worker = ManualPaperLedgerRepository(connection_factory=connect)
        barrier.wait(timeout=10)
        return worker.cancel_order(order["order_id"])

    def fill_worker():
        worker = ManualPaperLedgerRepository(connection_factory=connect)
        barrier.wait(timeout=10)
        return worker.apply_manual_order_fill(
            order_id=order["order_id"],
            bar_at=now.isoformat(),
            fill_calculator=lambda current, position: _buy_fill_plan(current, position, 50),
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        cancel_future = pool.submit(cancel_worker)
        fill_future = pool.submit(fill_worker)
        cancelled = cancel_future.result(timeout=30)
        filled = fill_future.result(timeout=30)

    assert cancelled["status"] == "cancelled"
    assert filled["filled"] in (True, False)
    connection = connect()
    order_state = connection.execute(
        "SELECT status,filled_quantity,reserved_cash FROM fusion_manual_order WHERE order_id=?",
        (order["order_id"],),
    ).fetchone()
    cash = connection.execute(
        "SELECT available_cash,frozen_cash FROM fusion_manual_account WHERE account_id=?",
        (account["account_id"],),
    ).fetchone()
    position = connection.execute(
        "SELECT quantity FROM fusion_manual_position WHERE account_id=? AND code='123001'",
        (account["account_id"],),
    ).fetchone()
    assert order_state[0] == "cancelled"
    assert order_state[2] == 0
    assert cash[1] == pytest.approx(0)
    if filled["filled"]:
        assert order_state[1] == 50
        assert position[0] == 50
        assert cash[0] == pytest.approx(100_000 - 50 * 99 - 1)
    else:
        assert order_state[1] == 0
        assert position is None
        assert cash[0] == pytest.approx(100_000)


def _manual_cancel_or_fill_process(db_path, order_id, action, barrier, queue, bar_at):
    def connect():
        connection = sqlite3.connect(db_path, timeout=30)
        connection.row_factory = sqlite3.Row
        return connection

    worker = ManualPaperLedgerRepository(connection_factory=connect)
    try:
        barrier.wait(timeout=15)
        if action == "cancel":
            result = worker.cancel_order(order_id)
        else:
            result = worker.apply_manual_order_fill(
                order_id=order_id,
                bar_at=bar_at,
                fill_calculator=lambda current, position: _buy_fill_plan(
                    current, position, max_quantity=50, price=99, fee=1,
                ),
            )
        queue.put((action, "ok", result))
    except Exception as exc:
        queue.put((action, "error", type(exc).__name__, str(exc)))


def _manual_duplicate_fill_process(db_path, order_id, bar_at, barrier, queue):
    def connect():
        connection = sqlite3.connect(db_path, timeout=30)
        connection.row_factory = sqlite3.Row
        return connection

    worker = ManualPaperLedgerRepository(connection_factory=connect)
    try:
        barrier.wait(timeout=15)
        result = worker.apply_manual_order_fill(
            order_id=order_id,
            bar_at=bar_at,
            fill_calculator=lambda current, position: _buy_fill_plan(
                current, position, max_quantity=50, price=99, fee=1,
            ),
        )
        queue.put(("ok", result))
    except Exception as exc:
        queue.put(("error", type(exc).__name__, str(exc)))


def _manual_restart_reader_process(db_path, account_id, order_id, queue):
    def connect():
        connection = sqlite3.connect(db_path, timeout=30)
        connection.row_factory = sqlite3.Row
        return connection

    try:
        repo = ManualPaperLedgerRepository(connection_factory=connect)
        orders = repo.list_orders(account_id)["orders"]
        fills = repo.list_fills(account_id)["fills"]
        order = next(item for item in orders if item["order_id"] == order_id)
        order_fills = [item for item in fills if item["order_id"] == order_id]
        db = connect()
        account = db.execute(
            "SELECT available_cash,frozen_cash FROM fusion_manual_account WHERE account_id=?",
            (account_id,),
        ).fetchone()
        position = db.execute(
            "SELECT quantity FROM fusion_manual_position WHERE account_id=? AND code='123001'",
            (account_id,),
        ).fetchone()
        queue.put(("ok", {
            "order": order, "fills": order_fills,
            "cash": tuple(account), "position_quantity": position[0] if position else 0,
        }))
        db.close()
    except Exception as exc:
        queue.put(("error", type(exc).__name__, str(exc)))


def test_manual_duplicate_fill_is_serialized_across_processes_and_recovers_after_restart(tmp_path):
    repo, account = _manual_file_repositories(tmp_path)
    now = datetime.now(timezone.utc)
    order = repo.create_order(
        account["account_id"], "123001", "BUY", 100, 100,
        (now - timedelta(minutes=1)).isoformat(),
        (now + timedelta(minutes=30)).isoformat(),
        "duplicate-fill-process-race", stop_price=95,
    )
    db_path = str(tmp_path / "manual-paper-restart.sqlite")
    context = multiprocessing.get_context("spawn")
    barrier = context.Barrier(2)
    queue = context.Queue()
    workers = [
        context.Process(
            target=_manual_duplicate_fill_process,
            args=(db_path, order["order_id"], now.isoformat(), barrier, queue),
        )
        for _ in range(2)
    ]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(30)
        assert not worker.is_alive(), "manual duplicate-fill process timed out"
        assert worker.exitcode == 0

    outcomes = [queue.get(timeout=5) for _ in workers]
    assert all(item[0] == "ok" for item in outcomes), outcomes
    assert all(item[1]["filled"] is True for item in outcomes)
    assert sum(bool(item[1].get("idempotent_replay")) for item in outcomes) == 1
    assert len({item[1]["fill_id"] for item in outcomes}) == 1

    check = sqlite3.connect(db_path)
    fill_total, fill_count = check.execute(
        "SELECT COALESCE(SUM(quantity),0),COUNT(*) FROM fusion_manual_fill WHERE order_id=?",
        (order["order_id"],),
    ).fetchone()
    order_state = check.execute(
        "SELECT status,filled_quantity,reserved_cash,reserved_quantity "
        "FROM fusion_manual_order WHERE order_id=?",
        (order["order_id"],),
    ).fetchone()
    account_state = check.execute(
        "SELECT available_cash,frozen_cash FROM fusion_manual_account WHERE account_id=?",
        (account["account_id"],),
    ).fetchone()
    position = check.execute(
        "SELECT quantity FROM fusion_manual_position WHERE account_id=? AND code='123001'",
        (account["account_id"],),
    ).fetchone()
    assert (fill_total, fill_count) == (50, 1)
    assert order_state[0:2] == ("partial", 50)
    assert order_state[2] > 0 and order_state[3] == 0
    assert sum(account_state) == pytest.approx(100_000 - 50 * 99 - 1)
    assert position[0] == 50
    check.close()

    recovered_context = multiprocessing.get_context("spawn")
    recovered_queue = recovered_context.Queue()
    reader = recovered_context.Process(
        target=_manual_restart_reader_process,
        args=(db_path, account["account_id"], order["order_id"], recovered_queue),
    )
    reader.start()
    reader.join(30)
    assert not reader.is_alive(), "manual restart reader timed out"
    assert reader.exitcode == 0
    recovered = recovered_queue.get(timeout=5)
    assert recovered[0] == "ok", recovered
    state = recovered[1]
    assert state["order"]["status"] == "partial"
    assert state["order"]["filled_quantity"] == 50
    assert len(state["fills"]) == 1
    assert state["fills"][0]["quantity"] == 50
    assert state["position_quantity"] == 50
    assert state["cash"][1] > 0


def test_manual_order_fill_replays_canonical_result_after_order_completion(tmp_path):
    repo, account = _manual_file_repositories(tmp_path)
    now = datetime.now(timezone.utc)
    order = repo.create_order(
        account["account_id"], "123001", "BUY", 100, 50,
        (now - timedelta(minutes=1)).isoformat(),
        (now + timedelta(minutes=30)).isoformat(), "canonical-fill-replay",
        stop_price=95,
    )
    bar_at = now.isoformat()
    first = repo.apply_manual_order_fill(
        order_id=order["order_id"], bar_at=bar_at,
        fill_calculator=lambda current, position: _buy_fill_plan(
            current, position, max_quantity=50,
        ),
    )
    assert first["filled"] is True and first["status"] == "filled"
    replay = repo.apply_manual_order_fill(
        order_id=order["order_id"], bar_at=bar_at,
        fill_calculator=lambda current, position: (_ for _ in ()).throw(
            AssertionError("duplicate order fill must replay without recalculation")
        ),
    )
    assert replay == {**first, "idempotent_replay": True}
    connection = repo._connection_factory()
    assert connection.execute(
        "SELECT COUNT(*) FROM fusion_manual_fill WHERE order_id=?",
        (order["order_id"],),
    ).fetchone()[0] == 1


def test_manual_cancel_partial_fill_race_is_serialized_across_processes(tmp_path):
    repo, account = _manual_file_repositories(tmp_path)
    now = datetime.now(timezone.utc)
    order = repo.create_order(
        account["account_id"], "123001", "BUY", 100, 100,
        (now - timedelta(minutes=1)).isoformat(),
        (now + timedelta(minutes=30)).isoformat(),
        "cancel-fill-process-race", stop_price=95,
    )
    db_path = str(tmp_path / "manual-paper-restart.sqlite")
    context = multiprocessing.get_context("spawn")
    barrier = context.Barrier(2)
    queue = context.Queue()
    workers = [
        context.Process(
            target=_manual_cancel_or_fill_process,
            args=(db_path, order["order_id"], action, barrier, queue, now.isoformat()),
        )
        for action in ("cancel", "fill")
    ]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(30)
        assert worker.exitcode == 0

    outcomes = [queue.get(timeout=5) for _ in workers]
    check = sqlite3.connect(db_path)
    order_state = check.execute(
        "SELECT status,filled_quantity,reserved_cash,reserved_quantity "
        "FROM fusion_manual_order WHERE order_id=?",
        (order["order_id"],),
    ).fetchone()
    account_state = check.execute(
        "SELECT available_cash,frozen_cash FROM fusion_manual_account WHERE account_id=?",
        (account["account_id"],),
    ).fetchone()
    position = check.execute(
        "SELECT quantity FROM fusion_manual_position WHERE account_id=? AND code='123001'",
        (account["account_id"],),
    ).fetchone()
    fill_total, fill_count = check.execute(
        "SELECT COALESCE(SUM(f.quantity),0),COUNT(*) FROM fusion_manual_fill f "
        "WHERE f.order_id=?",
        (order["order_id"],),
    ).fetchone()
    assert order_state[0] == "cancelled"
    assert order_state[2:] == (0.0, 0)
    assert account_state[1] == pytest.approx(0)
    assert fill_total == order_state[1]
    assert fill_count in (0, 1)
    assert any(item[0] == "cancel" and item[1] == "ok" for item in outcomes)
    if fill_total:
        assert fill_total == 50
        assert position[0] == 50
        assert account_state[0] == pytest.approx(100_000 - 50 * 99 - 1)
    else:
        assert position is None
        assert account_state[0] == pytest.approx(100_000)
    check.close()


@pytest.mark.parametrize("qty, stop, error", [
    (100, 80.11996, "2%上限"),  # 2000.004 and 2000.00 display the same to cents
    (100.5, 99, "整数倍"),
    (100, True, "有效数字"),
])
def test_invalid_or_fractionally_over_budget_order_does_not_reserve(monkeypatch, qty, stop, error):
    repo, conn, account = _manual_memory_db(monkeypatch)
    now = datetime.now(timezone.utc)
    with pytest.raises(ValueError, match=error):
        repo.create_order(account["account_id"], "123001", "BUY", 100, qty, now.isoformat(),
                          (now + timedelta(minutes=30)).isoformat(), stop_price=stop)
    assert tuple(conn.execute("SELECT available_cash,frozen_cash FROM fusion_manual_account").fetchone()) == (100000, 0)
    assert not conn.execute("SELECT 1 FROM fusion_manual_order").fetchone()
    valid = repo.create_order(account["account_id"], "123001", "BUY", 100, 100, now.isoformat(),
                              (now + timedelta(minutes=30)).isoformat(), stop_price=80.12)
    assert valid["order_id"]


def _reserve_buy(repo, account, now, qty, code="123001"):
    return repo.create_order(account["account_id"], code, "BUY", 100, qty,
                             now.isoformat(), (now + timedelta(minutes=30)).isoformat(),
                             stop_price=80.12)


def test_split_orders_serialize_risk_and_recover_after_restart(tmp_path):
    repo, account = _manual_file_repositories(tmp_path)
    now = datetime.now(timezone.utc)
    barrier = threading.Barrier(2)

    def buy():
        barrier.wait(timeout=5)
        try:
            return _reserve_buy(repo, account, now, 60)
        except ValueError as exc:
            assert "2%上限" in str(exc)
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: buy(), range(2)))
    assert results.count(None) == 1
    first = next(item for item in results if item)
    restarted = ManualPaperLedgerRepository(connection_factory=repo._connection_factory)
    second = _reserve_buy(restarted, account, now, 40)
    assert float(second["buy_risk"]["pending_risk"]) == 1200
    assert second["buy_risk"]["max_quantity"] == 40
    with pytest.raises(ValueError, match="2%上限"):
        _reserve_buy(restarted, account, now, 10)
    other = _reserve_buy(restarted, account, now, 100, "123002")
    assert float(other["buy_risk"]["pending_risk"]) == 0
    restarted.cancel_order(first["order_id"])
    restarted.expire_order(second["order_id"])
    assert _reserve_buy(restarted, account, now, 100)["buy_risk"]["max_quantity"] == 100


def test_partial_cancel_keeps_filled_risk_and_reconciles_cash(monkeypatch):
    import json

    repo, conn, account = _manual_memory_db(monkeypatch)
    now = datetime.now(timezone.utc)
    first = _reserve_buy(repo, account, now, 60)
    repo.apply_manual_order_fill(
        order_id=first["order_id"], bar_at=(now + timedelta(minutes=1)).isoformat(),
        fill_calculator=lambda order, position: _buy_fill_plan(order, position, 20),
    )
    next_time = now + timedelta(minutes=2)
    next_order = _reserve_buy(repo, account, next_time, 30)
    evidence = next_order["buy_risk"]
    assert float(evidence["protected_risk"]) == 400
    assert float(evidence["pending_risk"]) == 800
    payload = conn.execute("SELECT payload_json FROM fusion_manual_order_event WHERE order_id=?",
                           (next_order["order_id"],)).fetchone()[0]
    assert json.loads(payload)["buy_risk"] == evidence
    repo.cancel_order(first["order_id"])
    repo.cancel_order(next_order["order_id"])
    with pytest.raises(ValueError, match="2%上限"):
        _reserve_buy(repo, account, next_time, 80)  # equity reduced by one yuan fee
    assert _reserve_buy(repo, account, next_time, 70)["buy_risk"]["max_quantity"] == 70


@pytest.mark.parametrize("corrupt", ["reserved_cash=0", "stop_price=NULL", "status='unknown'"])
def test_unreconciled_pending_buy_blocks_new_risk_but_not_cancel(monkeypatch, corrupt):
    repo, conn, account = _manual_memory_db(monkeypatch)
    now = datetime.now(timezone.utc)
    first = _reserve_buy(repo, account, now, 10)
    conn.execute(f"UPDATE fusion_manual_order SET {corrupt}")
    conn.commit()
    with pytest.raises(ValueError, match="DATA_UNAVAILABLE"):
        _reserve_buy(repo, account, now, 10)
    assert conn.execute("SELECT count(*) FROM fusion_manual_order").fetchone()[0] == 1
    if corrupt == "stop_price=NULL":
        assert repo.cancel_order(first["order_id"])["status"] == "cancelled"


def test_new_partial_fill_restores_protection_after_manual_sale(monkeypatch):
    repo, conn, account = _manual_memory_db(monkeypatch)
    now = datetime.now(timezone.utc)
    buy = _reserve_buy(repo, account, now, 40)

    def fill(order, minute, plan):
        result = repo.apply_manual_order_fill(
            order_id=order["order_id"], bar_at=(now + timedelta(minutes=minute)).isoformat(),
            fill_calculator=lambda order, position: plan(order, position, 20))
        assert result["filled"]

    fill(buy, 1, _buy_fill_plan)
    sell = repo.create_order(account["account_id"], "123001", "SELL", 105, 20,
                             (now + timedelta(minutes=2)).isoformat(),
                             (now + timedelta(minutes=30)).isoformat())
    fill(sell, 3, _sell_fill_plan)
    query = "SELECT status,requested_quantity FROM fusion_manual_stop"
    assert tuple(conn.execute(query).fetchone()) == ("cancelled", 0)
    fill(buy, 4, _buy_fill_plan)
    assert tuple(conn.execute(query).fetchone()) == ("active", 20)
    later = _reserve_buy(repo, account, now + timedelta(minutes=5), 10)
    assert float(later["buy_risk"]["protected_risk"]) == 400
