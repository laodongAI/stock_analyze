from __future__ import annotations

import json

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import subprocess
import sys
import sqlite3

import pytest

from backend.strategy_v2.application.execution_model import (
    ExecutionBar, ExecutionRequest, FillStatus, NextBarExecutionModel, OrderSide,
)
from backend.strategy_v2.application.decision_runtime import DecisionContext, DecisionResult, SignalType
from backend.strategy_v2.application.unified_engine import (
    HistoricalBacktestAdapter, RealtimePaperAdapter, UnifiedExecutionEngine,
)
from backend.strategy_v2.infrastructure.paper_account_repository import (
    AccountError, IdempotencyConflict, SQLitePaperAccountRepository,
)


def _time(minute: int) -> datetime:
    return datetime(2026, 2, 3, 10, 0, tzinfo=timezone.utc) + timedelta(minutes=minute)


def _bar(minute: int, *, volume: float = 1000, suspended: bool = False,
         limit_up=120, limit_down=80, open_price: float = 100) -> ExecutionBar:
    return ExecutionBar(_time(minute), open_price, open_price + 1, open_price - 1,
                        open_price, volume, True, suspended, limit_up, limit_down, True, True, True)


def test_execution_uses_next_bar_and_supports_partial_fill() -> None:
    request = ExecutionRequest(_time(0), OrderSide.BUY, 80, participation_rate=0.05,
                               slippage_bps=0, fee_rate=0, max_wait_bars=1)
    result = NextBarExecutionModel().execute(request, [_bar(0), _bar(1)])
    assert result.status is FillStatus.PARTIAL
    assert result.filled_quantity == 50
    assert result.remaining_quantity == 30
    assert result.fills[0].timestamp == _time(1)
    assert result.fills[0].source_bar_timestamp > request.signal_timestamp


def test_execution_skips_suspension_and_locked_limit_then_fills_next_executable_bar() -> None:
    request = ExecutionRequest(_time(0), OrderSide.BUY, 20, participation_rate=0.5,
                               slippage_bps=0, fee_rate=0, max_wait_bars=3)
    result = NextBarExecutionModel().execute(request, [
        _bar(1, suspended=True), _bar(2, limit_up=100, open_price=100), _bar(3),
    ])
    assert result.status is FillStatus.FILLED
    assert result.fills[0].timestamp == _time(3)


def test_execution_never_fills_on_signal_bar() -> None:
    request = ExecutionRequest(_time(0), OrderSide.SELL, 10)
    result = NextBarExecutionModel().execute(request, [_bar(0)])
    assert result.status is FillStatus.EXPIRED
    assert result.filled_quantity == 0


def test_paper_account_partial_fills_idempotency_and_reconciliation(tmp_path) -> None:
    repo = SQLitePaperAccountRepository(str(tmp_path / "paper.db"))
    account = repo.create_account("paper", 100000)
    account_id = account["account_id"]
    order = repo.submit_order(
        account_id=account_id, run_id="run-1", snapshot_id="snapshot-1",
        symbol="123001", side="BUY", quantity=20, limit_price=100,
        fee_rate=0.0005, idempotency_key="buy:run-1:bar-0",
        signal_timestamp=_time(0), strategy_version="buy-asset@v1",
    )
    assert repo.submit_order(
        account_id=account_id, run_id="run-1", snapshot_id="snapshot-1",
        symbol="123001", side="BUY", quantity=20, limit_price=100,
        fee_rate=0.0005, idempotency_key="buy:run-1:bar-0",
        signal_timestamp=_time(0), strategy_version="buy-asset@v1",
    )["order_id"] == order["order_id"]
    with pytest.raises(IdempotencyConflict):
        repo.submit_order(
            account_id=account_id, run_id="run-1", snapshot_id="snapshot-1",
            symbol="123001", side="BUY", quantity=30, limit_price=100,
            fee_rate=0.0005, idempotency_key="buy:run-1:bar-0",
            signal_timestamp=_time(0), strategy_version="buy-asset@v1",
        )

    first = repo.record_fill(order_id=order["order_id"], timestamp=_time(1),
                             quantity=10, price=99, fee=0.5, idempotency_key="fill-1")
    assert repo.record_fill(order_id=order["order_id"], timestamp=_time(1),
                            quantity=10, price=99, fee=0.5, idempotency_key="fill-1")["fill_id"] == first["fill_id"]
    with pytest.raises(IdempotencyConflict):
        repo.record_fill(order_id=order["order_id"], timestamp=_time(1),
                         quantity=9, price=99, fee=0.5, idempotency_key="fill-1")
    repo.record_fill(order_id=order["order_id"], timestamp=_time(2),
                     quantity=10, price=100, fee=0.5, idempotency_key="fill-2")
    state = repo.get_account(account_id)
    assert state["cash"] == pytest.approx(98009.0)
    assert state["frozen_cash"] == pytest.approx(0)
    assert state["positions"][0]["quantity"] == 20
    assert repo.reconcile_account(account_id)["balanced"] is True


def test_sell_order_freezes_position_and_cancel_releases_it(tmp_path) -> None:
    repo = SQLitePaperAccountRepository(str(tmp_path / "paper.db"))
    account = repo.create_account("paper", 100000)
    account_id = account["account_id"]
    buy = repo.submit_order(account_id=account_id, run_id="r", snapshot_id="s",
        symbol="123001", side="BUY", quantity=20, limit_price=100, fee_rate=0,
        idempotency_key="buy", signal_timestamp=_time(0), strategy_version="buy@1")
    repo.record_fill(order_id=buy["order_id"], timestamp=_time(1), quantity=20,
                     price=100, fee=0, idempotency_key="fill-buy")
    sell = repo.submit_order(account_id=account_id, run_id="r", snapshot_id="s",
        symbol="123001", side="SELL", quantity=10, limit_price=110, fee_rate=0,
        idempotency_key="sell", signal_timestamp=_time(2), strategy_version="sell@1")
    assert repo.get_account(account_id)["positions"][0]["frozen_quantity"] == 10
    repo.cancel_order(sell["order_id"], idempotency_key="cancel-sell")
    assert repo.get_account(account_id)["positions"][0]["frozen_quantity"] == 0
    assert repo.reconcile_account(account_id)["balanced"] is True


def test_fill_must_occur_after_signal_bar_and_cash_shortage_blocks_order(tmp_path) -> None:
    repo = SQLitePaperAccountRepository(str(tmp_path / "paper.db"))
    account = repo.create_account("small", 100)
    with pytest.raises(AccountError, match="资金不足"):
        repo.submit_order(account_id=account["account_id"], run_id="r", snapshot_id="s",
            symbol="123001", side="BUY", quantity=20, limit_price=100, fee_rate=0,
            idempotency_key="too-large", signal_timestamp=_time(0), strategy_version="buy@1")
    order = repo.submit_order(account_id=account["account_id"], run_id="r", snapshot_id="s",
        symbol="123001", side="BUY", quantity=1, limit_price=10, fee_rate=0,
        idempotency_key="small-order", signal_timestamp=_time(0), strategy_version="buy@1")
    with pytest.raises(AccountError, match="晚于信号"):
        repo.record_fill(order_id=order["order_id"], timestamp=_time(0), quantity=1,
                         price=10, fee=0, idempotency_key="same-bar")


def test_expired_order_releases_frozen_cash_and_is_audited(tmp_path) -> None:
    repo = SQLitePaperAccountRepository(str(tmp_path / "paper.db"))
    account = repo.create_account("expiry", 10000)
    order = repo.submit_order(account_id=account["account_id"], run_id="r", snapshot_id="s",
        symbol="123001", side="BUY", quantity=20, limit_price=100, fee_rate=0.001,
        idempotency_key="expire-order", signal_timestamp=_time(0), strategy_version="buy@1")
    assert repo.get_account(account["account_id"])["frozen_cash"] > 0
    expired = repo.expire_order(order["order_id"], idempotency_key="expired-window")
    assert expired["status"] == "expired"
    state = repo.get_account(account["account_id"])
    assert state["frozen_cash"] == 0
    assert repo.reconcile_account(account["account_id"])["balanced"] is True


