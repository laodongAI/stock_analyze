import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from infrastructure.repositories.fusion_paper_ledger import FusionPaperLedgerRepository
from infrastructure.repositories.manual_paper_ledger import ManualPaperLedgerRepository


def _sell_plan(order, position):
    quantity = min(
        40,
        int(order["requested_quantity"]) - int(order["filled_quantity"]),
        int(order["reserved_quantity"]),
        int(position["quantity"]),
    ) // 10 * 10
    if quantity < 10:
        return {"filled": False, "reason": "position_insufficient"}
    price = 105.0
    fee = 1.0
    allocated = float(position["entry_fee"]) * quantity / int(position["quantity"])
    gross = price * quantity
    return {
        "filled": True,
        "quantity": quantity,
        "price": price,
        "fee": fee,
        "slippage": 0.001,
        "position_quantity": int(position["quantity"]) - quantity,
        "entry_fee": float(position["entry_fee"]) - allocated,
        "realized_pnl": gross - fee - float(position["average_cost"]) * quantity - allocated,
        "cash_proceeds": gross - fee,
    }


def _stop_plan(stop, position):
    quantity = min(
        int(stop["requested_quantity"]) - int(stop["filled_quantity"]),
        int(position["quantity"]),
    ) // 10 * 10
    if quantity < 10:
        return {"filled": False, "reason": "below_lot"}
    price = 94.0
    fee = 1.0
    allocated = float(position["entry_fee"]) * quantity / int(position["quantity"])
    gross = price * quantity
    return {
        "filled": True,
        "quantity": quantity,
        "price": price,
        "fee": fee,
        "slippage": 0.001,
        "position_quantity": int(position["quantity"]) - quantity,
        "entry_fee": float(position["entry_fee"]) - allocated,
        "realized_pnl": gross - fee - float(position["average_cost"]) * quantity - allocated,
        "cash_proceeds": gross - fee,
    }


def test_file_sqlite_serializes_competing_sell_and_stop_and_recovers_outbox(tmp_path):
    db_path = tmp_path / "manual-paper-concurrency.sqlite3"
    opened = []
    opened_lock = threading.Lock()

    def connect():
        conn = sqlite3.connect(str(db_path), timeout=15, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=15000")
        with opened_lock:
            opened.append(conn)
        return conn

    repo = ManualPaperLedgerRepository(connection_factory=connect)
    repo.ensure_schema()
    fusion = FusionPaperLedgerRepository(connection_factory=connect)
    account = fusion.create_manual_paper_account("sqlite-concurrency", 100_000)
    now = datetime.now(timezone.utc)
    conn = connect()
    conn.execute(
        """INSERT INTO fusion_manual_position
           (position_id,account_id,code,quantity,average_cost,entry_fee,last_price,
            realized_pnl,opened_at,updated_at)
           VALUES('concurrent-position',?,'123001',100,100,10,100,0,?,?)""",
        (account["account_id"], now.isoformat(), now.isoformat()),
    )
    conn.execute(
        """INSERT INTO fusion_manual_order
           (order_id,account_id,code,side,order_type,limit_price,requested_quantity,
            filled_quantity,reserved_cash,reserved_quantity,status,signal_at,expires_at,
            reason,created_at,updated_at)
           VALUES('concurrent-parent',?,'123001','BUY','LIMIT',100,100,100,0,0,
                  'filled',?,?,?, ?,?)""",
        (account["account_id"], now.isoformat(), (now + timedelta(hours=1)).isoformat(),
         "parent", now.isoformat(), now.isoformat()),
    )
    conn.execute(
        """INSERT INTO fusion_manual_stop
           (stop_id,parent_order_id,account_id,code,stop_price,requested_quantity,
            filled_quantity,status,created_at,updated_at)
           VALUES('concurrent-stop','concurrent-parent',?,'123001',95,100,0,'active',?,?)""",
        (account["account_id"], now.isoformat(), now.isoformat()),
    )
    conn.commit()
    conn.close()

    sell = repo.create_order(
        account["account_id"], "123001", "SELL", 105, 40,
        (now - timedelta(minutes=1)).isoformat(),
        (now + timedelta(minutes=30)).isoformat(),
        "race-sell",
    )
    barrier = threading.Barrier(2)

    def race_trigger():
        barrier.wait()
        return repo.trigger_manual_stop(
            "concurrent-stop", (now + timedelta(minutes=1)).isoformat()
        )

    def race_sell():
        barrier.wait()
        return repo.apply_manual_order_fill(
            order_id=sell["order_id"],
            bar_at=(now + timedelta(minutes=1)).isoformat(),
            fill_calculator=_sell_plan,
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        trigger_future = pool.submit(race_trigger)
        sell_future = pool.submit(race_sell)
        trigger_result = trigger_future.result()
        sell_result = sell_future.result()

    assert trigger_result.get("triggered") is True or trigger_result.get("reason") == "already_checked"
    assert sell_result.get("filled") is True or sell_result.get("reason") == "order_not_pending"

    # Recreate the repository after the simulated worker restart. Trigger events
    # are committed with the status transition and retain the same id until ack.
    restarted = ManualPaperLedgerRepository(connection_factory=connect)
    events = restarted.list_pending_manual_stop_events()
    assert len(events) == 1
    event_id = events[0]["event_id"]
    assert restarted.list_pending_manual_stop_events()[0]["event_id"] == event_id

    stop_fill = restarted.apply_manual_stop_fill(
        stop_id="concurrent-stop",
        bar_at=(now + timedelta(minutes=2)).isoformat(),
        fill_calculator=_stop_plan,
    )
    assert stop_fill["filled"] is True

    check = connect()
    position_quantity = check.execute(
        "SELECT quantity FROM fusion_manual_position WHERE account_id=? AND code='123001'",
        (account["account_id"],),
    ).fetchone()[0]
    sell_quantity = check.execute(
        "SELECT COALESCE(SUM(quantity),0) FROM fusion_manual_fill WHERE order_id=?",
        (sell["order_id"],),
    ).fetchone()[0]
    stop_quantity = check.execute(
        "SELECT COALESCE(SUM(quantity),0) FROM fusion_manual_stop_fill WHERE stop_id='concurrent-stop'"
    ).fetchone()[0]
    assert position_quantity >= 0
    assert sell_quantity + stop_quantity <= 100
    assert position_quantity == 100 - sell_quantity - stop_quantity
    assert restarted.acknowledge_manual_stop_event(event_id) is True

    for opened_conn in opened:
        try:
            opened_conn.close()
        except Exception:
            pass
