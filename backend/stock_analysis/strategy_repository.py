# -*- coding: utf-8 -*-
"""SQLite persistence for typed strategy definitions and immutable versions.

Legacy StrategySpec and fusion_strategy_version remain untouched. This repository
stores only definitions created through the new domain contract.
"""
from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any, Mapping

from . import store
from .strategy_domain import (StrategyCombination, StrategyKind, StrategyLifecycle,
                              StrategyVersion)

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_ALLOWED_TRANSITIONS = {
    StrategyLifecycle.DRAFT: {StrategyLifecycle.RESEARCH, StrategyLifecycle.DISABLED},
    StrategyLifecycle.RESEARCH: {StrategyLifecycle.BACKTEST_VALIDATED, StrategyLifecycle.DISABLED},
    StrategyLifecycle.BACKTEST_VALIDATED: {StrategyLifecycle.PAPER_VALIDATING, StrategyLifecycle.DISABLED},
    StrategyLifecycle.PAPER_VALIDATING: {StrategyLifecycle.PENDING_APPROVAL, StrategyLifecycle.RESEARCH, StrategyLifecycle.DISABLED},
    StrategyLifecycle.PENDING_APPROVAL: {StrategyLifecycle.APPROVED, StrategyLifecycle.RESEARCH, StrategyLifecycle.DISABLED},
    StrategyLifecycle.APPROVED: {StrategyLifecycle.DISABLED},
    StrategyLifecycle.DISABLED: {StrategyLifecycle.RESEARCH},
}


def _connection():
    return store.connect()


def ensure_schema() -> None:
    conn = _connection()
    conn.execute("""
        CREATE TABLE IF NOT EXISTS strategy_definition (
            strategy_id TEXT PRIMARY KEY,
            kind TEXT NOT NULL,
            name TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS strategy_definition_version (
            strategy_id TEXT NOT NULL,
            version INTEGER NOT NULL,
            kind TEXT NOT NULL,
            lifecycle TEXT NOT NULL,
            snapshot_json TEXT NOT NULL,
            digest TEXT NOT NULL,
            created_at TEXT NOT NULL,
            PRIMARY KEY(strategy_id, version),
            FOREIGN KEY(strategy_id) REFERENCES strategy_definition(strategy_id)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS strategy_lifecycle_event (
            event_id INTEGER PRIMARY KEY AUTOINCREMENT,
            strategy_id TEXT NOT NULL,
            version INTEGER NOT NULL,
            from_status TEXT,
            to_status TEXT NOT NULL,
            actor TEXT NOT NULL,
            reason TEXT NOT NULL,
            evidence_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY(strategy_id, version)
              REFERENCES strategy_definition_version(strategy_id, version)
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_strategy_version_created ON strategy_definition_version(created_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_strategy_lifecycle_strategy ON strategy_lifecycle_event(strategy_id, version, event_id)")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS strategy_validation_evidence (
            evidence_id TEXT PRIMARY KEY,
            strategy_id TEXT NOT NULL,
            version INTEGER NOT NULL,
            evidence_kind TEXT NOT NULL,
            source_type TEXT NOT NULL,
            source_id TEXT NOT NULL,
            content_digest TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'valid',
            created_at TEXT NOT NULL,
            report_json TEXT NOT NULL DEFAULT '{}',
            FOREIGN KEY(strategy_id, version)
              REFERENCES strategy_definition_version(strategy_id, version)
        )
    """)
    evidence_columns = {item[1] for item in conn.execute("PRAGMA table_info(strategy_validation_evidence)")}
    if "report_json" not in evidence_columns:
        conn.execute("ALTER TABLE strategy_validation_evidence ADD COLUMN report_json TEXT NOT NULL DEFAULT '{}'")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_strategy_evidence_scope ON strategy_validation_evidence(strategy_id,version,evidence_kind,status)")



def _validate_id(strategy_id: str) -> str:
    value = str(strategy_id or "").strip()
    if not _ID_RE.fullmatch(value):
        raise ValueError("strategy_id格式非法")
    return value


def _decode(row) -> dict[str, Any]:
    payload = json.loads(row[4])
    return {
        "strategy_id": row[0], "version": row[1], "kind": row[2],
        "lifecycle": row[3], "snapshot": payload, "digest": row[5],
        "created_at": row[6],
    }


def _validate_combination_references(conn, definition: Mapping[str, Any]) -> None:
    """组合必须固定引用存在且类型正确的选股/交易策略版本。"""
    selection_id = _validate_id(definition.get("selection_strategy_id", ""))
    four_part = any(key in definition for key in (
        "buy_strategy_id", "sell_strategy_id", "risk_strategy_id"
    ))
    try:
        selection_version = int(definition.get("selection_version"))
        if not four_part:
            trading_id = _validate_id(definition.get("trading_strategy_id", ""))
            trading_version = int(definition.get("trading_version"))
    except (TypeError, ValueError) as exc:
        raise ValueError("组合必须指定选债及对应交易策略的精确版本") from exc
    if selection_version < 1 or (not four_part and trading_version < 1):
        raise ValueError("组合引用版本必须大于0")
    if four_part:
        refs = [
            (selection_id, selection_version, StrategyKind.SELECTION.value, "选债"),
        ]
        for key, version_key, expected_kind, label in (
            ("buy_strategy_id", "buy_version", StrategyKind.BUY.value, "买入"),
            ("sell_strategy_id", "sell_version", StrategyKind.SELL.value, "卖出"),
            ("risk_strategy_id", "risk_version", StrategyKind.RISK.value, "风控"),
        ):
            refs.append((_validate_id(definition.get(key, "")),
                         int(definition.get(version_key) or 0), expected_kind, label))
    else:
        refs = [
            (selection_id, selection_version, StrategyKind.SELECTION.value, "选股"),
            (trading_id, trading_version, StrategyKind.TRADING.value, "交易"),
        ]
    for strategy_id, version, expected_kind, label in refs:
        row = conn.execute(
            "SELECT kind FROM strategy_definition_version WHERE strategy_id=? AND version=?",
            (strategy_id, version),
        ).fetchone()
        if row is None:
            raise ValueError(f"组合引用的{label}策略版本不存在：{strategy_id}@{version}")
        if row[0] != expected_kind:
            raise ValueError(f"组合引用的{label}策略类型错误：期望{expected_kind}，实际{row[0]}")


def create_combination_version(combination: StrategyCombination, version: int,
                               lifecycle: StrategyLifecycle = StrategyLifecycle.DRAFT,
                               parent_version: int | None = None,
                               actor: str = "system", reason: str = "组合版本创建") -> dict[str, Any]:
    """将组合转成不可变快照，并在持久化事务中校验精确引用版本。"""
    definition = {
        "selection_strategy_id": combination.selection_strategy_id,
        "selection_version": int(combination.selection_version),
        "trading_strategy_id": combination.trading_strategy_id,
        "trading_version": int(combination.trading_version),
        "execution": dict(combination.execution),
        "account": dict(combination.account),
    }
    strategy_version = StrategyVersion(
        strategy_id=combination.strategy_id,
        version=int(version),
        kind=StrategyKind.COMBINATION,
        lifecycle=lifecycle,
        definition=definition,
        parent_version=parent_version,
    )
    return create_version(strategy_version, combination.name, combination.description,
                          actor=actor, reason=reason)


