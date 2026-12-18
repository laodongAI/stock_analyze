from __future__ import annotations

from datetime import datetime, timedelta, timezone
import multiprocessing
import sqlite3

import pytest

from backend.strategy_v2.application.trade_reconstructor import rebuild_round_trips
from backend.strategy_v2.infrastructure.paper_account_repository import (
    AccountError, IdempotencyConflict, SQLitePaperAccountRepository,
)


def _paper_account_schema_worker(db_path, result_queue):
    try:
        repository = SQLitePaperAccountRepository(db_path)
        with repository._connect() as db:
            fill_columns = {
                row["name"] for row in db.execute("PRAGMA table_info(paper_fills)").fetchall()
            }
            order_columns = {
                row["name"] for row in db.execute("PRAGMA table_info(paper_orders)").fetchall()
            }
        with repository._connect() as db:
            legacy_fill_count = db.execute(
                "SELECT COUNT(*) FROM paper_fills WHERE fill_id='legacy-fill'"
            ).fetchone()[0]
            legacy_order_count = db.execute(
                "SELECT COUNT(*) FROM paper_orders WHERE order_id='legacy-order'"
            ).fetchone()[0]
        result_queue.put((
            "ok", "execution_sequence" in fill_columns,
            {"participation_rate", "slippage_bps", "max_wait_bars",
             "bars_waited", "last_processed_bar_timestamp"} <= order_columns,
            legacy_fill_count, legacy_order_count,
        ))
    except Exception as exc:
        result_queue.put(("error", type(exc).__name__, str(exc)[:300]))


def test_paper_account_upgrades_legacy_fill_and_order_tables_without_rewriting_history(tmp_path):
    path = str(tmp_path / "legacy-paper-account.sqlite")
    with sqlite3.connect(path) as db:
        db.executescript("""
            CREATE TABLE paper_accounts(
                account_id TEXT PRIMARY KEY, name TEXT NOT NULL,
                cash REAL NOT NULL, frozen_cash REAL NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            );
            CREATE TABLE paper_positions(
                account_id TEXT NOT NULL, symbol TEXT NOT NULL,
                quantity INTEGER NOT NULL DEFAULT 0, frozen_quantity INTEGER NOT NULL DEFAULT 0,
                average_price REAL NOT NULL DEFAULT 0, PRIMARY KEY(account_id,symbol)
            );
            CREATE TABLE paper_orders(
                order_id TEXT PRIMARY KEY, account_id TEXT NOT NULL,
                run_id TEXT NOT NULL, snapshot_id TEXT NOT NULL, symbol TEXT NOT NULL, side TEXT NOT NULL,
                quantity INTEGER NOT NULL, remaining_quantity INTEGER NOT NULL,
                status TEXT NOT NULL, idempotency_key TEXT NOT NULL UNIQUE,
                signal_timestamp TEXT NOT NULL, strategy_version TEXT NOT NULL,
                limit_price REAL NOT NULL, fee_rate REAL NOT NULL,
                reserved_cash REAL NOT NULL DEFAULT 0, created_at TEXT NOT NULL
            );
            CREATE TABLE paper_fills(
                fill_id TEXT PRIMARY KEY, order_id TEXT NOT NULL,
                timestamp TEXT NOT NULL, quantity INTEGER NOT NULL, price REAL NOT NULL,
                fee REAL NOT NULL, idempotency_key TEXT NOT NULL UNIQUE
            );
            CREATE TABLE paper_ledger_events(
                event_id TEXT PRIMARY KEY, account_id TEXT NOT NULL, event_type TEXT NOT NULL,
                reference_id TEXT NOT NULL, amount REAL NOT NULL DEFAULT 0,
                quantity INTEGER NOT NULL DEFAULT 0, idempotency_key TEXT NOT NULL UNIQUE,
                payload_json TEXT NOT NULL, created_at TEXT NOT NULL
            );
            INSERT INTO paper_accounts VALUES('legacy-account','legacy',10000,0,'t0');
            INSERT INTO paper_positions VALUES('legacy-account','123001',10,0,100);
            INSERT INTO paper_orders
                (order_id,account_id,run_id,snapshot_id,symbol,side,quantity,remaining_quantity,
                 status,idempotency_key,signal_timestamp,strategy_version,limit_price,fee_rate,
                 reserved_cash,created_at)
                VALUES('legacy-order','legacy-account','legacy-run','legacy-snapshot',
                       '123001','BUY',10,0,'filled','legacy-order-key','2026-01-01T09:30:00+00:00',
                       'suite-v1',100,0,0,'2026-01-01T09:30:00+00:00');
            INSERT INTO paper_fills VALUES(
                'legacy-fill','legacy-order','2026-01-01T09:35:00+00:00',10,100,0,'legacy-fill-key'
            );
        """)

    repository = SQLitePaperAccountRepository(path)
    with repository._connect() as db:
        fill_columns = {row["name"] for row in db.execute("PRAGMA table_info(paper_fills)")}
        order_columns = {row["name"] for row in db.execute("PRAGMA table_info(paper_orders)")}
        legacy = db.execute(
            "SELECT fill_id,quantity,price,execution_sequence FROM paper_fills WHERE fill_id='legacy-fill'"
        ).fetchone()
    assert "execution_sequence" in fill_columns
    assert {"participation_rate", "slippage_bps", "max_wait_bars",
            "bars_waited", "last_processed_bar_timestamp"} <= order_columns
    assert tuple(legacy) == ("legacy-fill", 10, 100.0, None)
    migrated_lots = repository.list_position_lots("legacy-account", symbol="123001")
    assert len(migrated_lots) == 1
    assert migrated_lots[0]["source_fill_id"] == "legacy-fill"
    assert migrated_lots[0]["opened_at"] == "2026-01-01T09:35:00+00:00"
    assert migrated_lots[0]["remaining_quantity"] == 10
    t2 = datetime(2026, 1, 2, 9, 30, tzinfo=timezone.utc)
    new_order = repository.submit_order(
        account_id="legacy-account", run_id="new-run", snapshot_id="new-snapshot",
        symbol="123001", side="BUY", quantity=1, limit_price=100, fee_rate=0,
        idempotency_key="post-migration-order", signal_timestamp=t2,
        strategy_version="buy@v2",
    )
    new_fill = repository.record_fill(
        order_id=new_order["order_id"], timestamp=t2 + timedelta(minutes=5),
        quantity=1, price=100, fee=0, idempotency_key="post-migration-fill",
    )
    assert new_fill["execution_sequence"] == 2
    ordered_lots = repository.list_position_lots("legacy-account", symbol="123001")
    assert [item["source_fill_id"] for item in ordered_lots] == [
        "legacy-fill", new_fill["fill_id"],
    ]


