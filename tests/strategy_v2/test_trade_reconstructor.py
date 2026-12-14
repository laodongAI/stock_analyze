from __future__ import annotations

from datetime import datetime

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
        as_of_timestamp=datetime.fromisoformat("2026-04-01T10:20:00+00:00"),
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
    assert result["open_lots"][0]["holding_minutes_as_of"] == 15
    assert result["open_lots"][0]["holding_period_basis"] == "open_position_as_of_run_end"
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


def test_trade_reconstruction_calculates_mfe_mae_and_real_holding_time_from_closed_bars():
    fills = [
        _fill("buy", "BUY", "2026-04-01T10:00:00+00:00", 100, 100, 0),
        _fill("sell", "SELL", "2026-04-01T10:20:00+00:00", 100, 103, 0),
    ]
    bars = []
    for index, (high, low, close) in enumerate((
        (102.0, 99.0, 101.0),
        (105.0, 98.0, 103.0),
        (104.0, 100.0, 102.0),
    ), start=1):
        stamp = f"2026-04-01T10:{index * 5:02d}:00+00:00"
        bars.append({
            "run_id": "run-1", "snapshot_id": "snapshot-1",
            "symbol": "123001", "timeframe": "5m", "timestamp": stamp,
            "complete": True,
            "ohlcv": {"open": 100.0, "high": high, "low": low, "close": close, "volume": 1000},
        })
    result = rebuild_round_trips(
        fills, run_id="run-1", snapshot_id="snapshot-1", timeframe="5m",
        market_bars=bars, market_bars_complete=True,
    )
    trade = result["closed_trade_lots"][0]
    assert trade["run_id"] == "run-1"
    assert trade["snapshot_id"] == "snapshot-1"
    assert trade["timeframe"] == "5m"
    assert trade["holding_seconds"] == 1200
    assert trade["holding_minutes"] == 20
    assert trade["holding_bar_count"] == 3
    assert trade["max_favorable_excursion_pct"] == pytest.approx(0.05)
    assert trade["max_adverse_excursion_pct"] == pytest.approx(0.02)
    assert trade["max_gain_close"] == pytest.approx(0.03)
    assert trade["mfe_at"] == "2026-04-01T10:10:00+00:00"
    assert trade["mae_at"] == "2026-04-01T10:10:00+00:00"
    assert trade["excursion_coverage"] == "complete_over_run_market_bars"


def test_trade_reconstruction_rejects_partial_market_bar_coverage():
    with pytest.raises(TradeReconstructionError, match="explicitly complete"):
        rebuild_round_trips(
            [_fill("buy", "BUY", "2026-04-01T10:00:00+00:00", 10, 100)],
            run_id="run-1", snapshot_id="snapshot-1", timeframe="5m",
            market_bars=[{
                "run_id": "run-1", "snapshot_id": "snapshot-1",
                "symbol": "123001", "timeframe": "5m",
                "timestamp": "2026-04-01T10:05:00+00:00",
                "complete": True,
                "ohlcv": {"open": 100, "high": 101, "low": 99, "close": 100, "volume": 100},
            }],
        )