def test_execution_fails_closed_when_volume_status_or_price_limits_are_unverified() -> None:
    request = ExecutionRequest(_time(0), OrderSide.BUY, 10, participation_rate=1,
                               slippage_bps=0, fee_rate=0, max_wait_bars=1)
    unverified = ExecutionBar(_time(1), 100, 101, 99, 100, 1000, volume_trusted=True)
    result = NextBarExecutionModel().execute(request, [unverified])
    assert result.status is FillStatus.BLOCKED
    assert result.filled_quantity == 0


def test_next_bar_fill_uses_completed_bar_close_not_lookahead_open_price() -> None:
    request = ExecutionRequest(_time(0), OrderSide.BUY, 10, participation_rate=1,
                               slippage_bps=0, fee_rate=0, max_wait_bars=1)
    bar = ExecutionBar(_time(1), 100, 103, 99, 102, 1000,
        volume_trusted=True, status_trusted=True, limits_trusted=True,
        limit_up=120, limit_down=80, bar_open_timestamp=_time(0))
    result = NextBarExecutionModel().execute(request, [bar])
    assert result.status is FillStatus.FILLED
    assert result.fills[0].price == 102
    assert result.fills[0].timestamp == _time(1)


def test_execution_skips_bar_that_opened_before_signal_timestamp() -> None:
    request = ExecutionRequest(_time(0), OrderSide.BUY, 10, participation_rate=1,
                               slippage_bps=0, fee_rate=0, max_wait_bars=2)
    overlapping = replace(_bar(1), bar_open_timestamp=_time(-1))
    next_bar = replace(_bar(2), bar_open_timestamp=_time(0))
    result = NextBarExecutionModel().execute(request, [overlapping, next_bar])
    assert result.status is FillStatus.FILLED
    assert result.fills[0].source_bar_timestamp == _time(2)


def test_unified_engine_keeps_partial_order_across_bars_and_recovers_after_restart(tmp_path) -> None:
    database = str(tmp_path / "engine.db")
    repo = SQLitePaperAccountRepository(database)
    account = repo.create_account("engine", 100000)

    class BuyRuntime:
        def evaluate(self, context):
            return DecisionResult(
                SignalType.BUY, "BUY_RULE_MATCH", "test buy", context.run_id,
                context.snapshot_id, context.symbol, context.timeframe,
                context.bar_timestamp, {"buy": {"asset_id": "buy-asset", "version": 1}}, {},
            )

    engine = UnifiedExecutionEngine(BuyRuntime(), NextBarExecutionModel(), repo)
    context = DecisionContext(
        run_id="run-partial", snapshot_id="snapshot-1", symbol="123001",
        timeframe="5m", as_of=_time(0), bar_timestamp=_time(0), closed_bar=True,
        features={"bond_price": 100.0}, available_cash=100000,
    )
    outcome = engine.process_bar(
        context, account_id=account["account_id"], future_bars=[_bar(1)],
        order_quantity=80, participation_rate=0.05, slippage_bps=0, fee_rate=0,
        max_wait_bars=2,
    )
    assert outcome.execution is not None
    assert outcome.execution.status is FillStatus.PARTIAL
    assert outcome.execution.filled_quantity == 50
    assert outcome.order is not None and outcome.order["status"] == "partial"
    assert outcome.order["remaining_quantity"] == 30
    assert outcome.order["bars_waited"] == 1

    # Replaying the same signal/Bar is idempotent and cannot change the partial fill.
    replay = engine.process_bar(
        context, account_id=account["account_id"], future_bars=[_bar(1)],
        order_quantity=80, participation_rate=0.05, slippage_bps=0, fee_rate=0,
        max_wait_bars=2,
    )
    assert replay.order is not None and replay.order["remaining_quantity"] == 30
    assert replay.execution is None
    assert repo.get_account(account["account_id"])["positions"][0]["quantity"] == 50

    # Simulate process restart: a new repository/engine instance reads the open
    # order, remaining quantity, reservation and wait counter from SQLite.
    recovered_repo = SQLitePaperAccountRepository(database)
    assert recovered_repo.list_open_orders(account["account_id"])[0]["order_id"] == outcome.order["order_id"]
    recovered_engine = UnifiedExecutionEngine(BuyRuntime(), NextBarExecutionModel(), recovered_repo)
    progressed = recovered_engine.advance_pending_orders(
        account_id=account["account_id"], symbol="123001", completed_bar=_bar(2),
    )
    assert len(progressed) == 1
    assert progressed[0]["execution"].status is FillStatus.FILLED
    assert progressed[0]["order"]["status"] == "filled"
    assert progressed[0]["order"]["remaining_quantity"] == 0

    # Re-delivery of the same Bar after reconnect must not advance/fill twice.
    assert recovered_engine.advance_pending_orders(
        account_id=account["account_id"], symbol="123001", completed_bar=_bar(2),
    ) == []
    state = recovered_repo.get_account(account["account_id"])
    assert state["frozen_cash"] == pytest.approx(0)
    assert state["positions"][0]["quantity"] == 80
    assert recovered_repo.reconcile_account(account["account_id"])["balanced"] is True


def test_pending_order_wait_counter_is_idempotent_and_persisted(tmp_path):
    database = str(tmp_path / "pending.db")
    repo = SQLitePaperAccountRepository(database)
    account = repo.create_account("pending", 10000)
    order = repo.submit_order(
        account_id=account["account_id"], run_id="r", snapshot_id="s",
        symbol="123001", side="BUY", quantity=10, limit_price=100,
        fee_rate=0, idempotency_key="pending-order", signal_timestamp=_time(0),
        strategy_version="buy@v1", max_wait_bars=3,
    )
    first = repo.mark_order_bar_processed(order["order_id"], _time(1))
    duplicate = repo.mark_order_bar_processed(order["order_id"], _time(1))
    assert first["bars_waited"] == duplicate["bars_waited"] == 1
    assert duplicate["last_processed_bar_timestamp"] == _time(1).isoformat()
    with pytest.raises(AccountError, match="不能倒退"):
        repo.mark_order_bar_processed(order["order_id"], _time(0) + timedelta(seconds=30))
    recovered = SQLitePaperAccountRepository(database).list_open_orders(account["account_id"])
    assert recovered[0]["max_wait_bars"] == 3
    assert recovered[0]["bars_waited"] == 1


def test_forced_risk_exit_order_binds_risk_strategy_version(tmp_path) -> None:
    repo = SQLitePaperAccountRepository(str(tmp_path / "risk-exit.db"))
    account = repo.create_account("risk-exit", 100000)
    opening = repo.submit_order(
        account_id=account["account_id"], run_id="run-risk", snapshot_id="snapshot-1",
        symbol="123001", side="BUY", quantity=10, limit_price=100, fee_rate=0,
        idempotency_key="opening-buy", signal_timestamp=_time(0), strategy_version="buy@v1",
    )
    repo.record_fill(
        order_id=opening["order_id"], timestamp=_time(1), quantity=10,
        price=100, fee=0, idempotency_key="opening-fill",
    )

    class ForcedRiskRuntime:
        def evaluate(self, context):
            return DecisionResult(
                SignalType.SELL, "MAX_TRADE_LOSS_EXIT", "hard loss limit",
                context.run_id, context.snapshot_id, context.symbol, context.timeframe,
                context.bar_timestamp,
                {"sell": {"asset_id": "sell-asset", "version": 3},
                 "risk": {"asset_id": "risk-asset", "version": 2}}, {},
            )

    engine = UnifiedExecutionEngine(ForcedRiskRuntime(), NextBarExecutionModel(), repo)
    context = DecisionContext(
        run_id="run-risk", snapshot_id="snapshot-1", symbol="123001", timeframe="5m",
        as_of=_time(2), bar_timestamp=_time(2), closed_bar=True,
        features={"bond_price": 100.0}, position_quantity=10, available_cash=99000,
    )
    result = engine.process_bar(
        context, account_id=account["account_id"], future_bars=[_bar(3)],
        participation_rate=1, slippage_bps=0, fee_rate=0, max_wait_bars=1,
    )
    assert result.order is not None
    assert result.order["strategy_version"] == "risk-asset@v2"
    assert result.order["status"] == "filled"