def test_persisted_paper_fills_map_to_fifo_with_durable_same_timestamp_sequence(tmp_path):
    repository = SQLitePaperAccountRepository(str(tmp_path / "fifo-paper.sqlite"))
    account = repository.create_account("fifo", 10000)
    t0 = datetime(2026, 4, 1, 9, 30, tzinfo=timezone.utc)
    t1 = datetime(2026, 4, 1, 9, 35, tzinfo=timezone.utc)
    t2 = datetime(2026, 4, 1, 9, 40, tzinfo=timezone.utc)
    t3 = datetime(2026, 4, 1, 9, 45, tzinfo=timezone.utc)

    buy = repository.submit_order(
        account_id=account["account_id"], run_id="fifo-run", snapshot_id="fifo-snapshot",
        symbol="123001", side="BUY", quantity=20, limit_price=100, fee_rate=0,
        idempotency_key="fifo-buy-order", signal_timestamp=t0, strategy_version="suite-v1",
    )
    repository.record_fill(
        order_id=buy["order_id"], timestamp=t1, quantity=20, price=100, fee=0,
        idempotency_key="fifo-buy-fill",
    )
    sell = repository.submit_order(
        account_id=account["account_id"], run_id="fifo-run", snapshot_id="fifo-snapshot",
        symbol="123001", side="SELL", quantity=20, limit_price=100, fee_rate=0,
        idempotency_key="fifo-sell-order", signal_timestamp=t2, strategy_version="suite-v1",
    )
    repository.record_fill(
        order_id=sell["order_id"], timestamp=t3, quantity=10, price=110, fee=0,
        idempotency_key="fifo-sell-fill-1",
    )
    repository.record_fill(
        order_id=sell["order_id"], timestamp=t3, quantity=10, price=111, fee=0,
        idempotency_key="fifo-sell-fill-2",
    )

    persisted_fills = repository.list_account_fills(account["account_id"])
    assert [item["execution_sequence"] for item in persisted_fills] == [1, 2, 3]
    result = rebuild_round_trips(
        persisted_fills, run_id="fifo-run", snapshot_id="fifo-snapshot", timeframe="5m",
    )
    assert result["summary"]["closed_quantity"] == 20
    assert len(result["closed_trade_lots"]) == 2
    assert all(
        item["entry_fill_id"] == persisted_fills[0]["fill_id"]
        for item in result["closed_trade_lots"]
    )
    assert [item["exit_fill_id"] for item in result["closed_trade_lots"]] == [
        persisted_fills[1]["fill_id"], persisted_fills[2]["fill_id"],
    ]


