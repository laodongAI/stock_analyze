import uuid

from infrastructure.repositories.fusion_paper_ledger import FusionPaperLedgerRepository
from infrastructure.repositories.manual_paper_stop_protection import (
    ManualPaperStopProtectionRepository,
)
from stock_analysis import store


def test_manual_sell_reduces_active_stop_protection_in_fifo_order():
    ledger = FusionPaperLedgerRepository()
    ledger.ensure_schema()
    account = ledger.create_manual_paper_account(f"fifo-test-{uuid.uuid4().hex[:8]}", 100_000)
    account_id = account["account_id"]
    conn = store.connect()
    order_ids = [uuid.uuid4().hex for _ in range(3)]
    stop_ids = [uuid.uuid4().hex for _ in range(3)]
    now = "2026-12-15T10:00:00+08:00"
    try:
        for index, order_id in enumerate(order_ids):
            conn.execute(
                """INSERT INTO fusion_manual_order
                   (order_id,account_id,code,side,order_type,limit_price,requested_quantity,
                    filled_quantity,reserved_cash,reserved_quantity,status,signal_at,expires_at,
                    reason,created_at,updated_at)
                   VALUES (?,?,?,'BUY','LIMIT',100,100,0,0,0,'filled',?,?,?, ?,?)""",
                (order_id, account_id, "123001", now, now, "test", f"0{index}", now),
            )
        conn.executemany(
            """INSERT INTO fusion_manual_stop
               (stop_id,parent_order_id,account_id,code,stop_price,requested_quantity,
                filled_quantity,status,created_at,updated_at)
               VALUES (?,?,?,?,100,?,?, 'active',?,?)""",
            [
                (stop_ids[0], order_ids[0], account_id, "123001", 100, 20, "01", now),
                (stop_ids[1], order_ids[1], account_id, "123001", 50, 50, "02", now),
                (stop_ids[2], order_ids[2], account_id, "123001", 40, 0, "03", now),
            ],
        )
        conn.commit()

        remaining = ManualPaperStopProtectionRepository().reduce_active_stops_fifo(
            conn, account_id, "123001", 100, now
        )
        rows = conn.execute(
            "SELECT requested_quantity,filled_quantity,status FROM fusion_manual_stop "
            "WHERE stop_id IN (?,?,?) ORDER BY created_at",
            stop_ids,
        ).fetchall()

        assert remaining == 0
        assert rows == [(20, 20, "cancelled"), (50, 50, "active"), (20, 0, "active")]
    finally:
        conn.execute("DELETE FROM fusion_manual_stop WHERE stop_id IN (?,?,?)", stop_ids)
        conn.execute("DELETE FROM fusion_manual_order WHERE order_id IN (?,?,?)", order_ids)
        conn.execute("DELETE FROM fusion_manual_account WHERE account_id=?", (account_id,))
        conn.commit()