def test_execution_rejects_unknown_side_instead_of_treating_it_as_sell() -> None:
    request = ExecutionRequest(_time(0), "BUY", 10)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="side must be an OrderSide"):
        NextBarExecutionModel().execute(request, [_bar(1)])


def test_execution_rejects_boolean_max_wait_bars() -> None:
    request = ExecutionRequest(_time(0), OrderSide.BUY, 10, max_wait_bars=True)
    with pytest.raises(ValueError, match="max_wait_bars invalid"):
        NextBarExecutionModel().execute(request, [_bar(1)])


def test_execution_skips_fill_when_slippage_price_is_outside_observed_bar_range() -> None:
    request = ExecutionRequest(
        _time(0), OrderSide.BUY, 10, participation_rate=1,
        slippage_bps=200, fee_rate=0, max_wait_bars=1,
    )
    result = NextBarExecutionModel().execute(request, [_bar(1)])
    assert result.status is FillStatus.BLOCKED
    assert result.filled_quantity == 0
    assert result.reason_code == "NO_EXECUTABLE_LIQUIDITY"


def test_execution_rejects_boolean_volume_multiplier_even_when_equal_to_one() -> None:
    request = ExecutionRequest(
        _time(0), OrderSide.BUY, 10, participation_rate=1,
        slippage_bps=0, fee_rate=0, max_wait_bars=1,
    )
    malformed = replace(_bar(1), volume_multiplier=True)
    result = NextBarExecutionModel().execute(request, [malformed])
    assert result.status is FillStatus.BLOCKED
    assert result.filled_quantity == 0


def test_pending_order_advancement_is_scoped_to_requested_symbol(tmp_path):
    repo = SQLitePaperAccountRepository(str(tmp_path / "symbol-scope.db"))
    account = repo.create_account("symbol-scope", 100000)
    first = repo.submit_order(
        account_id=account["account_id"], run_id="r", snapshot_id="s",
        symbol="123001", side="BUY", quantity=10, limit_price=100,
        fee_rate=0, idempotency_key="order-123001", signal_timestamp=_time(0),
        strategy_version="buy@v1", max_wait_bars=3,
    )
    second = repo.submit_order(
        account_id=account["account_id"], run_id="r", snapshot_id="s",
        symbol="123002", side="BUY", quantity=10, limit_price=100,
        fee_rate=0, idempotency_key="order-123002", signal_timestamp=_time(0),
        strategy_version="buy@v1", max_wait_bars=3,
    )

    class UnusedRuntime:
        def evaluate(self, context):
            raise AssertionError("pending order advancement must not evaluate a new signal")

    engine = UnifiedExecutionEngine(UnusedRuntime(), NextBarExecutionModel(), repo)
    outcomes = engine.advance_pending_orders(
        account_id=account["account_id"], symbol="123001",
        completed_bar=_bar(1, suspended=True),
    )
    assert len(outcomes) == 1
    assert outcomes[0]["order"]["order_id"] == first["order_id"]
    assert repo.get_order(first["order_id"])["bars_waited"] == 1
    assert repo.get_order(second["order_id"])["bars_waited"] == 0


def test_recovery_expires_order_when_wait_limit_was_committed_before_restart(tmp_path):
    database = str(tmp_path / "expire-recovery.db")
    repo = SQLitePaperAccountRepository(database)
    account = repo.create_account("expire-recovery", 10000)
    order = repo.submit_order(
        account_id=account["account_id"], run_id="r", snapshot_id="s",
        symbol="123001", side="BUY", quantity=10, limit_price=100,
        fee_rate=0, idempotency_key="expire-recovery-order", signal_timestamp=_time(0),
        strategy_version="buy@v1", max_wait_bars=1,
    )
    # Simulate a process crash after persisting the last allowed Bar count but
    # before it can release the remaining reservation via expire_order().
    repo.mark_order_bar_processed(order["order_id"], _time(1))
    recovered = SQLitePaperAccountRepository(database)
    class UnusedRuntime:
        def evaluate(self, context):
            raise AssertionError("recovery must not evaluate a signal")
    engine = UnifiedExecutionEngine(UnusedRuntime(), NextBarExecutionModel(), recovered)
    result = engine.advance_pending_orders(
        account_id=account["account_id"], symbol="123001", completed_bar=_bar(1),
    )
    assert len(result) == 1
    assert result[0]["order"]["status"] == "expired"
    state = recovered.get_account(account["account_id"])
    assert state["frozen_cash"] == pytest.approx(0)
    assert recovered.reconcile_account(account["account_id"])["balanced"] is True


def test_pending_order_does_not_advance_on_unclosed_bar(tmp_path):
    repo = SQLitePaperAccountRepository(str(tmp_path / "unclosed.db"))
    account = repo.create_account("unclosed", 10000)
    order = repo.submit_order(
        account_id=account["account_id"], run_id="r", snapshot_id="s",
        symbol="123001", side="BUY", quantity=10, limit_price=100,
        fee_rate=0, idempotency_key="unclosed-order", signal_timestamp=_time(0),
        strategy_version="buy@v1", max_wait_bars=2,
    )
    class UnusedRuntime:
        def evaluate(self, context):
            raise AssertionError("pending order advancement must not evaluate a signal")
    engine = UnifiedExecutionEngine(UnusedRuntime(), NextBarExecutionModel(), repo)
    with pytest.raises(ValueError, match="completed Bar"):
        engine.advance_pending_orders(
            account_id=account["account_id"], symbol="123001",
            completed_bar=replace(_bar(1), is_closed=False),
        )
    assert repo.get_order(order["order_id"])["bars_waited"] == 0


def test_realtime_adapter_advances_pending_orders_on_matching_completed_bar(tmp_path):
    repo = SQLitePaperAccountRepository(str(tmp_path / "adapter.db"))
    account = repo.create_account("adapter", 10000)
    order = repo.submit_order(
        account_id=account["account_id"], run_id="paper-run", snapshot_id="snapshot",
        symbol="123001", side="BUY", quantity=10, limit_price=100,
        fee_rate=0, idempotency_key="adapter-order", signal_timestamp=_time(0),
        strategy_version="buy@v1", participation_rate=1, slippage_bps=0, max_wait_bars=2,
    )

    class HoldRuntime:
        def evaluate(self, context):
            return DecisionResult(
                SignalType.HOLD, "NO_SIGNAL", "no new signal", context.run_id,
                context.snapshot_id, context.symbol, context.timeframe,
                context.bar_timestamp, {}, {},
            )

    engine = UnifiedExecutionEngine(HoldRuntime(), NextBarExecutionModel(), repo)
    adapter = RealtimePaperAdapter(engine)
    context = DecisionContext(
        run_id="paper-run", snapshot_id="snapshot", symbol="123001", timeframe="5m",
        as_of=_time(1), bar_timestamp=_time(1), closed_bar=True,
        features={"bond_price": 100.0}, execution_mode="paper",
    )
    result = adapter.process_completed_bar(
        context, account_id=account["account_id"], completed_bar=_bar(1),
    )
    assert len(result.pending_orders) == 1
    assert result.pending_orders[0]["order"]["order_id"] == order["order_id"]
    assert result.pending_orders[0]["order"]["status"] == "filled"
    assert repo.get_order(order["order_id"])["remaining_quantity"] == 0