def test_paper_account_schema_initialization_is_safe_across_workers(tmp_path):
    # A copied pre-migration database: existing order/fill rows must survive
    # while six workers concurrently add the new execution columns/indexes.
    path = str(tmp_path / "paper-account-workers.sqlite")
    with sqlite3.connect(path) as db:
        db.executescript("""
            CREATE TABLE paper_accounts(
              account_id TEXT PRIMARY KEY, name TEXT NOT NULL,
              cash REAL NOT NULL, frozen_cash REAL NOT NULL DEFAULT 0,
              created_at TEXT NOT NULL);
            CREATE TABLE paper_positions(
              account_id TEXT NOT NULL, symbol TEXT NOT NULL,
              quantity INTEGER NOT NULL DEFAULT 0, frozen_quantity INTEGER NOT NULL DEFAULT 0,
              average_price REAL NOT NULL DEFAULT 0, PRIMARY KEY(account_id,symbol));
            CREATE TABLE paper_orders(
              order_id TEXT PRIMARY KEY, account_id TEXT NOT NULL, run_id TEXT NOT NULL,
              snapshot_id TEXT NOT NULL, symbol TEXT NOT NULL, side TEXT NOT NULL,
              quantity INTEGER NOT NULL, remaining_quantity INTEGER NOT NULL,
              status TEXT NOT NULL, idempotency_key TEXT NOT NULL UNIQUE,
              signal_timestamp TEXT NOT NULL, strategy_version TEXT NOT NULL,
              limit_price REAL NOT NULL, fee_rate REAL NOT NULL,
              reserved_cash REAL NOT NULL DEFAULT 0, created_at TEXT NOT NULL);
            CREATE TABLE paper_fills(
              fill_id TEXT PRIMARY KEY, order_id TEXT NOT NULL, timestamp TEXT NOT NULL,
              quantity INTEGER NOT NULL, price REAL NOT NULL, fee REAL NOT NULL,
              idempotency_key TEXT NOT NULL UNIQUE);
            CREATE TABLE paper_ledger_events(
              event_id TEXT PRIMARY KEY, account_id TEXT NOT NULL, event_type TEXT NOT NULL,
              reference_id TEXT NOT NULL, amount REAL NOT NULL DEFAULT 0,
              quantity INTEGER NOT NULL DEFAULT 0, idempotency_key TEXT NOT NULL UNIQUE,
              payload_json TEXT NOT NULL, created_at TEXT NOT NULL);
            INSERT INTO paper_accounts VALUES('legacy-account','legacy',10000,0,'t0');
            INSERT INTO paper_orders
              (order_id,account_id,run_id,snapshot_id,symbol,side,quantity,remaining_quantity,
               status,idempotency_key,signal_timestamp,strategy_version,limit_price,fee_rate,
               reserved_cash,created_at)
              VALUES('legacy-order','legacy-account','legacy-run','legacy-snapshot',
                     '123001','BUY',10,0,'filled','legacy-order-key','t0','suite-v1',100,0,0,'t0');
            INSERT INTO paper_fills VALUES(
              'legacy-fill','legacy-order','t1',10,100,0,'legacy-fill-key');
        """)
    context = multiprocessing.get_context("spawn")
    result_queue = context.Queue()
    workers = [
        context.Process(target=_paper_account_schema_worker, args=(path, result_queue))
        for _ in range(6)
    ]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(60)
        assert not worker.is_alive(), "paper account schema worker timed out"
        assert worker.exitcode == 0
    results = [result_queue.get(timeout=5) for _ in workers]
    assert all(result == ("ok", True, True, 1, 1) for result in results), results
    with sqlite3.connect(path) as db:
        assert db.execute(
            "SELECT fill_id,quantity,price,execution_sequence FROM paper_fills"
        ).fetchone() == ("legacy-fill", 10, 100.0, None)
        assert db.execute(
            "SELECT order_id,quantity,remaining_quantity,status FROM paper_orders"
        ).fetchone() == ("legacy-order", 10, 0, "filled")


