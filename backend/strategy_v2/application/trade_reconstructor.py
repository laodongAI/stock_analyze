"""Deterministic FIFO round-trip reconstruction from immutable paper fills."""
from __future__ import annotations

from collections import defaultdict, deque
from datetime import datetime, timezone
import hashlib
import math
from typing import Any, Mapping, Sequence


class TradeReconstructionError(ValueError):
    """The immutable fill stream cannot form a valid position history."""


def rebuild_round_trips(
    fills: Sequence[Mapping[str, Any]],
    *,
    run_id: str,
    snapshot_id: str,
    timeframe: str,
    market_bars: Sequence[Mapping[str, Any]] = (),
    market_bars_complete: bool = False,
    as_of_timestamp: datetime | None = None,
) -> dict[str, Any]:
    """Rebuild closed FIFO trade lots and remaining open lots without inventing prices.

    Fees are allocated pro-rata to each fill. Each SELL fill closes the oldest
    remaining BUY lots. Intrabar maximum gain is deliberately not inferred here;
    it requires a separate, complete point-in-time market-bar stream.
    """
    if (not isinstance(run_id, str) or not run_id.strip()
            or not isinstance(snapshot_id, str) or not snapshot_id.strip()
            or not isinstance(timeframe, str) or not timeframe.strip()):
        raise TradeReconstructionError("run_id, snapshot_id and timeframe are required")
    try:
        minutes = int(timeframe[:-1]) * (1 if timeframe.endswith("m") else 60 if timeframe.endswith("h") else 0)
    except (TypeError, ValueError):
        minutes = 0
    if minutes <= 0 or timeframe[-1:] not in {"m", "h"}:
        raise TradeReconstructionError("timeframe must be a positive minute/hour interval such as 5m or 1h")

    def chronological_key(item: Mapping[str, Any]):
        try:
            stamp = datetime.fromisoformat(str(item.get("timestamp", "")).replace("Z", "+00:00"))
        except (TypeError, ValueError) as exc:
            raise TradeReconstructionError("fill timestamp must be ISO-8601") from exc
        if stamp.tzinfo is None:
            raise TradeReconstructionError("fill timestamp must include timezone")
        sequence = item.get("execution_sequence")
        if sequence is not None and (
            not isinstance(sequence, int) or isinstance(sequence, bool) or sequence < 0
        ):
            raise TradeReconstructionError("execution_sequence must be a non-negative integer")
        return (
            stamp.astimezone(timezone.utc), str(item.get("symbol") or ""),
            sequence if sequence is not None else -1, str(item.get("fill_id", "")),
        )

    seen_input_fill_ids: set[str] = set()
    for item in fills:
        fill_id = str(item.get("fill_id") or "").strip()
        if fill_id and fill_id in seen_input_fill_ids:
            raise TradeReconstructionError("duplicate fill_id in immutable fill stream")
        if fill_id:
            seen_input_fill_ids.add(fill_id)

    # A UUID/fill_id lexical order is not proof of actual execution order. When
    # multiple fills for one symbol share a timestamp, require a persisted
    # monotonic execution_sequence rather than inventing FIFO chronology.
    tied_fills: dict[tuple[str, datetime], list[Mapping[str, Any]]] = defaultdict(list)
    for item in fills:
        try:
            stamp = datetime.fromisoformat(str(item.get("timestamp", "")).replace("Z", "+00:00"))
        except (TypeError, ValueError) as exc:
            raise TradeReconstructionError("fill timestamp must be ISO-8601") from exc
        if stamp.tzinfo is None:
            raise TradeReconstructionError("fill timestamp must include timezone")
        tied_fills[(str(item.get("symbol") or ""), stamp.astimezone(timezone.utc))].append(item)
    for (symbol, stamp), tied in tied_fills.items():
        if len(tied) > 1:
            sequences = [item.get("execution_sequence") for item in tied]
            if (
                not symbol
                or any(not isinstance(value, int) or isinstance(value, bool) or value < 0
                       for value in sequences)
                or len(set(sequences)) != len(sequences)
            ):
                raise TradeReconstructionError(
                    f"same-symbol fills at {stamp.isoformat()} for {symbol or 'unknown'} "
                    "require unique persisted execution_sequence values"
                )

    ordered = sorted(fills, key=chronological_key)
    if as_of_timestamp is not None and (
        not isinstance(as_of_timestamp, datetime) or as_of_timestamp.tzinfo is None
    ):
        raise TradeReconstructionError("as_of_timestamp must be timezone-aware")
    as_of_utc = as_of_timestamp.astimezone(timezone.utc) if as_of_timestamp else None
    for fill in ordered:
        fill_stamp = datetime.fromisoformat(
            str(fill.get("timestamp", "")).replace("Z", "+00:00")
        )
        if as_of_utc is not None and fill_stamp.astimezone(timezone.utc) > as_of_utc:
            raise TradeReconstructionError("fill timestamp exceeds the run as_of_timestamp")
    if market_bars and market_bars_complete is not True:
        raise TradeReconstructionError("MFE/MAE requires an explicitly complete run-scoped market-bar set")
    if market_bars_complete is True and not market_bars:
        raise TradeReconstructionError(
            "market_bars_complete cannot be true when the run-scoped market-bar set is empty"
        )
    normalized_market_bars: list[dict[str, Any]] = []
    for item in market_bars:
        if not isinstance(item, Mapping):
            raise TradeReconstructionError("market bar evidence must be an object")
        if item.get("run_id") != run_id or item.get("snapshot_id") != snapshot_id:
            raise TradeReconstructionError("market bar run_id/snapshot_id does not match requested run")
        if item.get("timeframe") != timeframe or item.get("complete") is not True:
            raise TradeReconstructionError("market bar is incomplete or timeframe mismatched")
        try:
            stamp = datetime.fromisoformat(str(item.get("timestamp", "")).replace("Z", "+00:00"))
        except ValueError as exc:
            raise TradeReconstructionError("market bar timestamp must be ISO-8601") from exc
        if stamp.tzinfo is None:
            raise TradeReconstructionError("market bar timestamp must include timezone")
        if as_of_utc is not None and stamp.astimezone(timezone.utc) > as_of_utc:
            raise TradeReconstructionError("market bar timestamp exceeds the run as_of_timestamp")
        ohlcv = item.get("ohlcv")
        if not isinstance(ohlcv, Mapping):
            raise TradeReconstructionError("market bar is missing normalized OHLCV")
        values = [ohlcv.get(key) for key in ("open", "high", "low", "close", "volume")]
        if (not all(isinstance(value, (int, float)) and not isinstance(value, bool)
                    for value in values)
                or not all(math.isfinite(float(value)) for value in values)):
            raise TradeReconstructionError("market bar OHLCV must be finite numbers")
        open_, high, low, close, volume = map(float, values)
        if high < max(open_, close, low) or low > min(open_, close, high) or volume < 0:
            raise TradeReconstructionError("market bar OHLCV range is invalid")
        normalized_market_bars.append({
            **dict(item), "_timestamp": stamp,
            "ohlcv": {"open": open_, "high": high, "low": low, "close": close, "volume": volume},
        })
    # Multiple symbols legitimately share a market timestamp. Enforce strict
    # chronology within each symbol, not across the entire multi-asset run.
    normalized_market_bars.sort(
        key=lambda item: (str(item.get("symbol") or ""), item["_timestamp"])
    )
    last_bar_at: dict[str, datetime] = {}
    for item in normalized_market_bars:
        symbol = str(item.get("symbol") or "").strip()
        if not symbol:
            raise TradeReconstructionError("market bar symbol is required")
        previous = last_bar_at.get(symbol)
        if previous is not None and item["_timestamp"] <= previous:
            raise TradeReconstructionError(
                f"market bars for {symbol} must have strictly increasing timestamps"
            )
        last_bar_at[symbol] = item["_timestamp"]
    queues: dict[str, deque[dict[str, Any]]] = defaultdict(deque)
    trades: list[dict[str, Any]] = []
    total_buy_qty = total_sell_qty = 0
    seen_fill_ids: set[str] = set()

    for fill in ordered:
        if fill.get("run_id") != run_id or fill.get("snapshot_id") != snapshot_id:
            raise TradeReconstructionError("fill run_id/snapshot_id does not match requested run")
        symbol = str(fill.get("symbol") or "")
        side = fill.get("side")
        quantity, price, fee = fill.get("quantity"), fill.get("price"), fill.get("fee")
        fill_id = str(fill.get("fill_id") or "").strip()
        if not symbol or side not in {"BUY", "SELL"} or not fill_id:
            raise TradeReconstructionError("fill id, symbol or side is invalid")
        if fill_id in seen_fill_ids:
            raise TradeReconstructionError("duplicate fill_id in immutable fill stream")
        seen_fill_ids.add(fill_id)
        if (not isinstance(quantity, int) or isinstance(quantity, bool) or quantity <= 0
                or not isinstance(price, (int, float)) or isinstance(price, bool) or price <= 0
                or not isinstance(fee, (int, float)) or isinstance(fee, bool) or fee < 0):
            raise TradeReconstructionError("fill quantity, price or fee is invalid")
        try:
            timestamp = datetime.fromisoformat(str(fill["timestamp"]).replace("Z", "+00:00"))
        except (KeyError, ValueError) as exc:
            raise TradeReconstructionError("fill timestamp must be ISO-8601") from exc
        if timestamp.tzinfo is None:
            raise TradeReconstructionError("fill timestamp must include timezone")
        fee_per_unit = float(fee) / quantity

        if side == "BUY":
            total_buy_qty += quantity
            queues[symbol].append({
                "fill_id": str(fill.get("fill_id") or ""),
                "timestamp": timestamp,
                "remaining": quantity,
                "unit_cost": float(price) + fee_per_unit,
                "entry_price": float(price),
                "entry_fee_per_unit": fee_per_unit,
            })
            continue

        total_sell_qty += quantity
        remaining_to_close = quantity
        exit_fee_per_unit = fee_per_unit
        while remaining_to_close:
            if not queues[symbol]:
                raise TradeReconstructionError(f"sell fill exceeds available FIFO position for {symbol}")
            lot = queues[symbol][0]
            matched = min(remaining_to_close, int(lot["remaining"]))
            entry_cost = float(lot["unit_cost"]) * matched
            net_proceeds = (float(price) - exit_fee_per_unit) * matched
            pnl = net_proceeds - entry_cost
            ret = pnl / entry_cost if entry_cost > 0 else 0.0
            entry_at = lot["timestamp"]
            elapsed_minutes = max(0.0, (timestamp - entry_at).total_seconds() / 60.0)
            bars_held = max(0, int(elapsed_minutes // minutes))
            identity = "|".join((
                run_id, snapshot_id, symbol, lot["fill_id"],
                str(fill.get("fill_id") or ""), str(matched),
            ))
            trade_id = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:24]
            entry_price_with_fee = entry_cost / matched
            exit_price_after_fee = net_proceeds / matched
            holding_seconds = max(0.0, (timestamp - entry_at).total_seconds())
            holding_bars = [
                item for item in normalized_market_bars
                if item.get("symbol") == symbol
                and entry_at < item["_timestamp"] < timestamp
            ]
            excursions = [item["ohlcv"] for item in holding_bars]
            highest = max((item["high"] for item in excursions), default=None)
            lowest = min((item["low"] for item in excursions), default=None)
            highest_close = max((item["close"] for item in excursions), default=None)
            trade = {
                "trade_id": trade_id,
                "run_id": run_id,
                "snapshot_id": snapshot_id,
                "timeframe": timeframe,
                "code": symbol,
                "day": entry_at.date().isoformat(),
                "entry_at": entry_at.isoformat(),
                "exit_at": timestamp.isoformat(),
                "entry_price": round(entry_price_with_fee, 8),
                "exit_price": round(exit_price_after_fee, 8),
                "quantity": matched,
                "pnl": round(pnl, 8),
                "ret": round(ret, 10),
                "entry_fee": round(float(lot["entry_fee_per_unit"]) * matched, 8),
                "exit_fee": round(exit_fee_per_unit * matched, 8),
                "bars_held": len(holding_bars) if market_bars else bars_held,
                "holding_seconds": round(holding_seconds, 3),
                "holding_minutes": round(holding_seconds / 60.0, 3),
                "holding_bar_count": len(holding_bars),
                "max_favorable_excursion_pct": (
                    round(highest / entry_price_with_fee - 1.0, 8) if highest is not None else None
                ),
                "max_adverse_excursion_pct": (
                    round(1.0 - lowest / entry_price_with_fee, 8) if lowest is not None else None
                ),
                "max_gain": (
                    round(highest / entry_price_with_fee - 1.0, 8) if highest is not None else None
                ),
                "max_gain_close": (
                    round(highest_close / entry_price_with_fee - 1.0, 8)
                    if highest_close is not None else None
                ),
                "mfe_at": next((
                    item["_timestamp"].isoformat() for item in holding_bars
                    if item["ohlcv"]["high"] == highest
                ), None),
                "mae_at": next((
                    item["_timestamp"].isoformat() for item in holding_bars
                    if item["ohlcv"]["low"] == lowest
                ), None),
                "excursion_bar_count": len(holding_bars),
                "excursion_coverage": (
                    "complete_over_run_market_bars" if market_bars_complete else "unavailable"
                ),
                "stages": [],
                "exit_fill_id": str(fill.get("fill_id") or ""),
                "entry_fill_id": lot["fill_id"],
            }
            trades.append(trade)
            lot["remaining"] -= matched
            remaining_to_close -= matched
            if lot["remaining"] == 0:
                queues[symbol].popleft()

    open_lots = []
    for symbol, lots in sorted(queues.items()):
        for lot in lots:
            elapsed = (
                max(0.0, (as_of_timestamp - lot["timestamp"]).total_seconds())
                if as_of_timestamp is not None else None
            )
            observed_holding_bars = [
                item for item in normalized_market_bars
                if item.get("symbol") == symbol
                and lot["timestamp"] < item["_timestamp"]
                and (as_of_timestamp is None or item["_timestamp"] <= as_of_timestamp)
            ]
            open_lots.append({
                "run_id": run_id,
                "snapshot_id": snapshot_id,
                "timeframe": timeframe,
                "symbol": symbol,
                "entry_fill_id": lot["fill_id"],
                "entry_at": lot["timestamp"].isoformat(),
                "remaining_quantity": int(lot["remaining"]),
                "entry_price_with_allocated_fee": round(float(lot["unit_cost"]), 8),
                "remaining_cost": round(float(lot["unit_cost"]) * int(lot["remaining"]), 8),
                "holding_seconds_as_of": round(elapsed, 3) if elapsed is not None else None,
                "holding_minutes_as_of": round(elapsed / 60.0, 3) if elapsed is not None else None,
                "holding_bar_count_as_of": len(observed_holding_bars),
                "holding_period_basis": "open_position_as_of_run_end",
            })
    return {
        "run_id": run_id,
        "snapshot_id": snapshot_id,
        "timeframe": timeframe,
        "method": "FIFO",
        "closed_trade_lots": trades,
        "open_lots": open_lots,
        "summary": {
            "buy_quantity": total_buy_qty,
            "sell_quantity": total_sell_qty,
            "closed_quantity": sum(item["quantity"] for item in trades),
            "open_quantity": sum(item["remaining_quantity"] for item in open_lots),
            "closed_trade_lots": len(trades),
            "open_lots": len(open_lots),
        },
        "market_bar_count": len(normalized_market_bars),
        "market_bars_complete": bool(market_bars_complete),
        "excursion_method": "closed bars strictly after entry fill timestamp and strictly before exit fill timestamp",
        "limitations": [
            "entry and exit fill bars are excluded from MFE/MAE because intrabar fill ordering is unknown",
            "excursion coverage is limited to complete closed bars supplied by the same backtest snapshot",
            "FIFO lots are separate review units when one sell fill closes multiple entry fills",
        ],
    }


def compare_round_trip_reconstructions(
    expected: Mapping[str, Any], actual: Mapping[str, Any], *, limit: int = 200,
) -> list[dict[str, Any]]:
    """Return stable, field-level FIFO differences keyed by fill lineage."""
    if not isinstance(expected, Mapping) or not isinstance(actual, Mapping):
        raise TradeReconstructionError("FIFO reconstruction comparison requires two objects")
    if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
        raise TradeReconstructionError("difference limit must be a positive integer")
    differences: list[dict[str, Any]] = []

    def add(scope: str, identity: Mapping[str, Any], field: str,
            expected_value: Any, actual_value: Any) -> None:
        if expected_value != actual_value:
            differences.append({
                "scope": scope, **dict(identity), "field": field,
                "expected": expected_value, "actual": actual_value,
            })

    for field in ("run_id", "snapshot_id", "timeframe", "method", "market_bar_count",
                  "market_bars_complete", "excursion_method"):
        add("reconstruction", {}, field, expected.get(field), actual.get(field))

    for field in ("buy_quantity", "sell_quantity", "closed_quantity", "open_quantity",
                  "closed_trade_lots", "open_lots"):
        left_summary = expected.get("summary") if isinstance(expected.get("summary"), Mapping) else {}
        right_summary = actual.get("summary") if isinstance(actual.get("summary"), Mapping) else {}
        add("summary", {}, field, left_summary.get(field), right_summary.get(field))

    def compare_lots(scope: str, field: str, identity_key: str,
                     identity_fields: tuple[str, ...]) -> None:
        left, right = expected.get(field), actual.get(field)
        if not isinstance(left, list) or not isinstance(right, list):
            add(scope, {}, "collection_type", type(left).__name__, type(right).__name__)
            return
        left_map = {str(item.get(identity_key) or ""): item for item in left if isinstance(item, Mapping)}
        right_map = {str(item.get(identity_key) or ""): item for item in right if isinstance(item, Mapping)}
        if len(left_map) != len(left) or len(right_map) != len(right):
            add(scope, {}, "identity_missing_or_duplicate", len(left), len(right))
        for key in sorted(set(left_map) | set(right_map)):
            l_item, r_item = left_map.get(key), right_map.get(key)
            identity_source = l_item or r_item
            identity = {name: identity_source.get(name) for name in identity_fields}
            if l_item is None:
                add(scope, identity, "record_presence", "present", "missing")
                continue
            if r_item is None:
                add(scope, identity, "record_presence", "missing", "present")
                continue
            for name in sorted(set(l_item) | set(r_item)):
                add(scope, identity, name, l_item.get(name), r_item.get(name))

    compare_lots("closed_trade_lot", "closed_trade_lots", "trade_id",
                 ("trade_id", "entry_fill_id", "exit_fill_id", "code", "quantity"))
    compare_lots("open_fifo_lot", "open_lots", "entry_fill_id",
                 ("entry_fill_id", "symbol", "remaining_quantity"))
    add("reconstruction", {}, "limitations", expected.get("limitations"), actual.get("limitations"))
    return differences[:limit]



def rebuild_external_broker_round_trips(
    evidence_repository: Any,
    paper_account_repository: Any,
    *,
    run_id: str,
    snapshot_id: str,
    timeframe: str,
    source: str,
    market_bars: Sequence[Mapping[str, Any]] = (),
    market_bars_complete: bool = False,
    as_of_timestamp: datetime | None = None,
) -> dict[str, Any]:
    """Rebuild FIFO lots from broker evidence only after exact V2 order lineage checks.

    Broker fills remain external immutable evidence; this adapter does not insert
    them into paper_fills or mutate the simulated paper-account ledger.
    """
    if not isinstance(source, str) or not source.strip():
        raise TradeReconstructionError("external broker source is required")
    if any(not isinstance(value, str) or not value.strip()
           for value in (run_id, snapshot_id, timeframe)):
        raise TradeReconstructionError("run_id, snapshot_id and timeframe are required")
    rows = evidence_repository.list_fills(run_id=run_id, source=source)
    if not rows:
        raise TradeReconstructionError("no external broker fills are mapped to the requested run")

    normalized: list[dict[str, Any]] = []
    quantity_by_order: dict[str, int] = defaultdict(int)
    order_cache: dict[str, Mapping[str, Any]] = {}
    broker_accounts: set[str] = set()
    strategy_versions: set[str] = set()
    for row in rows:
        if row.get("accounting_eligible") is not True or row.get("blockers"):
            raise TradeReconstructionError(
                f"external broker fill is not accounting-eligible: {row.get('fill_id')}"
            )
        required_text = (
            "external_account_id", "external_order_id", "v2_account_id",
            "v2_order_id", "run_id", "snapshot_id", "timeframe",
            "strategy_version", "symbol", "fill_id",
        )
        if any(not isinstance(row.get(key), str) or not row[key].strip() for key in required_text):
            raise TradeReconstructionError("external broker fill is missing exact order/run provenance")
        if row["run_id"] != run_id or row["snapshot_id"] != snapshot_id:
            raise TradeReconstructionError("external broker fill run_id/snapshot_id mismatch")
        if row["timeframe"] != timeframe:
            raise TradeReconstructionError("external broker fill timeframe mismatch")
        broker_accounts.add(row["external_account_id"])
        strategy_versions.add(row["strategy_version"])
        if len(broker_accounts) > 1:
            raise TradeReconstructionError("one FIFO run cannot mix external broker accounts")
        order_id = row["v2_order_id"]
        order = order_cache.get(order_id)
        if order is None:
            try:
                order = paper_account_repository.get_order(order_id)
            except Exception as exc:
                raise TradeReconstructionError(
                    f"mapped V2 paper order is unavailable: {order_id}"
                ) from exc
            if not isinstance(order, Mapping):
                raise TradeReconstructionError(f"mapped V2 paper order is invalid: {order_id}")
            order_cache[order_id] = order
        expected_order_fields = {
            "account_id": row["v2_account_id"],
            "run_id": run_id,
            "snapshot_id": snapshot_id,
            "symbol": row["symbol"],
            "side": row["side"],
            "strategy_version": row["strategy_version"],
        }
        mismatches = {
            key: {"expected": expected, "actual": order.get(key)}
            for key, expected in expected_order_fields.items()
            if order.get(key) != expected
        }
        if mismatches:
            raise TradeReconstructionError(
                f"external broker fill does not match mapped V2 order {order_id}: {mismatches}"
            )
        quantity = row.get("quantity")
        if not isinstance(quantity, int) or isinstance(quantity, bool) or quantity <= 0:
            raise TradeReconstructionError("external broker fill quantity is invalid")
        quantity_by_order[order_id] += quantity
        if quantity_by_order[order_id] > int(order.get("quantity") or 0):
            raise TradeReconstructionError(
                f"external broker fills exceed mapped V2 order quantity: {order_id}"
            )
        normalized.append({
            "fill_id": row["fill_id"],
            "run_id": run_id,
            "snapshot_id": snapshot_id,
            "timeframe": timeframe,
            "symbol": row["symbol"],
            "side": row["side"],
            "timestamp": row["timestamp"],
            "quantity": quantity,
            "price": row["price"],
            "fee": row["fee"],
            "execution_sequence": row.get("execution_sequence"),
            "external_source": source,
            "external_account_id": row["external_account_id"],
            "external_order_id": row["external_order_id"],
            "external_deal_id": row.get("external_deal_id"),
            "v2_account_id": row["v2_account_id"],
            "v2_order_id": order_id,
            "strategy_version": row["strategy_version"],
        })

    if len(strategy_versions) != 1:
        raise TradeReconstructionError("external broker fills contain multiple strategy versions")
    result = rebuild_round_trips(
        normalized,
        run_id=run_id,
        snapshot_id=snapshot_id,
        timeframe=timeframe,
        market_bars=market_bars,
        market_bars_complete=market_bars_complete,
        as_of_timestamp=as_of_timestamp,
    )
    evidence_by_fill = {item["fill_id"]: item for item in normalized}

    def attach_fill_lineage(lot: dict[str, Any], prefix: str, fill_key: str) -> None:
        fill = evidence_by_fill.get(str(lot.get(fill_key) or ""))
        if fill is None:
            raise TradeReconstructionError(f"FIFO lot lost external fill lineage: {lot.get(fill_key)}")
        for target, source_key in (
            (f"{prefix}_external_order_id", "external_order_id"),
            (f"{prefix}_external_deal_id", "external_deal_id"),
            (f"{prefix}_v2_order_id", "v2_order_id"),
            (f"{prefix}_v2_account_id", "v2_account_id"),
            (f"{prefix}_strategy_version", "strategy_version"),
        ):
            lot[target] = fill.get(source_key)
        lot[f"{prefix}_external_source"] = source

    for trade in result["closed_trade_lots"]:
        attach_fill_lineage(trade, "entry", "entry_fill_id")
        attach_fill_lineage(trade, "exit", "exit_fill_id")
    for lot in result["open_lots"]:
        attach_fill_lineage(lot, "entry", "entry_fill_id")

    result["external_broker_evidence"] = {
        "source": source,
        "external_account_id": next(iter(broker_accounts)),
        "strategy_version": next(iter(strategy_versions)),
        "fill_count": len(normalized),
        "mapped_v2_order_count": len(order_cache),
        "v2_order_ids": sorted(order_cache),
        "paper_ledger_mutated": False,
    }
    return result
