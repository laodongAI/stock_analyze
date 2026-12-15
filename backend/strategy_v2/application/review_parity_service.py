"""Build a reproducible V1/V2 review-calculator parity sample from a completed V2 run."""
from __future__ import annotations

from datetime import datetime
import json
import math
from typing import Any, Mapping, Sequence

from backend.strategy_v2.infrastructure.strategy_repository import content_hash

import pandas as pd

from backend.strategy_v2.application.review_parity import ReviewParityRunner
from backend.strategy_v2.infrastructure.review_parity_repository import ReviewParityRepository


class ReviewParityUnavailable(ValueError):
    pass


def _external_broker_review_lineage(
    reconstruction: Mapping[str, Any],
    *,
    run_id: str,
    snapshot_id: str,
    closed_trades: Sequence[Mapping[str, Any]],
    open_lots: Sequence[Mapping[str, Any]],
) -> dict[str, Any] | None:
    evidence = reconstruction.get("external_broker_evidence")
    if evidence is None:
        return None
    if not isinstance(evidence, Mapping):
        raise ReviewParityUnavailable("外部券商成交证据摘要结构无效")
    if reconstruction.get("run_id") != run_id or reconstruction.get("snapshot_id") != snapshot_id:
        raise ReviewParityUnavailable("外部券商 FIFO 重建的 run_id/snapshot_id 与复盘范围不一致")
    source = evidence.get("source")
    account_id = evidence.get("external_account_id")
    strategy_version = evidence.get("strategy_version")
    fill_count = evidence.get("fill_count")
    mapped_order_count = evidence.get("mapped_v2_order_count")
    order_ids = evidence.get("v2_order_ids")
    if (
        not isinstance(source, str) or not source.strip()
        or not isinstance(account_id, str) or not account_id.strip()
        or not isinstance(strategy_version, str) or not strategy_version.strip()
        or not isinstance(fill_count, int) or isinstance(fill_count, bool) or fill_count < 1
        or not isinstance(mapped_order_count, int) or isinstance(mapped_order_count, bool)
        or mapped_order_count < 1
        or not isinstance(order_ids, list) or len(order_ids) != mapped_order_count
        or any(not isinstance(value, str) or not value.strip() for value in order_ids)
        or len(set(order_ids)) != len(order_ids)
        or evidence.get("paper_ledger_mutated") is not False
    ):
        raise ReviewParityUnavailable("外部券商成交证据缺少账户、版本、订单或账本隔离证明")
    order_set = set(order_ids)
    fill_ids: set[str] = set()
    lineage = []
    for kind, lots in (("closed", closed_trades), ("open", open_lots)):
        for lot in lots:
            if lot.get("run_id") != run_id or lot.get("snapshot_id") != snapshot_id:
                raise ReviewParityUnavailable("FIFO 批次 run_id/snapshot_id 与外部券商复盘范围不一致")
            entry_fill_id = lot.get("entry_fill_id")
            entry_order_id = lot.get("entry_v2_order_id")
            entry_external_order = lot.get("entry_external_order_id")
            entry_account = lot.get("entry_v2_account_id")
            if not all(isinstance(value, str) and value.strip() for value in (
                entry_fill_id, entry_order_id, entry_external_order, entry_account,
            )):
                raise ReviewParityUnavailable("FIFO 入场批次丢失外部成交/V2 委托 ID 关联")
            if (
                entry_order_id not in order_set
                or lot.get("entry_strategy_version") != strategy_version
                or lot.get("entry_external_source") != source
            ):
                raise ReviewParityUnavailable("FIFO 入场批次与外部券商/V2 策略版本映射不一致")
            fill_ids.add(entry_fill_id)
            item = {
                "lot_kind": kind, "symbol": lot.get("code"),
                "quantity": lot.get("quantity") if kind == "closed" else lot.get("remaining_quantity"),
                "entry_fill_id": entry_fill_id,
                "entry_external_order_id": entry_external_order,
                "entry_external_deal_id": lot.get("entry_external_deal_id"),
                "entry_v2_order_id": entry_order_id,
                "entry_v2_account_id": entry_account,
                "strategy_version": strategy_version,
            }
            if kind == "closed":
                exit_fill_id = lot.get("exit_fill_id")
                exit_order_id = lot.get("exit_v2_order_id")
                exit_external_order = lot.get("exit_external_order_id")
                exit_account = lot.get("exit_v2_account_id")
                if not all(isinstance(value, str) and value.strip() for value in (
                    exit_fill_id, exit_order_id, exit_external_order, exit_account,
                )):
                    raise ReviewParityUnavailable("FIFO 出场批次丢失外部成交/V2 委托 ID 关联")
                if (
                    exit_order_id not in order_set
                    or lot.get("exit_strategy_version") != strategy_version
                    or lot.get("exit_external_source") != source
                ):
                    raise ReviewParityUnavailable("FIFO 出场批次与外部券商/V2 策略版本映射不一致")
                fill_ids.add(exit_fill_id)
                item.update({
                    "exit_fill_id": exit_fill_id,
                    "exit_external_order_id": exit_external_order,
                    "exit_external_deal_id": lot.get("exit_external_deal_id"),
                    "exit_v2_order_id": exit_order_id,
                    "exit_v2_account_id": exit_account,
                })
            lineage.append(item)
    if len(fill_ids) != fill_count:
        raise ReviewParityUnavailable(
            f"外部券商成交到 FIFO 的 fill_id 链路不完整：expected={fill_count}, actual={len(fill_ids)}"
        )
    return {
        "source": source,
        "external_account_id": account_id,
        "strategy_version": strategy_version,
        "external_fill_count": fill_count,
        "mapped_v2_order_count": mapped_order_count,
        "v2_order_ids": sorted(order_set),
        "fifo_unique_fill_count": len(fill_ids),
        "paper_ledger_mutated": False,
        "lots": lineage,
    }