def test_paper_account_migration_rolls_back_all_ddl_when_unique_sequence_upgrade_fails(tmp_path):
    path = str(tmp_path / "legacy-paper-account-invalid-sequence.sqlite")
    with sqlite3.connect(path) as db:
        db.executescript("""
            CREATE TABLE paper_accounts(
              account_id TEXT PRIMARY KEY, name TEXT NOT NULL, cash REAL NOT NULL,
              frozen_cash REAL NOT NULL DEFAULT 0, created_at TEXT NOT NULL);
            CREATE TABLE paper_positions(
              account_id TEXT NOT NULL, symbol TEXT NOT NULL,
              quantity INTEGER NOT NULL DEFAULT 0, frozen_quantity INTEGER NOT NULL DEFAULT 0,
              average_price REAL NOT NULL DEFAULT 0, PRIMARY KEY(account_id,symbol));
            CREATE TABLE paper_orders(
              order_id TEXT PRIMARY KEY, account_id TEXT NOT NULL, run_id TEXT NOT NULL,
              snapshot_id TEXT NOT NULL, symbol TEXT NOT NULL, side TEXT NOT NULL,
              quantity INTEGER NOT NULL, remaining_quantity INTEGER NOT NULL,
              status TEXT NOT NULL, idempotency_key TEXT NOT NULL UNIQUE,
              signal_timestamp TEXT NOT NULL, strategy_version TEXT NOT NULL,
              limit_price REAL NOT NULL, fee_rate REAL NOT NULL,
              reserved_cash REAL NOT NULL DEFAULT 0, created_at TEXT NOT NULL);
            CREATE TABLE paper_fills(
              fill_id TEXT PRIMARY KEY, order_id TEXT NOT NULL, timestamp TEXT NOT NULL,
              quantity INTEGER NOT NULL, price REAL NOT NULL, fee REAL NOT NULL,
              idempotency_key TEXT NOT NULL UNIQUE, execution_sequence INTEGER);
            INSERT INTO paper_fills VALUES
              ('f1','o1','t1',1,100,0,'k1',7),
              ('f2','o2','t2',1,101,0,'k2',7);
        """)
    with pytest.raises(sqlite3.IntegrityError):
        SQLitePaperAccountRepository(path)
    with sqlite3.connect(path) as db:
        order_columns = {row[1] for row in db.execute("PRAGMA table_info(paper_orders)")}
        triggers = {row[0] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='trigger'"
        )}
        indexes = {row[1] for row in db.execute("PRAGMA index_list(paper_orders)")}
        assert "participation_rate" not in order_columns
        assert "paper_fills_no_update" not in triggers
        assert "paper_fills_no_delete" not in triggers
        assert "idx_paper_orders_pending" not in indexes
        assert db.execute("SELECT COUNT(*) FROM paper_fills").fetchone()[0] == 2


