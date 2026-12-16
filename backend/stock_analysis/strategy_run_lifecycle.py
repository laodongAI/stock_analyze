# -*- coding: utf-8 -*-
"""Fail-closed lifecycle and pinned-universe manifest for four-part paper runs.

This service intentionally does not start a trading loop. It prepares and audits the
immutable run universe, and rejects start until a run-scoped executor is genuinely wired.
"""
from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from . import store, strategy_run_ledger, strategy_combo_adapter

_ALLOWED = {
    "configured": {"prepared", "stopped", "blocked"},
    "prepared": {"blocked", "stopped"},
    "blocked": {"prepared", "stopped"},
    "stopped": set(),
}
_TERMINAL = {"stopped"}


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def ensure_schema() -> None:
    with store.connect() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS strategy_run_lifecycle_event (
          event_id INTEGER PRIMARY KEY AUTOINCREMENT,
          run_id TEXT NOT NULL,
          from_state TEXT,
          to_state TEXT NOT NULL,
          actor TEXT NOT NULL,
          reason TEXT NOT NULL,
          payload_json TEXT NOT NULL DEFAULT '{}',
          created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_run_lifecycle_event
          ON strategy_run_lifecycle_event(run_id,event_id);
        CREATE TABLE IF NOT EXISTS strategy_run_universe (
          run_id TEXT NOT NULL,
          selection_run_id TEXT NOT NULL,
          code TEXT NOT NULL,
          ordinal INTEGER NOT NULL,
          created_at TEXT NOT NULL,
          PRIMARY KEY(run_id,code),
          UNIQUE(run_id,ordinal)
        );
        """)


def _run(run_id: str):
    with store.connect() as conn:
        row = conn.execute(
            """SELECT run_id,combination_id,combination_version,state,selection_run_id,
                      created_at,updated_at
               FROM strategy_run_instance WHERE run_id=?""", (str(run_id),)
        ).fetchone()
    if not row:
        raise KeyError("模拟运行实例不存在")
    return {"run_id": row[0], "combination_id": row[1],
            "combination_version": int(row[2]), "state": row[3],
            "selection_run_id": row[4], "created_at": row[5], "updated_at": row[6]}


def get_run(run_id: str) -> dict[str, Any] | None:
    """Return the persisted V1 run identity for Application-layer readers."""
    try:
        return _run(run_id)
    except KeyError:
        return None


def _transition(run_id: str, target: str, actor: str, reason: str,
                payload: dict[str, Any] | None = None) -> dict[str, Any]:
    if not actor.strip() or not reason.strip():
        raise ValueError("状态变更必须提供操作人和原因")
    ensure_schema()
    now = _now()
    with store.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT state FROM strategy_run_instance WHERE run_id=?",
                           (run_id,)).fetchone()
        if not row:
            raise KeyError("模拟运行实例不存在")
        current = str(row[0])
        if target not in _ALLOWED.get(current, set()):
            raise ValueError(f"不允许的运行状态迁移：{current} -> {target}")
        conn.execute(
            """UPDATE strategy_run_instance SET state=?,updated_at=? WHERE run_id=?""",
            (target, now, run_id),
        )
        conn.execute(
            """INSERT INTO strategy_run_lifecycle_event
               (run_id,from_state,to_state,actor,reason,payload_json,created_at)
               VALUES(?,?,?,?,?,?,?)""",
            (run_id, current, target, actor, reason,
             json.dumps(payload or {}, ensure_ascii=False, sort_keys=True,
                        separators=(",", ":"), allow_nan=False), now),
        )
        conn.commit()
    return get_run(run_id)


def prepare_run(run_id: str, actor: str = "operator") -> dict[str, Any]:
    """Freeze the exact ten selected codes into a run-scoped immutable manifest."""
    run = _run(run_id)
    if run["state"] not in {"configured", "prepared", "blocked"}:
        raise ValueError(f"当前状态{run['state']}不能准备运行")
    if not run["selection_run_id"]:
        raise ValueError("该运行实例没有固定选债快照，禁止准备")
    ensure_schema()
    from . import strategy_repository
    combo = strategy_repository.get_version(run["combination_id"], run["combination_version"])
    if not combo or combo.get("kind") != "combination":
        raise ValueError("运行实例绑定的组合版本不存在，禁止准备")
    definition = combo.get("snapshot", {}).get("definition") or {}
    selection_ref = (definition.get("refs") or {}).get("selection") or {}
    if not selection_ref.get("strategy_id") or not selection_ref.get("version"):
        raise ValueError("组合版本缺少精确选债策略引用，禁止准备")
    with store.connect() as conn:
        snapshot = conn.execute(
            """SELECT combination_id,combination_version,selection_strategy_id,
                      selection_version,selected_count,state,rule_version
               FROM strategy_combo_selection_run WHERE run_id=?""",
            (run["selection_run_id"],),
        ).fetchone()
        if not snapshot:
            raise ValueError("运行实例绑定的选债快照不存在，禁止准备")
        if (str(snapshot[0]) != run["combination_id"]
                or int(snapshot[1]) != run["combination_version"]):
            raise ValueError("选债快照所属组合或组合版本不匹配，禁止准备")
        if (str(snapshot[2]) != str(selection_ref["strategy_id"])
                or int(snapshot[3]) != int(selection_ref["version"])):
            raise ValueError("选债快照策略版本与组合固定引用不一致，禁止准备")
        if int(snapshot[4]) != 10 or str(snapshot[5]) != "ready":
            raise ValueError("选债快照未达到恰好10只且ready状态，禁止准备")
        selection_asset = strategy_repository.get_version(
            str(selection_ref["strategy_id"]), int(selection_ref["version"])
        )
        if (not selection_asset or selection_asset.get("kind") != "selection"
                or selection_asset.get("lifecycle") == "disabled"
                or str(snapshot[6]) != str(selection_asset.get("digest"))):
            raise ValueError("选债快照规则摘要与组合绑定的选债策略版本不一致，禁止准备")
        rows = conn.execute(
            """SELECT code FROM strategy_combo_selection_item
               WHERE run_id=? AND selected=1 ORDER BY rank_order,code""",
            (run["selection_run_id"],),
        ).fetchall()
        codes = [str(r[0]).strip() for r in rows]
        if len(codes) != 10 or len(set(codes)) != 10 or any(not c for c in codes):
            raise ValueError("固定选债快照必须包含恰好10只不同且非空的可转债")
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute(
            "SELECT selection_run_id,COUNT(*) FROM strategy_run_universe WHERE run_id=? GROUP BY selection_run_id",
            (run_id,),
        ).fetchone()
        if existing and (existing[0] != run["selection_run_id"] or int(existing[1]) != 10):
            raise ValueError("运行实例已有不一致的固定标的清单，禁止覆盖")
        if existing:
            existing_codes = [str(row[0]).strip() for row in conn.execute(
                "SELECT code FROM strategy_run_universe WHERE run_id=? ORDER BY ordinal",
                (run_id,),
            ).fetchall()]
            if existing_codes != codes:
                raise ValueError("运行实例已有固定标的清单与当前选债快照不一致，禁止继续")
        if not existing:
            now = _now()
            conn.executemany(
                """INSERT INTO strategy_run_universe(run_id,selection_run_id,code,ordinal,created_at)
                   VALUES(?,?,?,?,?)""",
                [(run_id, run["selection_run_id"], code, i + 1, now)
                 for i, code in enumerate(codes)],
            )
        conn.commit()
    # Initialize the isolated run ledger from the run's immutable initial-cash allocation.
    # Never borrow the mutable legacy paper account balance.
    with store.connect() as conn:
        account = conn.execute(
            "SELECT initial_cash FROM strategy_run_account WHERE run_id=?", (run_id,)
        ).fetchone()
    if not account:
        raise ValueError("运行实例缺少初始资金配置，不能初始化独立账本")
    strategy_run_ledger.initialize_account(run_id, float(account[0]), max_drawdown_pct=8)
    if run["state"] in {"configured", "blocked"}:
        run = _transition(run_id, "prepared", actor, "重新校验并固定10只选债标的清单",
                          {"selection_run_id": run["selection_run_id"], "codes": codes})
    elif run["state"] != "prepared":
        raise ValueError(f"当前状态{run['state']}不能准备运行")
    return get_run(run_id)


def start_run(run_id: str, actor: str = "operator") -> dict[str, Any]:
    """Fail closed: do not claim started while no run-scoped executor exists."""
    run = _run(run_id)
    if run["state"] != "prepared":
        raise ValueError("运行实例必须先完成固定选债池准备")
    manifest = get_universe(run_id)
    if len(manifest) != 10:
        raise ValueError("运行实例固定标的清单不完整，禁止启动")
    try:
        compiled = strategy_combo_adapter.compile_four_part_combination(
            run["combination_id"], run["combination_version"], run["selection_run_id"]
        )
    except ValueError as exc:
        blockers = [str(exc), "组合策略编译未通过，未创建委托"]
        _transition(run_id, "blocked", actor, "启动门禁失败：组合策略编译错误",
                    {"blockers": blockers, "paper_only": True})
        return {"started": False, "execution_connected": False, "state": "blocked",
                "run_id": run_id, "blockers": blockers, "paper_only": True}
    blockers = list(compiled.blockers)
    blockers.append("自动行情订阅、后台调度循环、暂停/恢复与重启恢复尚未完成")
    blockers.append("临停/涨跌停价格边界及撮合时的完整账户风险重评估尚未完成")
    blockers.append("行情源尚未提供交易所实时停复牌状态/交易阶段，当前成交规则会失败关闭")
    if not compiled.execution_ready:
        _transition(run_id, "blocked", actor, "启动门禁失败：组合执行器未就绪",
                    {"blockers": blockers, "paper_only": True})
        return {"started": False, "execution_connected": False, "state": "blocked",
                "run_id": run_id, "blockers": blockers, "paper_only": True}
    # Defensive: current compiler must never reach this branch until the runtime is implemented.
    raise RuntimeError("执行器启动适配尚未实现；拒绝启动")


def stop_run(run_id: str, actor: str = "operator", reason: str = "操作员停止") -> dict[str, Any]:
    run = _run(run_id)
    if run["state"] == "stopped":
        return get_run(run_id)
    return _transition(run_id, "stopped", actor, reason, {"paper_only": True})


def get_universe(run_id: str) -> list[dict[str, Any]]:
    ensure_schema()
    with store.connect() as conn:
        rows = conn.execute(
            """SELECT code,selection_run_id,ordinal,created_at FROM strategy_run_universe
               WHERE run_id=? ORDER BY ordinal""", (str(run_id),)
        ).fetchall()
    return [{"code": r[0], "selection_run_id": r[1],
             "ordinal": int(r[2]), "created_at": r[3]} for r in rows]


def get_run(run_id: str) -> dict[str, Any]:
    run = _run(run_id)
    ensure_schema()
    with store.connect() as conn:
        events = conn.execute(
            """SELECT from_state,to_state,actor,reason,payload_json,created_at
               FROM strategy_run_lifecycle_event WHERE run_id=? ORDER BY event_id""",
            (str(run_id),),
        ).fetchall()
    try:
        strategy_run_ledger.get_account(run_id)
        ledger_ready = True
    except ValueError:
        ledger_ready = False
    return run | {
        "universe": get_universe(run_id),
        "events": [{"from_state": r[0], "to_state": r[1], "actor": r[2],
                    "reason": r[3], "payload": json.loads(r[4] or "{}"),
                    "created_at": r[5]} for r in events],
        "ledger_ready": ledger_ready,
        "execution_connected": False,
        "paper_only": True,
    }
