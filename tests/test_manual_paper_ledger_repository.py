import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from infrastructure.repositories.fusion_paper_ledger import FusionPaperLedgerRepository
from infrastructure.repositories.manual_paper_ledger import ManualPaperLedgerRepository
from application.services.manual_paper_matching import ManualPaperMatchingService
from stock_analysis.config import BOND_COST
from stock_analysis import store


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
        price=99.0, quantity=50, fee=1.0, slippage=0.001,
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

    trigger_at = (now + timedelta(minutes=1)).isoformat()
    triggered = repo.trigger_manual_stop(stop[0], trigger_at)
    assert triggered["triggered"] is True
    # Trigger state is durable, but its Bar remains replayable until fill/no-fill commits.
    assert conn.execute(
        "SELECT last_checked_at FROM fusion_manual_stop WHERE stop_id=?", (stop[0],)
    ).fetchone()[0] == now.isoformat()
    stop_fill = repo.apply_manual_stop_fill(
        stop_id=stop[0], bar_at=trigger_at, open_price=94.0,
        stop_price=95.0, quantity_cap=50, slippage=0.001,
        commission=0.0001, min_commission=1.0, stamp_tax_sell=0.0005,
    )
    assert stop_fill["filled"] is True
    assert stop_fill["quantity"] == 50
    assert stop_fill["status"] == "filled"
    assert conn.execute(
        "SELECT quantity FROM fusion_manual_position WHERE account_id=? AND code='123001'",
        (account["account_id"],),
    ).fetchone()[0] == 0
    assert conn.execute(
        "SELECT status,filled_quantity FROM fusion_manual_stop WHERE stop_id=?",
        (stop[0],),
    ).fetchone()[:] == ("filled", 50)



def test_manual_repository_rejects_stale_fill_quantity_without_partial_ledger_mutation(monkeypatch):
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
        price=99.0, quantity=60, fee=1.0, slippage=0.001,
    )
    assert first["filled"] is True

    stale = repo.apply_manual_order_fill(
        order_id=order["order_id"], bar_at=(now + timedelta(minutes=1)).isoformat(),
        price=99.0, quantity=60, fee=1.0, slippage=0.001,
    )
    assert stale == {"filled": False, "reason": "stale_order_snapshot"}
    state = conn.execute(
        "SELECT filled_quantity,status FROM fusion_manual_order WHERE order_id=?",
        (order["order_id"],),
    ).fetchone()
    assert tuple(state) == (60, "partial")
    assert conn.execute(
        "SELECT COUNT(*) FROM fusion_manual_fill WHERE order_id=?",
        (order["order_id"],),
    ).fetchone()[0] == 1
