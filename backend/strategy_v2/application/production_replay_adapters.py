"""Concrete adapters for the production V1 strategy-set and V2 backtest engines.

Data/context builders are injected deliberately: both engines consume different
native feature structures, but they must be built from the same frozen replay
input and fingerprint. The adapters do not replace either engine's accounting.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
import math
from typing import Any, Callable, Mapping
from zoneinfo import ZoneInfo

from backend.application.services.legacy_strategy_set_engine import (
    CodeData, replay as replay_v1,
)
from backend.domains.strategy.legacy_strategy_set_rules import build_decision_frame
from backend.strategy_v2.application.same_input_replay import (
    FusionPaperReplayEvidenceCollector, SameInputReplayService, fingerprint_from_input,
    canonical_order_key, sha256,
)
from backend.strategy_v2.application.backtest_runner import BacktestRunner


def _parse_aware_timestamp(value: Any) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError("replay Bar timestamp is invalid") from exc
    else:
        raise ValueError("replay Bar timestamp must be a datetime or ISO-8601 string")
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("replay Bar timestamp must be timezone-aware")
    return parsed


class FrozenMarketSnapshotV1DataBuilder:
    """Build V1 CodeData only from the immutable OHLCV payload in market_snapshot.

    Expected market_snapshot schema:
      code, bond_bars, execution_bars, optional stock_bars/index_bars and metadata.
    Bar timestamps are timezone-aware ISO strings; V1's legacy frame uses
    Asia/Shanghai-naive timestamps, so conversion is explicit and deterministic.
    """

    def __call__(self, replay_input: Mapping[str, Any]) -> dict[str, Any]:
        import pandas as pd

        snapshot = replay_input.get("market_snapshot")
        if not isinstance(snapshot, Mapping):
            raise ValueError("market_snapshot must be an object")
        code = str(snapshot.get("code") or replay_input.get("replay_scope", {}).get("code") or "").strip()
        if not code:
            raise ValueError("market_snapshot requires one convertible-bond code")
        candidate_map = snapshot.get("candidate_universe_by_timestamp")
        if not isinstance(candidate_map, Mapping):
            raise ValueError("market_snapshot requires candidate_universe_by_timestamp for exact top-10 selection")
        for bar in replay_input.get("bars", []):
            stamp = _parse_aware_timestamp(bar["timestamp"])
            utc_key = stamp.astimezone(timezone.utc).isoformat()
            candidates = candidate_map.get(bar["timestamp"]) or candidate_map.get(utc_key)
            if not isinstance(candidates, list) or len(candidates) < 10:
                raise ValueError("each frozen decision Bar requires at least 10 selection candidates")
            symbols = [str(item.get("symbol") or "").strip() for item in candidates if isinstance(item, Mapping)]
            if len(symbols) != len(candidates) or any(not item for item in symbols) or len(set(symbols)) != len(symbols):
                raise ValueError("frozen selection candidate symbols must be non-empty and unique")
            if any(not isinstance(item.get("factor_values"), Mapping) for item in candidates):
                raise ValueError("every frozen selection candidate requires factor_values")
        raw_bond = snapshot.get("bond_bars")
        raw_execution = snapshot.get("execution_bars")
        if not isinstance(raw_bond, list) or not raw_bond:
            raise ValueError("market_snapshot.bond_bars must contain completed OHLCV bars")
        if not isinstance(raw_execution, list) or not raw_execution:
            raise ValueError("market_snapshot.execution_bars must contain next-Bar execution OHLCV bars")

        def frame(rows: Any, field: str, *, required: bool) -> Any:
            if rows is None and not required:
                return None
            if not isinstance(rows, list) or (required and not rows):
                raise ValueError(f"market_snapshot.{field} must be a non-empty Bar list")
            result = pd.DataFrame(rows)
            time_column = next((name for name in ("datetime", "dt", "date") if name in result.columns), None)
            required_columns = {"open", "high", "low", "close", "volume"}
            if time_column is None or not required_columns.issubset(result.columns):
                raise ValueError(f"market_snapshot.{field} requires timestamp and OHLCV fields")
            for raw_stamp in result[time_column].tolist():
                try:
                    parsed_stamp = (
                        raw_stamp if isinstance(raw_stamp, datetime)
                        else datetime.fromisoformat(str(raw_stamp).replace("Z", "+00:00"))
                    )
                except (TypeError, ValueError) as exc:
                    raise ValueError(f"market_snapshot.{field} contains invalid Bar timestamps") from exc
                if parsed_stamp.tzinfo is None or parsed_stamp.utcoffset() is None:
                    raise ValueError(f"market_snapshot.{field} timestamps must be timezone-aware")
            stamps = pd.to_datetime(result[time_column], errors="coerce", utc=True)
            if stamps.isna().any():
                raise ValueError(f"market_snapshot.{field} contains invalid Bar timestamps")
            if not stamps.is_monotonic_increasing or stamps.duplicated().any():
                raise ValueError(f"market_snapshot.{field} Bar timestamps must be strictly increasing")
            for name in required_columns:
                numeric = pd.to_numeric(result[name], errors="coerce")
                invalid = bool(numeric.isna().any())
                if name == "volume":
                    invalid = invalid or bool((numeric < 0).any())
                else:
                    invalid = invalid or bool((numeric <= 0).any())
                if invalid:
                    raise ValueError(f"market_snapshot.{field}.{name} contains invalid values")
                result[name] = numeric.astype(float)
            if (
                (result["high"] < result[["open", "close", "low"]].max(axis=1)).any()
                or (result["low"] > result[["open", "close", "high"]].min(axis=1)).any()
            ):
                raise ValueError(f"market_snapshot.{field} contains inconsistent OHLC values")
            result[time_column] = stamps.dt.tz_convert("Asia/Shanghai").dt.tz_localize(None)
            if time_column != "datetime":
                result = result.rename(columns={time_column: "datetime"})
            return result

        bond = frame(raw_bond, "bond_bars", required=True)
        execution = frame(raw_execution, "execution_bars", required=True)
        stock = frame(snapshot.get("stock_bars"), "stock_bars", required=True)
        index = frame(snapshot.get("index_bars"), "index_bars", required=True)
        if not snapshot.get("stock_code") or not snapshot.get("index_code"):
            raise ValueError("same-input market_snapshot requires explicit stock_code and index_code")
        revisions = snapshot.get("asset_source_revisions")
        if not isinstance(revisions, Mapping) or not all(
            isinstance(revisions.get(asset), str) and revisions[asset].strip()
            for asset in ("bond", "stock", "index")
        ):
            raise ValueError("same-input market_snapshot requires bond/stock/index source revisions")
        last = pd.Timestamp(_parse_aware_timestamp(replay_input["bars"][-1]["timestamp"]))
        last = last.tz_convert("Asia/Shanghai").tz_localize(None)
        expected_stamps = [
            pd.Timestamp(_parse_aware_timestamp(item["timestamp"])).tz_convert("Asia/Shanghai").tz_localize(None)
            for item in replay_input["bars"]
        ]
        decision = bond[bond["datetime"].isin(expected_stamps)]
        if decision.empty or set(decision["datetime"]) != set(expected_stamps):
            raise ValueError("bond_bars must contain every exact timestamp in the frozen replay Bar sequence")
        bar_minutes = int(snapshot.get("bar_minutes") or 5)
        if bar_minutes != 5:
            raise ValueError("V1 strategy-set production replay currently requires 5-minute decision Bars")
        # Keep pre-window history for indicator warm-up, but never pass post-window data
        # into either the V1 feature builder or execution-bar cursor.
        bond = bond[bond["datetime"] <= last].copy()
        execution = execution[execution["datetime"] <= last].copy()
        if stock is not None:
            stock = stock[stock["datetime"] <= last].copy()
        if index is not None:
            index = index[index["datetime"] <= last].copy()
        decision_frame = build_decision_frame(bond, stock, index)
        if decision_frame.empty:
            raise ValueError("V1 decision-frame builder requires at least 30 valid 5-minute bond Bars")
        available_stamps = set(decision_frame["dt"])
        if not set(expected_stamps).issubset(available_stamps):
            raise ValueError("V1 decision-frame builder omitted one or more frozen replay Bars")
        if (decision_frame["dt"] > last).any():
            raise ValueError("V1 decision-frame builder exposed post-window Bars")
        data = CodeData(
            code=code, frame=decision_frame,
            listing_date=snapshot.get("listing_date"),
            status=snapshot.get("status"),
            name=str(snapshot.get("name") or code),
            stock_code=snapshot.get("stock_code"),
            bar_minutes=bar_minutes,
            exec_bars=execution.rename(columns={"datetime": "datetime"}),
            volume_meta=dict(snapshot.get("volume_meta") or {}),
        )
        return {
            "data_by_code": {code: data},
            "input_fingerprint": fingerprint_from_input(replay_input),
        }


class V1SQLiteFrozenReplayContextBuilder:
    """Use the production read-only V1 context builder and attest it to frozen OHLCV.

    This makes the V2 runner consume server-built contexts from the existing V1
    market database while proving every bond OHLCV value against the exact
    immutable market_snapshot supplied to the V1 adapter.
    """

    def __init__(self, context_builder: Any) -> None:
        self._context_builder = context_builder

    def __call__(self, replay_input: Mapping[str, Any]) -> tuple[Any, Any, dict[str, str]]:
        import math

        scope = replay_input["replay_scope"]
        snapshot = replay_input["market_snapshot"]
        code = str(scope.get("code") or snapshot.get("code") or "").strip()
        timeframe = str(scope.get("timeframe") or "").strip()
        run_id = str(scope.get("run_id") or "").strip()
        snapshot_id = str(replay_input["binding"].get("snapshot_id") or "").strip()
        if not code or not timeframe or not run_id or not snapshot_id:
            raise ValueError("frozen V2 context builder requires code, timeframe, run_id and snapshot_id")
        timestamps = [
            _parse_aware_timestamp(item["timestamp"])
            for item in replay_input["bars"]
        ]
        if any(item.tzinfo is None or item.utcoffset() is None for item in timestamps):
            raise ValueError("frozen V2 replay timestamps must be timezone-aware")
        if timestamps != sorted(set(timestamps)):
            raise ValueError("frozen V2 replay timestamps must be strictly increasing and unique")
        built = self._context_builder.build(
            bond_code=code, timeframe=timeframe,
            start=timestamps[0], end=timestamps[-1],
            run_id=run_id, snapshot_id=snapshot_id,
            index_code=scope.get("index_code"),
        )
        contexts = tuple(built.contexts)
        future_bars = built.future_bars_by_timestamp
        if tuple(item.bar_timestamp for item in contexts) != tuple(timestamps):
            raise ValueError("V1 SQLite context builder did not return the exact frozen Bar sequence")
        raw_rows = snapshot.get("bond_bars")
        if not isinstance(raw_rows, list) or not raw_rows:
            raise ValueError("frozen market_snapshot requires bond_bars for V2 OHLCV attestation")
        raw_by_stamp: dict[str, Mapping[str, Any]] = {}
        for row in raw_rows:
            if not isinstance(row, Mapping) or not isinstance(row.get("datetime"), str):
                raise ValueError("frozen bond_bars require timezone-aware datetime fields")
            raw_stamp = _parse_aware_timestamp(row["datetime"])
            if raw_stamp.tzinfo is None or raw_stamp.utcoffset() is None:
                raise ValueError("frozen bond_bars timestamps must be timezone-aware")
            key = raw_stamp.astimezone(timezone.utc).isoformat()
            if key in raw_by_stamp:
                raise ValueError("frozen bond_bars contain duplicate timestamps")
            raw_by_stamp[key] = row
        candidate_map = snapshot.get("candidate_universe_by_timestamp")
        if not isinstance(candidate_map, Mapping):
            raise ValueError("frozen market_snapshot requires candidate_universe_by_timestamp for V2 selection")
        market_snapshot_id = str(replay_input.get("market_snapshot_id") or "").strip()
        if not market_snapshot_id:
            raise ValueError("same-input replay requires a market_snapshot_id for candidate-universe binding")
        from dataclasses import replace
        enriched_contexts = []
        for context in contexts:
            key = context.bar_timestamp.astimezone(timezone.utc).isoformat()
            raw = raw_by_stamp.get(key)
            if raw is None:
                raise ValueError("V2 context Bar is absent from the frozen bond OHLCV snapshot")
            candidates = candidate_map.get(context.bar_timestamp.isoformat())
            if candidates is None:
                candidates = candidate_map.get(key)
            if not isinstance(candidates, list) or len(candidates) < 10:
                raise ValueError("each V2 Bar requires at least 10 frozen selection candidates")
            seen_symbols: set[str] = set()
            for candidate in candidates:
                if not isinstance(candidate, Mapping):
                    raise ValueError("candidate-universe rows must be objects")
                symbol = str(candidate.get("symbol") or "").strip()
                if not symbol or symbol in seen_symbols:
                    raise ValueError("candidate-universe symbols must be non-empty and unique")
                seen_symbols.add(symbol)
                if not isinstance(candidate.get("factor_values"), Mapping):
                    raise ValueError(f"candidate {symbol} is missing factor_values")
            context = replace(
                context,
                market_snapshot_id=market_snapshot_id,
                candidate_universe=tuple(dict(item) for item in candidates),
                candidate_universe_snapshot_id=market_snapshot_id,
            )
            enriched_contexts.append(context)
            market_bar = context.features.get("__market_bar__")
            if not isinstance(market_bar, Mapping):
                raise ValueError("V2 context is missing its source OHLCV market-bar evidence")
            if market_bar.get("timestamp") != context.bar_timestamp.isoformat():
                raise ValueError("V2 context source-bar timestamp does not match its decision Bar")
            for field in ("open", "high", "low", "close", "volume"):
                expected, actual = raw.get(field), market_bar.get(field)
                if (
                    not isinstance(expected, (int, float)) or isinstance(expected, bool)
                    or not isinstance(actual, (int, float)) or isinstance(actual, bool)
                    or not math.isclose(float(expected), float(actual), rel_tol=0, abs_tol=1e-9)
                ):
                    raise ValueError(f"V2 context {field} differs from frozen market_snapshot OHLCV")
            expected_revision = snapshot.get("bond_source_revision")
            if expected_revision and market_bar.get("source_revision") != expected_revision:
                raise ValueError("V2 bond source revision differs from frozen market_snapshot")
        contexts = tuple(enriched_contexts)
        expected_assets = snapshot.get("asset_source_revisions")
        if not isinstance(expected_assets, Mapping) or not all(
            isinstance(expected_assets.get(asset), str) and expected_assets[asset].strip()
            for asset in ("bond", "stock", "index")
        ):
            raise ValueError("frozen market_snapshot requires bond/stock/index source revisions")
        for context in contexts:
            meta = context.features.get("__meta__", {})
            actual_assets = meta.get("asset_source_revisions", {})
            actual_codes = meta.get("asset_codes", {})
            if actual_codes.get("stock") != snapshot.get("stock_code"):
                raise ValueError("V2 historical stock mapping differs from frozen market_snapshot")
            if actual_codes.get("index") != snapshot.get("index_code"):
                raise ValueError("V2 index mapping differs from frozen market_snapshot")
            for asset in ("bond", "stock", "index"):
                if actual_assets.get(asset) != expected_assets[asset]:
                    raise ValueError(f"V2 {asset} source revision differs from frozen market_snapshot")
        return contexts, future_bars, fingerprint_from_input(replay_input)


def _aware_timestamp(value: Any, *, naive_zone: ZoneInfo | None = None) -> str | None:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            # V1's legacy _iso() intentionally emits naive Asia/Shanghai wall time.
            try:
                parsed = datetime.strptime(value, "%Y-%m-%d %H:%M:%S")
            except ValueError:
                return None
    else:
        return None
    if parsed.tzinfo is None:
        if naive_zone is None:
            return None
        parsed = parsed.replace(tzinfo=naive_zone)
    return parsed.isoformat()


class LegacyV1StrategySetReplayAdapter:
    """Run the real V1 replay() and normalize its persisted sink stream."""

    def __init__(
        self,
        *,
        data_builder: Callable[[Mapping[str, Any]], Mapping[str, Any]],
        strategy_set_resolver: Callable[[Mapping[str, Any]], list[Any]],
        review_builder: Callable[[Mapping[str, Any]], Mapping[str, Any]] | None = None,
    ):
        self._data_builder = data_builder
        self._strategy_set_resolver = strategy_set_resolver
        self._review_builder = review_builder

    def __call__(self, replay_input: Mapping[str, Any]) -> dict[str, Any]:
        scope = replay_input["replay_scope"]
        if self._review_builder is not None and not replay_input["review_settings"].get("review_builder_id"):
            raise ValueError("shared review_builder requires a fingerprinted review_settings.review_builder_id")
        strategy_id = scope.get("strategy_id")
        version = scope.get("strategy_version")
        if not isinstance(strategy_id, str) or not strategy_id:
            raise ValueError("V1 replay scope requires strategy_id")
        if not isinstance(version, int) or isinstance(version, bool) or version < 1:
            raise ValueError("V1 replay scope requires a positive strategy_version")
        execution = replay_input["execution_parameters"]
        selection_mod = scope.get("selection_mod")
        if not isinstance(selection_mod, int) or isinstance(selection_mod, bool) or selection_mod <= 0:
            raise ValueError("V1 replay scope requires a fingerprinted positive selection_mod")
        if not execution.get("cost_scale") or not execution.get("v1_cost_model_id"):
            raise ValueError("V1 replay requires fingerprinted cost_scale and v1_cost_model_id")
        expected_fingerprint = replay_input.get("input_fingerprint") or fingerprint_from_input(replay_input)
        if expected_fingerprint != fingerprint_from_input(replay_input):
            raise ValueError("V1 adapter received a mutated replay input fingerprint")
        input_state_hash = sha256(replay_input)
        built = self._data_builder(replay_input)
        if sha256(replay_input) != input_state_hash:
            raise RuntimeError("V1 data builder mutated the frozen replay input")
        if (
            not isinstance(built, Mapping)
            or built.get("input_fingerprint") != expected_fingerprint
            or not isinstance(built.get("data_by_code"), Mapping)
            or not built["data_by_code"]
        ):
            raise ValueError("V1 data builder must attest to the exact replay fingerprint and return data_by_code")
        data_by_code = built["data_by_code"]
        strategy_sets = self._strategy_set_resolver(replay_input)
        selected_sets = [item for item in strategy_sets if item.strategy_id == strategy_id]
        if len(selected_sets) != 1:
            raise ValueError("V1 replay must resolve exactly one immutable strategy-set definition")
        try:
            v1_selection_count = int(selected_sets[0].selection.pool_size)
        except (AttributeError, TypeError, ValueError) as exc:
            raise ValueError("V1 strategy-set resolver must supply selection.pool_size") from exc
        if v1_selection_count != 10:
            raise ValueError("V1 strategy-set selection.pool_size must equal the fixed V2 top-10 target")
        starting_cash = float(replay_input["trade_inputs"]["starting_cash"])
        try:
            v1_starting_cash = float(selected_sets[0].account.initial_cash)
        except (AttributeError, TypeError, ValueError) as exc:
            raise ValueError("V1 strategy-set resolver must supply a valid account.initial_cash") from exc
        if not math.isclose(v1_starting_cash, starting_cash, rel_tol=0, abs_tol=1e-8):
            raise ValueError("V1 strategy-set account initial_cash must equal the shared replay starting_cash")
        records: list[tuple[str, dict[str, Any]]] = []

        def sink(kind: str, record: dict[str, Any]) -> None:
            records.append((str(kind), dict(record)))

        replay_days = sorted({
            _parse_aware_timestamp(item["timestamp"])
                .astimezone(ZoneInfo("Asia/Shanghai")).date().isoformat()
            for item in replay_input["bars"]
        })
        supplied_days = scope.get("days")
        if supplied_days is not None:
            normalized_days = {
                item.date().isoformat() if isinstance(item, datetime)
                else str(item)[:10]
                for item in supplied_days
            }
            if normalized_days != set(replay_days):
                raise ValueError("V1 replay_scope.days must exactly match the frozen Bar sequence dates")
        summary = replay_v1(
            dict(data_by_code), selected_sets,
            versions={strategy_id: version},
            days=replay_days,
            decision_timestamps=[
                _parse_aware_timestamp(item["timestamp"])
                    .astimezone(ZoneInfo("Asia/Shanghai")).replace(tzinfo=None)
                for item in replay_input["bars"]
            ],
            source="same_input_parity",
            sink=sink,
            selection_mod=selection_mod,
            cost_scale=float(execution["cost_scale"]),
        )
        matching = [
            (kind, record) for kind, record in records
            if record.get("strategy_id") == strategy_id
            and int(record.get("version", version)) == version
        ]
        canonical_order_keys: dict[str, str] = {}
        canonical_key_owners: dict[str, str] = {}
        for kind, record in matching:
            if kind != "order":
                continue
            order_id = str(record.get("order_id") or "")
            if not order_id or order_id in canonical_order_keys:
                continue
            stable_key = canonical_order_key(
                record.get("code"), record.get("side"), record.get("signal_at"),
                naive_zone=ZoneInfo("Asia/Shanghai"),
            )
            if stable_key in canonical_key_owners and canonical_key_owners[stable_key] != order_id:
                raise ValueError("V1 replay has ambiguous duplicate orders for the same instrument/side/Bar")
            canonical_order_keys[order_id] = stable_key
            canonical_key_owners[stable_key] = order_id
        last_fill_timestamp: dict[str, str] = {}
        order_events = []
        sequence: dict[str, int] = defaultdict(int)
        for kind, record in matching:
            if kind == "fill":
                order_id = (record.get("detail") or {}).get("order_id")
                if order_id:
                    last_fill_timestamp[str(order_id)] = _aware_timestamp(
                        record.get("bar_end") or record.get("bar_at"),
                        naive_zone=ZoneInfo("Asia/Shanghai"),
                    ) or ""
                continue
            if kind != "order":
                continue
            order_id = str(record.get("order_id") or "")
            if not order_id:
                continue
            requested = int(record.get("quantity") or 0)
            filled = int(record.get("filled") or 0)
            if requested <= 0 or filled < 0 or filled > requested:
                raise ValueError("V1 persisted order snapshot has invalid requested/filled quantity")
            stamp = _aware_timestamp(
                record.get("event_at"), naive_zone=ZoneInfo("Asia/Shanghai"),
            ) or last_fill_timestamp.get(order_id) or _aware_timestamp(
                record.get("signal_at"), naive_zone=ZoneInfo("Asia/Shanghai"),
            )
            raw_status = str(record.get("status") or "pending").lower()
            if raw_status == "pending" and filled == 0:
                event_label, status = "created", "open"
            elif raw_status == "pending" and filled > 0:
                event_label, status = "partial", "partial"
            else:
                event_label, status = raw_status, raw_status
            order_events.append({
                "order_key": canonical_order_keys[order_id],
                "event_sequence": sequence[order_id],
                "bar_timestamp": stamp,
                "side": str(record.get("side") or "").upper(),
                "event": event_label,
                "status": status,
                "requested_quantity": requested,
                "filled_quantity": filled,
                "remaining_quantity": requested - filled,
                "cancel_reason": record.get("reason") if record.get("status") == "cancelled" else "",
            })
            sequence[order_id] += 1
        fills = []
        for kind, record in matching:
            if kind != "fill":
                continue
            order_id = (record.get("detail") or {}).get("order_id")
            if not order_id:
                raise ValueError("V1 fill sink record is missing its stable order_id")
            fill_stamp = _aware_timestamp(
                record.get("bar_end") or record.get("bar_at"),
                naive_zone=ZoneInfo("Asia/Shanghai"),
            )
            signal_stamp = _aware_timestamp(
                record.get("signal_at"), naive_zone=ZoneInfo("Asia/Shanghai"),
            )
            last_replay_stamp = _parse_aware_timestamp(replay_input["bars"][-1]["timestamp"])
            if (
                not fill_stamp or not signal_stamp
                or datetime.fromisoformat(fill_stamp) <= datetime.fromisoformat(signal_stamp)
                or datetime.fromisoformat(fill_stamp).astimezone(timezone.utc)
                    > last_replay_stamp.astimezone(timezone.utc)
            ):
                raise ValueError("V1 fill must occur strictly after its signal Bar and within the frozen replay window")
            fills.append({
                "event_key": canonical_order_keys[str(order_id)], "order_id": str(order_id),
                "bar_timestamp": fill_stamp,
                "effective_price": float(record["price"]),
                "quantity": int(record["quantity"]), "fee": float(record["fee"]),
                "side": str(record["side"]).upper(), "fill_id": record.get("fill_id"),
            })
        account_rows = [record for kind, record in matching if kind == "account"]
        cash = float(account_rows[-1]["cash"]) if account_rows else float(
            replay_input["trade_inputs"]["starting_cash"]
        )
        position_rows: dict[str, dict[str, Any]] = {}
        for kind, record in matching:
            if kind == "position":
                position_rows[str(record.get("position_id") or record.get("trade_id"))] = record
        market_value = 0.0
        position_quantity = 0
        marks_complete = True
        for position in position_rows.values():
            quantity = int(position.get("quantity") or 0)
            if quantity <= 0 or position.get("status") == "closed":
                continue
            code = str(position.get("code") or "")
            data = data_by_code.get(code)
            frame = getattr(data, "frame", None)
            if frame is None or len(frame) == 0 or "close" not in frame:
                marks_complete = False
                continue
            mark = float(frame["close"].iloc[-1])
            market_value += quantity * mark
            position_quantity += quantity
        fees = sum(float(item["fee"]) for item in fills)
        economic_ledger = {
            "cash": cash,
            "position_quantity": position_quantity,
            "total_fees": fees,
        }
        if marks_complete:
            economic_ledger.update({
                "market_value": market_value,
                "net_asset_value": cash + market_value,
                "total_pnl": cash + market_value - float(replay_input["trade_inputs"]["starting_cash"]),
            })
        strategy_summary = next(
            (item for item in summary.get("sets", []) if item.get("strategy_id") == strategy_id),
            {},
        )
        selection_events = []
        for kind, record in matching:
            if kind != "event" or record.get("event_type") != "pool":
                continue
            detail = record.get("detail") if isinstance(record.get("detail"), Mapping) else {}
            selection_events.append({
                "bar_timestamp": _aware_timestamp(
                    record.get("occurred_at"), naive_zone=ZoneInfo("Asia/Shanghai"),
                ),
                "snapshot_id": replay_input.get("market_snapshot_id"),
                "candidate_count": detail.get("candidates"),
                "selected_codes": list(detail.get("codes") or []),
            })
        review = (
            dict(self._review_builder({
                "trades": strategy_summary.get("trades", []),
                "fills": fills,
                "order_events": order_events,
                "events": [record for kind, record in matching if kind == "event"],
                "bars": replay_input["bars"],
                "settings": replay_input["review_settings"],
                "engine": "v1",
                "engine_summary": strategy_summary,
            }))
            if self._review_builder else None
        )
        return {
            "input_fingerprint": expected_fingerprint,
            "order_events": order_events,
            "fills": fills,
            "selection_events": selection_events,
            "economic_ledger": economic_ledger,
            "review": review,
            "engine_result": strategy_summary,
            "capture_counts": {
                "orders": len(order_events), "fills": len(fills),
                "events": sum(kind == "event" for kind, _ in matching),
                "trades": sum(kind == "trade" for kind, _ in matching),
            },
        }


class V2BacktestReplayAdapter:
    """Run the real V2 BacktestRunner from server-built contexts and next-Bar data."""

    def __init__(
        self,
        *,
        runner: BacktestRunner,
        context_builder: Callable[[Mapping[str, Any]], tuple[Any, Any]],
        order_sizer: Callable[[Any], int | None] | None = None,
        review_builder: Callable[[Mapping[str, Any]], Mapping[str, Any]] | None = None,
    ):
        self._runner = runner
        self._context_builder = context_builder
        self._order_sizer = order_sizer
        self._review_builder = review_builder

    def __call__(self, replay_input: Mapping[str, Any]) -> dict[str, Any]:
        if self._review_builder is not None and not replay_input["review_settings"].get("review_builder_id"):
            raise ValueError("shared review_builder requires a fingerprinted review_settings.review_builder_id")
        scope = replay_input["replay_scope"]
        snapshot_id = replay_input["binding"].get("snapshot_id")
        run_id = scope.get("run_id")
        if not isinstance(snapshot_id, str) or not snapshot_id:
            raise ValueError("V2 replay binding requires the approved suite snapshot_id")
        if not isinstance(run_id, str) or not run_id.strip():
            raise ValueError("V2 replay scope requires a unique run_id")
        expected_fingerprint = replay_input.get("input_fingerprint") or fingerprint_from_input(replay_input)
        if expected_fingerprint != fingerprint_from_input(replay_input):
            raise ValueError("V2 adapter received a mutated replay input fingerprint")
        input_state_hash = sha256(replay_input)
        built = self._context_builder(replay_input)
        if sha256(replay_input) != input_state_hash:
            raise RuntimeError("V2 context builder mutated the frozen replay input")
        if (
            not isinstance(built, tuple) or len(built) != 3
            or built[2] != expected_fingerprint
        ):
            raise ValueError("V2 context builder must return contexts, future bars and the exact replay fingerprint")
        contexts, future_bars, _attested_fingerprint = built
        if not isinstance(contexts, (list, tuple)) or not contexts:
            raise ValueError("V2 context builder must return a non-empty ordered context sequence")
        expected_timestamps = [
            _parse_aware_timestamp(item["timestamp"])
            for item in replay_input["bars"]
        ]
        actual_timestamps = [item.bar_timestamp for item in contexts]
        if actual_timestamps != expected_timestamps:
            raise ValueError("V2 contexts must match the exact frozen Bar timestamps in order")
        if any(
            item.as_of != item.bar_timestamp or item.closed_bar is not True
            or item.execution_mode != "backtest"
            for item in contexts
        ):
            raise ValueError("V2 contexts must be completed-bar, as-of aligned backtest contexts")
        if len({item.symbol for item in contexts}) != 1 or len({item.timeframe for item in contexts}) != 1:
            raise ValueError("V2 same-input replay currently requires one symbol and one timeframe")
        if contexts[0].symbol != str(scope.get("code") or ""):
            raise ValueError("V2 context symbol does not match replay_scope.code")
        if contexts[0].timeframe != str(scope.get("timeframe") or ""):
            raise ValueError("V2 context timeframe does not match replay_scope.timeframe")
        if any(item.run_id != run_id or item.snapshot_id != snapshot_id for item in contexts):
            raise ValueError("V2 contexts must bind to the exact replay run_id and suite snapshot_id")
        if not isinstance(future_bars, Mapping):
            raise ValueError("V2 future bars must be a timestamp-keyed mapping")
        for signal_timestamp, bars_for_signal in future_bars.items():
            if signal_timestamp not in expected_timestamps:
                raise ValueError("V2 future-bar map contains a timestamp outside the frozen decision sequence")
            if not isinstance(bars_for_signal, (list, tuple)):
                raise ValueError("V2 future-bar map values must be Bar sequences")
            if any(
                bar.timestamp <= signal_timestamp or not bar.is_closed
                for bar in bars_for_signal
            ):
                raise ValueError("V2 execution Bars must be completed and strictly after their signal Bar")
        trade = replay_input["trade_inputs"]
        execution = replay_input["execution_parameters"]
        if not execution.get("execution_model_id"):
            raise ValueError("V2 replay requires a fingerprinted execution_model_id")
        for field in ("participation_rate", "slippage_bps", "fee_rate"):
            if field not in execution:
                raise ValueError(f"V2 replay requires fingerprinted execution_parameters.{field}")
        start_value = scope.get("out_of_sample_start")
        out_of_sample_start = (
            datetime.fromisoformat(start_value.replace("Z", "+00:00"))
            if isinstance(start_value, str) else start_value
        )
        if self._order_sizer is not None and not execution.get("order_sizer_id"):
            raise ValueError("custom V2 order_sizer requires a fingerprinted execution_parameters.order_sizer_id")
        result = self._runner.run(
            run_id=run_id,
            snapshot_id=snapshot_id,
            account_name=str(trade.get("account_name") or f"same-input-{run_id}"),
            starting_cash=float(trade["starting_cash"]),
            contexts=contexts,
            future_bars_by_timestamp=future_bars,
            order_sizer=self._order_sizer,
            window_type=str(trade.get("window_type") or "in_sample"),
            out_of_sample_start=out_of_sample_start,
            participation_rate=float(execution["participation_rate"]),
            slippage_bps=float(execution["slippage_bps"]),
            fee_rate=float(execution["fee_rate"]),
        )
        report = dict(result.report)
        orders = list(report.get("orders") or [])
        events = list(report.get("execution_events") or [])
        order_by_id = {str(item["order_id"]): item for item in orders}
        canonical_order_keys: dict[str, str] = {}
        canonical_key_owners: dict[str, str] = {}
        for order_id, order in order_by_id.items():
            stable_key = canonical_order_key(
                order.get("symbol") or order.get("code"), order.get("side"),
                order.get("signal_timestamp"), naive_zone=None,
            )
            if stable_key in canonical_key_owners and canonical_key_owners[stable_key] != order_id:
                raise ValueError("V2 replay has ambiguous duplicate orders for the same instrument/side/Bar")
            canonical_order_keys[order_id] = stable_key
            canonical_key_owners[stable_key] = order_id
        fill_sequence_by_id = {
            str(fill["fill_id"]): int(fill.get("execution_sequence") or 0)
            for fill in report.get("fills", []) if fill.get("fill_id")
        }
        event_groups: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
        for event in events:
            payload = event.get("payload") if isinstance(event.get("payload"), Mapping) else {}
            # Fill references identify the fill, not its parent order.
            if event.get("event_type") == "FILL_RECORDED":
                order_id = payload.get("order_id")
                if not order_id or str(order_id) not in order_by_id:
                    raise ValueError("V2 fill event has no matching order")
            else:
                order_id = event.get("reference_id") or payload.get("order_id")
            if order_id and str(order_id) in order_by_id:
                event_groups[str(order_id)].append(event)
        order_events = []
        for order_id, order in order_by_id.items():
            requested = int(order["quantity"])
            side = str(order["side"]).upper()
            sequence = 0
            rows = event_groups.get(order_id, [])

            def event_sort_key(event: Mapping[str, Any]):
                payload = event.get("payload") if isinstance(event.get("payload"), Mapping) else {}
                event_type = str(event.get("event_type") or "")
                stamp = (
                    payload.get("fill_timestamp") if event_type == "FILL_RECORDED"
                    else payload.get("signal_timestamp") if event_type == "ORDER_SUBMITTED"
                    else payload.get("bar_timestamp") if event_type in {
                        "ORDER_BAR_PROCESSED", "ORDER_CANCELLED", "ORDER_EXPIRED"
                    }
                    else event.get("occurred_at")
                )
                parsed = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
                if parsed.tzinfo is None:
                    raise ValueError("V2 persisted lifecycle event timestamp must be timezone-aware")
                priority = {
                    "ORDER_SUBMITTED": 0, "FILL_RECORDED": 1,
                    "ORDER_BAR_PROCESSED": 2, "ORDER_CANCELLED": 3, "ORDER_EXPIRED": 3,
                }.get(event_type, 9)
                fill_sequence = (
                    fill_sequence_by_id.get(str(event.get("reference_id")), 0)
                    if event_type == "FILL_RECORDED" else 0
                )
                return parsed.astimezone(timezone.utc), priority, fill_sequence, str(event.get("event_id") or "")

            # Order by the immutable Bar timestamps carried in event payloads,
            # not the wall-clock time at which SQLite happened to persist them.
            rows = sorted(rows, key=event_sort_key)
            last_bar_stamp = order.get("signal_timestamp")
            for event in rows:
                event_type = str(event.get("event_type") or "")
                payload = event.get("payload") if isinstance(event.get("payload"), Mapping) else {}
                if event_type == "ORDER_SUBMITTED":
                    stamp = payload.get("signal_timestamp") or order.get("signal_timestamp")
                    filled = 0
                    remaining = requested
                    status = "open"
                    label = "created"
                elif event_type == "FILL_RECORDED":
                    stamp = payload.get("fill_timestamp")
                    remaining = int(payload.get("remaining_quantity", order.get("remaining_quantity", 0)))
                    filled = requested - remaining
                    status = str(payload.get("order_status") or ("filled" if remaining == 0 else "partial"))
                    label = status
                    last_bar_stamp = stamp or last_bar_stamp
                elif event_type == "ORDER_BAR_PROCESSED":
                    last_bar_stamp = payload.get("bar_timestamp") or last_bar_stamp
                    continue
                elif event_type in {"ORDER_CANCELLED", "ORDER_EXPIRED"}:
                    remaining = int(payload.get("remaining_quantity", order.get("remaining_quantity", 0)))
                    filled = requested - remaining
                    status = str(payload.get("terminal_status") or (
                        "cancelled" if event_type == "ORDER_CANCELLED" else "expired"
                    ))
                    label = status
                    stamp = last_bar_stamp
                else:
                    continue
                order_events.append({
                    "order_key": canonical_order_keys[order_id], "event_sequence": sequence,
                    "bar_timestamp": _aware_timestamp(stamp),
                    "side": side, "event": label, "status": status,
                    "requested_quantity": requested, "filled_quantity": filled,
                    "remaining_quantity": remaining,
                    "cancel_reason": payload.get("reason", "") if status == "cancelled" else "",
                })
                sequence += 1
        selection_events = []
        for decision in report.get("decisions", []):
            evidence = decision.get("evidence") if isinstance(decision, Mapping) else None
            native = evidence.get("native_decision") if isinstance(evidence, Mapping) else None
            selection = native.get("selection") if isinstance(native, Mapping) else None
            if not isinstance(selection, Mapping):
                continue
            selection_events.append({
                "bar_timestamp": decision.get("bar_timestamp"),
                "snapshot_id": selection.get("snapshot_id"),
                "candidate_count": selection.get("candidate_count"),
                "selected_codes": [
                    str(item.get("symbol")) for item in selection.get("selected", [])
                    if isinstance(item, Mapping)
                ],
            })
        fills = []
        last_replay_stamp = expected_timestamps[-1].astimezone(timezone.utc)
        for item in report.get("fills", []):
            order_id = str(item["order_id"])
            fill_stamp = _parse_aware_timestamp(item.get("timestamp"))
            signal_stamp = _parse_aware_timestamp(order_by_id[order_id].get("signal_timestamp"))
            if (
                fill_stamp <= signal_stamp
                or fill_stamp.astimezone(timezone.utc) > last_replay_stamp
            ):
                raise ValueError("V2 fill must occur strictly after its signal Bar and within the frozen replay window")
            fills.append({
                "event_key": canonical_order_keys[order_id], "order_id": order_id,
                "fill_id": item.get("fill_id"), "bar_timestamp": fill_stamp.isoformat(),
                "effective_price": float(item["price"]), "quantity": int(item["quantity"]),
                "fee": float(item["fee"]), "side": str(item["side"]).upper(),
                "symbol": str(item.get("symbol") or order_by_id[order_id].get("symbol") or scope.get("code") or ""),
                "execution_sequence": fill_sequence_by_id.get(str(item.get("fill_id")), 0),
            })
        account = dict(result.account)
        contexts_by_symbol: dict[str, Any] = {}
        for context in contexts:
            contexts_by_symbol[str(context.symbol)] = context
        market_value = 0.0
        position_quantity = 0
        marks_complete = True
        for position in account.get("positions", []):
            symbol = str(position["symbol"])
            context = contexts_by_symbol.get(symbol)
            price = context.features.get("bond_price") if context is not None else None
            if not isinstance(price, (int, float)) or isinstance(price, bool) or float(price) <= 0:
                marks_complete = False
                continue
            quantity = int(position["quantity"])
            position_quantity += quantity
            market_value += quantity * float(price)
        cash = float(account["cash"])
        fees = sum(float(item["fee"]) for item in fills)
        economic_ledger = {
            "cash": cash,
            "position_quantity": position_quantity,
            "total_fees": fees,
        }
        if marks_complete:
            economic_ledger.update({
                "market_value": market_value,
                "net_asset_value": cash + market_value,
                "total_pnl": cash + market_value - float(trade["starting_cash"]),
            })
        review = (
            dict(self._review_builder({
                "trades": report.get("trade_reconstruction", {}),
                "fills": fills,
                "order_events": order_events,
                "events": events,
                "bars": replay_input["bars"],
                "settings": replay_input["review_settings"],
                "engine": "v2",
                "engine_report": report,
            }))
            if self._review_builder else None
        )
        return {
            "input_fingerprint": expected_fingerprint,
            "order_events": order_events,
            "fills": fills,
            "selection_events": selection_events,
            "economic_ledger": economic_ledger,
            "review": review,
            "fifo_reconstruction": report.get("trade_reconstruction"),
            "engine_result": {
                "report_id": report.get("report_id"),
                "report_hash": report.get("report_hash"),
                "run_id": run_id,
                "status": report.get("status"),
            },
            "capture_counts": {
                "orders": len(order_events), "fills": len(fills),
                "events": len(events), "decisions": len(report.get("decisions") or []),
            },
        }


def create_production_same_input_replay_service(
    *,
    v1_data_builder: Callable[[Mapping[str, Any]], Mapping[str, Any]] | None = None,
    v1_strategy_set_resolver: Callable[[Mapping[str, Any]], list[Any]],
    v2_backtest_runner: BacktestRunner,
    v2_context_builder: Callable[[Mapping[str, Any]], tuple[Any, Any, Any]] | None = None,
    evidence_collector: FusionPaperReplayEvidenceCollector | None = None,
    v2_order_sizer: Callable[[Any], int | None] | None = None,
    review_builder: Callable[[Mapping[str, Any]], Mapping[str, Any]] | None = None,
) -> SameInputReplayService:
    """Wire the real V1/V2 engines behind the shared frozen-input application entry."""
    if v2_context_builder is None:
        from infrastructure.persistence.sqlite.paths import strategy_market_database_path
        from backend.strategy_v2.infrastructure.v1_backtest_context_builder import V1BacktestContextBuilder
        v2_context_builder = V1SQLiteFrozenReplayContextBuilder(
            V1BacktestContextBuilder(strategy_market_database_path())
        )
    return SameInputReplayService(
        v1_runner=LegacyV1StrategySetReplayAdapter(
            data_builder=v1_data_builder or FrozenMarketSnapshotV1DataBuilder(),
            strategy_set_resolver=v1_strategy_set_resolver,
            review_builder=review_builder,
        ),
        v2_runner=V2BacktestReplayAdapter(
            runner=v2_backtest_runner,
            context_builder=v2_context_builder,
            order_sizer=v2_order_sizer,
            review_builder=review_builder,
        ),
        evidence_collector=evidence_collector,
    )


__all__ = [
    "FrozenMarketSnapshotV1DataBuilder",
    "V1SQLiteFrozenReplayContextBuilder",
    "LegacyV1StrategySetReplayAdapter",
    "V2BacktestReplayAdapter",
    "create_production_same_input_replay_service",
]
