"""Application use case for strict broker-to-paper FIFO reconciliation."""
from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any


class ExternalReconciliationError(ValueError):
    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.detail = message


class ExternalBrokerRunReconciliationService:
    def __init__(self, *, run_repository: Any, evidence_repository: Any,
                 paper_account_repository: Any, rebuild_round_trips: Any) -> None:
        self._runs = run_repository
        self._evidence = evidence_repository
        self._accounts = paper_account_repository
        self._rebuild = rebuild_round_trips

    @staticmethod
    def _group_fills(items: list[dict[str, Any]], *, external: bool) -> dict[str, dict[str, Any]]:
        groups: dict[str, dict[str, Any]] = {}
        for item in items:
            order_id = item["v2_order_id"] if external else item["order_id"]
            key = f"{order_id}|{item['symbol']}|{item['side']}"
            group = groups.setdefault(key, {
                "v2_order_id": order_id, "symbol": item["symbol"], "side": item["side"],
                "fill_count": 0, "quantity": 0, "gross": 0.0, "fee": 0.0,
            })
            group["fill_count"] += 1
            group["quantity"] += int(item["quantity"])
            group["gross"] += float(item["quantity"]) * float(item["price"])
            group["fee"] += float(item["fee"])
        for group in groups.values():
            group["average_price"] = round(group["gross"] / group["quantity"], 8)
            group["gross"] = round(group["gross"], 8)
            group["fee"] = round(group["fee"], 8)
        return groups

    @staticmethod
    def _group_fifo(result: Mapping[str, Any],
                    fill_orders: Mapping[str, str]) -> dict[str, dict[str, Any]]:
        groups: dict[str, dict[str, Any]] = {}
        for lot in result.get("closed_trade_lots", []):
            entry_order = fill_orders.get(
                str(lot.get("entry_fill_id")), str(lot.get("entry_fill_id")),
            )
            exit_order = fill_orders.get(
                str(lot.get("exit_fill_id")), str(lot.get("exit_fill_id")),
            )
            key = f"{lot.get('symbol') or lot.get('code')}|{entry_order}|{exit_order}"
            group = groups.setdefault(key, {
                "symbol": lot.get("symbol"), "entry_v2_order_id": entry_order,
                "exit_v2_order_id": exit_order, "quantity": 0, "pnl": 0.0,
                "entry_fee": 0.0, "exit_fee": 0.0,
            })
            group["quantity"] += int(lot.get("quantity") or 0)
            for field in ("pnl", "entry_fee", "exit_fee"):
                group[field] += float(lot.get(field) or 0)
        return groups

    @staticmethod
    def _fill_signature(item: Mapping[str, Any]) -> tuple:
        stamp = datetime.fromisoformat(
            str(item.get("timestamp", "")).replace("Z", "+00:00")
        )
        if stamp.tzinfo is None:
            raise ExternalReconciliationError(409, "成交时间缺少时区，不能建立逐笔成交关联")
        return (
            str(item.get("symbol") or ""),
            str(item.get("side") or "").upper(),
            stamp.astimezone(timezone.utc),
            int(item.get("quantity") or 0),
            round(float(item.get("price") or 0), 8),
            round(float(item.get("fee") or 0), 8),
        )

    @classmethod
    def _match_fill_lineage(
        cls, external: list[dict[str, Any]], paper_fills: list[dict[str, Any]],
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Match broker deals to immutable V2 fills only on an exact unique signature."""
        by_order: dict[str, list[dict[str, Any]]] = {}
        for fill in paper_fills:
            by_order.setdefault(str(fill["order_id"]), []).append(fill)
        used_paper_ids: set[str] = set()
        lineage: list[dict[str, Any]] = []
        differences: list[dict[str, Any]] = []
        for broker in external:
            order_id = str(broker["v2_order_id"])
            signature = cls._fill_signature(broker)
            candidates = [
                fill for fill in by_order.get(order_id, [])
                if cls._fill_signature(fill) == signature
                and str(fill["fill_id"]) not in used_paper_ids
            ]
            if len(candidates) == 1:
                paper = candidates[0]
                used_paper_ids.add(str(paper["fill_id"]))
                lineage.append({
                    "status": "matched",
                    "external_deal_id": broker.get("external_deal_id"),
                    "external_order_id": broker.get("external_order_id"),
                    "external_fill_id": broker["fill_id"],
                    "v2_account_id": broker.get("v2_account_id"),
                    "v2_order_id": order_id,
                    "v2_fill_id": paper["fill_id"],
                    "symbol": broker["symbol"], "side": broker["side"],
                    "timestamp": broker["timestamp"],
                    "quantity": int(broker["quantity"]),
                    "price": float(broker["price"]), "fee": float(broker["fee"]),
                })
            else:
                status = "ambiguous" if len(candidates) > 1 else "unmatched"
                lineage.append({
                    "status": status,
                    "external_deal_id": broker.get("external_deal_id"),
                    "external_order_id": broker.get("external_order_id"),
                    "external_fill_id": broker["fill_id"],
                    "v2_account_id": broker.get("v2_account_id"),
                    "v2_order_id": order_id, "v2_fill_id": None,
                    "symbol": broker["symbol"], "side": broker["side"],
                    "timestamp": broker["timestamp"],
                    "quantity": int(broker["quantity"]),
                    "price": float(broker["price"]), "fee": float(broker["fee"]),
                })
                differences.append({
                    "scope": "fill_lineage",
                    "identity": str(broker.get("external_deal_id")),
                    "field": "v2_fill_id",
                    "paper": "ambiguous" if candidates else "missing_or_not_exact",
                    "broker": broker["fill_id"],
                })
        for paper in paper_fills:
            if str(paper["fill_id"]) not in used_paper_ids:
                differences.append({
                    "scope": "fill_lineage",
                    "identity": str(paper["fill_id"]),
                    "field": "external_deal_id",
                    "paper": paper["fill_id"],
                    "broker": "missing_or_not_exact",
                })
        return lineage, differences

    def reconcile(self, run_id: str, external_account_id: str) -> dict[str, Any]:
        run = self._runs.get_run(run_id)
        if run.get("status") not in {"completed", "blocked"} or not run.get("account_id"):
            raise ExternalReconciliationError(409, "运行实例尚无可复盘的持久化账户账本")
        external = self._evidence.list_fills(run_id=run_id, source="eastmoney")
        external = [
            item for item in external
            if item["external_account_id"] == external_account_id
        ]
        if not external:
            raise ExternalReconciliationError(404, "该运行实例没有已导入的东方财富成交证据")
        blocked = [item for item in external if not item["accounting_eligible"]]
        if blocked:
            return {
                "ok": True, "status": "blocked", "run_id": run_id,
                "snapshot_id": run.get("snapshot_id"), "blocked_count": len(blocked),
                "blockers": [{
                    "external_deal_id": item["external_deal_id"],
                    "blockers": item["blockers"],
                } for item in blocked],
                "message": "存在未完成委托映射或费用核验的券商成交；不生成 FIFO 一致性结论",
            }
        if any(item["snapshot_id"] != run.get("snapshot_id") for item in external):
            raise ExternalReconciliationError(409, "外部成交映射的选债快照与运行实例不一致")
        timeframes = {item["payload"].get("timeframe") for item in external}
        if len(timeframes) != 1 or not next(iter(timeframes)):
            raise ExternalReconciliationError(409, "外部成交映射周期缺失或不一致")
        timeframe = str(next(iter(timeframes)))
        account_id = run["account_id"]
        paper_fills = self._accounts.list_account_fills(account_id, run_id=run_id)
        paper_orders = self._accounts.list_account_orders(account_id, run_id=run_id)
        order_map = {item["order_id"]: item for item in paper_orders}
        external_for_fifo = []
        external_order_by_fill: dict[str, str] = {}
        seen_times: set[tuple[str, str]] = set()
        for item in external:
            if item["v2_account_id"] != account_id:
                raise ExternalReconciliationError(409, "券商成交映射到账户与当前运行实例不一致")
            mapped_order = order_map.get(item["v2_order_id"])
            if (
                mapped_order is None
                or mapped_order.get("snapshot_id") != run.get("snapshot_id")
                or mapped_order.get("symbol") != item["symbol"]
                or mapped_order.get("side") != item["side"]
            ):
                raise ExternalReconciliationError(
                    409, "券商成交映射的 V2 委托与代码/方向/快照不一致",
                )
            tie = (item["symbol"], item["timestamp"])
            if tie in seen_times:
                raise ExternalReconciliationError(
                    409, "同一代码存在相同秒级成交时间，券商记录缺少可靠执行顺序，拒绝猜测 FIFO",
                )
            seen_times.add(tie)
            external_order_by_fill[item["fill_id"]] = item["v2_order_id"]
            external_for_fifo.append({
                "fill_id": item["fill_id"], "order_id": item["v2_order_id"],
                "run_id": run_id, "snapshot_id": run["snapshot_id"],
                "symbol": item["symbol"], "side": item["side"],
                "timestamp": item["timestamp"], "quantity": item["quantity"],
                "price": item["price"], "fee": item["fee"],
                "external_order_id": item.get("external_order_id"),
                "external_deal_id": item.get("external_deal_id"),
                "v2_order_id": item["v2_order_id"],
                "v2_account_id": item["v2_account_id"],
                "strategy_version": item.get("strategy_version"),
            })
        for item in paper_fills:
            item["run_id"] = run_id
            item["snapshot_id"] = run["snapshot_id"]
            item["v2_order_id"] = item["order_id"]
            item["v2_account_id"] = account_id
            mapped_order = order_map.get(item["order_id"], {})
            item["strategy_version"] = mapped_order.get("strategy_version")
        fill_lineage, lineage_differences = self._match_fill_lineage(external, paper_fills)
        paper_fifo = self._rebuild(
            paper_fills, run_id=run_id, snapshot_id=run["snapshot_id"], timeframe=timeframe,
        )
        external_fifo = self._rebuild(
            external_for_fifo, run_id=run_id, snapshot_id=run["snapshot_id"], timeframe=timeframe,
        )

        paper_fill_by_id = {str(item["fill_id"]): item for item in paper_fills}
        broker_fill_by_id = {str(item["fill_id"]): item for item in external_for_fifo}

        def attach_paper_lineage(lot: dict[str, Any], prefix: str, fill_key: str) -> None:
            fill = paper_fill_by_id.get(str(lot.get(fill_key) or ""))
            if fill is None:
                raise ExternalReconciliationError(409, "V2 FIFO lot lost immutable paper fill lineage")
            lot[f"{prefix}_v2_fill_id"] = fill["fill_id"]
            lot[f"{prefix}_v2_order_id"] = fill["order_id"]
            lot[f"{prefix}_v2_account_id"] = account_id
            lot[f"{prefix}_strategy_version"] = order_map.get(
                fill["order_id"], {},
            ).get("strategy_version")

        def attach_broker_lineage(lot: dict[str, Any], prefix: str, fill_key: str) -> None:
            fill = broker_fill_by_id.get(str(lot.get(fill_key) or ""))
            if fill is None:
                raise ExternalReconciliationError(409, "券商 FIFO lot 丢失原始成交证据关联")
            for suffix, field in (
                ("external_fill_id", "fill_id"),
                ("external_deal_id", "external_deal_id"),
                ("external_order_id", "external_order_id"),
                ("v2_order_id", "v2_order_id"),
                ("v2_account_id", "v2_account_id"),
                ("strategy_version", "strategy_version"),
            ):
                lot[f"{prefix}_{suffix}"] = fill.get(field)

        for trade in paper_fifo.get("closed_trade_lots", []):
            attach_paper_lineage(trade, "entry", "entry_fill_id")
            attach_paper_lineage(trade, "exit", "exit_fill_id")
        for lot in paper_fifo.get("open_lots", []):
            attach_paper_lineage(lot, "entry", "entry_fill_id")
        for trade in external_fifo.get("closed_trade_lots", []):
            attach_broker_lineage(trade, "entry", "entry_fill_id")
            attach_broker_lineage(trade, "exit", "exit_fill_id")
        for lot in external_fifo.get("open_lots", []):
            attach_broker_lineage(lot, "entry", "entry_fill_id")

        paper_groups = self._group_fills(paper_fills, external=False)
        broker_groups = self._group_fills(external, external=True)
        differences = list(lineage_differences)
        for key in sorted(set(paper_groups) | set(broker_groups)):
            left, right = paper_groups.get(key), broker_groups.get(key)
            if left is None or right is None:
                differences.append({
                    "scope": "order_fill_group", "identity": key, "field": "record_presence",
                    "paper": "present" if left else "missing",
                    "broker": "present" if right else "missing",
                })
                continue
            for field in ("fill_count", "quantity", "average_price", "fee"):
                if left[field] != right[field]:
                    differences.append({
                        "scope": "order_fill_group", "identity": key, "field": field,
                        "paper": left[field], "broker": right[field],
                    })

        paper_by_fill = {item["fill_id"]: item["order_id"] for item in paper_fills}
        paper_lots = self._group_fifo(paper_fifo, paper_by_fill)
        broker_lots = self._group_fifo(external_fifo, external_order_by_fill)
        for key in sorted(set(paper_lots) | set(broker_lots)):
            left, right = paper_lots.get(key), broker_lots.get(key)
            if left is None or right is None:
                differences.append({
                    "scope": "fifo_lot_group", "identity": key, "field": "record_presence",
                    "paper": "present" if left else "missing",
                    "broker": "present" if right else "missing",
                })
                continue
            for field in ("quantity", "pnl", "entry_fee", "exit_fee"):
                if round(float(left[field]), 8) != round(float(right[field]), 8):
                    differences.append({
                        "scope": "fifo_lot_group", "identity": key, "field": field,
                        "paper": left[field], "broker": right[field],
                    })
        return {
            "ok": True, "status": "matched" if not differences else "variance",
            "run_id": run_id, "snapshot_id": run["snapshot_id"],
            "external_account_id": external_account_id, "timeframe": timeframe,
            "external_fill_count": len(external), "paper_fill_count": len(paper_fills),
            "fill_lineage_count": len(fill_lineage),
            "fill_lineage_matched": sum(item["status"] == "matched" for item in fill_lineage),
            "fill_lineage": fill_lineage,
            "external_fifo": external_fifo, "paper_fifo": paper_fifo,
            "difference_count": len(differences), "differences": differences,
            "limitations": [
                "券商成交保存在独立证据表，绝不写入 paper_fills",
                "按精确 V2 委托映射比较，不使用代码/时间相近匹配",
                "同代码同秒成交因缺乏可靠执行序列而拒绝 FIFO 猜测",
                "MFE/MAE 仍需同一运行实例完整的点时行情 Bar",
            ],
        }


__all__ = ["ExternalBrokerRunReconciliationService", "ExternalReconciliationError"]
