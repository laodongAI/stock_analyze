"""Application use case for evidence-verified V2 backtest review generation."""
from __future__ import annotations

import hashlib
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any


class NativeReviewConflict(ValueError):
    def __init__(self, detail: dict[str, Any]) -> None:
        super().__init__(str(detail.get("message") or "native review evidence conflict"))
        self.detail = detail


class NativeBacktestReviewService:
    def __init__(
        self, *, run_repository: Any, backtest_report_repository: Any,
        paper_account_repository: Any, context_builder: Any,
        calculation_service: Any, review_repository: Any,
        strategy_repository: Any, rebuild_round_trips: Any,
        compare_round_trip_reconstructions: Any,
        unavailable_error: type[BaseException],
        reconstruction_error: type[BaseException],
    ) -> None:
        self._runs = run_repository
        self._backtests = backtest_report_repository
        self._accounts = paper_account_repository
        self._context_builder = context_builder
        self._calculator = calculation_service
        self._reviews = review_repository
        self._strategies = strategy_repository
        self._rebuild_round_trips = rebuild_round_trips
        self._compare_reconstructions = compare_round_trip_reconstructions
        self._unavailable = unavailable_error
        self._reconstruction_error = reconstruction_error

    def create(self, run_id: str) -> dict[str, Any]:
        run = self._runs.get_run(run_id)
        if run.get("status") not in {"completed", "blocked"} or not run.get("report_id"):
            raise ValueError("回测尚未完成或没有可复盘的正式回测报告")
        backtest = self._backtests.get_report(run["report_id"])
        if backtest is None:
            raise ValueError("回测运行引用的报告不存在")
        if backtest.get("run_id") != run_id or backtest.get("snapshot_id") != run.get("snapshot_id"):
            raise ValueError("回测报告与运行快照绑定不一致")

        evidence = self._runs.list_decision_evidence(run_id)
        report_manifest = backtest.get("decision_evidence_manifest")
        actual_manifest = [{
            "evidence_id": item.get("evidence_id"),
            "symbol": item.get("symbol"),
            "timeframe": item.get("timeframe"),
            "bar_timestamp": item.get("bar_timestamp"),
            "payload_hash": item.get("payload_hash"),
        } for item in evidence]
        if report_manifest != actual_manifest:
            raise self._unavailable("原始回测报告决策证据 manifest 与持久化逐 Bar 证据不一致")

        report_fills = backtest.get("fills")
        if not isinstance(report_fills, list):
            raise self._unavailable("原始回测报告缺少逐笔成交明细")
        account_id = run.get("account_id")
        persisted_fills = self._accounts.list_account_fills(account_id, run_id=run_id) if account_id else []
        persisted_orders = self._accounts.list_account_orders(account_id, run_id=run_id) if account_id else []
        if backtest.get("orders") != persisted_orders:
            raise self._unavailable("回测报告委托明细与持久化账户委托账本不一致")

        def fill_projection(item: Mapping[str, Any]) -> dict[str, Any]:
            return {key: item.get(key) for key in (
                "fill_id", "order_id", "symbol", "side", "timestamp",
                "quantity", "price", "fee", "run_id", "snapshot_id",
                "execution_sequence",
            )}

        report_fill_map = {
            str(item.get("fill_id")): fill_projection(item)
            for item in report_fills if isinstance(item, Mapping)
        }
        persisted_fill_map = {
            str(item.get("fill_id")): fill_projection(item) for item in persisted_fills
        }
        if len(report_fill_map) != len(report_fills) or report_fill_map != persisted_fill_map:
            raise self._unavailable("回测报告成交明细与持久化账户成交账本不一致")

        report_orders = backtest.get("orders")
        if not isinstance(report_orders, list):
            raise self._unavailable("原始回测报告缺少委托明细")
        order_sides = {
            str(item.get("order_id")): item.get("side")
            for item in report_orders if isinstance(item, Mapping)
        }
        evidence_fill_map: dict[str, dict[str, Any]] = {}
        for record in evidence:
            payload = record.get("payload") if isinstance(record.get("payload"), Mapping) else {}
            fills = payload.get("fills", [])
            if not isinstance(fills, list):
                raise self._unavailable("逐 Bar 决策证据 fills 必须是列表")
            for item in fills:
                if not isinstance(item, Mapping):
                    raise self._unavailable("逐 Bar 决策证据包含非法成交对象")
                fill_id = str(item.get("fill_id") or "")
                if not fill_id or fill_id in evidence_fill_map:
                    raise self._unavailable("逐 Bar 决策证据成交 fill_id 缺失或重复")
                evidence_fill_map[fill_id] = {
                    "fill_id": fill_id, "order_id": item.get("order_id"),
                    "symbol": record.get("symbol"),
                    "side": order_sides.get(str(item.get("order_id") or "")),
                    "timestamp": item.get("timestamp"), "quantity": item.get("quantity"),
                    "price": item.get("price"), "fee": item.get("fee"),
                    "run_id": run_id, "snapshot_id": run["snapshot_id"],
                    "execution_sequence": None,
                }
        if set(evidence_fill_map) != set(report_fill_map):
            raise self._unavailable("决策证据成交集合与原始回测报告成交集合不一致")
        for fill_id, projected in evidence_fill_map.items():
            expected = report_fill_map[fill_id]
            for key in ("fill_id", "order_id", "symbol", "side", "timestamp", "quantity", "price", "fee"):
                if projected.get(key) != expected.get(key):
                    raise self._unavailable(
                        f"成交 {fill_id} 的决策证据字段 {key} 与回测报告不一致"
                    )

        reconstruction = backtest.get("trade_reconstruction")
        if not isinstance(reconstruction, Mapping):
            raise self._unavailable("原始回测报告缺少 FIFO 交易回合")
        market_bars = []
        for record in evidence:
            payload = record.get("payload") if isinstance(record.get("payload"), Mapping) else {}
            market = payload.get("market_bar")
            if isinstance(market, Mapping) and market.get("complete") is True:
                market_bars.append({
                    "run_id": run_id, "snapshot_id": run["snapshot_id"],
                    "symbol": record.get("symbol"), **dict(market),
                })
        market_manifest = backtest.get("market_bar_manifest", {})
        if not isinstance(market_manifest, Mapping):
            raise self._unavailable("回测报告缺少行情 Bar manifest")
        market_complete = market_manifest.get("complete") is True
        if len(market_bars) != market_manifest.get("bar_count"):
            raise self._unavailable("回测报告行情 manifest 与逐 Bar 决策证据数量不一致")
        if market_manifest.get("expected_bar_count") != len(evidence):
            raise self._unavailable("回测报告预期行情 Bar 数量与逐 Bar 决策证据数量不一致")
        if market_complete and len(market_bars) != len(evidence):
            raise self._unavailable("回测报告声明行情完整，但逐 Bar 决策证据存在缺口")
        try:
            rebuilt = self._rebuild_round_trips(
                persisted_fills, run_id=run_id, snapshot_id=run["snapshot_id"],
                timeframe=str(reconstruction.get("timeframe") or ""),
                market_bars=market_bars if market_complete else (),
                market_bars_complete=market_complete,
                as_of_timestamp=datetime.fromisoformat(
                    str(backtest["window_end"]).replace("Z", "+00:00")
                ),
            )
        except (self._reconstruction_error, KeyError, TypeError, ValueError) as exc:
            raise self._unavailable(
                "无法从当前运行的持久化成交和行情证据重建 FIFO 交易回合"
            ) from exc
        differences = self._compare_reconstructions(reconstruction, rebuilt, limit=200)
        if differences:
            raise NativeReviewConflict({
                "message": "原始回测报告 FIFO 与持久化账户成交/行情重建存在逐笔差异",
                "difference_count_returned": len(differences),
                "truncated": len(differences) >= 200,
                "differences": differences,
            })

        events = []
        for item in self._runs.list_events(run_id):
            payload = item.get("payload") if isinstance(item.get("payload"), Mapping) else {}
            events.append({
                **item, "run_id": run_id, "snapshot_id": run["snapshot_id"],
                "occurred_at": payload.get("bar_timestamp") or item.get("created_at"),
            })
        if account_id:
            events.extend(self._accounts.list_account_events(account_id, run_id=run_id))
        context = self._context_builder.build(
            evidence_records=evidence,
            trade_reconstruction=reconstruction,
            events=events,
            run_id=run_id,
            snapshot_id=run["snapshot_id"],
            strategy_repository=self._strategies,
        )
        report_id = "v2-review-" + hashlib.sha256(
            f"{run_id}:{context.evidence_manifest_hash}".encode("utf-8")
        ).hexdigest()[:24]
        report = self._calculator.calculate(
            context, report_id=report_id,
            generated_at=run.get("finished_at") or datetime.now(timezone.utc).isoformat(),
        )
        return self._reviews.save_report(report)


__all__ = ["NativeBacktestReviewService", "NativeReviewConflict"]