def test_fifo_reconstruction_preserves_multiple_partial_entry_and_exit_fill_lineage(tmp_path):
    repository = SQLitePaperAccountRepository(str(tmp_path / "fifo-multi-partial.sqlite"))
    account = repository.create_account("fifo-multi", 20000)
    stamps = [
        datetime(2026, 4, 2, 9, 35, tzinfo=timezone.utc),
        datetime(2026, 4, 2, 9, 40, tzinfo=timezone.utc),
        datetime(2026, 4, 2, 9, 45, tzinfo=timezone.utc),
        datetime(2026, 4, 2, 9, 50, tzinfo=timezone.utc),
    ]
    buy = repository.submit_order(
        account_id=account["account_id"], run_id="fifo-multi-run",
        snapshot_id="fifo-multi-snapshot", symbol="123002", side="BUY",
        quantity=20, limit_price=110, fee_rate=0,
        idempotency_key="fifo-multi-buy", signal_timestamp=stamps[0] - timedelta(minutes=5),
        strategy_version="buy@v2",
    )
    first_entry = repository.record_fill(
        order_id=buy["order_id"], timestamp=stamps[0], quantity=10,
        price=100, fee=0, idempotency_key="fifo-entry-1",
    )
    second_entry = repository.record_fill(
        order_id=buy["order_id"], timestamp=stamps[1], quantity=10,
        price=105, fee=0, idempotency_key="fifo-entry-2",
    )
    sell = repository.submit_order(
        account_id=account["account_id"], run_id="fifo-multi-run",
        snapshot_id="fifo-multi-snapshot", symbol="123002", side="SELL",
        quantity=20, limit_price=110, fee_rate=0,
        idempotency_key="fifo-multi-sell", signal_timestamp=stamps[1],
        strategy_version="sell@v2",
    )
    first_exit = repository.record_fill(
        order_id=sell["order_id"], timestamp=stamps[2], quantity=15,
        price=110, fee=0, idempotency_key="fifo-exit-1",
    )
    second_exit = repository.record_fill(
        order_id=sell["order_id"], timestamp=stamps[3], quantity=5,
        price=111, fee=0, idempotency_key="fifo-exit-2",
    )
    fills = repository.list_account_fills(account["account_id"], run_id="fifo-multi-run")
    rebuilt = rebuild_round_trips(
        fills, run_id="fifo-multi-run", snapshot_id="fifo-multi-snapshot",
        timeframe="5m",
    )
    lots = rebuilt["closed_trade_lots"]
    assert [(lot["entry_fill_id"], lot["exit_fill_id"], lot["quantity"]) for lot in lots] == [
        (first_entry["fill_id"], first_exit["fill_id"], 10),
        (second_entry["fill_id"], first_exit["fill_id"], 5),
        (second_entry["fill_id"], second_exit["fill_id"], 5),
    ]
    assert rebuilt["summary"]["closed_quantity"] == 20
    assert rebuilt["summary"]["open_quantity"] == 0
    assert repository.reconcile_account(account["account_id"])["balanced"] is True


