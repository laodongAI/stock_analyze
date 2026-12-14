"""Strict adapter from a completed V2 backtest run to post-hoc review inputs.

The builder never invents legacy signal meanings. A versioned signal adapter must
supply canonical market rows and boolean review signals for every decision Bar.
Missing inputs fail closed instead of being interpreted as false or reconstructed
from future information.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Mapping, Sequence

import numpy as np
import pandas as pd

from backend.strategy_v2.application.decision_runtime import DecisionContext
from backend.strategy_v2.application.review_calculators import (
    LossReviewSettings,
    MissedBuySettings,
    MissedSellSettings,
    ReviewCodeData,
)

_REQUIRED_MARKET_COLUMNS = {
    "open", "high", "low", "close", "idx_regime15", "j15l", "j15l_prev",
    "k15l", "d15l", "vr5", "stk_ret3", "stk_day_ret", "stk_hist15",
    "c15_breakout_high", "c15_low_prev", "phase", "f15_bars", "hist",
    "hist_prev5", "prev_low5", "node_mod",
}
_REQUIRED_SIGNAL_KEYS = {
    "kdj_at_bottom", "t1", "time_ok", "gate_ok",
    "kdj_top_turn", "macd_green", "break_prev_low",
}


class ReviewContextUnavailable(ValueError):
    """The backtest does not contain enough point-in-time evidence for review."""


@dataclass(frozen=True, slots=True)
class ReviewRunContext:
    run_id: str
    snapshot_id: str
    dataset: Mapping[str, ReviewCodeData]
    trades: tuple[Mapping[str, Any], ...]
    events: tuple[Mapping[str, Any], ...]
    loss_settings: LossReviewSettings
    missed_buy_settings: MissedBuySettings
    missed_sell_settings: MissedSellSettings
    strategy_version_refs: Mapping[str, Mapping[str, Any]]
    signal_adapter_metadata: Mapping[str, Any]
    source_bar_count: int


class ReviewContextBuilder:
    """Validate and assemble already captured, point-in-time review inputs."""

    def build(
        self,
        *,
        contexts: Sequence[DecisionContext],
        market_rows_by_bar: Mapping[tuple[str, str], Mapping[str, Any]],
        signals_by_bar: Mapping[tuple[str, str], Mapping[str, Any]],
        requirement_notes_by_bar: Mapping[
            tuple[str, str], Mapping[str, tuple[list[str], list[str]]]
        ],
        trades: Sequence[Mapping[str, Any]],
        events: Sequence[Mapping[str, Any]],
        loss_settings: LossReviewSettings,
        missed_buy_settings: MissedBuySettings,
        missed_sell_settings: MissedSellSettings,
        strategy_version_refs: Mapping[str, Mapping[str, Any]],
        signal_adapter_metadata: Mapping[str, Any] | None = None,
        symbol_names: Mapping[str, str] | None = None,
    ) -> ReviewRunContext:
        if not contexts:
            raise ReviewContextUnavailable("回测没有可复盘的决策 Bar")
        if (
            not isinstance(signal_adapter_metadata, Mapping)
            or signal_adapter_metadata.get("semantics") != "v1_indicator_rule_signals"
            or signal_adapter_metadata.get("adapter_id") != "v1-strategy-set-indicator-rules"
            or signal_adapter_metadata.get("adapter_version") != "1.0.0"
            or signal_adapter_metadata.get("future_data") is not False
        ):
            raise ReviewContextUnavailable(
                "V1 指标信号必须通过显式版本化 V1IndicatorReviewSignalAdapter 提供；"
                "V2 原生策略 truth 不得转换为 V1 指标布尔信号"
            )
        run_ids = {item.run_id for item in contexts}
        snapshot_ids = {item.snapshot_id for item in contexts}
        symbols = {item.symbol for item in contexts}
        if len(run_ids) != 1 or len(snapshot_ids) != 1 or len(symbols) != 1:
            raise ReviewContextUnavailable("当前复盘上下文要求单 run、单 snapshot、单债券标的")
        run_id, snapshot_id = next(iter(run_ids)), next(iter(snapshot_ids))
        ordered = sorted(contexts, key=lambda item: item.bar_timestamp)
        seen: set[tuple[str, str]] = set()
        rows_by_symbol: dict[str, list[dict[str, Any]]] = {}
        signals_by_symbol: dict[str, dict[str, list[bool]]] = {}
        notes_by_symbol: dict[str, dict[str, dict[int, tuple[list[str], list[str]]]]] = {}

        dynamic_buy_keys = {
            key for requirement in missed_buy_settings.required_keys
            for key in (requirement if isinstance(requirement, tuple) else (requirement,))
        }
        required_signal_keys = _REQUIRED_SIGNAL_KEYS | dynamic_buy_keys
        for context in ordered:
            if context.execution_mode != "backtest" or not context.closed_bar:
                raise ReviewContextUnavailable("复盘只接受已完成的历史回测决策 Bar")
            if context.as_of.tzinfo is None or context.bar_timestamp.tzinfo is None:
                raise ReviewContextUnavailable("决策时间必须包含时区")
            if context.as_of != context.bar_timestamp:
                raise ReviewContextUnavailable("当前回测复盘要求 as_of 与决策 Bar 时间一致")
            metadata = context.features.get("__meta__", {})
            if (not isinstance(metadata, Mapping) or metadata.get("closed_bar") is not True
                    or metadata.get("fresh") is not True or metadata.get("validity") != "valid"
                    or metadata.get("bar_timestamp") != context.bar_timestamp.isoformat()
                    or metadata.get("as_of") != context.as_of.isoformat()
                    or not metadata.get("source_revision")):
                raise ReviewContextUnavailable("决策 Bar 缺少完整、有效的点时数据来源证据")
            key = (context.symbol, context.bar_timestamp.isoformat())
            if key in seen:
                raise ReviewContextUnavailable("同一标的决策 Bar 时间戳重复")
            seen.add(key)
            market_row = market_rows_by_bar.get(key)
            signal_row = signals_by_bar.get(key)
            if not isinstance(market_row, Mapping) or not isinstance(signal_row, Mapping):
                raise ReviewContextUnavailable(f"{key[1]} 缺少市场行或版本化信号快照")
            missing_market = sorted(_REQUIRED_MARKET_COLUMNS - set(market_row))
            missing_signals = sorted(required_signal_keys - set(signal_row))
            if missing_market or missing_signals:
                raise ReviewContextUnavailable(
                    f"{key[1]} 复盘输入不完整；market={missing_market}; signals={missing_signals}"
                )
            if any(not isinstance(signal_row[name], (bool, np.bool_)) for name in required_signal_keys):
                raise ReviewContextUnavailable(f"{key[1]} 信号必须是明确的 true/false，未知值不能当作 false")
            row = dict(market_row)
            row["dt"] = context.bar_timestamp
            row["day"] = context.bar_timestamp.date()
            row["mod"] = context.bar_timestamp.hour * 60 + context.bar_timestamp.minute
            rows_by_symbol.setdefault(context.symbol, []).append(row)
            signal_target = signals_by_symbol.setdefault(
                context.symbol, {name: [] for name in sorted(required_signal_keys)}
            )
            for name in signal_target:
                signal_target[name].append(bool(signal_row[name]))
            notes = requirement_notes_by_bar.get(key, {})
            note_target = notes_by_symbol.setdefault(context.symbol, {"t1": {}, "sell": {}})
            for stage in ("t1", "sell"):
                pair = notes.get(stage, ([], []))
                if (not isinstance(pair, tuple) or len(pair) != 2
                        or not all(isinstance(part, list) for part in pair)):
                    raise ReviewContextUnavailable(f"{key[1]} 的 {stage} 条件说明格式无效")
                note_target[stage][len(rows_by_symbol[context.symbol]) - 1] = pair

        for trade in trades:
            if trade.get("run_id") != run_id or trade.get("snapshot_id") != snapshot_id:
                raise ReviewContextUnavailable("交易记录没有绑定当前 run_id/snapshot_id")
            if str(trade.get("code")) not in symbols:
                raise ReviewContextUnavailable("交易记录标的与回测决策标的不一致")
        for event in events:
            if event.get("run_id") != run_id or event.get("snapshot_id") != snapshot_id:
                raise ReviewContextUnavailable("回测事件没有绑定当前 run_id/snapshot_id")
            if not event.get("event_type") or not event.get("occurred_at"):
                raise ReviewContextUnavailable("回测事件缺少类型或发生时间")

        dataset: dict[str, ReviewCodeData] = {}
        names = symbol_names or {}
        for symbol, rows in rows_by_symbol.items():
            frame = pd.DataFrame(rows).reset_index(drop=True)
            dataset[symbol] = ReviewCodeData(
                code=symbol,
                name=str(names.get(symbol, symbol)),
                frame=frame,
                signals={
                    name: np.asarray(values, dtype=bool)
                    for name, values in signals_by_symbol[symbol].items()
                },
                requirement_notes=notes_by_symbol[symbol],
            )
        if set(strategy_version_refs) != {"selection", "buy", "sell", "risk"}:
            raise ReviewContextUnavailable("策略版本引用必须完整绑定 selection/buy/sell/risk 四类")
        for kind, ref in strategy_version_refs.items():
            if (not isinstance(ref, Mapping) or not ref.get("asset_id")
                    or not isinstance(ref.get("version"), int) or isinstance(ref.get("version"), bool)
                    or ref.get("version", 0) < 1):
                raise ReviewContextUnavailable(f"{kind} 策略版本引用无效")
        return ReviewRunContext(
            run_id=run_id,
            snapshot_id=snapshot_id,
            dataset=dataset,
            trades=tuple(dict(item) for item in trades),
            events=tuple(dict(item) for item in events),
            loss_settings=loss_settings,
            missed_buy_settings=missed_buy_settings,
            missed_sell_settings=missed_sell_settings,
            strategy_version_refs={key: dict(value) for key, value in strategy_version_refs.items()},
            signal_adapter_metadata=dict(signal_adapter_metadata),
            source_bar_count=len(ordered),
        )