def _compare_v1_v2_trade_execution(
    v1_trades: Sequence[Mapping[str, Any]],
    v2_closed_trades: Sequence[Mapping[str, Any]],
    v2_open_lots: Sequence[Mapping[str, Any]],
    *,
    v1_open_position_count: int = 0,
) -> dict[str, Any]:
    """Match V1 completed positions to the aggregate FIFO V2 fills, preserving each diff."""
    used_v2: set[int] = set()
    comparisons = []
    differences = []

    def timestamp(value: Any, label: str) -> pd.Timestamp:
        try:
            result = pd.Timestamp(value)
        except (TypeError, ValueError) as exc:
            raise ReviewParityUnavailable(f"{label} 时间戳无效") from exc
        if result.tzinfo is None:
            raise ReviewParityUnavailable(f"{label} 时间戳必须包含时区")
        return result

    for index, trade in enumerate(v1_trades):
        code = str(trade.get("code") or "")
        if not code:
            raise ReviewParityUnavailable("V1 交易记录缺少 code")
        v1_entry = timestamp(trade.get("entry_at"), f"V1 trade[{index}].entry_at")
        v1_exit = timestamp(trade.get("exit_at"), f"V1 trade[{index}].exit_at")
        try:
            v1_quantity = int(trade.get("quantity"))
            v1_pnl = float(trade.get("pnl"))
        except (TypeError, ValueError, OverflowError) as exc:
            raise ReviewParityUnavailable("V1 交易记录 quantity/pnl 无效") from exc
        if v1_quantity <= 0 or not math.isfinite(v1_pnl):
            raise ReviewParityUnavailable("V1 交易记录 quantity/pnl 无效")

        matched = []
        for v2_index, item in enumerate(v2_closed_trades):
            if v2_index in used_v2 or str(item.get("code") or item.get("symbol") or "") != code:
                continue
            v2_entry = timestamp(item.get("entry_at"), f"V2 trade[{v2_index}].entry_at")
            v2_exit = timestamp(item.get("exit_at"), f"V2 trade[{v2_index}].exit_at")
            if v1_entry <= v2_entry <= v1_exit and v2_entry <= v2_exit <= v1_exit:
                matched.append((v2_index, item))
        for v2_index, _ in matched:
            used_v2.add(v2_index)
        v2_quantity = sum(int(item.get("quantity") or 0) for _, item in matched)
        v2_pnl = sum(float(item.get("pnl") or 0.0) for _, item in matched)
        quantity_diff = v2_quantity - v1_quantity
        pnl_diff = round(v2_pnl - v1_pnl, 8)
        matched_ok = bool(matched) and quantity_diff == 0 and abs(pnl_diff) <= 0.01
        item_result = {
            "v1_trade_id": str(trade.get("trade_id") or ""),
            "code": code,
            "v1_entry_at": v1_entry.isoformat(),
            "v1_exit_at": v1_exit.isoformat(),
            "v1_quantity": v1_quantity,
            "v2_quantity": v2_quantity,
            "quantity_diff": quantity_diff,
            "v1_pnl": round(v1_pnl, 8),
            "v2_pnl": round(v2_pnl, 8),
            "pnl_diff": pnl_diff,
            "v2_trade_ids": [str(item.get("trade_id") or "") for _, item in matched],
            "v2_entry_fill_ids": [str(item.get("entry_fill_id") or "") for _, item in matched],
            "v2_exit_fill_ids": [str(item.get("exit_fill_id") or "") for _, item in matched],
            "v2_external_order_lineage": [
                {
                    "entry_external_order_id": item.get("entry_external_order_id"),
                    "exit_external_order_id": item.get("exit_external_order_id"),
                    "entry_v2_order_id": item.get("entry_v2_order_id"),
                    "exit_v2_order_id": item.get("exit_v2_order_id"),
                }
                for _, item in matched
            ],
            "equal": matched_ok,
        }
        comparisons.append(item_result)
        if not matched_ok:
            differences.append(item_result)

    unmatched_v2 = [
        {
            "trade_id": str(item.get("trade_id") or ""),
            "code": str(item.get("code") or item.get("symbol") or ""),
            "entry_at": item.get("entry_at"), "exit_at": item.get("exit_at"),
            "quantity": item.get("quantity"), "pnl": item.get("pnl"),
            "entry_fill_id": item.get("entry_fill_id"),
            "exit_fill_id": item.get("exit_fill_id"),
        }
        for index, item in enumerate(v2_closed_trades) if index not in used_v2
    ]
    if unmatched_v2:
        differences.extend(unmatched_v2)
    closed_status = "parity" if not differences else "diverged"
    open_status = "parity" if v1_open_position_count == 0 and not v2_open_lots else "not_proven"
    overall = "diverged" if closed_status == "diverged" else (
        "parity" if open_status == "parity" else "not_proven"
    )
    return {
        "status": overall,
        "closed_trade_status": closed_status,
        "open_position_status": open_status,
        "same_market_sample": True,
        "v1_closed_trade_count": len(v1_trades),
        "v2_closed_fifo_lot_count": len(v2_closed_trades),
        "matched_v1_trade_count": sum(item["equal"] for item in comparisons),
        "unmatched_v2_trade_count": len(unmatched_v2),
        "v1_open_position_count": v1_open_position_count,
        "v2_open_lot_count": len(v2_open_lots),
        "comparisons": comparisons,
        "differences": differences,
        "open_position_note": (
            "V1 replay exposes only an open-position count, not per-position lots; "
            "open-position parity is not claimed when either side remains open."
        ),
    }