def test_historical_adapter_rejects_mismatched_or_unclosed_bar(tmp_path):
    repo = SQLitePaperAccountRepository(str(tmp_path / "historical-adapter.db"))
    class HoldRuntime:
        def evaluate(self, context):
            return DecisionResult(
                SignalType.HOLD, "NO_SIGNAL", "no new signal", context.run_id,
                context.snapshot_id, context.symbol, context.timeframe,
                context.bar_timestamp, {}, {},
            )
    adapter = HistoricalBacktestAdapter(
        UnifiedExecutionEngine(HoldRuntime(), NextBarExecutionModel(), repo)
    )
    context = DecisionContext(
        run_id="backtest-run", snapshot_id="snapshot", symbol="123001", timeframe="5m",
        as_of=_time(1), bar_timestamp=_time(1), closed_bar=True,
        features={"bond_price": 100.0}, execution_mode="backtest",
    )
    with pytest.raises(ValueError, match="matching completed signal Bar"):
        adapter.process_bar(
            context, account_id="missing-account", completed_bar=_bar(2),
        )


def test_account_ledger_events_are_queryable_by_run_and_include_order_fill_links(tmp_path):
    repo = SQLitePaperAccountRepository(str(tmp_path / "events.db"))
    account = repo.create_account("events", 10000)
    order = repo.submit_order(
        account_id=account["account_id"], run_id="run-1", snapshot_id="snapshot-1",
        symbol="123001", side="BUY", quantity=10, limit_price=100, fee_rate=0,
        idempotency_key="event-order-1", signal_timestamp=_time(0),
        strategy_version="buy-asset@v1",
    )
    fill = repo.record_fill(
        order_id=order["order_id"], timestamp=_time(1), quantity=10,
        price=100, fee=0, idempotency_key="event-fill-1",
    )
    other = repo.submit_order(
        account_id=account["account_id"], run_id="run-2", snapshot_id="snapshot-2",
        symbol="123002", side="BUY", quantity=10, limit_price=100, fee_rate=0,
        idempotency_key="event-order-2", signal_timestamp=_time(2),
        strategy_version="buy-asset@v1",
    )
    events = repo.list_account_events(account["account_id"], run_id="run-1")
    assert [item["event_type"] for item in events] == ["ORDER_SUBMITTED", "FILL_RECORDED"]
    assert all(item["run_id"] == "run-1" for item in events)
    assert events[1]["payload"]["order_id"] == order["order_id"]
    assert events[1]["payload"]["fill_id"] == fill["fill_id"]
    assert events[1]["payload"]["fill_timestamp"] == _time(1).isoformat()
    assert events[1]["payload"]["order_status"] == "filled"
    assert events[1]["payload"]["remaining_quantity"] == 0
    assert events[1]["reference_id"] == fill["fill_id"]
    assert events[1]["occurred_at"] == events[1]["created_at"]
    assert [item["order_id"] for item in repo.list_account_orders(
        account["account_id"], run_id="run-2",
    )] == [other["order_id"]]



@pytest.mark.parametrize("terminal_action", ["cancel", "expire"])
def test_fill_races_with_cancel_or_expiry_without_double_booking(tmp_path, terminal_action):
    repo = SQLitePaperAccountRepository(str(tmp_path / f"race-{terminal_action}.db"))
    account = repo.create_account("race", 10000)
    order = repo.submit_order(
        account_id=account["account_id"], run_id="race-run", snapshot_id="race-snapshot",
        symbol="123001", side="BUY", quantity=10, limit_price=100, fee_rate=0,
        idempotency_key="race-order", signal_timestamp=_time(0), strategy_version="buy@v1",
    )
    barrier = Barrier(2)

    def apply_fill():
        barrier.wait()
        try:
            return repo.record_fill(
                order_id=order["order_id"], timestamp=_time(1), quantity=10,
                price=100, fee=0, idempotency_key="race-fill",
            )
        except AccountError as exc:
            return exc

    def terminate_order():
        barrier.wait()
        if terminal_action == "cancel":
            return repo.cancel_order(order["order_id"], idempotency_key="race-cancel")
        return repo.expire_order(order["order_id"], idempotency_key="race-expire")

    with ThreadPoolExecutor(max_workers=2) as pool:
        fill_future = pool.submit(apply_fill)
        terminal_future = pool.submit(terminate_order)
        fill_result = fill_future.result(timeout=15)
        terminal_result = terminal_future.result(timeout=15)

    final_order = repo.get_order(order["order_id"])
    fills = repo.list_fills(order["order_id"])
    assert final_order["status"] in {"filled", "cancelled", "expired"}
    assert final_order["remaining_quantity"] == (0 if final_order["status"] == "filled" else 10)
    assert len(fills) == (1 if final_order["status"] == "filled" else 0)
    if final_order["status"] == "filled":
        assert not isinstance(fill_result, AccountError)
        assert terminal_result["status"] == "filled"
    else:
        assert isinstance(fill_result, AccountError)
        assert final_order["status"] == ("cancelled" if terminal_action == "cancel" else "expired")

    account_state = repo.get_account(account["account_id"])
    assert account_state["frozen_cash"] == pytest.approx(0)
    if fills:
        assert account_state["positions"][0]["quantity"] == 10
    else:
        assert account_state["positions"] == []
    assert repo.reconcile_account(account["account_id"])["balanced"] is True
    run_events = repo.list_account_events(account["account_id"], run_id="race-run")
    event_types = [event["event_type"] for event in run_events]
    assert event_types.count("FILL_RECORDED") == len(fills)
    assert event_types.count("ORDER_CANCELLED") == (1 if final_order["status"] == "cancelled" else 0)
    assert event_types.count("ORDER_EXPIRED") == (1 if final_order["status"] == "expired" else 0)

    # Replaying either side of the race cannot append a second event or fill.
    if final_order["status"] == "filled":
        replayed = repo.record_fill(
            order_id=order["order_id"], timestamp=_time(1), quantity=10,
            price=100, fee=0, idempotency_key="race-fill",
        )
        assert replayed["fill_id"] == fills[0]["fill_id"]
    elif terminal_action == "cancel":
        assert repo.cancel_order(order["order_id"], idempotency_key="race-cancel")["status"] == "cancelled"
    else:
        assert repo.expire_order(order["order_id"], idempotency_key="race-expire")["status"] == "expired"
    assert len(repo.list_fills(order["order_id"])) == len(fills)
    assert len(repo.list_account_events(account["account_id"], run_id="race-run")) == len(run_events)



