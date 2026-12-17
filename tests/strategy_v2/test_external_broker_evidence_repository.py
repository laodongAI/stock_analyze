from __future__ import annotations

import multiprocessing
import sqlite3

import pytest

from datetime import datetime, timezone

from backend.strategy_v2.application.eastmoney_deal_adapter import normalize_eastmoney_deals
from backend.strategy_v2.application.trade_reconstructor import (
    TradeReconstructionError, rebuild_external_broker_round_trips,
)
from backend.strategy_v2.infrastructure.paper_account_repository import SQLitePaperAccountRepository
from backend.strategy_v2.infrastructure.external_broker_evidence_repository import (
    ExternalBrokerEvidenceError,
    ExternalBrokerEvidenceRepository,
)


def _external_evidence_schema_worker(database_path, result_queue):
    try:
        repository = ExternalBrokerEvidenceRepository(database_path)
        with repository._connect() as db:
            tables = {
                row["name"] for row in db.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            row_count = db.execute("SELECT COUNT(*) FROM external_broker_fills").fetchone()[0]
        result_queue.put(("ok", "external_broker_fills" in tables, row_count))
    except Exception as exc:
        result_queue.put(("error", type(exc).__name__, str(exc)[:300]))


def _mapping():
    return {
        "run_id": "run-1",
        "snapshot_id": "snapshot-1",
        "timeframe": "5m",
        "strategy_version": "buy-v2",
        "v2_account_id": "paper-account-1",
        "v2_order_id": "paper-order-1",
    }


def _row(**changes):
    row = {
        "trade_date": "2026-12-14",
        "ts": "09:35:12",
        "code": "123255",
        "side": "买入",
        "price": 118.25,
        "num": 10,
        "amount": 1182.5,
        "deal_no": "deal-1",
        "order_no": "broker-order-1",
        "fee": 0.12,
    }
    row.update(changes)
    return row


def test_broker_order_mapping_is_durable_and_immutable(tmp_path):
    repo = ExternalBrokerEvidenceRepository(str(tmp_path / "external.db"))
    mapping = {
        "source": "eastmoney",
        "external_account_id": "broker-account",
        "external_order_id": "broker-order-1",
        **_mapping(),
    }
    first = repo.create_order_mapping(mapping)
    replay = repo.create_order_mapping(mapping)
    assert first["v2_order_id"] == "paper-order-1"
    assert replay["run_id"] == "run-1"
    with pytest.raises(ExternalBrokerEvidenceError, match="immutable"):
        repo.create_order_mapping({**mapping, "v2_order_id": "different-v2-order"})
    assert len(repo.list_order_mappings(
        source="eastmoney", external_account_id="broker-account", run_id="run-1"
    )) == 1


def test_external_deal_ingest_is_idempotent_and_kept_outside_paper_fills(tmp_path):
    repo = ExternalBrokerEvidenceRepository(str(tmp_path / "external.db"))
    normalized = normalize_eastmoney_deals(
        [_row()], account_id="broker-account", timezone_name="Asia/Shanghai",
        order_mapping={"broker-order-1": _mapping()},
    )
    first = repo.persist_candidates(
        source="eastmoney", external_account_id="broker-account",
        candidates=normalized["candidates"],
    )
    replay = repo.persist_candidates(
        source="eastmoney", external_account_id="broker-account",
        candidates=normalized["candidates"],
    )
    assert first == {"inserted": 1, "replayed": 0}
    assert replay == {"inserted": 0, "replayed": 1}
    fills = repo.list_fills(run_id="run-1", source="eastmoney")
    assert len(fills) == 1
    assert fills[0]["v2_order_id"] == "paper-order-1"
    assert fills[0]["accounting_eligible"] is True


def test_unmapped_external_deal_is_persisted_as_blocked_not_assigned_to_a_run(tmp_path):
    repo = ExternalBrokerEvidenceRepository(str(tmp_path / "external.db"))
    normalized = normalize_eastmoney_deals(
        [_row(order_no="unknown-order", fee=None)],
        account_id="broker-account", timezone_name="Asia/Shanghai",
        order_mapping={},
    )
    result = repo.persist_candidates(
        source="eastmoney", external_account_id="broker-account",
        candidates=normalized["candidates"],
    )
    assert result == {"inserted": 1, "replayed": 0}
    rows = repo.list_account_fills(source="eastmoney", external_account_id="broker-account")
    assert len(rows) == 1
    assert rows[0]["accounting_eligible"] is False
    assert rows[0]["run_id"] is None
    with repo._connect() as db:
        row = db.execute(
            "SELECT run_id,v2_order_id,accounting_eligible,blockers_json FROM external_broker_fills"
        ).fetchone()
    assert row["run_id"] is None
    assert row["v2_order_id"] is None
    assert row["accounting_eligible"] == 0
    assert "UNMAPPED_V2_ORDER" in row["blockers_json"]


def test_duplicate_deal_identity_with_changed_payload_is_rejected(tmp_path):
    repo = ExternalBrokerEvidenceRepository(str(tmp_path / "external.db"))
    first = normalize_eastmoney_deals(
        [_row()], account_id="broker-account", timezone_name="Asia/Shanghai",
        order_mapping={"broker-order-1": _mapping()},
    )["candidates"]
    changed = normalize_eastmoney_deals(
        [_row(price=118.30)], account_id="broker-account", timezone_name="Asia/Shanghai",
        order_mapping={"broker-order-1": _mapping()},
    )["candidates"]
    repo.persist_candidates(source="eastmoney", external_account_id="broker-account", candidates=first)
    with pytest.raises(ExternalBrokerEvidenceError, match="different payload"):
        repo.persist_candidates(source="eastmoney", external_account_id="broker-account", candidates=changed)


def test_external_evidence_schema_is_multiworker_safe_and_preserves_imported_rows(tmp_path):
    database = str(tmp_path / "external-workers.db")
    repository = ExternalBrokerEvidenceRepository(database)
    normalized = normalize_eastmoney_deals(
        [_row()], account_id="broker-account", timezone_name="Asia/Shanghai",
        order_mapping={"broker-order-1": _mapping()},
    )
    repository.persist_candidates(
        source="eastmoney", external_account_id="broker-account",
        candidates=normalized["candidates"],
    )
    with sqlite3.connect(database) as db:
        schema_before = db.execute(
            "SELECT type,name,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name"
        ).fetchall()
    context = multiprocessing.get_context("spawn")
    result_queue = context.Queue()
    workers = [
        context.Process(target=_external_evidence_schema_worker, args=(database, result_queue))
        for _ in range(6)
    ]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(60)
        assert not worker.is_alive(), "external evidence schema worker timed out"
        assert worker.exitcode == 0
    results = [result_queue.get(timeout=5) for _ in workers]
    assert all(result == ("ok", True, 1) for result in results), results
    ExternalBrokerEvidenceRepository(database)
    with sqlite3.connect(database) as db:
        schema_after = db.execute(
            "SELECT type,name,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name"
        ).fetchall()
        assert db.execute("SELECT COUNT(*) FROM external_broker_fills").fetchone()[0] == 1
    assert schema_after == schema_before


def test_late_order_mapping_unblocks_existing_ocr_deal_without_mutating_raw_evidence(tmp_path):
    repo = ExternalBrokerEvidenceRepository(str(tmp_path / "late-mapping.db"))
    rows = [_row(fee=0.12)]
    first_normalized = normalize_eastmoney_deals(
        rows, account_id="broker-account", timezone_name="Asia/Shanghai",
        order_mapping={},
    )
    first = repo.persist_candidates(
        source="eastmoney", external_account_id="broker-account",
        candidates=first_normalized["candidates"],
    )
    assert first == {"inserted": 1, "replayed": 0}
    assert repo.list_fills(run_id="run-1", source="eastmoney") == []

    repo.create_order_mapping({
        "source": "eastmoney", "external_account_id": "broker-account",
        "external_order_id": "O-001", "v2_account_id": "paper-account-1",
        "v2_order_id": "paper-order-1", "run_id": "run-1",
        "snapshot_id": "snapshot-1", "timeframe": "5m",
        "strategy_version": "buy-v3",
    })
    linked = repo.list_fills(run_id="run-1", source="eastmoney")
    assert len(linked) == 1
    assert linked[0]["accounting_eligible"] is True
    assert linked[0]["v2_order_id"] == "paper-order-1"
    assert linked[0]["payload"]["timeframe"] == "5m"

    mapped_normalized = normalize_eastmoney_deals(
        rows, account_id="broker-account", timezone_name="Asia/Shanghai",
        order_mapping={"O-001": _mapping()},
    )
    replay = repo.persist_candidates(
        source="eastmoney", external_account_id="broker-account",
        candidates=mapped_normalized["candidates"],
    )
    assert replay == {"inserted": 0, "replayed": 1}
    assert len(repo.list_fills(run_id="run-1", source="eastmoney")) == 1


def test_external_order_mappings_and_ocr_fills_are_append_only(tmp_path):
    repo = ExternalBrokerEvidenceRepository(str(tmp_path / "external-append-only.db"))
    repo.create_order_mapping({
        "source": "eastmoney", "external_account_id": "broker-account",
        "external_order_id": "O-001", **_mapping(),
    })
    candidate = normalize_eastmoney_deals(
        [_row()], account_id="broker-account", timezone_name="Asia/Shanghai",
        order_mapping={"O-001": _mapping()},
    )["candidates"]
    repo.persist_candidates(
        source="eastmoney", external_account_id="broker-account", candidates=candidate,
    )
    with repo._connect() as db:
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            db.execute(
                "UPDATE external_broker_order_mappings SET v2_order_id='changed'"
            )
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            db.execute(
                "DELETE FROM external_broker_fills WHERE external_deal_id='deal-1'"
            )


def test_external_broker_fills_rebuild_fifo_only_after_exact_v2_order_lineage(tmp_path):
    paper = SQLitePaperAccountRepository(str(tmp_path / "paper.db"))
    account = paper.create_account("paper", 10000)
    run_id, snapshot_id, strategy_version = "run-real-1", "snapshot-real-1", "suite-1@v1"
    buy_order = paper.submit_order(
        account_id=account["account_id"], run_id=run_id, snapshot_id=snapshot_id,
        symbol="123255", side="BUY", quantity=10, limit_price=120,
        fee_rate=0.001, idempotency_key="paper-buy-1",
        signal_timestamp=datetime.fromisoformat("2026-12-14T09:30:00+08:00"),
        strategy_version=strategy_version,
    )
    paper.record_fill(
        order_id=buy_order["order_id"],
        timestamp=datetime.fromisoformat("2026-12-14T09:35:00+08:00"),
        quantity=10, price=100, fee=0.1, idempotency_key="paper-buy-fill-1",
    )
    sell_order = paper.submit_order(
        account_id=account["account_id"], run_id=run_id, snapshot_id=snapshot_id,
        symbol="123255", side="SELL", quantity=10, limit_price=90,
        fee_rate=0.001, idempotency_key="paper-sell-1",
        signal_timestamp=datetime.fromisoformat("2026-12-14T09:36:00+08:00"),
        strategy_version=strategy_version,
    )

    evidence = ExternalBrokerEvidenceRepository(str(tmp_path / "external.db"))
    mappings = {
        "broker-buy": {
            "source": "eastmoney", "external_account_id": "broker-account",
            "external_order_id": "broker-buy", "v2_account_id": account["account_id"],
            "v2_order_id": buy_order["order_id"], "run_id": run_id,
            "snapshot_id": snapshot_id, "timeframe": "5m",
            "strategy_version": strategy_version,
        },
        "broker-sell": {
            "source": "eastmoney", "external_account_id": "broker-account",
            "external_order_id": "broker-sell", "v2_account_id": account["account_id"],
            "v2_order_id": sell_order["order_id"], "run_id": run_id,
            "snapshot_id": snapshot_id, "timeframe": "5m",
            "strategy_version": strategy_version,
        },
    }
    for mapping in mappings.values():
        evidence.create_order_mapping(mapping)
    normalized = normalize_eastmoney_deals(
        [
            _row(deal_no="broker-deal-buy", order_no="broker-buy", side="买入",
                 ts="09:35:00", price=100, num=10, amount=1000, fee=0.1),
            _row(deal_no="broker-deal-sell", order_no="broker-sell", side="卖出",
                 ts="09:40:00", price=105, num=10, amount=1050, fee=0.1),
        ],
        account_id="broker-account", timezone_name="Asia/Shanghai",
        order_mapping={
            key: {name: value for name, value in mapping.items()
                  if name not in {"source", "external_account_id", "external_order_id"}}
            for key, mapping in mappings.items()
        },
    )
    evidence.persist_candidates(
        source="eastmoney", external_account_id="broker-account",
        candidates=normalized["candidates"],
    )

    # Reopen both SQLite repositories to prove broker mapping and paper order
    # lineage survive process restart before FIFO reconstruction.
    evidence_reloaded = ExternalBrokerEvidenceRepository(str(tmp_path / "external.db"))
    paper_reloaded = SQLitePaperAccountRepository(str(tmp_path / "paper.db"))
    result = rebuild_external_broker_round_trips(
        evidence_reloaded, paper_reloaded, run_id=run_id, snapshot_id=snapshot_id,
        timeframe="5m", source="eastmoney",
        as_of_timestamp=datetime.fromisoformat("2026-12-14T09:45:00+08:00"),
    )
    assert len(result["closed_trade_lots"]) == 1
    assert result["closed_trade_lots"][0]["quantity"] == 10
    assert result["closed_trade_lots"][0]["run_id"] == run_id
    assert result["closed_trade_lots"][0]["snapshot_id"] == snapshot_id
    assert result["closed_trade_lots"][0]["entry_external_order_id"] == "broker-buy"
    assert result["closed_trade_lots"][0]["entry_v2_order_id"] == buy_order["order_id"]
    assert result["closed_trade_lots"][0]["exit_external_order_id"] == "broker-sell"
    assert result["closed_trade_lots"][0]["exit_v2_order_id"] == sell_order["order_id"]
    assert result["external_broker_evidence"]["mapped_v2_order_count"] == 2
    assert result["external_broker_evidence"]["paper_ledger_mutated"] is False
    assert len(paper_reloaded.list_account_fills(account["account_id"], run_id=run_id)) == 1
    assert paper_reloaded.get_order(sell_order["order_id"])["status"] == "open"
    assert paper_reloaded.reconcile_account(account["account_id"])["balanced"] is True


def test_external_broker_fifo_rejects_wrong_mapped_v2_order_identity(tmp_path):
    paper = SQLitePaperAccountRepository(str(tmp_path / "paper.db"))
    account = paper.create_account("paper", 10000)
    order = paper.submit_order(
        account_id=account["account_id"], run_id="run-1", snapshot_id="snapshot-1",
        symbol="123255", side="BUY", quantity=10, limit_price=120,
        fee_rate=0.001, idempotency_key="paper-buy-1",
        signal_timestamp=datetime.fromisoformat("2026-12-14T09:30:00+08:00"),
        strategy_version="suite-1@v1",
    )
    evidence = ExternalBrokerEvidenceRepository(str(tmp_path / "external.db"))
    evidence.create_order_mapping({
        "source": "eastmoney", "external_account_id": "broker-account",
        "external_order_id": "broker-order-1", "v2_account_id": account["account_id"],
        "v2_order_id": order["order_id"], "run_id": "run-1",
        "snapshot_id": "wrong-snapshot", "timeframe": "5m",
        "strategy_version": "suite-1@v1",
    })
    normalized = normalize_eastmoney_deals(
        [_row()], account_id="broker-account", timezone_name="Asia/Shanghai",
        order_mapping={"broker-order-1": {
            "run_id": "run-1", "snapshot_id": "wrong-snapshot", "timeframe": "5m",
            "strategy_version": "suite-1@v1", "v2_account_id": account["account_id"],
            "v2_order_id": order["order_id"],
        }},
    )
    evidence.persist_candidates(
        source="eastmoney", external_account_id="broker-account",
        candidates=normalized["candidates"],
    )
    with pytest.raises(TradeReconstructionError, match="snapshot_id mismatch"):
        rebuild_external_broker_round_trips(
            evidence, paper, run_id="run-1", snapshot_id="snapshot-1",
            timeframe="5m", source="eastmoney",
        )