def test_multi_symbol_market_bars_allow_same_timestamp_across_symbols():
    fills = [
        {**_fill("buy-a", "BUY", "2026-04-01T10:00:00+00:00", 10, 100), "symbol": "123001"},
        {**_fill("sell-a", "SELL", "2026-04-01T10:10:00+00:00", 10, 101), "symbol": "123001"},
        {**_fill("buy-b", "BUY", "2026-04-01T10:00:00+00:00", 10, 200), "symbol": "123002"},
        {**_fill("sell-b", "SELL", "2026-04-01T10:10:00+00:00", 10, 202), "symbol": "123002"},
    ]
    bars = []
    for symbol, high, low, close in (
        ("123001", 105.0, 98.0, 103.0),
        ("123002", 210.0, 195.0, 205.0),
    ):
        bars.append({
            "run_id": "run-1", "snapshot_id": "snapshot-1",
            "symbol": symbol, "timeframe": "5m",
            "timestamp": "2026-04-01T10:05:00+00:00", "complete": True,
            "ohlcv": {
                "open": 100.0 if symbol == "123001" else 200.0,
                "high": high, "low": low, "close": close, "volume": 1000,
            },
        })

    result = rebuild_round_trips(
        fills, run_id="run-1", snapshot_id="snapshot-1", timeframe="5m",
        market_bars=bars, market_bars_complete=True,
    )

    by_symbol = {item["code"]: item for item in result["closed_trade_lots"]}
    assert set(by_symbol) == {"123001", "123002"}
    assert by_symbol["123001"]["max_favorable_excursion_pct"] == pytest.approx(0.05)
    assert by_symbol["123001"]["max_adverse_excursion_pct"] == pytest.approx(0.02)
    assert by_symbol["123002"]["max_favorable_excursion_pct"] == pytest.approx(0.05)
    assert by_symbol["123002"]["max_adverse_excursion_pct"] == pytest.approx(0.025)


def test_multi_symbol_market_bars_reject_duplicate_timestamp_within_same_symbol():
    bars = []
    for close in (100.0, 101.0):
        bars.append({
            "run_id": "run-1", "snapshot_id": "snapshot-1",
            "symbol": "123001", "timeframe": "5m",
            "timestamp": "2026-04-01T10:05:00+00:00", "complete": True,
            "ohlcv": {
                "open": 100.0, "high": 102.0, "low": 99.0,
                "close": close, "volume": 1000,
            },
        })
    with pytest.raises(TradeReconstructionError, match="123001.*strictly increasing"):
        rebuild_round_trips(
            [], run_id="run-1", snapshot_id="snapshot-1", timeframe="5m",
            market_bars=bars, market_bars_complete=True,
        )


def test_fifo_reconstruction_rejects_duplicate_fill_ids_instead_of_double_counting():
    buy = _fill("same-fill", "BUY", "2026-04-01T10:00:00+00:00", 10, 100)
    with pytest.raises(TradeReconstructionError, match="duplicate fill_id"):
        rebuild_round_trips(
            [buy, dict(buy)], run_id="run-1", snapshot_id="snapshot-1", timeframe="5m",
        )


def test_fifo_reconstruction_rejects_same_symbol_same_timestamp_without_persisted_sequence():
    fills = [
        _fill("z-buy", "BUY", "2026-04-01T10:00:00+00:00", 10, 100),
        _fill("a-sell", "SELL", "2026-04-01T10:00:00+00:00", 10, 101),
    ]
    with pytest.raises(TradeReconstructionError, match="execution_sequence"):
        rebuild_round_trips(
            fills, run_id="run-1", snapshot_id="snapshot-1", timeframe="5m",
        )


def test_fifo_reconstruction_uses_persisted_execution_sequence_for_timestamp_ties():
    fills = [
        {**_fill("later-sell", "SELL", "2026-04-01T10:00:00+00:00", 10, 101),
         "execution_sequence": 2},
        {**_fill("earlier-buy", "BUY", "2026-04-01T10:00:00+00:00", 10, 100),
         "execution_sequence": 1},
    ]
    result = rebuild_round_trips(
        fills, run_id="run-1", snapshot_id="snapshot-1", timeframe="5m",
    )
    assert len(result["closed_trade_lots"]) == 1
    assert result["closed_trade_lots"][0]["entry_fill_id"] == "earlier-buy"
    assert result["closed_trade_lots"][0]["exit_fill_id"] == "later-sell"


def test_fifo_reconstruction_rejects_empty_market_bars_claimed_complete():
    with pytest.raises(TradeReconstructionError, match="empty"):
        rebuild_round_trips(
            [_fill("buy", "BUY", "2026-04-01T10:00:00+00:00", 10, 100)],
            run_id="run-1", snapshot_id="snapshot-1", timeframe="5m",
            market_bars=[], market_bars_complete=True,
        )


