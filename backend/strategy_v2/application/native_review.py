"""V2-native post-hoc review pipeline built only from persisted run evidence.

This path deliberately does not call V1 indicator calculators. V1-compatible
indicator replay remains a separate, explicitly versioned adapter path.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import math
from typing import Any, Mapping, Sequence

from backend.strategy_v2.application.review_signal_adapters import (
    V2NativeReviewSignalAdapter,
)
from backend.strategy_v2.domain.review import (
    EvidenceReference, EvidenceScope, ReviewFinding,
    ReviewMetricDefinition, ReviewReport,
)
from backend.strategy_v2.infrastructure.strategy_repository import (
    SQLiteStrategyRepository, StrategyRepositoryError,
)


class NativeReviewUnavailable(ValueError):
    """A completed run lacks sufficient immutable V2-native evidence."""


def _canonical(value: Any) -> str:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False,
    )


def _hash(value: Any) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class NativeReviewRunContext:
    run_id: str
    snapshot_id: str
    strategy_version_refs: Mapping[str, Mapping[str, Any]]
    decisions: tuple[Mapping[str, Any], ...]
    trades: tuple[Mapping[str, Any], ...]
    open_lots: tuple[Mapping[str, Any], ...]
    trade_reconstruction_summary: Mapping[str, Any]
    events: tuple[Mapping[str, Any], ...]
    market_bar_count: int
    market_bar_complete: bool
    evidence_manifest_hash: str


class V2NativeReviewContextBuilder:
    """Load persisted decision evidence; keep V2 truth tri-state and independent."""

    def build(
        self,
        *,
        evidence_records: Sequence[Mapping[str, Any]],
        trade_reconstruction: Mapping[str, Any],
        events: Sequence[Mapping[str, Any]],
        run_id: str,
        snapshot_id: str,
        strategy_repository: SQLiteStrategyRepository | None = None,
    ) -> NativeReviewRunContext:
        if not evidence_records:
            raise NativeReviewUnavailable("回测没有逐 Bar 决策证据，不能生成 V2 原生复盘")
        if trade_reconstruction.get("run_id") != run_id or trade_reconstruction.get("snapshot_id") != snapshot_id:
            raise NativeReviewUnavailable("交易回合重建结果没有绑定当前 run/snapshot")
        adapter = V2NativeReviewSignalAdapter()
        decisions: list[dict[str, Any]] = []
        version_refs: dict[str, dict[str, Any]] | None = None
        market_count = 0
        market_complete = True
        hashes = []
        expected = {"selection", "buy", "sell", "risk"}
        seen: set[tuple[str, str, str]] = set()

        for record in evidence_records:
            payload = record.get("payload")
            if not isinstance(payload, Mapping):
                raise NativeReviewUnavailable("逐 Bar 证据缺少已解析 payload")
            payload_hash = _hash(dict(payload))
            if payload_hash != record.get("payload_hash"):
                raise NativeReviewUnavailable("逐 Bar 证据 Hash 校验失败")
            if (
                record.get("run_id") != run_id
                or record.get("snapshot_id") != snapshot_id
                or payload.get("run_id") != run_id
                or payload.get("snapshot_id") != snapshot_id
            ):
                raise NativeReviewUnavailable("逐 Bar 证据跨越 run/snapshot")
            record_symbol = str(record.get("symbol") or "")
            payload_symbol = str(payload.get("symbol") or "")
            if record_symbol and payload_symbol and record_symbol != payload_symbol:
                raise NativeReviewUnavailable("逐 Bar 证据记录与 payload 的 symbol 不一致")
            symbol = record_symbol or payload_symbol
            record_timeframe = str(record.get("timeframe") or "")
            payload_timeframe = str(payload.get("timeframe") or "")
            if record_timeframe and payload_timeframe and record_timeframe != payload_timeframe:
                raise NativeReviewUnavailable("逐 Bar 证据记录与 payload 的 timeframe 不一致")
            timeframe = record_timeframe or payload_timeframe
            record_stamp = str(record.get("bar_timestamp") or "")
            payload_stamp = str(payload.get("bar_timestamp") or "")
            if record_stamp and payload_stamp and record_stamp != payload_stamp:
                raise NativeReviewUnavailable("逐 Bar 证据记录与 payload 的时间戳不一致")
            stamp = record_stamp or payload_stamp
            identity = (symbol, timeframe, stamp)
            if not all(identity) or identity in seen:
                raise NativeReviewUnavailable("逐 Bar 证据标识缺失或重复")
            seen.add(identity)
            if (
                payload.get("closed_bar") is not True
                or payload.get("as_of") != stamp
                or payload_stamp != stamp
            ):
                raise NativeReviewUnavailable("逐 Bar 证据不是同一时点的已收盘 Bar")
            native = adapter.adapt(payload)
            bindings = native["strategy_bindings"]
            if set(bindings) != expected:
                raise NativeReviewUnavailable("V2 原生决策缺少四类策略版本")
            current_refs = {
                kind: {
                    "asset_id": binding["asset_id"],
                    "version": binding["version"],
                    **({"content_hash": binding["content_hash"]} if binding.get("content_hash") else {}),
                }
                for kind, binding in bindings.items()
            }
            if strategy_repository is not None:
                for kind, binding in bindings.items():
                    try:
                        asset = strategy_repository.get_asset(str(binding["asset_id"]))
                        version = strategy_repository.get_version(
                            str(binding["asset_id"]), int(binding["version"])
                        )
                    except (StrategyRepositoryError, KeyError, TypeError, ValueError) as exc:
                        raise NativeReviewUnavailable(
                            f"{kind} 策略绑定无法解析到不可变资产版本"
                        ) from exc
                    if asset.get("strategy_type") != kind:
                        raise NativeReviewUnavailable(
                            f"{kind} 策略绑定指向错误类型的策略资产"
                        )
                    if version.get("content_hash") != binding.get("content_hash"):
                        raise NativeReviewUnavailable(
                            f"{kind} 策略版本 Hash 与不可变资产版本不一致"
                        )
            if version_refs is None:
                version_refs = current_refs
            elif current_refs != version_refs:
                raise NativeReviewUnavailable("同一回测 run 的四类策略版本绑定发生变化")
            market = payload.get("market_bar")
            valid_market = (
                isinstance(market, Mapping)
                and market.get("complete") is True
                and market.get("timestamp") == stamp
                and market.get("timeframe") == timeframe
                and isinstance(market.get("ohlcv"), Mapping)
                and market.get("source_revision")
            )
            if valid_market:
                ohlcv = market["ohlcv"]
                values = [ohlcv.get(key) for key in ("open", "high", "low", "close", "volume")]
                if (
                    not all(
                        isinstance(value, (int, float)) and not isinstance(value, bool)
                        and math.isfinite(float(value))
                        for value in values
                    )
                ):
                    raise NativeReviewUnavailable("已标记完整的决策行情 Bar 含非有限或非数值 OHLCV")
                open_, high, low, close, volume = map(float, values)
                if any(value <= 0 for value in (open_, high, low, close)):
                    raise NativeReviewUnavailable("已标记完整的决策行情 Bar 含非正 OHLC 价格")
                if high < max(open_, close, low) or low > min(open_, close, high) or volume < 0:
                    raise NativeReviewUnavailable("已标记完整的决策行情 Bar OHLCV 区间关系无效")
            market_count += int(bool(valid_market))
            market_complete = market_complete and bool(valid_market)
            decisions.append({
                "evidence_id": record.get("evidence_id"),
                "evidence_hash": payload_hash,
                "symbol": symbol,
                "timeframe": timeframe,
                "bar_timestamp": stamp,
                "native_decision": native,
                "market_bar": dict(market) if isinstance(market, Mapping) else None,
                "risk_state": payload.get("risk_state", {}),
                "order": payload.get("order"),
                "fills": payload.get("fills", []),
            })
            hashes.append({
                "evidence_id": record.get("evidence_id"),
                "payload_hash": payload_hash,
            })

        if version_refs is None:
            raise NativeReviewUnavailable("没有可用的策略版本绑定")
        decision_timeframes = {item["timeframe"] for item in decisions}
        if len(decision_timeframes) != 1:
            raise NativeReviewUnavailable("同一复盘 run 必须使用唯一 Bar timeframe")
        run_timeframe = next(iter(decision_timeframes))
        # Build the exact run-scoped market-bar timestamp index from immutable
        # decision evidence. MFE/MAE must resolve to real bars for this symbol.
        market_bar_times: dict[str, set[datetime]] = {}
        market_bar_extrema: dict[str, list[tuple[datetime, float, float]]] = {}
        for decision in decisions:
            market = decision.get("market_bar")
            if not isinstance(market, Mapping) or market.get("complete") is not True:
                continue
            try:
                market_stamp = datetime.fromisoformat(
                    str(market.get("timestamp", "")).replace("Z", "+00:00")
                )
            except (TypeError, ValueError) as exc:
                raise NativeReviewUnavailable("决策行情 Bar 时间戳不是有效 ISO-8601") from exc
            if market_stamp.tzinfo is None:
                raise NativeReviewUnavailable("决策行情 Bar 时间戳缺少时区")
            symbol = str(decision["symbol"])
            stamp_utc = market_stamp.astimezone(timezone.utc)
            market_bar_times.setdefault(symbol, set()).add(stamp_utc)
            ohlcv = market.get("ohlcv")
            if not isinstance(ohlcv, Mapping):
                raise NativeReviewUnavailable("完整决策行情 Bar 缺少 OHLCV")
            market_bar_extrema.setdefault(symbol, []).append((
                stamp_utc, float(ohlcv["high"]), float(ohlcv["low"]),
            ))
        if trade_reconstruction.get("timeframe") != run_timeframe:
            raise NativeReviewUnavailable("交易回合 timeframe 与决策证据不一致")
        raw_trades = trade_reconstruction.get("closed_trade_lots", ())
        if not isinstance(raw_trades, (list, tuple)) or any(
            not isinstance(item, Mapping) for item in raw_trades
        ):
            raise NativeReviewUnavailable("已平仓交易回合必须是对象列表")
        trades = tuple(dict(item) for item in raw_trades)
        for trade in trades:
            if trade.get("run_id") != run_id or trade.get("snapshot_id") != snapshot_id:
                raise NativeReviewUnavailable("交易回合跨越 run/snapshot")
            if trade.get("timeframe") != run_timeframe:
                raise NativeReviewUnavailable("已平仓交易回合 timeframe 与决策证据不一致")
            quantity = trade.get("quantity")
            if not isinstance(quantity, int) or isinstance(quantity, bool) or quantity <= 0:
                raise NativeReviewUnavailable("已平仓交易回合 quantity 必须为正整数")
            coverage = trade.get("excursion_coverage")
            if coverage not in {"complete_over_run_market_bars", "unavailable"}:
                raise NativeReviewUnavailable("交易回合 MFE/MAE 覆盖状态无效")
            for metric_name in ("max_favorable_excursion_pct", "max_adverse_excursion_pct"):
                metric_value = trade.get(metric_name)
                if metric_value is not None and (
                    not isinstance(metric_value, (int, float))
                    or isinstance(metric_value, bool)
                    or not math.isfinite(float(metric_value))
                ):
                    raise NativeReviewUnavailable(f"交易回合 {metric_name} 不是有限数值")
            excursion_count = trade.get("excursion_bar_count")
            if excursion_count is not None and (
                not isinstance(excursion_count, int)
                or isinstance(excursion_count, bool)
                or excursion_count < 0
            ):
                raise NativeReviewUnavailable("交易回合 excursion_bar_count 无效")
        open_lots = tuple(dict(item) for item in trade_reconstruction.get("open_lots", ()))
        for lot in open_lots:
            if lot.get("run_id") != run_id or lot.get("snapshot_id") != snapshot_id:
                raise NativeReviewUnavailable("未平仓批次缺少精确的 run/snapshot 绑定")
            if lot.get("timeframe") != run_timeframe:
                raise NativeReviewUnavailable("未平仓批次 timeframe 与决策证据不一致")
            remaining_quantity = lot.get("remaining_quantity")
            if (
                not isinstance(remaining_quantity, int)
                or isinstance(remaining_quantity, bool)
                or remaining_quantity <= 0
            ):
                raise NativeReviewUnavailable("未平仓批次 remaining_quantity 必须为正整数")
        reconstruction_summary = trade_reconstruction.get("summary", {})
        if not isinstance(reconstruction_summary, Mapping):
            raise NativeReviewUnavailable("交易回合 summary 必须是对象")
        expected_summary_counts = {
            "closed_trade_lots": len(trades),
            "open_lots": len(open_lots),
            "closed_quantity": sum(
                item["quantity"] for item in trades
            ),
            "open_quantity": sum(
                item["remaining_quantity"] for item in open_lots
            ),
        }
        for key, expected_value in expected_summary_counts.items():
            actual_value = reconstruction_summary.get(key)
            if (
                not isinstance(actual_value, int)
                or isinstance(actual_value, bool)
                or actual_value < 0
                or actual_value != expected_value
            ):
                raise NativeReviewUnavailable(
                    f"交易回合 summary.{key} 与逐笔交易/未平仓批次不一致"
                )
        reconstruction_market_complete = trade_reconstruction.get("market_bars_complete")
        reconstruction_market_count = trade_reconstruction.get("market_bar_count")
        if not isinstance(reconstruction_market_complete, bool):
            raise NativeReviewUnavailable("交易回合缺少明确的 run-scoped market_bars_complete 证明")
        if (
            not isinstance(reconstruction_market_count, int)
            or isinstance(reconstruction_market_count, bool)
            or reconstruction_market_count < 0
        ):
            raise NativeReviewUnavailable("交易回合 market_bar_count 无效")
        if reconstruction_market_complete != market_complete:
            raise NativeReviewUnavailable("决策证据与交易回合的市场 Bar 完整性标记不一致")
        for trade in trades:
            expected_coverage = (
                "complete_over_run_market_bars"
                if reconstruction_market_complete else "unavailable"
            )
            if trade.get("excursion_coverage") != expected_coverage:
                raise NativeReviewUnavailable("交易回合 MFE/MAE 覆盖声明与 run 行情完整性不一致")
        expected_reconstruction_count = market_count if market_complete else 0
        if reconstruction_market_count != expected_reconstruction_count:
            raise NativeReviewUnavailable("决策证据与交易回合的市场 Bar 数量不一致")
        for trade in trades:
            excursion_count = trade.get("excursion_bar_count")
            if (
                not isinstance(excursion_count, int)
                or isinstance(excursion_count, bool)
                or excursion_count < 0
                or excursion_count > reconstruction_market_count
            ):
                raise NativeReviewUnavailable("交易回合 excursion_bar_count 超出同一 run 的行情覆盖")
            mfe_value = trade.get("max_favorable_excursion_pct")
            mae_value = trade.get("max_adverse_excursion_pct")
            if (mfe_value is None) != (mae_value is None):
                raise NativeReviewUnavailable("交易回合 MFE/MAE 必须同时存在或同时缺失")
            if excursion_count > 0 and (mfe_value is None or mae_value is None):
                raise NativeReviewUnavailable("交易回合存在 excursion Bar 却缺少 MFE/MAE 成对结果")
            if excursion_count == 0 and (mfe_value is not None or mae_value is not None):
                raise NativeReviewUnavailable("交易回合 MFE/MAE 有数值但没有对应行情 Bar")
            if excursion_count > 0 and (
                not isinstance(trade.get("mfe_at"), str) or not trade.get("mfe_at")
                or not isinstance(trade.get("mae_at"), str) or not trade.get("mae_at")
            ):
                raise NativeReviewUnavailable("交易回合 MFE/MAE 缺少对应行情时间戳")
            if excursion_count > 0:
                symbol = str(trade.get("code") or trade.get("symbol") or "")
                if not symbol or symbol not in market_bar_times:
                    raise NativeReviewUnavailable("MFE/MAE 交易标的在同一 run 决策行情证据中不存在")
                try:
                    entry_at = datetime.fromisoformat(
                        str(trade.get("entry_at", "")).replace("Z", "+00:00")
                    )
                    exit_at = datetime.fromisoformat(
                        str(trade.get("exit_at", "")).replace("Z", "+00:00")
                    )
                    mfe_at = datetime.fromisoformat(
                        str(trade["mfe_at"]).replace("Z", "+00:00")
                    )
                    mae_at = datetime.fromisoformat(
                        str(trade["mae_at"]).replace("Z", "+00:00")
                    )
                except (TypeError, ValueError) as exc:
                    raise NativeReviewUnavailable("交易回合 entry/exit/MFE/MAE 时间戳不是有效 ISO-8601") from exc
                if any(stamp.tzinfo is None for stamp in (entry_at, exit_at, mfe_at, mae_at)):
                    raise NativeReviewUnavailable("交易回合 entry/exit/MFE/MAE 时间戳必须包含时区")
                entry_utc, exit_utc = entry_at.astimezone(timezone.utc), exit_at.astimezone(timezone.utc)
                mfe_utc, mae_utc = mfe_at.astimezone(timezone.utc), mae_at.astimezone(timezone.utc)
                known_times = market_bar_times[symbol]
                if not (entry_utc < mfe_utc < exit_utc and mfe_utc in known_times):
                    raise NativeReviewUnavailable("MFE 时间戳不属于同一标的、同一 run 且位于 entry/exit 之间的行情 Bar")
                if not (entry_utc < mae_utc < exit_utc and mae_utc in known_times):
                    raise NativeReviewUnavailable("MAE 时间戳不属于同一标的、同一 run 且位于 entry/exit 之间的行情 Bar")
        if reconstruction_market_complete:
            for trade in trades:
                symbol = str(trade.get("code") or trade.get("symbol") or "")
                if not symbol or symbol not in market_bar_times:
                    raise NativeReviewUnavailable("完整行情复盘缺少交易标的的逐 Bar 时间索引")
                try:
                    entry_bound = datetime.fromisoformat(
                        str(trade.get("entry_at", "")).replace("Z", "+00:00")
                    )
                    exit_bound = datetime.fromisoformat(
                        str(trade.get("exit_at", "")).replace("Z", "+00:00")
                    )
                except (TypeError, ValueError) as exc:
                    raise NativeReviewUnavailable("完整行情复盘缺少有效 entry_at/exit_at") from exc
                if (entry_bound.tzinfo is None or exit_bound.tzinfo is None
                        or entry_bound.astimezone(timezone.utc) >= exit_bound.astimezone(timezone.utc)):
                    raise NativeReviewUnavailable("交易回合 entry_at/exit_at 必须是递增的带时区时间")
                entry_bound_utc = entry_bound.astimezone(timezone.utc)
                exit_bound_utc = exit_bound.astimezone(timezone.utc)
                expected_excursion_count = sum(
                    entry_bound_utc < stamp < exit_bound_utc
                    for stamp in market_bar_times[symbol]
                )
                if trade.get("excursion_bar_count") != expected_excursion_count:
                    raise NativeReviewUnavailable(
                        "交易回合 excursion_bar_count 与 entry/exit 区间内真实行情 Bar 数量不一致"
                    )
                excursion_bars = [
                    (stamp, high, low)
                    for stamp, high, low in market_bar_extrema.get(symbol, ())
                    if entry_bound_utc < stamp < exit_bound_utc
                ]
                if expected_excursion_count:
                    entry_price = trade.get("entry_price")
                    if (
                        not isinstance(entry_price, (int, float))
                        or isinstance(entry_price, bool)
                        or not math.isfinite(float(entry_price))
                        or float(entry_price) <= 0
                    ):
                        raise NativeReviewUnavailable("交易回合 entry_price 无效，无法复算 MFE/MAE")
                    highest = max(item[1] for item in excursion_bars)
                    lowest = min(item[2] for item in excursion_bars)
                    expected_mfe = round(highest / float(entry_price) - 1.0, 8)
                    expected_mae = round(1.0 - lowest / float(entry_price), 8)
                    if (
                        not math.isclose(float(trade["max_favorable_excursion_pct"]),
                                         expected_mfe, rel_tol=0, abs_tol=1e-8)
                        or not math.isclose(float(trade["max_adverse_excursion_pct"]),
                                            expected_mae, rel_tol=0, abs_tol=1e-8)
                    ):
                        raise NativeReviewUnavailable(
                            "交易回合 MFE/MAE 数值与 entry/exit 区间真实 OHLC 极值重算结果不一致"
                        )
                    expected_mfe_at = next(
                        stamp for stamp, high, _low in excursion_bars if high == highest
                    )
                    expected_mae_at = next(
                        stamp for stamp, _high, low in excursion_bars if low == lowest
                    )
                    if (
                        datetime.fromisoformat(str(trade["mfe_at"]).replace("Z", "+00:00"))
                            .astimezone(timezone.utc) != expected_mfe_at
                        or datetime.fromisoformat(str(trade["mae_at"]).replace("Z", "+00:00"))
                            .astimezone(timezone.utc) != expected_mae_at
                    ):
                        raise NativeReviewUnavailable(
                            "交易回合 MFE/MAE 时间戳与真实 OHLC 极值发生时间不一致"
                        )
        normalized_events = []
        for event in events:
            item = dict(event)
            if item.get("run_id") != run_id:
                raise NativeReviewUnavailable("事件没有绑定当前 run_id")
            if item.get("snapshot_id") not in {None, snapshot_id}:
                raise NativeReviewUnavailable("事件没有绑定当前 snapshot_id")
            if not item.get("event_type"):
                raise NativeReviewUnavailable("事件类型缺失")
            normalized_events.append(item)
        return NativeReviewRunContext(
            run_id=run_id,
            snapshot_id=snapshot_id,
            strategy_version_refs=version_refs,
            decisions=tuple(decisions),
            trades=trades,
            open_lots=open_lots,
            trade_reconstruction_summary=dict(reconstruction_summary),
            events=tuple(normalized_events),
            market_bar_count=market_count,
            market_bar_complete=market_complete,
            evidence_manifest_hash=_hash(hashes),
        )


class V2NativeReviewCalculationService:
    """Generate V2-native findings; never reinterpret strategy truth as KDJ/MACD."""

    def calculate(
        self,
        context: NativeReviewRunContext,
        *,
        report_id: str,
        generated_at: str,
    ) -> ReviewReport:
        findings: list[ReviewFinding] = []

        def finding(category: str, source_id: str, summary: str,
                    payload: Mapping[str, Any], *, severity: str = "warning",
                    scope: EvidenceScope = EvidenceScope.POST_HOC,
                    observed_at: str | None = None,
                    data_as_of: str | None = None,
                    post_hoc: bool = True) -> ReviewFinding:
            body = _canonical(dict(payload))
            digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
            reference = EvidenceReference(
                evidence_id=f"v2-review:{category}:{digest[:20]}",
                source_kind="v2_native_review",
                source_id=source_id,
                scope=scope,
                observed_at=observed_at,
                data_as_of=data_as_of,
                symbol=str(payload.get("symbol") or payload.get("code") or "") or None,
                timeframe=str(payload.get("timeframe") or "") or None,
                payload_hash=digest,
                payload_json=body,
            )
            finding_id = hashlib.sha256(
                f"{context.run_id}:{category}:{source_id}:{digest}".encode()
            ).hexdigest()
            return ReviewFinding(
                finding_id=finding_id, category=category, severity=severity,
                summary=summary, evidence=(reference,),
                legacy_reason_code=str(payload.get("reason_code") or "") or None,
                attributed=False, post_hoc=post_hoc,
            )

        # Realized losses use net FIFO PnL and attach MFE/MAE only when the run
        # supplied a complete normalized market-bar set.
        for trade in context.trades:
            if float(trade.get("pnl") or 0.0) >= 0:
                continue
            findings.append(finding(
                "realized_loss",
                str(trade.get("trade_id") or "unknown"),
                f"已实现亏损 {trade.get('code', '')}：净亏损 {float(trade.get('pnl') or 0):.2f}",
                trade,
            ))

        membership_events = sorted(
            (
                item for item in context.events
                if item.get("event_type") == "MONITOR_POOL_MEMBERSHIP_OBSERVED"
            ),
            key=lambda item: str(
                (item.get("payload") or {}).get("bar_timestamp")
                or item.get("occurred_at") or ""
            ),
        )
        previous_membership: dict[str, str] = {}
        membership_transitions = 0
        for event in membership_events:
            payload = event.get("payload") if isinstance(event.get("payload"), Mapping) else {}
            symbol = str(payload.get("symbol") or "")
            current = str(payload.get("membership") or "unknown")
            previous = previous_membership.get(symbol)
            previous_membership[symbol] = current
            if previous is not None and previous != current:
                membership_transitions += 1
                body = {**dict(payload), "previous_membership": previous,
                        "membership": current, "pool_scope": payload.get("pool_scope")}
                findings.append(finding(
                    "monitor_pool_transition",
                    str(event.get("event_id") or f"{symbol}:{payload.get('bar_timestamp')}"),
                    f"监控池成员状态变化 {symbol}：{previous} → {current}",
                    body, severity="info",
                ))

        for event in context.events:
            event_type = str(event.get("event_type") or "")
            payload = event.get("payload") if isinstance(event.get("payload"), Mapping) else {}
            if event_type == "BUY_BLOCKED":
                body = {**dict(payload), "symbol": event.get("symbol") or payload.get("symbol"),
                        "event_type": event_type, "timeframe": event.get("timeframe")}
                findings.append(finding(
                    "blocked_buy_decision",
                    str(event.get("event_id") or payload.get("evidence_id") or "unknown"),
                    f"V2 买入决策被阻断 {body.get('symbol') or ''}：{body.get('reason_code') or 'UNKNOWN'}",
                    body,
                    scope=EvidenceScope.POST_HOC,
                ))
            if event_type in {"ORDER_EXPIRED", "ORDER_CANCELLED"} and event.get("side") == "SELL":
                body = {**dict(payload), "symbol": event.get("symbol"),
                        "side": "SELL", "event_type": event_type}
                findings.append(finding(
                    "unfilled_sell_order",
                    str(event.get("reference_id") or event.get("event_id") or "unknown"),
                    f"V2 卖出委托未完成 {body.get('symbol') or ''}：{event_type}",
                    body,
                ))

        loss_count = sum(float(item.get("pnl") or 0.0) < 0 for item in context.trades)
        blocked_buys = sum(item.category == "blocked_buy_decision" for item in findings)
        unfilled_sells = sum(item.category == "unfilled_sell_order" for item in findings)
        metrics = (
            ReviewMetricDefinition(
                metric_id="v2.realized_loss", version=1,
                formula="FIFO realized net PnL < 0; MFE/MAE are descriptive and not causal attribution",
                observation_window="entry fill to exit fill; excursion bars strictly exclude entry and exit fill bars",
                price_basis="actual fill prices and fees; complete run-scoped raw OHLCV for MFE/MAE",
                uses_future_data=True, includes_costs=True,
                parameters={"trade_reconstruction": "FIFO", "market_bar_count": context.market_bar_count},
            ),
            ReviewMetricDefinition(
                metric_id="v2.blocked_buy_decision", version=1,
                formula="V2 Runtime emitted BLOCKED while position quantity before decision was zero",
                observation_window="single completed decision Bar",
                price_basis="point-in-time V2 expression truth and risk state; no hypothetical future return",
                uses_future_data=False, includes_costs=False,
                parameters={"truth_values": ["true", "false", "unknown"]},
            ),
            ReviewMetricDefinition(
                metric_id="v2.unfilled_sell_order", version=1,
                formula="SELL order reached expired or cancelled state with remaining quantity",
                observation_window="order lifecycle from submission to terminal event",
                price_basis="immutable paper order and ledger event",
                uses_future_data=True, includes_costs=True,
                parameters={"terminal_events": ["ORDER_EXPIRED", "ORDER_CANCELLED"]},
            ),
        )
        mfe_mae_complete = bool(context.trades) and context.market_bar_complete and all(
            item.get("excursion_coverage") == "complete_over_run_market_bars"
            and item.get("max_favorable_excursion_pct") is not None
            and item.get("max_adverse_excursion_pct") is not None
            for item in context.trades
        )
        metadata = {
            "review_semantics": "v2_native_expression_truth",
            "signal_adapter": {"adapter_id": "v2-native-expression-truth", "version": "1.0.0"},
            "source_bar_count": len(context.decisions),
            "decision_evidence_manifest": [
                {
                    "evidence_id": item.get("evidence_id"),
                    "evidence_hash": item.get("evidence_hash"),
                    "symbol": item.get("symbol"),
                    "timeframe": item.get("timeframe"),
                    "bar_timestamp": item.get("bar_timestamp"),
                    "signal": item.get("native_decision", {}).get("signal"),
                    "reason_code": item.get("native_decision", {}).get("reason_code"),
                    "truth": item.get("native_decision", {}).get("truth"),
                    "reasons": item.get("native_decision", {}).get("reasons"),
                    "strategy_bindings": item.get("native_decision", {}).get("strategy_bindings"),
                    "market_bar": {
                        "ohlcv": (item.get("market_bar") or {}).get("ohlcv"),
                        "source": (item.get("market_bar") or {}).get("source"),
                        "source_revision": (item.get("market_bar") or {}).get("source_revision"),
                        "price_basis": (item.get("market_bar") or {}).get("price_basis"),
                        "complete": (item.get("market_bar") or {}).get("complete"),
                        "indicator_implementation": (item.get("market_bar") or {}).get("indicator_implementation"),
                        "indicator_snapshot_hash": _hash(
                            (item.get("market_bar") or {}).get("indicator_snapshot", {})
                        ),
                    },
                }
                for item in context.decisions
            ],
            "market_bar_count": context.market_bar_count,
            "market_bar_complete": context.market_bar_complete,
            "evidence_manifest_hash": context.evidence_manifest_hash,
            "closed_trade_count": len(context.trades),
            "closed_trade_lots": [dict(item) for item in context.trades],
            "open_lot_count": len(context.open_lots),
            "open_lots": [dict(item) for item in context.open_lots],
            "trade_reconstruction_summary": dict(context.trade_reconstruction_summary),
            "realized_loss_count": loss_count,
            "blocked_buy_count": blocked_buys,
            "unfilled_sell_count": unfilled_sells,
            "monitor_pool_observation_count": len(membership_events),
            "monitor_pool_transition_count": membership_transitions,
            "order_lifecycle_event_counts": {
                event_type: sum(item.get("event_type") == event_type for item in context.events)
                for event_type in sorted({
                    str(item.get("event_type") or "") for item in context.events
                    if str(item.get("event_type") or "").startswith("ORDER_")
                    or item.get("event_type") == "FILL_RECORDED"
                })
            },
            "mfe_mae_available": mfe_mae_complete,
            "mfe_mae_covered_trade_count": sum(
                item.get("excursion_coverage") == "complete_over_run_market_bars"
                and item.get("max_favorable_excursion_pct") is not None
                and item.get("max_adverse_excursion_pct") is not None
                for item in context.trades
            ),
            "mfe_mae_uncovered_trade_count": sum(
                item.get("excursion_coverage") != "complete_over_run_market_bars"
                or item.get("max_favorable_excursion_pct") is None
                or item.get("max_adverse_excursion_pct") is None
                for item in context.trades
            ),
            "attribution_policy": "No AST/node attribution without real node_evaluation evidence.",
            "v1_indicator_signal_policy": "V1 indicator booleans are not derived from V2 truth and are excluded from this native report.",
        }
        return ReviewReport(
            report_id=report_id, run_id=context.run_id, snapshot_id=context.snapshot_id,
            strategy_version_refs={key: dict(value) for key, value in context.strategy_version_refs.items()},
            metric_definitions=metrics, findings=tuple(findings),
            generated_at=generated_at, source="automatic",
            metadata_json=_canonical(metadata),
        )
