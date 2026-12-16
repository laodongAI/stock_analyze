# -*- coding: utf-8 -*-
"""Resolve and freeze the exact V1 four-part run context for broker evidence."""
from __future__ import annotations

import hashlib
import json
import math
from typing import Any, Callable, Mapping


class StrategyRunContextError(ValueError):
    """A V1 run cannot be safely bound to external broker evidence."""


_REQUIRED_KINDS = ("selection", "buy", "sell", "risk")


def _as_int(value: Any, label: str) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError, OverflowError) as exc:
        raise StrategyRunContextError(f"{label} is invalid") from exc


def _canonical_digest(payload: Mapping[str, Any]) -> str:
    encoded = json.dumps(
        payload, ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


class StrategyRunContextResolver:
    """Application use case; repositories/readers are injected, never hidden globals.

    Readers:
      run_reader(run_id) -> run identity mapping
      strategy_reader(strategy_id, version) -> immutable strategy version mapping
      selection_reader(selection_run_id) -> {header: mapping, items: sequence}
      order_reader(run_id, order_id) -> internal run-ledger order mapping
    """

    def __init__(
        self, *, run_reader: Callable[[str], Mapping[str, Any] | None],
        strategy_reader: Callable[[str, int], Mapping[str, Any] | None],
        selection_reader: Callable[[str], Mapping[str, Any] | None],
        order_reader: Callable[[str, str], Mapping[str, Any] | None],
    ) -> None:
        self._run_reader = run_reader
        self._strategy_reader = strategy_reader
        self._selection_reader = selection_reader
        self._order_reader = order_reader

    def resolve(self, *, run_id: str, internal_order_id: str | None = None) -> dict[str, Any]:
        run_key, order_key = str(run_id or "").strip(), str(internal_order_id or "").strip()
        if not run_key:
            raise StrategyRunContextError("run_id is required")
        run = self._run_reader(run_key)
        if not isinstance(run, Mapping) or str(run.get("run_id") or "") != run_key:
            raise StrategyRunContextError("V1 strategy run does not exist")
        combination_id = str(run.get("combination_id") or "").strip()
        try:
            combination_version = int(run.get("combination_version") or 0)
        except (TypeError, ValueError) as exc:
            raise StrategyRunContextError("V1 combination version is invalid") from exc
        selection_run_id = str(run.get("selection_run_id") or "").strip()
        if not combination_id or combination_version < 1 or not selection_run_id:
            raise StrategyRunContextError("V1 run is missing pinned combination or selection snapshot")

        combination = self._strategy_reader(combination_id, combination_version)
        if (not isinstance(combination, Mapping) or combination.get("kind") != "combination"
                or _as_int(combination.get("version"), "combination version") != combination_version
                or str(combination.get("strategy_id") or "") != combination_id):
            raise StrategyRunContextError("pinned V1 combination version is missing or inconsistent")
        snapshot = combination.get("snapshot")
        if not isinstance(snapshot, Mapping):
            raise StrategyRunContextError("pinned V1 combination snapshot is malformed")
        definition = snapshot.get("definition")
        if not isinstance(definition, Mapping):
            raise StrategyRunContextError("pinned V1 combination definition is malformed")
        refs = definition.get("refs")
        if not isinstance(refs, Mapping) or set(refs) != set(_REQUIRED_KINDS):
            raise StrategyRunContextError("combination must pin exactly selection/buy/sell/risk refs")

        resolved_refs: dict[str, dict[str, Any]] = {}
        for kind in _REQUIRED_KINDS:
            ref = refs.get(kind)
            if not isinstance(ref, Mapping):
                raise StrategyRunContextError(f"{kind} strategy reference is malformed")
            strategy_id = str(ref.get("strategy_id") or "").strip()
            try:
                version = int(ref.get("version") or 0)
            except (TypeError, ValueError) as exc:
                raise StrategyRunContextError(f"{kind} strategy version is invalid") from exc
            if not strategy_id or version < 1:
                raise StrategyRunContextError(f"{kind} strategy reference is incomplete")
            asset = self._strategy_reader(strategy_id, version)
            if (not isinstance(asset, Mapping) or asset.get("kind") != kind
                    or str(asset.get("strategy_id") or "") != strategy_id
                    or _as_int(asset.get("version"), f"{kind} strategy version") != version
                    or asset.get("lifecycle") == "disabled"):
                raise StrategyRunContextError(f"{kind} strategy version is missing, disabled or mismatched")
            resolved_refs[kind] = {
                "strategy_id": strategy_id, "version": version,
                "digest": str(asset.get("digest") or ""),
            }
            if not resolved_refs[kind]["digest"]:
                raise StrategyRunContextError(f"{kind} strategy version has no immutable digest")

        selection = self._selection_reader(selection_run_id)
        if not isinstance(selection, Mapping) or not isinstance(selection.get("header"), Mapping):
            raise StrategyRunContextError("pinned V1 selection snapshot is missing")
        header = selection["header"]
        expected_selection = resolved_refs["selection"]
        if (str(header.get("run_id") or "") != selection_run_id
                or str(header.get("combination_id") or "") != combination_id
                or _as_int(header.get("combination_version"), "selection combination version") != combination_version
                or str(header.get("selection_strategy_id") or "") != expected_selection["strategy_id"]
                or _as_int(header.get("selection_version"), "selection strategy version") != expected_selection["version"]
                or str(header.get("rule_version") or "") != expected_selection["digest"]
                or str(header.get("state") or "") != "ready"
                or _as_int(header.get("selected_count"), "selection selected_count") != 10):
            raise StrategyRunContextError("selection snapshot does not match pinned combination/selection version")
        items = selection.get("items")
        if not isinstance(items, (list, tuple)):
            raise StrategyRunContextError("selection snapshot items are unavailable")
        normalized_items = []
        for item in items:
            if not isinstance(item, Mapping) or item.get("selected") not in (1, True, "1"):
                continue
            code = str(item.get("code") or "").strip()
            if len(code) != 6 or not code.isdigit():
                raise StrategyRunContextError("selection snapshot contains an invalid six-digit bond code")
            rank = _as_int(item.get("rank_order"), "selection item rank")
            score = item.get("score")
            try:
                score_value = float(score) if score is not None else None
            except (TypeError, ValueError, OverflowError) as exc:
                raise StrategyRunContextError("selection snapshot score is invalid") from exc
            if score_value is not None and not math.isfinite(score_value):
                raise StrategyRunContextError("selection snapshot contains a non-finite score")
            normalized_items.append({
                "code": code,
                "rank": rank,
                "score": score_value,
                "reason": item.get("reason"),
            })
        if len(normalized_items) != 10 or len({item["code"] for item in normalized_items}) != 10:
            raise StrategyRunContextError("pinned selection snapshot must contain exactly ten unique selected codes")
        if sorted(item["rank"] for item in normalized_items) != list(range(1, 11)):
            raise StrategyRunContextError("pinned selection snapshot ranks must be exactly 1 through 10")
        normalized_items.sort(key=lambda item: (item["rank"], item["code"]))

        internal_order = None
        if order_key:
            order = self._order_reader(run_key, order_key)
            if not order or str(order.get("run_id") or "") != run_key or str(order.get("order_id") or "") != order_key:
                raise StrategyRunContextError("internal order does not belong to the requested V1 run")
            code = str(order.get("code") or "").strip()
            side = str(order.get("side") or "").upper()
            quantity = _as_int(order.get("quantity"), "internal order quantity")
            if code not in {item["code"] for item in normalized_items}:
                raise StrategyRunContextError("internal order code is outside the pinned ten-bond universe")
            filled_quantity = _as_int(order.get("filled"), "internal order filled quantity")
            if side not in {"BUY", "SELL"} or quantity <= 0 or not 0 <= filled_quantity <= quantity:
                raise StrategyRunContextError("internal order side/quantity/fill state is invalid")
            internal_order = {
                "order_id": order_key, "code": code, "side": side,
                "quantity": quantity, "filled_quantity": filled_quantity,
                "status": str(order.get("status") or ""),
                "signal_at": str(order.get("signal_at") or ""),
            }

        run_context = {
            "schema_version": 1,
            "run": {
                "run_id": run_key, "state": str(run.get("state") or ""),
                "combination_id": combination_id,
                "combination_version": combination_version,
                "combination_digest": str(combination.get("digest") or ""),
                "selection_run_id": selection_run_id,
            },
            "strategy_refs": resolved_refs,
            "selection_snapshot": {
                "run_id": selection_run_id,
                "rule_digest": expected_selection["digest"],
                "selected_count": 10,
                "items": normalized_items,
            },
        }
        if not run_context["run"]["combination_digest"]:
            raise StrategyRunContextError("combination version has no immutable digest")
        context_digest = _canonical_digest(run_context)
        if internal_order is None:
            return {**run_context, "context_digest": context_digest}
        order_context_digest = _canonical_digest({
            "context_digest": context_digest, "internal_order": internal_order,
        })
        return {
            **run_context, "context_digest": context_digest,
            "internal_order": internal_order,
            "order_context_digest": order_context_digest,
        }

    def resolve_run(self, *, run_id: str) -> dict[str, Any]:
        """Resolve the stable run-level context without requiring an order/fill."""
        return self.resolve(run_id=run_id)


__all__ = ["StrategyRunContextError", "StrategyRunContextResolver"]



def build_v1_strategy_run_context_resolver() -> StrategyRunContextResolver:
    """Compose the V1 resolver against the existing V1 SQLite read models."""
    from stock_analysis import strategy_repository, strategy_run_lifecycle, strategy_selection, store

    def read_selection(selection_run_id: str):
        strategy_selection.ensure_schema()
        with store.connect() as db:
            header = db.execute(
                """SELECT run_id,combination_id,combination_version,
                          selection_strategy_id,selection_version,rule_version,
                          selected_count,state
                   FROM strategy_combo_selection_run WHERE run_id=?""",
                (selection_run_id,),
            ).fetchone()
            if header is None:
                return None
            rows = db.execute(
                """SELECT code,rank_order,selected,score,reasons_json
                   FROM strategy_combo_selection_item
                   WHERE run_id=? ORDER BY rank_order,code""",
                (selection_run_id,),
            ).fetchall()
        import json
        return {
            "header": dict(zip(
                ("run_id","combination_id","combination_version",
                 "selection_strategy_id","selection_version","rule_version",
                 "selected_count","state"), header,
            )),
            "items": [{
                "code": row[0], "rank_order": row[1], "selected": row[2],
                "score": row[3], "reason": json.loads(row[4] or "[]"),
            } for row in rows],
        }

    def read_order(run_id: str, order_id: str):
        with store.connect() as db:
            row = db.execute(
                """SELECT run_id,order_id,code,side,status,quantity,filled
                   FROM strategy_run_ledger_order WHERE run_id=? AND order_id=?""",
                (run_id, order_id),
            ).fetchone()
        if row is None:
            return None
        return {
            "run_id": row[0], "order_id": row[1], "code": row[2],
            "side": row[3], "status": row[4], "quantity": int(row[5]),
            "filled": int(row[6]),
        }

    return StrategyRunContextResolver(
        run_reader=strategy_run_lifecycle.get_run,
        strategy_reader=strategy_repository.get_version,
        selection_reader=read_selection,
        order_reader=read_order,
    )


class V1ExternalBrokerMappingService:
    """Validate and freeze the full V1 strategy context before creating a broker mapping."""

    def __init__(self, *, context_resolver: StrategyRunContextResolver, repository: Any):
        self._contexts = context_resolver
        self._repository = repository

    def create_mapping(self, mapping: Mapping[str, Any]) -> dict[str, Any]:
        context = self._contexts.resolve(
            run_id=str(mapping.get("run_id") or ""),
            internal_order_id=str(mapping.get("internal_order_id") or ""),
        )
        return self._repository.create_order_mapping({
            **dict(mapping),
            "run_context": context,
        })


__all__ = [
    "StrategyRunContextError", "StrategyRunContextResolver",
    "V1ExternalBrokerMappingService", "build_v1_strategy_run_context_resolver",
]