def test_open_lots_carry_exact_run_snapshot_and_timeframe_identity():
    result = rebuild_round_trips(
        [_fill("buy", "BUY", "2026-04-01T10:00:00+00:00", 10, 100)],
        run_id="run-1", snapshot_id="snapshot-1", timeframe="5m",
    )
    assert result["open_lots"][0]["run_id"] == "run-1"
    assert result["open_lots"][0]["snapshot_id"] == "snapshot-1"
    assert result["open_lots"][0]["timeframe"] == "5m"

def test_fifo_reconstruction_rejects_fills_after_run_as_of_timestamp():
    with pytest.raises(TradeReconstructionError, match="fill timestamp exceeds"):
        rebuild_round_trips(
            [_fill("buy", "BUY", "2026-04-01T10:05:00+00:00", 10, 100)],
            run_id="run-1", snapshot_id="snapshot-1", timeframe="5m",
            as_of_timestamp=datetime.fromisoformat("2026-04-01T10:00:00+00:00"),
        )


def test_fifo_reconstruction_rejects_excursion_bars_after_run_as_of_timestamp():
    bar = {
        "run_id": "run-1", "snapshot_id": "snapshot-1",
        "symbol": "123001", "timeframe": "5m",
        "timestamp": "2026-04-01T10:10:00+00:00", "complete": True,
        "ohlcv": {"open": 100, "high": 101, "low": 99, "close": 100, "volume": 100},
    }
    with pytest.raises(TradeReconstructionError, match="market bar timestamp exceeds"):
        rebuild_round_trips(
            [_fill("buy", "BUY", "2026-04-01T10:00:00+00:00", 10, 100)],
            run_id="run-1", snapshot_id="snapshot-1", timeframe="5m",
            market_bars=[bar], market_bars_complete=True,
            as_of_timestamp=datetime.fromisoformat("2026-04-01T10:05:00+00:00"),
        )



def test_compare_round_trip_reconstructions_reports_fill_lineage_and_field_differences():
    from copy import deepcopy
    from backend.strategy_v2.application.trade_reconstructor import (
        compare_round_trip_reconstructions,
    )

    expected = {
        "run_id": "run-1", "snapshot_id": "snapshot-1", "timeframe": "5m",
        "method": "FIFO", "market_bar_count": 3, "market_bars_complete": True,
        "excursion_method": "closed bars strictly after entry fill timestamp and strictly before exit fill timestamp",
        "summary": {
            "buy_quantity": 100, "sell_quantity": 60, "closed_quantity": 60,
            "open_quantity": 40, "closed_trade_lots": 1, "open_lots": 1,
        },
        "closed_trade_lots": [{
            "trade_id": "trade-1", "entry_fill_id": "fill-buy-1",
            "exit_fill_id": "fill-sell-1", "code": "123001", "quantity": 60,
            "pnl": 120.0, "max_favorable_excursion_pct": 0.03,
        }],
        "open_lots": [{
            "entry_fill_id": "fill-buy-2", "symbol": "123001",
            "remaining_quantity": 40, "remaining_cost": 4000.0,
        }],
        "limitations": ["entry and exit fill bars are excluded"],
    }
    actual = deepcopy(expected)
    actual["closed_trade_lots"][0]["exit_fill_id"] = "fill-sell-2"
    actual["closed_trade_lots"][0]["pnl"] = 100.0
    actual["open_lots"][0]["remaining_quantity"] = 35
    differences = compare_round_trip_reconstructions(expected, actual)

    assert {
        (item["scope"], item.get("trade_id"), item.get("entry_fill_id"),
         item.get("exit_fill_id"), item["field"])
        for item in differences
    } >= {
        ("closed_trade_lot", "trade-1", "fill-buy-1", "fill-sell-1", "exit_fill_id"),
        ("closed_trade_lot", "trade-1", "fill-buy-1", "fill-sell-1", "pnl"),
        ("open_fifo_lot", None, "fill-buy-2", None, "remaining_quantity"),
    }