@pytest.mark.parametrize("terminal_action", ["cancel", "expire"])
def test_partial_fill_races_with_cancel_or_expiry_release_only_remaining_reservation(tmp_path, terminal_action):
    repo = SQLitePaperAccountRepository(str(tmp_path / f"partial-race-{terminal_action}.db"))
    account = repo.create_account("partial-race", 10000)
    order = repo.submit_order(
        account_id=account["account_id"], run_id="partial-race-run",
        snapshot_id="partial-race-snapshot", symbol="123001", side="BUY",
        quantity=20, limit_price=100, fee_rate=0,
        idempotency_key="partial-race-order", signal_timestamp=_time(0),
        strategy_version="buy@v1",
    )
    barrier = Barrier(2)

    def apply_partial_fill():
        barrier.wait()
        try:
            return repo.record_fill(
                order_id=order["order_id"], timestamp=_time(1), quantity=10,
                price=100, fee=0, idempotency_key="partial-race-fill",
            )
        except AccountError as exc:
            return exc

    def terminate_order():
        barrier.wait()
        if terminal_action == "cancel":
            return repo.cancel_order(order["order_id"], idempotency_key="partial-race-cancel")
        return repo.expire_order(order["order_id"], idempotency_key="partial-race-expire")

    with ThreadPoolExecutor(max_workers=2) as pool:
        fill_future = pool.submit(apply_partial_fill)
        terminal_future = pool.submit(terminate_order)
        fill_result = fill_future.result(timeout=15)
        terminal_result = terminal_future.result(timeout=15)

    final_order = repo.get_order(order["order_id"])
    fills = repo.list_fills(order["order_id"])
    assert final_order["status"] in {"cancelled", "expired"}
    assert final_order["remaining_quantity"] in {10, 20}
    assert len(fills) == (1 if final_order["remaining_quantity"] == 10 else 0)
    if fills:
        assert not isinstance(fill_result, AccountError)
        assert fills[0]["quantity"] == 10
        assert terminal_result["status"] == final_order["status"]
    else:
        assert isinstance(fill_result, AccountError)
        assert final_order["remaining_quantity"] == 20

    state = repo.get_account(account["account_id"])
    assert state["cash"] == pytest.approx(9000 if fills else 10000)
    assert state["frozen_cash"] == pytest.approx(0)
    assert (state["positions"][0]["quantity"] if state["positions"] else 0) == (10 if fills else 0)
    assert repo.reconcile_account(account["account_id"])["balanced"] is True
    events = repo.list_account_events(account["account_id"], run_id="partial-race-run")
    types = [item["event_type"] for item in events]
    assert types.count("FILL_RECORDED") == len(fills)
    assert types.count("ORDER_CANCELLED") == (1 if final_order["status"] == "cancelled" else 0)
    assert types.count("ORDER_EXPIRED") == (1 if final_order["status"] == "expired" else 0)



def test_process_crash_after_fill_event_insert_rolls_back_entire_transaction_and_recovers(tmp_path):
    database = str(tmp_path / "crash-during-fill.db")
    repo = SQLitePaperAccountRepository(database)
    account = repo.create_account("crash-recovery", 10000)
    order = repo.submit_order(
        account_id=account["account_id"], run_id="crash-run", snapshot_id="crash-snapshot",
        symbol="123001", side="BUY", quantity=10, limit_price=100, fee_rate=0,
        idempotency_key="crash-order", signal_timestamp=_time(0), strategy_version="buy@v1",
    )
    child = """
import os, sys
from datetime import datetime, timezone
from backend.strategy_v2.infrastructure.paper_account_repository import SQLitePaperAccountRepository

database, order_id = sys.argv[1], sys.argv[2]
repo = SQLitePaperAccountRepository(database)
original = SQLitePaperAccountRepository._event

def crash_after_event_insert(db, account_id, event_type, reference_id, amount, quantity, key, payload):
    original(db, account_id, event_type, reference_id, amount, quantity, key, payload)
    if event_type == "FILL_RECORDED":
        os._exit(73)

SQLitePaperAccountRepository._event = staticmethod(crash_after_event_insert)
repo.record_fill(
    order_id=order_id,
    timestamp=datetime(2026, 2, 3, 10, 1, tzinfo=timezone.utc),
    quantity=10, price=100, fee=0, idempotency_key="crash-fill",
)
"""
    process = subprocess.run(
        [sys.executable, "-c", child, database, order["order_id"]],
        capture_output=True, text=True, timeout=20,
    )
    assert process.returncode == 73, process.stderr

    recovered = SQLitePaperAccountRepository(database)
    state = recovered.get_account(account["account_id"])
    recovered_order = recovered.get_order(order["order_id"])
    assert state["cash"] == pytest.approx(10000)
    assert state["frozen_cash"] == pytest.approx(1000)
    assert state["positions"] == []
    assert recovered_order["status"] == "open"
    assert recovered_order["remaining_quantity"] == 10
    assert recovered.list_fills(order["order_id"]) == []
    events = recovered.list_account_events(account["account_id"], run_id="crash-run")
    assert [item["event_type"] for item in events] == ["ORDER_SUBMITTED"]
    assert recovered.reconcile_account(account["account_id"])["balanced"] is True

    replay = recovered.record_fill(
        order_id=order["order_id"], timestamp=_time(1), quantity=10,
        price=100, fee=0, idempotency_key="crash-fill",
    )
    assert replay["quantity"] == 10
    assert recovered.get_order(order["order_id"])["status"] == "filled"
    assert recovered.reconcile_account(account["account_id"])["balanced"] is True



@pytest.mark.parametrize("invalid_quantity", [True, 1.5, 0, -1])
def test_fill_rejects_non_integer_or_non_positive_quantity(tmp_path, invalid_quantity):
    repo = SQLitePaperAccountRepository(str(tmp_path / "invalid-fill-quantity.db"))
    account = repo.create_account("invalid-fill", 10000)
    order = repo.submit_order(
        account_id=account["account_id"], run_id="r", snapshot_id="s",
        symbol="123001", side="BUY", quantity=10, limit_price=100, fee_rate=0,
        idempotency_key="invalid-fill-order", signal_timestamp=_time(0),
        strategy_version="buy@v1",
    )
    with pytest.raises(ValueError, match="成交参数无效"):
        repo.record_fill(
            order_id=order["order_id"], timestamp=_time(1), quantity=invalid_quantity,
            price=100, fee=0, idempotency_key="invalid-fill-key",
        )
    assert repo.get_order(order["order_id"])["remaining_quantity"] == 10
    assert repo.list_fills(order["order_id"]) == []
    assert repo.reconcile_account(account["account_id"])["balanced"] is True



def test_reconciliation_detects_missing_immutable_fill_event(tmp_path):
    database = str(tmp_path / "missing-fill-event.db")
    repo = SQLitePaperAccountRepository(database)
    account = repo.create_account("missing-event", 10000)
    order = repo.submit_order(
        account_id=account["account_id"], run_id="r", snapshot_id="s",
        symbol="123001", side="BUY", quantity=10, limit_price=100, fee_rate=0,
        idempotency_key="missing-event-order", signal_timestamp=_time(0),
        strategy_version="buy@v1",
    )
    fill = repo.record_fill(
        order_id=order["order_id"], timestamp=_time(1), quantity=10,
        price=100, fee=0, idempotency_key="missing-event-fill",
    )
    with sqlite3.connect(database) as db:
        db.execute("DROP TRIGGER paper_ledger_no_delete")
        db.execute(
            "DELETE FROM paper_ledger_events WHERE event_type='FILL_RECORDED' AND reference_id=?",
            (fill["fill_id"],),
        )
    audit = repo.reconcile_account(account["account_id"])
    assert audit["balanced"] is False
    assert f"FILL_EVENT_COUNT_MISMATCH:{fill['fill_id']}" in audit["differences"]


