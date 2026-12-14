from __future__ import annotations

import pytest

from backend.strategy_v2.application.trade_reconstructor import (
    TradeReconstructionError, rebuild_round_trips,
)


def _fill(fill_id, side, timestamp, quantity, price, fee=0.0):
    return {
        "fill_id": fill_id, "run_id": "run-1", "snapshot_id": "snapshot-1",
        "symbol": "123001", "side": side, "timestamp": timestamp,
        "quantity": quantity, "price": price, "fee": fee,
    }


def test_fifo_reconstruction_allocates_fees_and_supports_partial_closes():
    fills = [
        _fill("buy-1", "BUY", "2026-04-01T10:00:00+00:00", 100, 100, 10),
        _fill("buy-2", "BUY", "2026-04-01T10:05:00+00:00", 100, 102, 10),
        _fill("sell-1", "SELL", "2026-04-01T10:15:00+00:00", 150, 105, 15),
    ]
    result = rebuild_round_trips(
        fills, run_id="run-1", snapshot_id="snapshot-1", timeframe="5m",
    )
    assert [item["quantity"] for item in result["closed_trade_lots"]] == [100, 50]
    first, second = result["closed_trade_lots"]
    assert first["entry_price"] == pytest.approx(100.1)
    assert first["exit_price"] == pytest.approx(104.9)
    assert first["pnl"] == pytest.approx(480)
    assert second["entry_price"] == pytest.approx(102.1)
    assert second["exit_price"] == pytest.approx(104.9)
    assert second["pnl"] == pytest.approx(140)
    assert first["bars_held"] == 3
    assert second["bars_held"] == 2
    assert result["open_lots"][0]["remaining_quantity"] == 50
    assert result["summary"]["buy_quantity"] == 200
    assert result["summary"]["sell_quantity"] == 150


def test_fifo_reconstruction_rejects_cross_run_and_unmatched_sell_fills():
    with pytest.raises(TradeReconstructionError, match="run_id"):
        rebuild_round_trips(
            [_fill("buy", "BUY", "2026-04-01T10:00:00+00:00", 10, 100)],
            run_id="other-run", snapshot_id="snapshot-1", timeframe="5m",
        )
    with pytest.raises(TradeReconstructionError, match="exceeds"):
        rebuild_round_trips(
            [_fill("sell", "SELL", "2026-04-01T10:05:00+00:00", 10, 101)],
            run_id="run-1", snapshot_id="snapshot-1", timeframe="5m",
        )


def test_fifo_reconstruction_rejects_timezone_free_and_invalid_timeframe():
    with pytest.raises(TradeReconstructionError, match="timezone"):
        rebuild_round_trips(
            [_fill("buy", "BUY", "2026-04-01T10:00:00", 10, 100)],
            run_id="run-1", snapshot_id="snapshot-1", timeframe="5m",
        )
    with pytest.raises(TradeReconstructionError, match="timeframe"):
        rebuild_round_trips(
            [], run_id="run-1", snapshot_id="snapshot-1", timeframe="daily",
        )