def _frame_from_evidence(records: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    from stock_analysis.strategy_set_engine import CodeData

    grouped: dict[str, list[dict[str, Any]]] = {}
    for record in records:
        payload = record.get("payload")
        if not isinstance(payload, Mapping):
            raise ReviewParityUnavailable("逐 Bar 决策证据 payload 缺失")
        if (
            record.get("run_id") != payload.get("run_id")
            or record.get("snapshot_id") != payload.get("snapshot_id")
        ):
            raise ReviewParityUnavailable("逐 Bar 证据记录与 payload 的 run/snapshot 不一致")
        try:
            verified_hash = content_hash(dict(payload))
        except (TypeError, ValueError):
            verified_hash = None
        if not record.get("payload_hash") or verified_hash != record.get("payload_hash"):
            raise ReviewParityUnavailable("逐 Bar 证据 payload_hash 缺失或校验失败")
        record_symbol = str(record.get("symbol") or "")
        payload_symbol = str(payload.get("symbol") or "")
        if record_symbol and payload_symbol and record_symbol != payload_symbol:
            raise ReviewParityUnavailable("逐 Bar 证据记录与 payload 的 symbol 不一致")
        symbol = record_symbol or payload_symbol
        record_stamp = str(record.get("bar_timestamp") or "")
        payload_stamp = str(payload.get("bar_timestamp") or "")
        stamp = record_stamp or payload_stamp
        if record_stamp and payload_stamp and record_stamp != payload_stamp:
            raise ReviewParityUnavailable("逐 Bar 证据记录与 payload 的时间戳不一致")
        features = payload.get("feature_snapshot")
        if not symbol or not stamp or not isinstance(features, Mapping):
            raise ReviewParityUnavailable("逐 Bar 证据缺少 symbol/timestamp/feature_snapshot")
        if (
            payload.get("closed_bar") is not True
            or payload.get("as_of") != stamp
            or payload_stamp != stamp
        ):
            raise ReviewParityUnavailable("逐 Bar 样本不是同一时点的已收盘 Bar")
        record_timeframe = str(record.get("timeframe") or "")
        payload_timeframe = str(payload.get("timeframe") or "")
        if record_timeframe and payload_timeframe and record_timeframe != payload_timeframe:
            raise ReviewParityUnavailable("逐 Bar 证据记录与 payload 的 timeframe 不一致")
        timeframe = record_timeframe or payload_timeframe
        metadata = features.get("__meta__")
        if not isinstance(metadata, Mapping) or metadata.get("fresh") is not True or metadata.get("validity") != "valid":
            raise ReviewParityUnavailable(f"{symbol} {stamp} 特征快照缺少有效性证明")
        market = payload.get("market_bar")
        if (
            not isinstance(market, Mapping) or market.get("complete") is not True
            or market.get("timestamp") != stamp
            or market.get("timeframe") != timeframe
            or not market.get("source_revision")
            or not isinstance(market.get("ohlcv"), Mapping)
        ):
            raise ReviewParityUnavailable(f"{symbol} {stamp} 缺少完整且可追溯的标准 OHLCV")
        ohlcv = market["ohlcv"]
        if any(
            not isinstance(ohlcv.get(key), (int, float)) or isinstance(ohlcv.get(key), bool)
            or not math.isfinite(float(ohlcv.get(key)))
            for key in ("open", "high", "low", "close", "volume")
        ):
            raise ReviewParityUnavailable(f"{symbol} {stamp} OHLCV 字段无效")
        open_, high, low, close, volume = (
            float(ohlcv[key]) for key in ("open", "high", "low", "close", "volume")
        )
        if high < max(open_, close, low) or low > min(open_, close, high) or volume < 0:
            raise ReviewParityUnavailable(f"{symbol} {stamp} OHLCV 区间关系无效")
        try:
            timestamp = pd.Timestamp(stamp)
        except (TypeError, ValueError) as exc:
            raise ReviewParityUnavailable("逐 Bar 时间戳无效") from exc
        if timestamp.tzinfo is None:
            raise ReviewParityUnavailable("逐 Bar 时间戳必须包含时区")
        timestamp = timestamp.tz_convert("Asia/Shanghai").tz_localize(None)
        row = {}
        for key, value in features.items():
            if str(key).startswith("__"):
                continue
            if value is None or isinstance(value, (str, int, float, bool)):
                row[key] = value
        for key in ("open", "high", "low", "close", "volume"):
            row[key] = ohlcv[key]
        row["dt"] = timestamp
        row["day"] = timestamp.normalize()
        grouped.setdefault(symbol, []).append(row)

    output = {}
    for symbol, rows in grouped.items():
        frame = pd.DataFrame(rows).sort_values("dt")
        if frame.empty:
            raise ReviewParityUnavailable(f"{symbol} 没有可用历史决策帧")
        if frame["dt"].duplicated().any():
            raise ReviewParityUnavailable(f"{symbol} 存在重复 Bar 时间戳，不能静默去重后进行 parity")
        frame = frame.reset_index(drop=True)
        timeframes = {
            str(record.get("timeframe") or record.get("payload", {}).get("timeframe") or "")
            for record in records if str(record.get("symbol") or record.get("payload", {}).get("symbol") or "") == symbol
        }
        if timeframes != {"5m"}:
            raise ReviewParityUnavailable(
                f"{symbol} 的 V1 复盘基准要求统一 5m 历史 Bar，当前周期为 {sorted(timeframes)}"
            )
        output[symbol] = CodeData(
            code=symbol, name=symbol, frame=frame,
            bar_minutes=5,
        )
    return output


class ReviewParityService:
    """Run a pinned V1 baseline over the exact persisted V2 run market sample."""

    def run_for_backtest(
        self, *, run: Mapping[str, Any], evidence_records: Sequence[Mapping[str, Any]],
        v2_trade_reconstruction: Mapping[str, Any],
        v1_strategy_id: str, v1_strategy_version: int,
        repository: ReviewParityRepository,
    ) -> dict[str, Any]:
        if run.get("status") != "completed":
            raise ReviewParityUnavailable("只有已完成的 V2 回测可以进行历史样本 parity")
        if not isinstance(v1_strategy_id, str) or not v1_strategy_id.strip():
            raise ReviewParityUnavailable("必须明确指定 V1 基准策略 ID")
        if (
            not isinstance(v1_strategy_version, int)
            or isinstance(v1_strategy_version, bool) or v1_strategy_version < 1
        ):
            raise ReviewParityUnavailable("必须明确指定正整数 V1 基准策略版本")
        if not evidence_records:
            raise ReviewParityUnavailable("V2 回测没有持久化逐 Bar 行情/特征证据")
        run_id, snapshot_id = run.get("run_id"), run.get("snapshot_id")
        if not run_id or not snapshot_id:
            raise ReviewParityUnavailable("回测 run/snapshot 标识缺失")
        request = run.get("request") if isinstance(run.get("request"), Mapping) else {}
        if request.get("timeframe") != "5m":
            raise ReviewParityUnavailable("V1 复盘 parity 当前只支持原生 5m 回测样本")
        expected_count = request.get("context_count")
        if isinstance(expected_count, int) and expected_count != len(evidence_records):
            raise ReviewParityUnavailable(
                f"逐 Bar 证据数量不完整：expected={expected_count}, actual={len(evidence_records)}"
            )
        for record in evidence_records:
            if record.get("run_id") != run_id or record.get("snapshot_id") != snapshot_id:
                raise ReviewParityUnavailable("逐 Bar 证据跨越回测 run/snapshot")
        if (
            not isinstance(v2_trade_reconstruction, Mapping)
            or v2_trade_reconstruction.get("run_id") != run_id
            or v2_trade_reconstruction.get("snapshot_id") != snapshot_id
            or v2_trade_reconstruction.get("timeframe") != "5m"
        ):
            raise ReviewParityUnavailable("V2 原生交易回合没有绑定当前 run/snapshot/5m")
        v2_closed_trades = v2_trade_reconstruction.get("closed_trade_lots")
        v2_open_lots = v2_trade_reconstruction.get("open_lots")
        v2_summary = v2_trade_reconstruction.get("summary")
        if (
            not isinstance(v2_closed_trades, (list, tuple))
            or not isinstance(v2_open_lots, (list, tuple))
            or not isinstance(v2_summary, Mapping)
            or any(not isinstance(item, Mapping)
                   for item in list(v2_closed_trades) + list(v2_open_lots))
        ):
            raise ReviewParityUnavailable("V2 原生交易回合结构不完整")
        if any(
            item.get("run_id") != run_id or item.get("snapshot_id") != snapshot_id
            for item in list(v2_closed_trades) + list(v2_open_lots)
        ):
            raise ReviewParityUnavailable("V2 原生交易回合/未平仓批次跨越 run/snapshot")
        market_complete = v2_trade_reconstruction.get("market_bars_complete")
        market_count = v2_trade_reconstruction.get("market_bar_count")
        if (
            not isinstance(market_complete, bool)
            or not isinstance(market_count, int) or isinstance(market_count, bool)
            or market_count < 0
            or (market_complete and market_count != len(evidence_records))
            or (not market_complete and market_count != 0)
        ):
            raise ReviewParityUnavailable("V2 原生交易回合 MFE/MAE 行情覆盖与逐 Bar 证据不一致")
        external_lineage = _external_broker_review_lineage(
            v2_trade_reconstruction, run_id=str(run_id), snapshot_id=str(snapshot_id),
            closed_trades=v2_closed_trades, open_lots=v2_open_lots,
        )
        try:
            v2_reconstruction_hash = content_hash(dict(v2_trade_reconstruction))
        except (TypeError, ValueError):
            raise ReviewParityUnavailable("V2 原生交易回合无法生成规范化内容 Hash")

        from stock_analysis import strategy_set_engine as engine_v1
        from stock_analysis import strategy_set_store

        strategy_set = strategy_set_store.load_strategy_set(
            v1_strategy_id, v1_strategy_version,
        )
        if strategy_set is None:
            raise ReviewParityUnavailable(
                f"找不到指定的 V1 策略版本：{v1_strategy_id}@{v1_strategy_version}"
            )
        legacy_data = _frame_from_evidence(evidence_records)
        replay_events: list[dict[str, Any]] = []

        def sink(kind: str, record: dict[str, Any]) -> None:
            if kind == "event":
                replay_events.append(dict(record))

        try:
            replay = engine_v1.replay(
                legacy_data, [strategy_set],
                versions={v1_strategy_id: v1_strategy_version},
                source="review_parity",
                sink=sink,
            )
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise ReviewParityUnavailable(
                f"V1 基准策略无法在该 V2 历史特征帧上重放：{type(exc).__name__}: {exc}"
            ) from exc
        result_sets = replay.get("sets") or []
        if len(result_sets) != 1:
            raise ReviewParityUnavailable("V1 基准回放没有返回唯一策略结果")
        v1_replay = result_sets[0]
        trades = list(v1_replay.get("trades") or [])
        events = [
            item for item in replay_events
            if item.get("strategy_id") in {None, v1_strategy_id}
        ]
        try:
            report = ReviewParityRunner().run(
                legacy_data=legacy_data, strategy_set=strategy_set,
                trades=trades, events=events,
            )
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise ReviewParityUnavailable(
                f"V1/V2 复盘计算输入不完整或不兼容：{type(exc).__name__}: {exc}"
            ) from exc
        report["execution"]["sample_source"] = "persisted_v2_run_feature_snapshots"
        report["execution"]["source_run_id"] = run_id
        report["execution"]["source_snapshot_id"] = snapshot_id
        report["execution"]["v1_baseline"] = {
            "strategy_id": v1_strategy_id,
            "version": v1_strategy_version,
            "rules_digest": strategy_set.rules.digest(),
        }
        report["execution"]["v1_replay_trade_count"] = len(trades)
        report["execution"]["v1_replay_event_count"] = len(events)
        report["execution"]["trade_execution_parity"] = _compare_v1_v2_trade_execution(
            trades, v2_closed_trades, v2_open_lots,
            v1_open_position_count=int(v1_replay.get("open_positions") or 0),
        )
        report["execution"]["v2_native_trade_reconstruction"] = {
            "run_id": run_id,
            "snapshot_id": snapshot_id,
            "timeframe": "5m",
            "reconstruction_sha256": v2_reconstruction_hash,
            "closed_trade_count": len(v2_closed_trades),
            "open_lot_count": len(v2_open_lots),
            "closed_quantity": v2_summary.get("closed_quantity"),
            "open_quantity": v2_summary.get("open_quantity"),
            "net_realized_pnl": round(
                sum(float(item.get("pnl") or 0.0) for item in v2_closed_trades), 8,
            ),
            "market_bars_complete": market_complete,
            "market_bar_count": market_count,
        }
        if external_lineage is not None:
            report["execution"]["external_broker_fifo_review_lineage"] = external_lineage

        bindings = [
            record.get("payload", {}).get("strategy_bindings")
            for record in evidence_records
        ]
        expected_binding_kinds = {"selection", "buy", "sell", "risk"}
        if any(
            not isinstance(value, Mapping) or set(value) != expected_binding_kinds
            or any(
                not isinstance(value[kind], Mapping)
                or not value[kind].get("asset_id")
                or not isinstance(value[kind].get("version"), int)
                or isinstance(value[kind].get("version"), bool)
                or value[kind]["version"] < 1
                or not isinstance(value[kind].get("content_hash"), str)
                or not value[kind].get("content_hash", "").strip()
                for kind in expected_binding_kinds
            )
            for value in bindings
        ):
            raise ReviewParityUnavailable("V2 回测逐 Bar 四类策略版本绑定不完整")
        canonical_bindings = {
            json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            for value in bindings
        }
        if len(canonical_bindings) != 1 or len(bindings) != len(evidence_records):
            raise ReviewParityUnavailable("V2 回测逐 Bar 策略版本绑定发生漂移")
        report["execution"]["v2_strategy_bindings"] = json.loads(next(iter(canonical_bindings)))
        report["execution"]["comparison_scope"] = (
            "V1 and V2 review calculators consume the same V1 replay trade/event "
            "inputs and persisted market feature frames. trade_execution_parity "
            "separately compares V1 completed positions with V2 FIFO closed lots. "
            "This does not prove full order lifecycle parity; open-position parity "
            "remains not_proven whenever either replay ends with open positions."
        )
        return repository.save_report(
            report, run_id=str(run_id), snapshot_id=str(snapshot_id),
        )