def create_version(version: StrategyVersion, name: str, description: str = "",
                   actor: str = "system", reason: str = "created") -> dict[str, Any]:
    """Create definition or append a new immutable version (never overwrite)."""
    ensure_schema()
    strategy_id = _validate_id(version.strategy_id)
    if not str(name).strip():
        raise ValueError("策略名称不能为空")
    if not str(actor).strip():
        raise ValueError("actor不能为空")
    snapshot = version.snapshot()
    encoded = json.dumps(snapshot, ensure_ascii=False, sort_keys=True,
                          separators=(",", ":"), allow_nan=False)
    now = datetime.now().isoformat(timespec="seconds")
    conn = _connection()
    conn.execute("BEGIN IMMEDIATE")
    try:
        existing = conn.execute(
            "SELECT kind FROM strategy_definition WHERE strategy_id=?", (strategy_id,)
        ).fetchone()
        if existing and existing[0] != version.kind.value:
            raise ValueError("同一strategy_id不能改变策略类型")
        latest = conn.execute(
            "SELECT COALESCE(MAX(version),0) FROM strategy_definition_version WHERE strategy_id=?",
            (strategy_id,),
        ).fetchone()[0]
        if version.version != int(latest) + 1:
            raise ValueError(f"版本号冲突：期望{int(latest) + 1}，收到{version.version}")
        if version.parent_version is not None and version.parent_version != int(latest):
            raise ValueError("parent_version必须指向当前最新版本")
        if version.kind is StrategyKind.COMBINATION:
            _validate_combination_references(conn, version.definition)
        if not existing:
            conn.execute(
                "INSERT INTO strategy_definition(strategy_id,kind,name,description,created_at,updated_at) VALUES(?,?,?,?,?,?)",
                (strategy_id, version.kind.value, str(name).strip(), str(description).strip(), now, now),
            )
        else:
            conn.execute(
                "UPDATE strategy_definition SET name=?,description=?,updated_at=? WHERE strategy_id=?",
                (str(name).strip(), str(description).strip(), now, strategy_id),
            )
        conn.execute(
            """INSERT INTO strategy_definition_version
               (strategy_id,version,kind,lifecycle,snapshot_json,digest,created_at)
               VALUES(?,?,?,?,?,?,?)""",
            (strategy_id, version.version, version.kind.value, version.lifecycle.value,
             encoded, version.digest, now),
        )
        conn.execute(
            """INSERT INTO strategy_lifecycle_event
               (strategy_id,version,from_status,to_status,actor,reason,evidence_json,created_at)
               VALUES(?,?,NULL,?,?,?,?,?)""",
            (strategy_id, version.version, version.lifecycle.value, str(actor).strip(),
             str(reason), "{}", now),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return get_version(strategy_id, version.version)



def create_selection_and_combination_version_atomic(
    selection_version: StrategyVersion, selection_name: str, selection_description: str,
    combination_id: str, combination_name: str, combination_description: str,
    refs: Mapping[str, Mapping[str, Any]], account: Mapping[str, Any],
    execution: Mapping[str, Any] | None, expected_selection_parent: int,
    expected_combination_parent: int, actor: str = "operator",
    reason: str = "更新组合选债策略",
) -> dict[str, Any]:
    """Create a selection version and its binding combination version in one SQLite transaction."""
    ensure_schema()
    if selection_version.kind is not StrategyKind.SELECTION:
        raise ValueError("原子保存只允许创建selection策略版本")
    selection_id = _validate_id(selection_version.strategy_id)
    combination_id = _validate_id(combination_id)
    if not str(selection_name).strip() or not str(combination_name).strip():
        raise ValueError("策略名称不能为空")
    if not str(actor).strip() or not str(reason).strip():
        raise ValueError("actor和reason不能为空")
    if not isinstance(refs, Mapping):
        raise ValueError("组合策略引用格式错误")
    normalized: dict[str, dict[str, Any]] = {}
    for kind in ("selection", "buy", "sell", "risk"):
        item = refs.get(kind)
        if not isinstance(item, Mapping):
            raise ValueError(f"组合缺少{kind}策略引用")
        normalized_id = _validate_id(item.get("strategy_id", ""))
        try:
            normalized_version = int(item.get("version"))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{kind}策略必须指定明确版本") from exc
        if normalized_version < 1:
            raise ValueError(f"{kind}策略版本必须大于0")
        normalized[kind] = {"strategy_id": normalized_id, "version": normalized_version}
    if normalized["selection"]["strategy_id"] != selection_id:
        raise ValueError("组合选债引用必须与本次创建的选债策略ID一致")
    cash = float(account.get("initial_cash", 100000))
    single = float(account.get("max_single_position_pct", 15))
    exposure = float(account.get("max_total_exposure_pct", 60))
    trade_loss = float(account.get("max_trade_loss_pct", 2))
    drawdown = float(account.get("max_drawdown_pct", 8))
    if not 1000 <= cash <= 100_000_000:
        raise ValueError("初始资金必须在1000到1亿元之间")
    if not 0 < single <= 100 or not 0 < exposure <= 100:
        raise ValueError("仓位比例必须在0到100之间")
    if not 0 < trade_loss <= 2:
        raise ValueError("单笔风险上限必须大于0且不超过2%")
    if not 0 < drawdown <= 30:
        raise ValueError("组合回撤上限必须在0到30%之间")
    definition = {
        "selection_strategy_id": normalized["selection"]["strategy_id"],
        "selection_version": normalized["selection"]["version"],
        "buy_strategy_id": normalized["buy"]["strategy_id"],
        "buy_version": normalized["buy"]["version"],
        "sell_strategy_id": normalized["sell"]["strategy_id"],
        "sell_version": normalized["sell"]["version"],
        "risk_strategy_id": normalized["risk"]["strategy_id"],
        "risk_version": normalized["risk"]["version"],
        "refs": normalized,
        "account": {"initial_cash": cash, "max_single_position_pct": single,
                    "max_total_exposure_pct": exposure, "max_trade_loss_pct": trade_loss,
                    "max_drawdown_pct": drawdown},
        "execution": dict(execution or {}),
    }
    combo_latest = int(expected_combination_parent)
    if combo_latest < 1:
        raise ValueError("组合父版本必须大于0")
    combo_version = StrategyVersion(
        strategy_id=combination_id, version=combo_latest + 1,
        kind=StrategyKind.COMBINATION, lifecycle=StrategyLifecycle.DRAFT,
        definition=definition, parameters={}, parent_version=combo_latest,
    )
    now = datetime.now().isoformat(timespec="seconds")
    conn = _connection()
    conn.execute("BEGIN IMMEDIATE")
    try:
        combo_row = conn.execute(
            "SELECT kind FROM strategy_definition WHERE strategy_id=?", (combination_id,)
        ).fetchone()
        if not combo_row or combo_row[0] != StrategyKind.COMBINATION.value:
            raise ValueError("组合不存在或类型错误")
        combo_current = int(conn.execute(
            "SELECT COALESCE(MAX(version),0) FROM strategy_definition_version WHERE strategy_id=?",
            (combination_id,),
        ).fetchone()[0])
        if combo_current != combo_latest:
            raise ValueError(f"组合版本已变化：期望父版本{combo_latest}，当前最新版本{combo_current}")
        selection_row = conn.execute(
            "SELECT kind FROM strategy_definition WHERE strategy_id=?", (selection_id,)
        ).fetchone()
        if selection_row and selection_row[0] != StrategyKind.SELECTION.value:
            raise ValueError("同一strategy_id不能改变策略类型")
        selection_current = int(conn.execute(
            "SELECT COALESCE(MAX(version),0) FROM strategy_definition_version WHERE strategy_id=?",
            (selection_id,),
        ).fetchone()[0])
        if selection_current != int(expected_selection_parent):
            raise ValueError(
                f"选债策略版本已变化：期望父版本{expected_selection_parent}，当前最新版本{selection_current}"
            )
        if selection_version.version != selection_current + 1:
            raise ValueError(f"选债策略版本号冲突：期望{selection_current + 1}，收到{selection_version.version}")
        if selection_version.parent_version != (selection_current or None):
            raise ValueError("选债策略parent_version与当前最新版本不一致")
        if normalized["selection"]["version"] != selection_version.version:
            raise ValueError("组合绑定的选债版本与本次创建版本不一致")
        if not selection_row:
            conn.execute(
                "INSERT INTO strategy_definition(strategy_id,kind,name,description,created_at,updated_at) VALUES(?,?,?,?,?,?)",
                (selection_id, StrategyKind.SELECTION.value, selection_name.strip(),
                 selection_description.strip(), now, now),
            )
        else:
            conn.execute(
                "UPDATE strategy_definition SET name=?,description=?,updated_at=? WHERE strategy_id=?",
                (selection_name.strip(), selection_description.strip(), now, selection_id),
            )
        selection_encoded = json.dumps(selection_version.snapshot(), ensure_ascii=False,
                                        sort_keys=True, separators=(",", ":"), allow_nan=False)
        conn.execute(
            """INSERT INTO strategy_definition_version
               (strategy_id,version,kind,lifecycle,snapshot_json,digest,created_at)
               VALUES(?,?,?,?,?,?,?)""",
            (selection_id, selection_version.version, StrategyKind.SELECTION.value,
             selection_version.lifecycle.value, selection_encoded, selection_version.digest, now),
        )
        conn.execute(
            """INSERT INTO strategy_lifecycle_event
               (strategy_id,version,from_status,to_status,actor,reason,evidence_json,created_at)
               VALUES(?,?,NULL,?,?,?,?,?)""",
            (selection_id, selection_version.version, selection_version.lifecycle.value,
             actor.strip(), reason, "{}", now),
        )
        _validate_combination_references(conn, definition)
        existing_combo = conn.execute(
            "SELECT kind FROM strategy_definition WHERE strategy_id=?", (combination_id,)
        ).fetchone()
        if combo_version.version != combo_current + 1:
            raise ValueError("组合版本号冲突")
        combo_encoded = json.dumps(combo_version.snapshot(), ensure_ascii=False,
                                   sort_keys=True, separators=(",", ":"), allow_nan=False)
        conn.execute(
            "UPDATE strategy_definition SET name=?,description=?,updated_at=? WHERE strategy_id=?",
            (combination_name.strip(), combination_description.strip(), now, combination_id),
        )
        conn.execute(
            """INSERT INTO strategy_definition_version
               (strategy_id,version,kind,lifecycle,snapshot_json,digest,created_at)
               VALUES(?,?,?,?,?,?,?)""",
            (combination_id, combo_version.version, StrategyKind.COMBINATION.value,
             combo_version.lifecycle.value, combo_encoded, combo_version.digest, now),
        )
        conn.execute(
            """INSERT INTO strategy_lifecycle_event
               (strategy_id,version,from_status,to_status,actor,reason,evidence_json,created_at)
               VALUES(?,?,NULL,?,?,?,?,?)""",
            (combination_id, combo_version.version, combo_version.lifecycle.value,
             actor.strip(), reason, "{}", now),
        )
        selection_result = {
            "strategy_id": selection_id, "version": selection_version.version,
            "kind": StrategyKind.SELECTION.value, "lifecycle": selection_version.lifecycle.value,
            "snapshot": selection_version.snapshot(), "digest": selection_version.digest,
            "created_at": now,
        }
        combination_result = {
            "strategy_id": combination_id, "version": combo_version.version,
            "kind": StrategyKind.COMBINATION.value, "lifecycle": combo_version.lifecycle.value,
            "snapshot": combo_version.snapshot(), "digest": combo_version.digest,
            "created_at": now,
        }
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return {"selection": selection_result, "combination": combination_result}



def create_strategy_part_and_combination_version_atomic(
    strategy_version: StrategyVersion, part: str, strategy_name: str, strategy_description: str,
    combination_id: str, combination_name: str, combination_description: str,
    refs: Mapping[str, Mapping[str, Any]], account: Mapping[str, Any],
    execution: Mapping[str, Any] | None, expected_strategy_parent: int,
    expected_combination_parent: int, actor: str = "operator",
    reason: str = "更新组合策略",
) -> dict[str, Any]:
    """Atomically append one typed strategy version and its exact combination binding."""
    ensure_schema()
    expected_kinds = {
        "buy": StrategyKind.BUY, "sell": StrategyKind.SELL, "risk": StrategyKind.RISK,
    }
    if part not in expected_kinds or strategy_version.kind is not expected_kinds[part]:
        raise ValueError("仅支持原子更新buy/sell/risk策略")
    strategy_id = _validate_id(strategy_version.strategy_id)
    combination_id = _validate_id(combination_id)
    if not str(strategy_name).strip() or not str(combination_name).strip():
        raise ValueError("策略名称不能为空")
    if not str(actor).strip() or not str(reason).strip():
        raise ValueError("actor和reason不能为空")
    normalized = {}
    for kind in ("selection", "buy", "sell", "risk"):
        item = refs.get(kind) if isinstance(refs, Mapping) else None
        if not isinstance(item, Mapping):
            raise ValueError(f"组合缺少{kind}策略引用")
        normalized[kind] = {
            "strategy_id": _validate_id(item.get("strategy_id", "")),
            "version": int(item.get("version") or 0),
        }
        if normalized[kind]["version"] < 1:
            raise ValueError(f"{kind}策略必须指定明确版本")
    if normalized[part]["strategy_id"] != strategy_id or normalized[part]["version"] != strategy_version.version:
        raise ValueError("组合绑定版本必须与本次创建的策略版本完全一致")
    cash = float(account.get("initial_cash", 100000))
    single = float(account.get("max_single_position_pct", 15))
    exposure = float(account.get("max_total_exposure_pct", 60))
    trade_loss = float(account.get("max_trade_loss_pct", 2))
    drawdown = float(account.get("max_drawdown_pct", 8))
    if not 1000 <= cash <= 100_000_000:
        raise ValueError("初始资金必须在1000到1亿元之间")
    if not 0 < single <= 100 or not 0 < exposure <= 100:
        raise ValueError("仓位比例必须在0到100之间")
    if not 0 < trade_loss <= 2 or not 0 < drawdown <= 30:
        raise ValueError("单笔风险或组合回撤参数超出限制")
    definition = {
        "selection_strategy_id": normalized["selection"]["strategy_id"],
        "selection_version": normalized["selection"]["version"],
        "buy_strategy_id": normalized["buy"]["strategy_id"],
        "buy_version": normalized["buy"]["version"],
        "sell_strategy_id": normalized["sell"]["strategy_id"],
        "sell_version": normalized["sell"]["version"],
        "risk_strategy_id": normalized["risk"]["strategy_id"],
        "risk_version": normalized["risk"]["version"],
        "refs": normalized,
        "account": {"initial_cash": cash, "max_single_position_pct": single,
                    "max_total_exposure_pct": exposure, "max_trade_loss_pct": trade_loss,
                    "max_drawdown_pct": drawdown},
        "execution": dict(execution or {}),
    }
    now = datetime.now().isoformat(timespec="seconds")
    combo_version = StrategyVersion(
        strategy_id=combination_id, version=int(expected_combination_parent) + 1,
        kind=StrategyKind.COMBINATION, lifecycle=StrategyLifecycle.DRAFT,
        definition=definition, parameters={}, parent_version=int(expected_combination_parent),
    )
    conn = _connection()
    conn.execute("BEGIN IMMEDIATE")
    try:
        combo_row = conn.execute("SELECT kind FROM strategy_definition WHERE strategy_id=?", (combination_id,)).fetchone()
        if not combo_row or combo_row[0] != StrategyKind.COMBINATION.value:
            raise ValueError("组合不存在或类型错误")
        combo_current = int(conn.execute(
            "SELECT COALESCE(MAX(version),0) FROM strategy_definition_version WHERE strategy_id=?",
            (combination_id,),
        ).fetchone()[0])
        if combo_current != int(expected_combination_parent):
            raise ValueError(f"组合版本已变化：期望父版本{expected_combination_parent}，当前最新版本{combo_current}")
        asset_row = conn.execute("SELECT kind FROM strategy_definition WHERE strategy_id=?", (strategy_id,)).fetchone()
        if asset_row and asset_row[0] != strategy_version.kind.value:
            raise ValueError("同一策略ID不能改变策略类型")
        current = int(conn.execute(
            "SELECT COALESCE(MAX(version),0) FROM strategy_definition_version WHERE strategy_id=?",
            (strategy_id,),
        ).fetchone()[0])
        if current != int(expected_strategy_parent):
            raise ValueError(f"{part}策略版本已变化：期望父版本{expected_strategy_parent}，当前最新版本{current}")
        if strategy_version.version != current + 1 or strategy_version.parent_version != (current or None):
            raise ValueError(f"{part}策略版本号或父版本不一致")
        if not asset_row:
            conn.execute(
                "INSERT INTO strategy_definition(strategy_id,kind,name,description,created_at,updated_at) VALUES(?,?,?,?,?,?)",
                (strategy_id, strategy_version.kind.value, strategy_name.strip(),
                 strategy_description.strip(), now, now),
            )
        else:
            conn.execute(
                "UPDATE strategy_definition SET name=?,description=?,updated_at=? WHERE strategy_id=?",
                (strategy_name.strip(), strategy_description.strip(), now, strategy_id),
            )
        encoded = json.dumps(strategy_version.snapshot(), ensure_ascii=False, sort_keys=True,
                              separators=(",", ":"), allow_nan=False)
        conn.execute(
            """INSERT INTO strategy_definition_version
               (strategy_id,version,kind,lifecycle,snapshot_json,digest,created_at)
               VALUES(?,?,?,?,?,?,?)""",
            (strategy_id, strategy_version.version, strategy_version.kind.value,
             strategy_version.lifecycle.value, encoded, strategy_version.digest, now),
        )
        conn.execute(
            """INSERT INTO strategy_lifecycle_event
               (strategy_id,version,from_status,to_status,actor,reason,evidence_json,created_at)
               VALUES(?,?,NULL,?,?,?,?,?)""",
            (strategy_id, strategy_version.version, strategy_version.lifecycle.value,
             actor.strip(), reason, "{}", now),
        )
        _validate_combination_references(conn, definition)
        combo_encoded = json.dumps(combo_version.snapshot(), ensure_ascii=False, sort_keys=True,
                                   separators=(",", ":"), allow_nan=False)
        conn.execute(
            "UPDATE strategy_definition SET name=?,description=?,updated_at=? WHERE strategy_id=?",
            (combination_name.strip(), combination_description.strip(), now, combination_id),
        )
        conn.execute(
            """INSERT INTO strategy_definition_version
               (strategy_id,version,kind,lifecycle,snapshot_json,digest,created_at)
               VALUES(?,?,?,?,?,?,?)""",
            (combination_id, combo_version.version, StrategyKind.COMBINATION.value,
             combo_version.lifecycle.value, combo_encoded, combo_version.digest, now),
        )
        conn.execute(
            """INSERT INTO strategy_lifecycle_event
               (strategy_id,version,from_status,to_status,actor,reason,evidence_json,created_at)
               VALUES(?,?,NULL,?,?,?,?,?)""",
            (combination_id, combo_version.version, combo_version.lifecycle.value,
             actor.strip(), reason, "{}", now),
        )
        part_result = {"strategy_id": strategy_id, "version": strategy_version.version,
                       "kind": strategy_version.kind.value, "lifecycle": strategy_version.lifecycle.value,
                       "snapshot": strategy_version.snapshot(), "digest": strategy_version.digest,
                       "created_at": now}
        combo_result = {"strategy_id": combination_id, "version": combo_version.version,
                        "kind": combo_version.kind.value, "lifecycle": combo_version.lifecycle.value,
                        "snapshot": combo_version.snapshot(), "digest": combo_version.digest,
                        "created_at": now}
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return {"strategy": part_result, "combination": combo_result}


def get_version(strategy_id: str, version: int | None = None) -> dict[str, Any] | None:
    ensure_schema()
    strategy_id = _validate_id(strategy_id)
    conn = _connection()
    if version is None:
        row = conn.execute(
            """SELECT strategy_id,version,kind,lifecycle,snapshot_json,digest,created_at
               FROM strategy_definition_version WHERE strategy_id=?
               ORDER BY version DESC LIMIT 1""", (strategy_id,),
        ).fetchone()
    else:
        row = conn.execute(
            """SELECT strategy_id,version,kind,lifecycle,snapshot_json,digest,created_at
               FROM strategy_definition_version WHERE strategy_id=? AND version=?""",
            (strategy_id, int(version)),
        ).fetchone()
    return _decode(row) if row else None


def list_latest_definitions(limit: int = 500) -> list[dict[str, Any]]:
    """List the latest immutable version for every typed domain strategy."""
    ensure_schema()
    rows = _connection().execute(
        """SELECT d.strategy_id,d.kind,d.name,d.description,
                  v.version,v.lifecycle,v.snapshot_json,v.digest,v.created_at
           FROM strategy_definition d
           JOIN strategy_definition_version v
             ON v.strategy_id=d.strategy_id
            AND v.version=(SELECT MAX(v2.version)
                           FROM strategy_definition_version v2
                           WHERE v2.strategy_id=d.strategy_id)
           ORDER BY d.updated_at DESC,d.strategy_id
           LIMIT ?""",
        (max(1, min(int(limit), 1000)),),
    ).fetchall()
    result = []
    for row in rows:
        snapshot = json.loads(row[6])
        result.append({
            "strategy_id": row[0], "kind": row[1], "name": row[2],
            "description": row[3], "version": row[4], "lifecycle": row[5],
            "snapshot": snapshot, "digest": row[7], "created_at": row[8],
        })
    return result


def list_versions(strategy_id: str, limit: int = 100) -> list[dict[str, Any]]:
    ensure_schema()
    strategy_id = _validate_id(strategy_id)
    rows = _connection().execute(
        """SELECT strategy_id,version,kind,lifecycle,snapshot_json,digest,created_at
           FROM strategy_definition_version WHERE strategy_id=?
           ORDER BY version DESC LIMIT ?""",
        (strategy_id, max(1, min(int(limit), 500))),
    ).fetchall()
    return [_decode(row) for row in rows]


def transition_lifecycle(strategy_id: str, version: int, target: StrategyLifecycle,
                         actor: str, reason: str, evidence: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Append a lifecycle event; definition snapshot and digest remain immutable."""
    ensure_schema()
    strategy_id = _validate_id(strategy_id)
    if not str(actor).strip() or not str(reason).strip():
        raise ValueError("生命周期变更必须提供actor和reason")
    evidence = dict(evidence or {})
    evidence_json = json.dumps(evidence, ensure_ascii=False, sort_keys=True,
                               separators=(",", ":"), allow_nan=False)
    conn = _connection()
    conn.execute("BEGIN IMMEDIATE")
    try:
        row = conn.execute(
            """SELECT lifecycle,kind,snapshot_json FROM strategy_definition_version
               WHERE strategy_id=? AND version=?""", (strategy_id, int(version)),
        ).fetchone()
        if not row:
            raise KeyError("策略版本不存在")
        current = StrategyLifecycle(row[0])
        if target not in _ALLOWED_TRANSITIONS[current]:
            raise ValueError(f"不允许的生命周期迁移：{current.value} -> {target.value}")
        snapshot = json.loads(row[2])
        definition = snapshot.get("definition") or {}
        is_four_part = row[1] == StrategyKind.COMBINATION.value and bool(definition.get("refs"))
        required = {}
        if is_four_part and target in {
            StrategyLifecycle.BACKTEST_VALIDATED, StrategyLifecycle.PAPER_VALIDATING,
            StrategyLifecycle.PENDING_APPROVAL, StrategyLifecycle.APPROVED,
        }:
            required["backtest_report_id"] = "backtest"
        if is_four_part and target in {
            StrategyLifecycle.PENDING_APPROVAL, StrategyLifecycle.APPROVED,
        }:
            required["paper_report_id"] = "paper"
            required["risk_review_id"] = "risk_review"
        if target is StrategyLifecycle.APPROVED and not is_four_part:
            required = {
                "backtest_report_id": "backtest",
                "paper_report_id": "paper",
                "risk_review_id": "risk_review",
            }
        # IDs must resolve to persisted evidence scoped to this exact version.
        for field, evidence_kind in required.items():
            evidence_id = str(evidence.get(field) or "").strip()
            if not evidence_id:
                raise ValueError("生命周期变更缺少验证证据：" + field)
            evidence_row = conn.execute(
                """SELECT evidence_kind,source_type,source_id,content_digest,status
                   FROM strategy_validation_evidence
                   WHERE evidence_id=? AND strategy_id=? AND version=?""",
                (evidence_id, strategy_id, int(version)),
            ).fetchone()
            if not evidence_row:
                raise ValueError(f"验证证据不存在或不属于当前策略版本：{field}")
            if evidence_row[0] != evidence_kind or evidence_row[4] != "valid":
                raise ValueError(f"验证证据类型错误或已失效：{field}")
            if not evidence_row[1] or not evidence_row[2] or len(str(evidence_row[3])) != 64:
                raise ValueError(f"验证证据缺少来源或内容摘要：{field}")
        now = datetime.now().isoformat(timespec="seconds")
        conn.execute(
            """INSERT INTO strategy_lifecycle_event
               (strategy_id,version,from_status,to_status,actor,reason,evidence_json,created_at)
               VALUES(?,?,?,?,?,?,?,?)""",
            (strategy_id, int(version), current.value, target.value,
             str(actor).strip(), str(reason).strip(), evidence_json, now),
        )
        # Current status is a projection; the immutable snapshot remains unchanged.
        conn.execute(
            "UPDATE strategy_definition_version SET lifecycle=? WHERE strategy_id=? AND version=?",
            (target.value, strategy_id, int(version)),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    result = get_version(strategy_id, int(version))
    return result


def list_lifecycle_events(strategy_id: str, version: int) -> list[dict[str, Any]]:
    ensure_schema()
    rows = _connection().execute(
        """SELECT from_status,to_status,actor,reason,evidence_json,created_at
           FROM strategy_lifecycle_event WHERE strategy_id=? AND version=?
           ORDER BY event_id""", (_validate_id(strategy_id), int(version)),
    ).fetchall()
    return [{
        "from_status": row[0], "to_status": row[1], "actor": row[2],
        "reason": row[3], "evidence": json.loads(row[4]), "created_at": row[5],
    } for row in rows]


def register_validation_evidence(evidence_id: str, strategy_id: str, version: int,
                                 evidence_kind: str, source_type: str, source_id: str,
                                 content: Mapping[str, Any]) -> dict[str, Any]:
    """Register a server-produced report snapshot for a specific immutable version.

    Callers must pass the actual persisted report payload, not user-provided claims.
    Evidence IDs are unique and cannot be rebound to another report/version.
    """
    import hashlib
    ensure_schema()
    evidence_id = _validate_id(evidence_id)
    strategy_id = _validate_id(strategy_id)
    allowed = {"backtest", "paper", "risk_review"}
    if evidence_kind not in allowed:
        raise ValueError("不支持的审批证据类型")
    if not str(source_type).strip() or not str(source_id).strip():
        raise ValueError("证据必须包含可追溯来源")
    if not isinstance(content, Mapping) or not content:
        raise ValueError("证据报告内容不能为空")
    encoded = json.dumps(dict(content), ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"), allow_nan=False)
    digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
    now = datetime.now().isoformat(timespec="seconds")
    conn = _connection()
    conn.execute("BEGIN IMMEDIATE")
    try:
        if not conn.execute(
            "SELECT 1 FROM strategy_definition_version WHERE strategy_id=? AND version=?",
            (strategy_id, int(version)),
        ).fetchone():
            raise ValueError("证据关联的策略版本不存在")
        conn.execute(
            """INSERT INTO strategy_validation_evidence
               (evidence_id,strategy_id,version,evidence_kind,source_type,source_id,
                content_digest,status,created_at,report_json)
               VALUES(?,?,?,?,?,?,?,'valid',?,?)""",
            (evidence_id, strategy_id, int(version), evidence_kind,
             str(source_type).strip(), str(source_id).strip(), digest, now, encoded),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return {"evidence_id": evidence_id, "strategy_id": strategy_id,
            "version": int(version), "evidence_kind": evidence_kind,
            "source_type": str(source_type).strip(), "source_id": str(source_id).strip(),
            "content_digest": digest, "status": "valid", "created_at": now}


def has_valid_server_risk_review(strategy_id: str, version: int) -> bool:
    """Verify a persisted server risk-review report and its digest for this exact version."""
    import hashlib
    ensure_schema()
    strategy_id = _validate_id(strategy_id)
    rows = _connection().execute(
        """SELECT evidence_id,source_type,source_id,content_digest,status,report_json
           FROM strategy_validation_evidence
           WHERE strategy_id=? AND version=? AND evidence_kind='risk_review'
           ORDER BY created_at DESC,evidence_id DESC""",
        (strategy_id, int(version)),
    ).fetchall()
    for row in rows:
        evidence_id, source_type, source_id, digest, status, report_json = row
        if status != "valid" or source_type != "strategy_risk_review" or source_id != evidence_id:
            continue
        try:
            report = json.loads(report_json)
            if not isinstance(report, dict):
                continue
            encoded = json.dumps(report, ensure_ascii=False, sort_keys=True,
                                 separators=(",", ":"), allow_nan=False)
            report_version = int(report.get("version") or 0)
        except (TypeError, ValueError, json.JSONDecodeError):
            continue
        actual_digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
        if actual_digest != digest:
            continue
        if (report.get("report_id") != evidence_id
                or report.get("strategy_id") != strategy_id
                or report_version != int(version)
                or report.get("passed") is not True
                or report.get("source") != "server_combination_risk_review"):
            continue
        checks = report.get("checks")
        if not isinstance(checks, list) or not checks or any(
            not isinstance(check, dict) or check.get("passed") is not True for check in checks
        ):
            continue
        return True
    return False


def list_validation_evidence(strategy_id: str, version: int) -> list[dict[str, Any]]:
    ensure_schema()
    rows = _connection().execute(
        """SELECT evidence_id,evidence_kind,source_type,source_id,content_digest,status,created_at
           FROM strategy_validation_evidence WHERE strategy_id=? AND version=?
           ORDER BY created_at,evidence_id""",
        (_validate_id(strategy_id), int(version)),
    ).fetchall()
    return [{"evidence_id": r[0], "evidence_kind": r[1], "source_type": r[2],
             "source_id": r[3], "content_digest": r[4], "status": r[5],
             "created_at": r[6]} for r in rows]


def audit_lifecycle_projection(strategy_id: str, version: int) -> dict[str, Any]:
    """Verify materialized lifecycle status matches the append-only event chain."""
    ensure_schema()
    strategy_id = _validate_id(strategy_id)
    conn = _connection()
    row = conn.execute(
        "SELECT lifecycle FROM strategy_definition_version WHERE strategy_id=? AND version=?",
        (strategy_id, int(version)),
    ).fetchone()
    if not row:
        raise KeyError("策略版本不存在")
    events = conn.execute(
        """SELECT from_status,to_status FROM strategy_lifecycle_event
           WHERE strategy_id=? AND version=? ORDER BY event_id""",
        (strategy_id, int(version)),
    ).fetchall()
    errors = []
    if not events:
        errors.append("生命周期事件缺失")
        event_status = None
    else:
        event_status = events[0][1]
        if events[0][0] is not None:
            errors.append("首个生命周期事件的from_status必须为空")
        for index, event in enumerate(events[1:], start=1):
            if event[0] != events[index - 1][1]:
                errors.append(f"第{index + 1}个事件的状态链不连续")
            event_status = event[1]
    if event_status != row[0]:
        errors.append("当前状态投影与最后一条生命周期事件不一致")
    return {"strategy_id": strategy_id, "version": int(version),
            "projected_status": row[0], "event_status": event_status,
            "event_count": len(events), "consistent": not errors, "errors": errors}



def create_paper_run_instance(combination_id: str, combination_version: int,
                              initial_cash: float, created_by: str = "operator") -> dict[str, Any]:
    """Create an isolated paper account and configured run instance for a pinned combo.

    This creates the account/instance relationship only; it does not start a trading
    loop or claim that the execution adapter is connected.
    """
    import uuid
    ensure_schema()
    # Four-part combinations must pin a real, complete selection-pool snapshot.
    # Import lazily to keep the domain repository independent during module loading.
    from . import strategy_selection
    strategy_selection.ensure_schema()
    combination_id = _validate_id(combination_id)
    cash = float(initial_cash)
    if not (1000 <= cash <= 100_000_000):
        raise ValueError("模拟账户初始资金必须在1000到1亿元之间")
    if not str(created_by).strip():
        raise ValueError("创建人不能为空")
    conn = _connection()
    conn.execute("""
        CREATE TABLE IF NOT EXISTS strategy_run_instance (
            run_id TEXT PRIMARY KEY,
            combination_id TEXT NOT NULL,
            combination_version INTEGER NOT NULL,
            account_id TEXT NOT NULL UNIQUE,
            state TEXT NOT NULL,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            selection_run_id TEXT NOT NULL DEFAULT '',
            FOREIGN KEY(combination_id,combination_version)
              REFERENCES strategy_definition_version(strategy_id,version)
        )
    """)
    run_columns = {item[1] for item in conn.execute("PRAGMA table_info(strategy_run_instance)")}
    if "selection_run_id" not in run_columns:
        conn.execute("ALTER TABLE strategy_run_instance ADD COLUMN selection_run_id TEXT NOT NULL DEFAULT ''")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS strategy_run_account (
            account_id TEXT PRIMARY KEY,
            run_id TEXT NOT NULL UNIQUE,
            initial_cash REAL NOT NULL,
            available_cash REAL NOT NULL,
            frozen_cash REAL NOT NULL DEFAULT 0,
            realized_pnl REAL NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL,
            FOREIGN KEY(run_id) REFERENCES strategy_run_instance(run_id)
        )
    """)
    conn.execute("BEGIN IMMEDIATE")
    try:
        row = conn.execute(
            """SELECT lifecycle,snapshot_json FROM strategy_definition_version
               WHERE strategy_id=? AND version=? AND kind=?""",
            (combination_id, int(combination_version), StrategyKind.COMBINATION.value),
        ).fetchone()
        if not row:
            raise ValueError("组合策略版本不存在")
        if row[0] not in {StrategyLifecycle.PAPER_VALIDATING.value,
                          StrategyLifecycle.APPROVED.value}:
            raise ValueError("组合策略必须处于模拟验证或已批准状态才能创建运行实例")
        snapshot = json.loads(row[1])
        definition = snapshot.get("definition") or {}
        four_part = bool(definition.get("refs"))
        selection_run_id = ""
        if four_part:
            refs = [
                (item.get("strategy_id"), item.get("version"), kind)
                for kind, item in definition["refs"].items()
            ]
            if {item[2] for item in refs} != {"selection", "buy", "sell", "risk"}:
                raise ValueError("四类策略引用不完整，禁止创建模拟运行实例")
            selection_ref = definition["refs"]["selection"]
            selection_row = conn.execute(
                """SELECT run_id,selection_strategy_id,selection_version,selected_count,state,rule_version
                   FROM strategy_combo_selection_run
                   WHERE combination_id=? AND combination_version=?
                   ORDER BY created_at DESC LIMIT 1""",
                (combination_id, int(combination_version)),
            ).fetchone()
            if not selection_row:
                raise ValueError("组合尚无选债池快照，禁止创建模拟运行实例")
            if (selection_row[1] != selection_ref.get("strategy_id")
                    or int(selection_row[2]) != int(selection_ref.get("version") or 0)):
                raise ValueError("最新选债池快照与组合绑定的选债策略版本不一致")
            if selection_row[3] != 10 or selection_row[4] != "ready":
                raise ValueError("最新选债池未达到10只有效标的，禁止创建模拟运行实例")
            selection_asset = conn.execute(
                """SELECT digest,lifecycle FROM strategy_definition_version
                   WHERE strategy_id=? AND version=? AND kind=?""",
                (selection_ref.get("strategy_id"), int(selection_ref.get("version") or 0),
                 StrategyKind.SELECTION.value),
            ).fetchone()
            if (not selection_asset or selection_asset[1] == StrategyLifecycle.DISABLED.value
                    or str(selection_row[5]) != str(selection_asset[0])):
                raise ValueError("选债快照规则摘要与组合绑定的选债策略版本不一致，禁止创建模拟运行实例")
            selected_rows = conn.execute(
                """SELECT COUNT(*),COUNT(DISTINCT code),SUM(CASE WHEN TRIM(code)='' THEN 1 ELSE 0 END)
                   FROM strategy_combo_selection_item WHERE run_id=? AND selected=1""",
                (selection_row[0],),
            ).fetchone()
            if (not selected_rows or int(selected_rows[0] or 0) != 10
                    or int(selected_rows[1] or 0) != 10 or int(selected_rows[2] or 0) != 0):
                raise ValueError("选债池快照中的入选标的数量或代码完整性异常，禁止创建模拟运行实例")
            selection_run_id = str(selection_row[0])
        else:
            refs = (
                (definition.get("selection_strategy_id"), definition.get("selection_version"), "selection"),
                (definition.get("trading_strategy_id"), definition.get("trading_version"), "trading"),
            )
        for strategy_id, version, kind in refs:
            ref = conn.execute(
                """SELECT lifecycle FROM strategy_definition_version
                   WHERE strategy_id=? AND version=? AND kind=?""",
                (strategy_id, int(version or 0), kind),
            ).fetchone()
            if not ref:
                raise ValueError(f"组合引用的{kind}策略版本已不存在")
            if four_part:
                # The combination-level backtest evidence validates this exact pinned set.
                if ref[0] == StrategyLifecycle.DISABLED.value:
                    raise ValueError(f"组合引用的{kind}策略版本已停用")
            elif ref[0] not in {StrategyLifecycle.BACKTEST_VALIDATED.value,
                                StrategyLifecycle.PAPER_VALIDATING.value,
                                StrategyLifecycle.APPROVED.value}:
                raise ValueError(f"组合引用的{kind}策略版本尚未通过回测验证")
        now = datetime.now().isoformat(timespec="seconds")
        run_id, account_id = uuid.uuid4().hex, uuid.uuid4().hex
        conn.execute(
            """INSERT INTO strategy_run_instance
               (run_id,combination_id,combination_version,account_id,state,created_by,created_at,updated_at,selection_run_id)
               VALUES(?,?,?,?,?,?,?,?,?)""",
            (run_id, combination_id, int(combination_version), account_id,
             "configured", str(created_by).strip(), now, now, selection_run_id),
        )
        conn.execute(
            """INSERT INTO strategy_run_account
               (account_id,run_id,initial_cash,available_cash,created_at)
               VALUES(?,?,?,?,?)""",
            (account_id, run_id, cash, cash, now),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    # Provision the run-scoped ledger only after the instance/account transaction.
    # If provisioning fails, compensate the committed rows before returning an error.
    from . import strategy_run_ledger
    try:
        max_drawdown_pct = float((definition.get("account") or {}).get("max_drawdown_pct", 8))
        strategy_run_ledger.initialize_account(run_id, cash, max_drawdown_pct)
    except Exception:
        rollback_paper_run_instance(run_id)
        raise
    return {"run_id": run_id, "combination_id": combination_id,
            "combination_version": int(combination_version), "account_id": account_id,
            "selection_run_id": selection_run_id,
            "state": "configured", "initial_cash": cash,
            "ledger_ready": True, "execution_connected": False,
            "created_by": str(created_by).strip(), "created_at": now}


def rollback_paper_run_instance(run_id: str) -> None:
    """Remove a not-yet-started run and all run-scoped artifacts after setup failure.

    This is a compensating transaction for failures across the repository, lifecycle,
    and ledger setup steps. It must never be used for a run that has started trading.
    """
    run_id = str(run_id or "").strip()
    if not run_id:
        return
    from . import strategy_run_ledger, strategy_run_lifecycle
    strategy_run_ledger.ensure_schema()
    strategy_run_lifecycle.ensure_schema()
    conn = _connection()
    conn.execute("BEGIN IMMEDIATE")
    try:
        row = conn.execute(
            "SELECT state FROM strategy_run_instance WHERE run_id=?", (run_id,)
        ).fetchone()
        if row and str(row[0]) not in {"configured", "prepared", "blocked"}:
            raise ValueError("仅允许清理尚未启动的模拟运行实例")
        # Delete dependent run-scoped rows first; historical selection snapshots are immutable
        # and intentionally retained for audit/reproducibility.
        for table in (
            "strategy_run_ledger_fill", "strategy_run_ledger_order",
            "strategy_run_ledger_position", "strategy_run_ledger_equity",
            "strategy_run_ledger_event", "strategy_run_ledger_account",
            "strategy_run_universe", "strategy_run_lifecycle_event",
            "strategy_run_account", "strategy_run_instance",
        ):
            conn.execute(f"DELETE FROM {table} WHERE run_id=?", (run_id,))
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def list_paper_run_instances(combination_id: str | None = None) -> list[dict[str, Any]]:
    ensure_schema()
    conn = _connection()
    # Ensure tables exist for read-only deployments upgraded from older databases.
    conn.execute("""CREATE TABLE IF NOT EXISTS strategy_run_instance (
        run_id TEXT PRIMARY KEY, combination_id TEXT NOT NULL,
        combination_version INTEGER NOT NULL, account_id TEXT NOT NULL UNIQUE,
        state TEXT NOT NULL, created_by TEXT NOT NULL, created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL, selection_run_id TEXT NOT NULL DEFAULT '')""")
    conn.execute("""CREATE TABLE IF NOT EXISTS strategy_run_account (
        account_id TEXT PRIMARY KEY, run_id TEXT NOT NULL UNIQUE,
        initial_cash REAL NOT NULL, available_cash REAL NOT NULL,
        frozen_cash REAL NOT NULL DEFAULT 0, realized_pnl REAL NOT NULL DEFAULT 0,
        status TEXT NOT NULL DEFAULT 'active', created_at TEXT NOT NULL)""")
    run_columns = {item[1] for item in conn.execute("PRAGMA table_info(strategy_run_instance)")}
    if "selection_run_id" not in run_columns:
        conn.execute("ALTER TABLE strategy_run_instance ADD COLUMN selection_run_id TEXT NOT NULL DEFAULT ''")
    sql = """SELECT r.run_id,r.combination_id,r.combination_version,r.account_id,
                    r.state,r.created_by,r.created_at,a.initial_cash,a.available_cash,
                    a.realized_pnl,a.status,r.selection_run_id
             FROM strategy_run_instance r JOIN strategy_run_account a ON a.run_id=r.run_id"""
    args: tuple = ()
    if combination_id:
        sql += " WHERE r.combination_id=?"
        args = (_validate_id(combination_id),)
    sql += " ORDER BY r.created_at DESC"
    rows = conn.execute(sql, args).fetchall()
    keys = ("run_id","combination_id","combination_version","account_id","state",
            "created_by","created_at","initial_cash","available_cash","realized_pnl","account_status",
            "selection_run_id")
    from . import strategy_run_ledger
    strategy_run_ledger.ensure_schema()
    ledger_run_ids = {
        item[0] for item in conn.execute(
            "SELECT run_id FROM strategy_run_ledger_account"
        ).fetchall()
    }
    return [
        dict(zip(keys, row)) | {
            "ledger_ready": row[0] in ledger_run_ids,
            "execution_connected": False,
        }
        for row in rows
    ]



def create_four_part_combination_version(
    combination_id: str, name: str, description: str, version: int,
    refs: Mapping[str, Mapping[str, Any]], account: Mapping[str, Any],
    execution: Mapping[str, Any] | None = None,
    parent_version: int | None = None, actor: str = "operator",
    reason: str = "创建四策略组合版本",
) -> dict[str, Any]:
    """Persist a combination that pins exact selection/buy/sell/risk versions."""
    required = ("selection", "buy", "sell", "risk")
    normalized: dict[str, dict[str, Any]] = {}
    for kind in required:
        item = refs.get(kind) if isinstance(refs, Mapping) else None
        if not isinstance(item, Mapping):
            raise ValueError(f"组合缺少{kind}策略引用")
        strategy_id = _validate_id(item.get("strategy_id", ""))
        try:
            strategy_version = int(item.get("version"))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{kind}策略必须指定明确版本") from exc
        if strategy_version < 1:
            raise ValueError(f"{kind}策略版本必须大于0")
        normalized[kind] = {"strategy_id": strategy_id, "version": strategy_version}
    cash = float(account.get("initial_cash", 100000))
    single = float(account.get("max_single_position_pct", 15))
    exposure = float(account.get("max_total_exposure_pct", 60))
    trade_loss = float(account.get("max_trade_loss_pct", 2))
    drawdown = float(account.get("max_drawdown_pct", 8))
    if not 1000 <= cash <= 100_000_000:
        raise ValueError("初始资金必须在1000到1亿元之间")
    if not 0 < single <= 100 or not 0 < exposure <= 100:
        raise ValueError("仓位比例必须在0到100之间")
    if not 0 < trade_loss <= 2:
        raise ValueError("单笔风险上限必须大于0且不超过2%")
    if not 0 < drawdown <= 30:
        raise ValueError("组合回撤上限必须在0到30%之间")
    definition = {
        "selection_strategy_id": normalized["selection"]["strategy_id"],
        "selection_version": normalized["selection"]["version"],
        "buy_strategy_id": normalized["buy"]["strategy_id"],
        "buy_version": normalized["buy"]["version"],
        "sell_strategy_id": normalized["sell"]["strategy_id"],
        "sell_version": normalized["sell"]["version"],
        "risk_strategy_id": normalized["risk"]["strategy_id"],
        "risk_version": normalized["risk"]["version"],
        "refs": normalized,
        "account": {"initial_cash": cash, "max_single_position_pct": single,
                    "max_total_exposure_pct": exposure, "max_trade_loss_pct": trade_loss,
                    "max_drawdown_pct": drawdown},
        "execution": dict(execution or {}),
    }
    strategy_version = StrategyVersion(
        strategy_id=_validate_id(combination_id), version=int(version),
        kind=StrategyKind.COMBINATION, lifecycle=StrategyLifecycle.DRAFT,
        definition=definition, parameters={}, parent_version=parent_version,
    )
    return create_version(strategy_version, name, description, actor=actor, reason=reason)


def list_all_versions(limit: int = 5000) -> list[dict[str, Any]]:
    """List every immutable typed strategy version, including historical parents."""
    ensure_schema()
    rows = _connection().execute(
        """SELECT strategy_id,version,kind,lifecycle,snapshot_json,digest,created_at
           FROM strategy_definition_version
           ORDER BY strategy_id,version
           LIMIT ?""",
        (max(1, min(int(limit), 20000)),),
    ).fetchall()
    return [_decode(row) for row in rows]