@pytest.mark.parametrize("corruption,expected_code", [
    ("invalid_json", "LEDGER_EVENT_PAYLOAD_INVALID"),
    ("opening_amount", "ACCOUNT_OPEN_EVENT_PAYLOAD_MISMATCH"),
    ("opening_amount_text", "ACCOUNT_OPEN_EVENT_PAYLOAD_MISMATCH"),
    ("fill_amount_text", "FILL_EVENT_PAYLOAD_MISMATCH"),
    ("fill_payload", "FILL_EVENT_PAYLOAD_MISMATCH"),
    ("order_payload", "ORDER_SUBMITTED_EVENT_PAYLOAD_MISMATCH"),
])
def test_reconciliation_detects_ledger_event_payload_corruption(
    tmp_path, corruption, expected_code,
):
    database = str(tmp_path / f"ledger-payload-{corruption}.db")
    repo = SQLitePaperAccountRepository(database)
    account = repo.create_account("payload-audit", 10000)
    order = repo.submit_order(
        account_id=account["account_id"], run_id="audit-run", snapshot_id="audit-snapshot",
        symbol="123001", side="BUY", quantity=10, limit_price=100, fee_rate=0,
        idempotency_key="audit-order", signal_timestamp=_time(0), strategy_version="buy@v1",
    )
    fill = repo.record_fill(
        order_id=order["order_id"], timestamp=_time(1), quantity=10,
        price=100, fee=0, idempotency_key="audit-fill",
    )
    with sqlite3.connect(database) as db:
        db.execute("DROP TRIGGER paper_ledger_no_update")
        if corruption == "invalid_json":
            db.execute(
                "UPDATE paper_ledger_events SET payload_json='not-json' WHERE event_type='FILL_RECORDED'"
            )
        elif corruption == "opening_amount":
            db.execute(
                "UPDATE paper_ledger_events SET amount=9999 WHERE event_type='ACCOUNT_OPENED'"
            )
        elif corruption == "opening_amount_text":
            db.execute(
                "UPDATE paper_ledger_events SET amount='corrupt' WHERE event_type='ACCOUNT_OPENED'"
            )
        elif corruption == "fill_amount_text":
            db.execute(
                "UPDATE paper_ledger_events SET amount='corrupt' WHERE event_type='FILL_RECORDED'"
            )
        elif corruption == "fill_payload":
            db.execute(
                "UPDATE paper_ledger_events SET payload_json=? WHERE event_type='FILL_RECORDED'",
                ('{"fill_id":"wrong","order_id":"wrong"}',),
            )
        else:
            db.execute(
                "UPDATE paper_ledger_events SET payload_json=? WHERE event_type='ORDER_SUBMITTED'",
                ('{"order_id":"wrong"}',),
            )
    audit = repo.reconcile_account(account["account_id"])
    assert audit["balanced"] is False
    # 断言应引用参数 expected_code（原写成未定义的 code，属笔误）
    assert any(expected_code in item for item in audit["differences"])


def test_reconciliation_detects_negative_fee_in_event_amount(tmp_path):
    database = str(tmp_path / "ledger-event-amount.db")
    repo = SQLitePaperAccountRepository(database)
    account = repo.create_account("amount-audit", 10000)
    order = repo.submit_order(
        account_id=account["account_id"], run_id="audit-run", snapshot_id="audit-snapshot",
        symbol="123001", side="BUY", quantity=10, limit_price=100, fee_rate=0,
        idempotency_key="audit-order-amount", signal_timestamp=_time(0),
        strategy_version="buy@v1",
    )
    fill = repo.record_fill(
        order_id=order["order_id"], timestamp=_time(1), quantity=10,
        price=100, fee=0, idempotency_key="audit-fill-amount",
    )
    with sqlite3.connect(database) as db:
        db.execute("DROP TRIGGER paper_ledger_no_update")
        db.execute(
            "UPDATE paper_ledger_events SET amount=1 WHERE event_type='FILL_RECORDED' AND reference_id=?",
            (fill["fill_id"],),
        )
    audit = repo.reconcile_account(account["account_id"])
    assert audit["balanced"] is False
    assert f"FILL_EVENT_PAYLOAD_MISMATCH:{fill['fill_id']}" in audit["differences"]


@pytest.mark.parametrize("corruption,expected_code", [
    ("payload", "ORDER_CANCELLED_EVENT_PAYLOAD_MISMATCH"),
    ("quantity", "ORDER_CANCELLED_EVENT_PAYLOAD_MISMATCH"),
    ("amount", "ORDER_CANCELLED_EVENT_PAYLOAD_MISMATCH"),
    ("released_cash", "ORDER_CANCELLED_EVENT_PAYLOAD_MISMATCH"),
])
def test_reconciliation_audits_cancel_terminal_event_payload(tmp_path, corruption, expected_code):
    database = str(tmp_path / f"terminal-audit-{corruption}.db")
    repo = SQLitePaperAccountRepository(database)
    account = repo.create_account("terminal-audit", 10000)
    order = repo.submit_order(
        account_id=account["account_id"], run_id="terminal-run", snapshot_id="terminal-snapshot",
        symbol="123001", side="BUY", quantity=20, limit_price=100, fee_rate=0,
        idempotency_key="terminal-order", signal_timestamp=_time(0), strategy_version="buy@v1",
    )
    repo.record_fill(
        order_id=order["order_id"], timestamp=_time(1), quantity=10,
        price=100, fee=0, idempotency_key="terminal-partial-fill",
    )
    repo.cancel_order(order["order_id"], idempotency_key="terminal-cancel")
    with sqlite3.connect(database) as db:
        db.execute("DROP TRIGGER paper_ledger_no_update")
        if corruption == "payload":
            db.execute(
                "UPDATE paper_ledger_events SET payload_json=? WHERE event_type='ORDER_CANCELLED'",
                ('{"order_id":"wrong","terminal_status":"cancelled"}',),
            )
        elif corruption == "quantity":
            db.execute(
                "UPDATE paper_ledger_events SET quantity=999 WHERE event_type='ORDER_CANCELLED'"
            )
        elif corruption == "released_cash":
            event = db.execute(
                "SELECT payload_json FROM paper_ledger_events WHERE event_type='ORDER_CANCELLED'"
            ).fetchone()
            payload = json.loads(event[0])
            payload["released_cash"] = 1
            db.execute(
                "UPDATE paper_ledger_events SET payload_json=? WHERE event_type='ORDER_CANCELLED'",
                (json.dumps(payload),),
            )
        else:
            db.execute(
                "UPDATE paper_ledger_events SET amount=1 WHERE event_type='ORDER_CANCELLED'"
            )
    audit = repo.reconcile_account(account["account_id"])
    assert audit["balanced"] is False
    assert any(expected_code in item for item in audit["differences"])


def test_successful_fill_idempotency_replays_across_process_restart(tmp_path):
    database = str(tmp_path / "cross-process-replay.db")
    repo = SQLitePaperAccountRepository(database)
    account = repo.create_account("cross-process", 10000)
    order = repo.submit_order(
        account_id=account["account_id"], run_id="process-run", snapshot_id="process-snapshot",
        symbol="123001", side="BUY", quantity=10, limit_price=100, fee_rate=0,
        idempotency_key="process-order", signal_timestamp=_time(0), strategy_version="buy@v1",
    )
    child = """
import json, sys
from datetime import datetime, timezone
from backend.strategy_v2.infrastructure.paper_account_repository import SQLitePaperAccountRepository
repo = SQLitePaperAccountRepository(sys.argv[1])
fill = repo.record_fill(
    order_id=sys.argv[2],
    timestamp=datetime(2026, 2, 3, 10, 1, tzinfo=timezone.utc),
    quantity=10, price=100, fee=0, idempotency_key="durable-process-fill",
)
print(json.dumps(fill, sort_keys=True))
"""
    first = subprocess.run(
        [sys.executable, "-c", child, database, order["order_id"]],
        capture_output=True, text=True, timeout=20, check=True,
    )
    second = subprocess.run(
        [sys.executable, "-c", child, database, order["order_id"]],
        capture_output=True, text=True, timeout=20, check=True,
    )
    first_fill = json.loads(first.stdout)
    second_fill = json.loads(second.stdout)
    assert first_fill["fill_id"] == second_fill["fill_id"]
    assert len(repo.list_fills(order["order_id"])) == 1
    assert repo.reconcile_account(account["account_id"])["balanced"] is True