def test_paper_schema_and_legacy_columns_roll_back_as_one_transaction(tmp_path, monkeypatch):
    from backend.strategy_v2.infrastructure import paper_account_repository as module
    from infrastructure.persistence.sqlite import execute_schema_transaction as execute_atomic

    database = str(tmp_path / "paper-schema-rollback.sqlite")

    def fail_after_legacy_migration(connection, script, *, migration=None):
        def migrate_then_fail(db):
            if migration is not None:
                migration(db)
            raise RuntimeError("injected paper schema migration failure")

        return execute_atomic(connection, script, migration=migrate_then_fail)

    monkeypatch.setattr(module, "execute_schema_transaction", fail_after_legacy_migration)
    with pytest.raises(RuntimeError, match="injected paper schema migration failure"):
        SQLitePaperAccountRepository(database)

    with sqlite3.connect(database) as connection:
        tables = {
            row[0] for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
    assert tables == set()


def test_repository_records_fifo_lots_and_allocates_entry_and_exit_fees(tmp_path):
    repository = SQLitePaperAccountRepository(str(tmp_path / "fifo-lot-account.sqlite"))
    account = repository.create_account("fifo lots", 10000)
    t0 = datetime(2026, 4, 2, 9, 30, tzinfo=timezone.utc)
    t1 = datetime(2026, 4, 2, 9, 35, tzinfo=timezone.utc)
    t2 = datetime(2026, 4, 2, 9, 40, tzinfo=timezone.utc)
    t3 = datetime(2026, 4, 2, 9, 45, tzinfo=timezone.utc)

    buy = repository.submit_order(
        account_id=account["account_id"], run_id="fifo-fee-run", snapshot_id="snapshot",
        symbol="123001", side="BUY", quantity=20, limit_price=101, fee_rate=0.01,
        idempotency_key="fifo-fee-buy", signal_timestamp=t0, strategy_version="buy@v1",
    )
    buy_fill = repository.record_fill(
        order_id=buy["order_id"], timestamp=t1, quantity=20, price=100,
        fee=2, idempotency_key="fifo-fee-buy-fill",
    )
    sell = repository.submit_order(
        account_id=account["account_id"], run_id="fifo-fee-run", snapshot_id="snapshot",
        symbol="123001", side="SELL", quantity=20, limit_price=109, fee_rate=0.01,
        idempotency_key="fifo-fee-sell", signal_timestamp=t2, strategy_version="sell@v1",
    )
    first_sell = repository.record_fill(
        order_id=sell["order_id"], timestamp=t3, quantity=15, price=110,
        fee=1.5, idempotency_key="fifo-fee-sell-fill-1",
    )
    second_sell = repository.record_fill(
        order_id=sell["order_id"], timestamp=t3, quantity=5, price=111,
        fee=0.5, idempotency_key="fifo-fee-sell-fill-2",
    )

    lots = repository.list_position_lots(account["account_id"], symbol="123001")
    allocations = repository.list_fill_lot_allocations(account["account_id"], run_id="fifo-fee-run")
    assert len(lots) == 1
    assert lots[0]["source_fill_id"] == buy_fill["fill_id"]
    assert lots[0]["opened_at"] == t1.isoformat()
    assert lots[0]["original_quantity"] == 20
    assert lots[0]["remaining_quantity"] == 0
    assert lots[0]["unit_cost"] == pytest.approx(100.1)
    assert len(allocations) == 2
    assert [item["fill_id"] for item in allocations] == [
        first_sell["fill_id"], second_sell["fill_id"],
    ]
    assert sum(item["quantity"] for item in allocations) == 20
    assert sum(item["allocated_exit_fee"] for item in allocations) == pytest.approx(2.0)
    assert sum(item["realized_pnl"] for item in allocations) == pytest.approx(201.0)
    assert repository.reconcile_fifo_lots(account["account_id"])["balanced"] is True


def test_account_equity_curve_is_append_only_idempotent_and_tracks_drawdown(tmp_path):
    repository = SQLitePaperAccountRepository(str(tmp_path / "equity-curve.sqlite"))
    account = repository.create_account("equity", 10000)
    account_id = account["account_id"]
    t1 = datetime(2026, 4, 3, 9, 30, tzinfo=timezone.utc)
    t2 = t1 + timedelta(minutes=5)
    t3 = t2 + timedelta(minutes=5)

    first = repository.record_equity_snapshot(
        account_id=account_id, as_of=t1, cash=10000, frozen_cash=1000,
        market_value=0, marks={}, source_revision="market-v1",
    )
    assert first["equity"] == pytest.approx(10000)
    assert first["peak_equity"] == pytest.approx(10000)
    assert first["drawdown_pct"] == pytest.approx(0)

    second = repository.record_equity_snapshot(
        account_id=account_id, as_of=t2, cash=9900, frozen_cash=0,
        market_value=0, marks={}, source_revision="market-v2",
    )
    assert second["equity"] == pytest.approx(9900)
    assert second["peak_equity"] == pytest.approx(10000)
    assert second["drawdown_pct"] == pytest.approx(1.0)
    duplicate = repository.record_equity_snapshot(
        account_id=account_id, as_of=t2, cash=9900, frozen_cash=0,
        market_value=0, marks={}, source_revision="market-v2",
    )
    assert duplicate["curve_revision"] == second["curve_revision"]

    with pytest.raises(IdempotencyConflict):
        repository.record_equity_snapshot(
            account_id=account_id, as_of=t2, cash=9800, frozen_cash=0,
            market_value=0, marks={}, source_revision="market-v2",
        )
    degraded = repository.record_equity_snapshot(
        account_id=account_id, as_of=t3, cash=9900, frozen_cash=0,
        market_value=None, marks={}, source_revision="market-v3",
    )
    assert degraded["equity"] is None
    assert degraded["drawdown_pct"] is None
    assert degraded["quality_status"] == "degraded"
    assert degraded["peak_equity"] == pytest.approx(10000)
    assert len(repository.list_equity_snapshots(account_id)) == 3

    with pytest.raises(AccountError, match="时间不能倒退"):
        repository.record_equity_snapshot(
            account_id=account_id, as_of=t1 - timedelta(minutes=5),
            cash=10000, frozen_cash=0, market_value=0,
            marks={}, source_revision="older",
        )