def test_reconciliation_audits_expiry_terminal_event_payload(tmp_path):
    database = str(tmp_path / "expiry-terminal-audit.db")
    repo = SQLitePaperAccountRepository(database)
    account = repo.create_account("expiry-audit", 10000)
    order = repo.submit_order(
        account_id=account["account_id"], run_id="expiry-run", snapshot_id="expiry-snapshot",
        symbol="123001", side="BUY", quantity=20, limit_price=100, fee_rate=0,
        idempotency_key="expiry-order", signal_timestamp=_time(0), strategy_version="buy@v1",
    )
    repo.record_fill(
        order_id=order["order_id"], timestamp=_time(1), quantity=10,
        price=100, fee=0, idempotency_key="expiry-partial-fill",
    )
    repo.expire_order(order["order_id"], idempotency_key="expiry-terminal")
    with sqlite3.connect(database) as db:
        db.execute("DROP TRIGGER paper_ledger_no_update")
        db.execute(
            "UPDATE paper_ledger_events SET payload_json=? WHERE event_type='ORDER_EXPIRED'",
            ('{"order_id":"wrong","terminal_status":"expired","released_cash":0}',),
        )
    audit = repo.reconcile_account(account["account_id"])
    assert audit["balanced"] is False
    assert f"ORDER_EXPIRED_EVENT_PAYLOAD_MISMATCH:{order['order_id']}" in audit["differences"]


def test_persisted_account_fills_keep_order_run_snapshot_lineage_through_fifo_rebuild(tmp_path):
    from backend.strategy_v2.application.trade_reconstructor import rebuild_round_trips

    database = str(tmp_path / "fifo-ledger-lineage.db")
    repo = SQLitePaperAccountRepository(database)
    account = repo.create_account("fifo-lineage", 100000)
    run_id, snapshot_id = "fifo-run-1", "fifo-snapshot-1"

    def submit(side, quantity, price, key, minute, strategy_version):
        return repo.submit_order(
            account_id=account["account_id"], run_id=run_id, snapshot_id=snapshot_id,
            symbol="123001", side=side, quantity=quantity, limit_price=price,
            fee_rate=0.001, idempotency_key=key, signal_timestamp=_time(minute),
            strategy_version=strategy_version,
        )

    first_buy = submit("BUY", 10, 100, "fifo-buy-1", 0, "buy-asset@v3")
    first_fill = repo.record_fill(
        order_id=first_buy["order_id"], timestamp=_time(1), quantity=10,
        price=100, fee=1, idempotency_key="fifo-fill-buy-1",
    )
    # Follow the event timestamps so the first buy is settled before adding another lot.
    second_buy = submit("BUY", 10, 102, "fifo-buy-2", 2, "buy-asset@v4")
    second_fill = repo.record_fill(
        order_id=second_buy["order_id"], timestamp=_time(3), quantity=10,
        price=102, fee=1.02, idempotency_key="fifo-fill-buy-2",
    )
    sell = submit("SELL", 15, 105, "fifo-sell-1", 4, "sell-asset@v2")
    exit_fill = repo.record_fill(
        order_id=sell["order_id"], timestamp=_time(5), quantity=15,
        price=105, fee=1.575, idempotency_key="fifo-fill-sell-1",
    )

    fills = repo.list_account_fills(account["account_id"], run_id=run_id)
    assert len(fills) == 3
    assert {item["run_id"] for item in fills} == {run_id}
    assert {item["snapshot_id"] for item in fills} == {snapshot_id}
    assert {item["symbol"] for item in fills} == {"123001"}
    assert {item["order_id"] for item in fills} == {
        first_buy["order_id"], second_buy["order_id"], sell["order_id"],
    }
    assert [item["execution_sequence"] for item in fills] == sorted(
        item["execution_sequence"] for item in fills
    )

    reconstruction = rebuild_round_trips(
        fills, run_id=run_id, snapshot_id=snapshot_id, timeframe="5m",
        as_of_timestamp=_time(6),
    )
    lots = reconstruction["closed_trade_lots"]
    assert [item["quantity"] for item in lots] == [10, 5]
    assert [item["entry_fill_id"] for item in lots] == [
        first_fill["fill_id"], second_fill["fill_id"],
    ]
    assert {item["exit_fill_id"] for item in lots} == {exit_fill["fill_id"]}
    assert all(item["run_id"] == run_id and item["snapshot_id"] == snapshot_id for item in lots)
    assert reconstruction["open_lots"][0]["entry_fill_id"] == second_fill["fill_id"]
    assert reconstruction["open_lots"][0]["remaining_quantity"] == 5
    assert reconstruction["summary"]["buy_quantity"] == 20
    assert reconstruction["summary"]["sell_quantity"] == 15
    assert repo.reconcile_account(account["account_id"])["balanced"] is True


@pytest.mark.parametrize(("changes", "code"), [
    ({"volume_multiplier": 10}, "INVALID_VOLUME_UNIT"),
    ({"is_suspended": True}, "SUSPENDED"),
    ({"volume": 1}, "BELOW_LOT_SIZE"),
    ({"limit_up": 100}, "AT_LIMIT_UP"),
    ({"high": 100}, "PRICE_OUTSIDE_BAR"),
    ({"volume": float("nan")}, "INVALID_NUMERIC_DATA"),
])
def test_v2_rejection_is_repeatable_and_preserves_block(changes, code):
    request = ExecutionRequest(_time(0), OrderSide.BUY, 10)
    bars = [replace(_bar(1), **changes)]
    result = NextBarExecutionModel().execute(request, bars)
    assert result == NextBarExecutionModel().execute(request, bars)
    assert result.status is FillStatus.BLOCKED and not result.fills
    assert result.reason_code == "NO_EXECUTABLE_LIQUIDITY"
    assert result.rejection_codes == (code,)


def test_v2_rejections_count_once_per_order_and_only_within_window():
    bars = [replace(_bar(i), status_trusted=False, volume_trusted=False, limits_trusted=False)
            for i in range(3)] + [_bar(3, suspended=True), _bar(4)]
    request = ExecutionRequest(_time(0), OrderSide.BUY, 10, max_wait_bars=2)
    result = NextBarExecutionModel().execute(request, bars)
    assert result.rejection_codes == ("STATUS_UNTRUSTED", "VOLUME_UNTRUSTED", "LIMITS_UNTRUSTED")
    assert result.status is FillStatus.BLOCKED
    later = NextBarExecutionModel().execute(replace(request, max_wait_bars=4), bars)
    assert later.status is FillStatus.FILLED and later.fills[0].timestamp == _time(4)
    assert later.rejection_codes == result.rejection_codes + ("SUSPENDED",)


@pytest.mark.parametrize("rejection", ["STATUS_UNTRUSTED", "ORDER_LIMIT_EXCEEDED"])
def test_v2_adapters_share_rejection_partial_fills_restart_and_fifo(tmp_path, rejection):
    class FrozenSignals:
        def evaluate(self, context):
            signal = {0: SignalType.BUY, 3: SignalType.SELL}.get(context.bar_index, SignalType.HOLD)
            return DecisionResult(
                signal, "FROZEN", "fixed input", context.run_id, context.snapshot_id,
                context.symbol, context.timeframe, context.bar_timestamp,
                {kind: {"asset_id": kind, "version": 1} for kind in ("buy", "sell")}, {},
            )

    def trace(mode):
        path = str(tmp_path / (mode + ".db"))
        repo = SQLitePaperAccountRepository(path)
        account_id = repo.create_account(mode, 100000)["account_id"]
        events = []
        for i in range(6):
            # Reopen the SQLite account on every Bar, including partial orders.
            repo = SQLitePaperAccountRepository(path)
            engine = UnifiedExecutionEngine(FrozenSignals(), NextBarExecutionModel(), repo)
            process = (RealtimePaperAdapter(engine).process_completed_bar if mode == "paper"
                       else HistoricalBacktestAdapter(engine).process_bar)
            price = 102 if i >= 4 else 100
            gap = i == 1 and rejection == "ORDER_LIMIT_EXCEEDED"
            bar = replace(_bar(i, open_price=105 if gap else price), status_trusted=i != 1 or gap)
            position = sum(p["quantity"] for p in repo.get_account(account_id)["positions"])
            context = DecisionContext(
                run_id="run", snapshot_id="frozen", symbol="123001", timeframe="1m",
                as_of=_time(i), bar_timestamp=_time(i), closed_bar=True, bar_index=i,
                features={"bond_price": price, "__meta__": {
                    "source": "fixture", "source_revision": "v1", "price_basis": "raw"}},
                position_quantity=position, execution_mode=mode,
            )
            result = process(context, account_id=account_id, completed_bar=bar, order_quantity=80,
                             participation_rate=0.05, slippage_bps=5, fee_rate=0.0005, max_wait_bars=3)
            for pending in result.pending_orders:
                execution = pending["execution"]
                state = repo.get_account(account_id)
                events.append((execution.status.value, execution.filled_quantity,
                               execution.rejection_codes, execution.fills, state["cash"],
                               state["frozen_cash"], sum(p["quantity"] for p in state["positions"])))
        allocations = sorted((a["quantity"], a["realized_pnl"], a["allocated_exit_fee"])
                             for a in repo.list_fill_lot_allocations(account_id))
        assert [e[1] for e in events] == [0, 50, 30, 50, 30]
        assert events[0][2] == (rejection,)
        assert [e[-1] for e in events] == [0, 50, 80, 30, 0]
        assert events[-1][-2] == 0
        expected_cash = 100000 + 80 * (102 * 0.9995 * 0.9995 - 100 * 1.0005 * 1.0005)
        assert events[-1][4] == pytest.approx(expected_cash, abs=1e-7)
        assert sum(a[0] for a in allocations) == 80
        assert events[-1][4] == pytest.approx(100000 + sum(a[1] for a in allocations))
        assert all(lot["remaining_quantity"] == 0 for lot in repo.list_position_lots(account_id))
        return events, allocations

    assert trace("backtest") == trace("paper")


@pytest.mark.parametrize("side, outside", [(OrderSide.BUY, 101), (OrderSide.SELL, 99)])
def test_order_limit_skips_gap_and_allows_equality(side, outside):
    req = ExecutionRequest(_time(0), side, 10, slippage_bps=0, limit_price=100)
    result = NextBarExecutionModel().execute(req, [_bar(1, open_price=outside), _bar(2)])
    assert result.rejection_codes == ("ORDER_LIMIT_EXCEEDED",)
    assert result.status is FillStatus.FILLED and result.fills[0].timestamp == _time(2)


@pytest.mark.parametrize("limit", [0, -1, True, float("nan"), float("inf")])
def test_invalid_order_limit_is_rejected(limit):
    with pytest.raises(ValueError, match="limit_price"):
        NextBarExecutionModel().execute(ExecutionRequest(_time(0), OrderSide.BUY, 10,
                                                        limit_price=limit), [_bar(1)])


def test_same_bond_buy_reservation_serialized_across_runs_and_restart(tmp_path):
    from backend.strategy_v2.application.errors import BuyReservationError

    path = str(tmp_path / "pending.db")
    repo = SQLitePaperAccountRepository(path)
    account = repo.create_account("split", 100000)["account_id"]
    barrier = Barrier(2)

    def submit(key, symbol="123001"):
        return repo.submit_order(account_id=account, run_id=key, snapshot_id="s", symbol=symbol,
                                 side="BUY", quantity=20, limit_price=100, fee_rate=0,
                                 idempotency_key=key, signal_timestamp=_time(0), strategy_version="buy@v1")

    def concurrent(key):
        barrier.wait(timeout=5)
        try:
            return submit(key)
        except BuyReservationError as exc:
            assert exc.code == "BUY_ALREADY_PENDING"
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(concurrent, ("one", "two")))
    assert results.count(None) == 1
    order = next(x for x in results if x)
    assert submit(order["run_id"])["order_id"] == order["order_id"]
    repo.record_fill(order_id=order["order_id"], timestamp=_time(1), quantity=10,
                     price=100, fee=0, idempotency_key="first")
    repo = SQLitePaperAccountRepository(path)
    with pytest.raises(BuyReservationError, match="未结买单"):
        submit("another")
    assert submit("different", "123002")["status"] == "open"
    assert repo.get_account(account)["frozen_cash"] == 3000
    repo.cancel_order(order["order_id"], idempotency_key="release")
    assert submit("another")["status"] == "open"
    assert repo.get_account(account)["frozen_cash"] == 4000
    assert repo.reconcile_account(account)["balanced"]


@pytest.mark.parametrize("corrupt", [
    "UPDATE paper_accounts SET frozen_cash=0",
    "UPDATE paper_orders SET status='unknown'",
    "UPDATE paper_orders SET remaining_quantity=5",
    "UPDATE paper_orders SET reserved_cash=999",
])
def test_corrupt_buy_reservation_rejects_new_risk(tmp_path, corrupt):
    from backend.strategy_v2.application.errors import BuyReservationError

    path = str(tmp_path / "corrupt.db")
    repo = SQLitePaperAccountRepository(path)
    account = repo.create_account("corrupt", 10000)["account_id"]
    params = dict(account_id=account, run_id="r", snapshot_id="s", side="BUY", quantity=10,
                  limit_price=100, fee_rate=0, signal_timestamp=_time(0), strategy_version="buy@v1")
    repo.submit_order(**params, symbol="123001", idempotency_key="first")
    with sqlite3.connect(path) as db:
        db.execute(corrupt)
    with pytest.raises(BuyReservationError) as error:
        repo.submit_order(**params, symbol="123002", idempotency_key="second")
    assert error.value.code == "DATA_UNAVAILABLE"
    assert db.execute("SELECT COUNT(*) FROM paper_orders").fetchone()[0] == 1
    db.close()



def test_paper_reversal_exit_state_recovers_from_immutable_partial_sell_fills(tmp_path) -> None:
    repo = SQLitePaperAccountRepository(str(tmp_path / "paper-reversal.db"))
    account = repo.create_account("paper", 100000)
    account_id = account["account_id"]
    buy = repo.submit_order(
        account_id=account_id, run_id="r", snapshot_id="s", symbol="123001",
        side="BUY", quantity=20, limit_price=100, fee_rate=0,
        idempotency_key="reversal-buy", signal_timestamp=_time(0),
        strategy_version="buy@1",
    )
    repo.record_fill(
        order_id=buy["order_id"], timestamp=_time(1), quantity=20,
        price=100, fee=0, idempotency_key="reversal-buy-fill",
    )
    trim = repo.submit_order(
        account_id=account_id, run_id="r", snapshot_id="s", symbol="123001",
        side="SELL", quantity=10, limit_price=0.01, fee_rate=0,
        idempotency_key="reversal-trim", signal_timestamp=_time(2),
        strategy_version="sell@1", decision_reason_code="5M_TOP_REVERSAL_TRIM",
    )
    repo.record_fill(
        order_id=trim["order_id"], timestamp=_time(3), quantity=4,
        price=101, fee=0, idempotency_key="reversal-trim-fill-1",
    )
    # A partial first trim is already a real fill and must survive process restart.
    recovered_repo = SQLitePaperAccountRepository(str(tmp_path / "paper-reversal.db"))
    state = recovered_repo.get_reversal_fill_state(account_id, "123001")
    assert state["position_quantity_from_fills"] == 16
    assert state["first_exit_filled"] is True
    assert state["recovered_from_immutable_fills"] is True

    final = recovered_repo.submit_order(
        account_id=account_id, run_id="r", snapshot_id="s", symbol="123001",
        side="SELL", quantity=16, limit_price=0.01, fee_rate=0,
        idempotency_key="reversal-flat", signal_timestamp=_time(4),
        strategy_version="sell@1", decision_reason_code="5M_TOP_REVERSAL_EXIT",
    )
    recovered_repo.record_fill(
        order_id=final["order_id"], timestamp=_time(5), quantity=16,
        price=102, fee=0, idempotency_key="reversal-flat-fill",
    )
    assert recovered_repo.get_reversal_fill_state(account_id, "123001")["first_exit_filled"] is False
    assert recovered_repo.reconcile_account(account_id)["balanced"] is True
