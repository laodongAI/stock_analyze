# -*- coding: utf-8 -*-
"""Per-combination convertible-bond selection pools with isolated snapshots."""
from __future__ import annotations

import json
import uuid

import pandas as pd
from datetime import datetime, timezone
from typing import Any, Mapping

from . import bonds, paper_watchlist, store, strategy_repository
from .strategy_domain import StrategyKind


def ensure_schema() -> None:
    conn = store.connect()
    conn.execute("""
        CREATE TABLE IF NOT EXISTS strategy_combo_selection_run (
            run_id TEXT PRIMARY KEY,
            combination_id TEXT NOT NULL,
            combination_version INTEGER NOT NULL,
            selection_strategy_id TEXT NOT NULL,
            selection_version INTEGER NOT NULL,
            as_of TEXT NOT NULL,
            rule_version TEXT NOT NULL,
            market_state TEXT NOT NULL DEFAULT 'unknown',
            candidate_count INTEGER NOT NULL DEFAULT 0,
            excluded_count INTEGER NOT NULL DEFAULT 0,
            selected_count INTEGER NOT NULL DEFAULT 0,
            state TEXT NOT NULL,
            reason TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_combo_selection_run_latest
        ON strategy_combo_selection_run(combination_id, combination_version, created_at DESC)
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS strategy_combo_selection_item (
            run_id TEXT NOT NULL,
            code TEXT NOT NULL,
            name TEXT NOT NULL DEFAULT '',
            rank_order INTEGER NOT NULL,
            selected INTEGER NOT NULL DEFAULT 0,
            score REAL NOT NULL DEFAULT 0,
            score_parts_json TEXT NOT NULL DEFAULT '{}',
            reasons_json TEXT NOT NULL DEFAULT '[]',
            snapshot_json TEXT NOT NULL DEFAULT '{}',
            PRIMARY KEY(run_id, code)
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_combo_selection_item_run_rank
        ON strategy_combo_selection_item(run_id, selected DESC, rank_order)
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS strategy_combo_selection_change (
            change_id INTEGER PRIMARY KEY AUTOINCREMENT,
            combination_id TEXT NOT NULL,
            combination_version INTEGER NOT NULL,
            from_run_id TEXT,
            to_run_id TEXT NOT NULL,
            code TEXT NOT NULL,
            change_type TEXT NOT NULL,
            previous_rank INTEGER,
            new_rank INTEGER,
            reason TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_combo_selection_change_scope
        ON strategy_combo_selection_change(combination_id, combination_version, created_at DESC)
    """)
    # Upgrade databases created before excluded_count was introduced.
    run_columns = {row[1] for row in conn.execute("PRAGMA table_info(strategy_combo_selection_run)")}
    if "excluded_count" not in run_columns:
        conn.execute("ALTER TABLE strategy_combo_selection_run ADD COLUMN excluded_count INTEGER NOT NULL DEFAULT 0")
    if "market_state" not in run_columns:
        conn.execute("ALTER TABLE strategy_combo_selection_run ADD COLUMN market_state TEXT NOT NULL DEFAULT 'unknown'")
    conn.commit()


def _fetch_spot():
    spot = bonds.fetch_bond_spot()
    if spot is None or getattr(spot, "empty", True):
        return spot
    spot = spot.copy()
    if "price" not in spot.columns and "trade" in spot.columns:
        spot = spot.rename(columns={"trade": "price"})
    if "chg_pct" not in spot.columns and "changepercent" in spot.columns:
        spot = spot.rename(columns={"changepercent": "chg_pct"})
    if "code" in spot.columns:
        spot["code"] = spot["code"].astype(str)
    required = {"premium", "stock_code", "stock_chg"}
    if not required.issubset(spot.columns):
        comparison = bonds.fetch_comparison()
        if comparison is not None and not comparison.empty and "code" in comparison.columns:
            comparison = comparison.copy()
            comparison["code"] = comparison["code"].astype(str)
            extra = [field for field in ("code", "premium", "stock_code", "stock_chg")
                     if field in comparison.columns]
            spot = spot.merge(comparison[extra].drop_duplicates("code", keep="last"),
                              on="code", how="left", suffixes=("", "_comparison"))
    return spot


def _weighted_score(item: Mapping[str, Any], weights: Mapping[str, Any],
                    enabled_rules: Mapping[str, Any] | None = None) -> float:
    parts = dict(item.get("score_parts") or {})
    enabled = dict(enabled_rules or {})
    if enabled.get("opening_15m_strength") is False:
        parts["opening_15m_strength"] = 0
    if enabled.get("prior_2day_price_volume") is False:
        parts["prior_2day_price_volume"] = 0
    if enabled.get("macd_acceleration") is False:
        parts["macd_acceleration_15m"] = 0
        parts["macd_5m"] = 0
    if enabled.get("kdj_bottom_turn") is False:
        parts["kdj_15m"] = 0
    if enabled.get("higher_high_higher_low") is False:
        parts["higher_high_higher_low"] = 0
    if enabled.get("second_bottom_confirmation") is False:
        parts["second_bottom_15m"] = 0
    if enabled.get("stock_bond_relative_strength") is False:
        parts["stock_strength"] = 0
        parts["stock_linkage_15m"] = 0
    factor_values = {
        "amount": float(parts.get("liquidity", 0) or 0) / 15.0,
        "relative_strength": (
            float(parts.get("stock_strength", 0) or 0) / 12.0
            + float(parts.get("stock_linkage_15m", 0) or 0) / 5.0
            + float(parts.get("opening_15m_strength", 0) or 0) / 10.0
        ) / 3.0,
        "support": (float(parts.get("kdj_15m", 0) or 0) / 12.0 + float(parts.get("second_bottom_15m", 0) or 0) / 10.0) / 2.0,
        "momentum": (
            float(parts.get("bond_momentum", 0) or 0) / 8.0
            + float(parts.get("rebound", 0) or 0) / 10.0
            + float(parts.get("macd_acceleration_15m", 0) or 0) / 10.0
            + float(parts.get("macd_5m", 0) or 0) / 6.0
        ) / 4.0,
        "volume": float(parts.get("volume", 0) or 0) / 10.0,
        "prior_2day": float(parts.get("prior_2day_price_volume", 0) or 0) / 10.0,
        "structure": float(parts.get("higher_high_higher_low", 0) or 0) / 10.0,
    }
    normalized = {}
    for key, value in factor_values.items():
        try:
            normalized[key] = max(0.0, min(1.0, float(weights.get(key, 0) or 0)))
        except (TypeError, ValueError):
            normalized[key] = 0.0
    total_weight = sum(normalized.values())
    if total_weight <= 0:
        normalized = {"amount": .2, "relative_strength": .2, "support": .15,
                      "momentum": .15, "volume": .1, "prior_2day": .1, "structure": .1}
        total_weight = 1.0
    return round(sum(factor_values[key] * normalized[key] for key in factor_values) / total_weight * 100, 4)


def run_combination_selection(combination_id: str, version: int) -> dict[str, Any]:
    """Rank and persist a distinct ten-bond pool for one immutable combination version."""
    combo = strategy_repository.get_version(combination_id, version)
    if not combo or combo.get("kind") != StrategyKind.COMBINATION.value:
        raise ValueError("策略组合版本不存在")
    if combo.get("lifecycle") == "disabled":
        raise ValueError("已停用组合不能运行选债")
    definition = combo["snapshot"].get("definition") or {}
    selection_ref = (definition.get("refs") or {}).get("selection") or {}
    selection_id = str(selection_ref.get("strategy_id") or "")
    selection_version = int(selection_ref.get("version") or 0)
    asset = strategy_repository.get_version(selection_id, selection_version)
    if not asset or asset.get("kind") != StrategyKind.SELECTION.value:
        raise ValueError("组合绑定的选债策略版本不存在或类型错误")
    if asset.get("lifecycle") == "disabled":
        raise ValueError("组合绑定的选债策略版本已停用")
    selection = asset["snapshot"].get("definition") or {}
    filters = selection.get("filters") or {}
    weights = (selection.get("ranking") or {}).get("weights") or {}
    enabled_rules = selection.get("factors") or {}
    market_state = "not_checked"
    market_block_reason = ""
    if enabled_rules.get("market_regime", False):
        from .fusion_paper_engine import growth_index_market_gate
        market_gate = growth_index_market_gate()
        if not market_gate.get("available"):
            raise ValueError("市场状态数据不可用，不能执行启用了市场过滤的选债策略：" + str(market_gate.get("reason") or "未知原因"))
        if market_gate.get("risk_off") and market_gate.get("five_minute_warning"):
            market_state = "high_risk"
        elif market_gate.get("risk_off"):
            market_state = "bear"
        elif market_gate.get("buy_environment"):
            market_state = "bull"
        else:
            market_state = "range"
        allowed_states = selection.get("market_states") or ["bull", "range"]
        if market_state not in allowed_states:
            market_block_reason = f"当前市场状态为{market_state}，不在策略允许范围"
    spot = _fetch_spot()
    ranked = paper_watchlist.rank_watchlist_candidates(spot, limit=1000)
    candidates = list(ranked.get("candidates") or [])
    accepted, excluded = [], list(ranked.get("excluded") or [])
    source_candidate_count = len(candidates) + len(excluded)
    for item in candidates:
        reasons = list(item.get("reasons") or [])
        if market_block_reason:
            reasons.append(market_block_reason)
        code = str(item.get("code") or "")
        amount = float(item.get("amount") or 0)
        price = float(item.get("price") or 0)
        premium = float(item.get("premium") or 0)
        if amount < float(filters.get("min_amount", 0) or 0):
            reasons.append("成交额低于策略下限")
        if price < float(filters.get("min_price", 0) or 0):
            reasons.append("转债价格低于策略下限")
        if filters.get("max_price") is not None and price > float(filters.get("max_price")):
            reasons.append("转债价格高于策略上限")
        if filters.get("max_premium") is not None and premium > float(filters.get("max_premium")):
            reasons.append("溢价率超过策略上限")
        if filters.get("require_stock_linkage") and item.get("stock_linkage") == "bond_up_stock_weak":
            reasons.append("正股走弱而转债走强，存在补跌风险")
        min_history_days = int(filters.get("min_history_days", 0) or 0)
        needs_daily = min_history_days > 0 or enabled_rules.get("prior_2day_price_volume", False)
        daily = store.load_daily("bond", code) if needs_daily else None
        history_missing = bool(min_history_days > 0 and (daily is None or len(daily) < min_history_days))
        if history_missing:
            reasons.append(f"日线历史不足{min_history_days}个交易日")
        daily_closes = pd.to_numeric(daily["close"], errors="coerce").dropna() if daily is not None and "close" in daily else pd.Series(dtype=float)
        daily_volumes = pd.to_numeric(daily["volume"], errors="coerce").dropna() if daily is not None and "volume" in daily else pd.Series(dtype=float)
        prior_2day_score = 0.0
        if len(daily_closes) >= 3:
            prior_return = float(daily_closes.iloc[-1] / daily_closes.iloc[-3] - 1)
            prior_volume_ratio = (
                float(daily_volumes.iloc[-1] / daily_volumes.iloc[-3:-1].mean())
                if len(daily_volumes) >= 3 and float(daily_volumes.iloc[-3:-1].mean()) > 0 else 0.0
            )
            price_component = 5.0 if prior_return > 0 else 3.0 if prior_return >= -0.01 else 0.0
            volume_component = 5.0 if prior_volume_ratio >= 1.2 else 3.0 if prior_volume_ratio >= 1 else 1.0
            prior_2day_score = price_component + volume_component
        elif enabled_rules.get("prior_2day_price_volume", False):
            history_missing = True
            reasons.append("前两日量价数据不足，无法确认短线结构")
        structure_score = 10.0 if item.get("higher_high_higher_low_15m") else 0.0
        second_bottom_score = 10.0 if item.get("second_bottom_confirmed_15m") else 0.0
        if item.get("profile_known") is False:
            reasons.append("债券档案缺失，暂不纳入自动监控")
        hard_excluded = any(x in reasons for x in (
            "成交额低于策略下限", "转债价格低于策略下限", "转债价格高于策略上限",
            "溢价率超过策略上限", "正股走弱而转债走强，存在补跌风险",
            "债券档案缺失，暂不纳入自动监控",
        )) or history_missing or bool(market_block_reason)
        if hard_excluded:
            excluded.append({"code": code, "name": item.get("name"), "reasons": reasons})
            continue
        score_item = dict(item)
        score_parts = dict(item.get("score_parts") or {})
        score_parts["prior_2day_price_volume"] = prior_2day_score
        score_parts["higher_high_higher_low"] = structure_score
        score_parts["second_bottom_15m"] = second_bottom_score
        score_item["score_parts"] = score_parts
        score = _weighted_score(score_item, weights, enabled_rules)
        accepted.append({**score_item, "score": score, "reasons": reasons})
    accepted.sort(key=lambda x: (float(x["score"]), float(x.get("amount") or 0)), reverse=True)
    selected = accepted[:10]
    # Accepted candidates outside the top ten are also exclusions and must carry an explicit reason.
    ranked_out = []
    for rank, item in enumerate(accepted[10:], start=11):
        ranked_out.append({**item, "excluded": True,
                           "reasons": list(item.get("reasons") or [])
                           + [f"综合评分排名第{rank}，未进入前10名"]})
    persisted_items = accepted[:10] + ranked_out + [
        {**item, "score": float(item.get("score") or 0), "excluded": True}
        for item in excluded
    ]
    as_of = str(ranked.get("as_of") or datetime.now(timezone.utc).isoformat())
    rule_version = str(asset["digest"])
    run_id = uuid.uuid4().hex
    state = "ready" if len(selected) == 10 else "insufficient_candidates"
    reason = "" if len(selected) == 10 else f"符合条件的候选仅{len(selected)}只，未达到10只；不应自动启动该组合"
    excluded_count = max(0, len(persisted_items) - len(selected))
    ensure_schema()
    conn = store.connect()
    conn.execute("BEGIN IMMEDIATE")
    try:
        previous_run = conn.execute(
            """SELECT run_id FROM strategy_combo_selection_run
               WHERE combination_id=? AND combination_version=?
               ORDER BY created_at DESC LIMIT 1""",
            (combination_id, int(version)),
        ).fetchone()
        previous_rows = conn.execute(
            """SELECT code,rank_order FROM strategy_combo_selection_item
               WHERE run_id=? AND selected=1 ORDER BY rank_order""",
            (previous_run[0],),
        ).fetchall() if previous_run else []
        previous_ranks = {str(row[0]): int(row[1]) for row in previous_rows}
        current_ranks = {str(item.get("code") or ""): rank
                         for rank, item in enumerate(accepted[:10], start=1)}
        current_reasons = {str(item.get("code") or ""): "；".join(item.get("reasons") or [])
                           for item in persisted_items}
        conn.execute(
            """INSERT INTO strategy_combo_selection_run
               (run_id,combination_id,combination_version,selection_strategy_id,selection_version,
                as_of,rule_version,market_state,candidate_count,excluded_count,selected_count,state,reason,created_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (run_id, combination_id, int(version), selection_id, selection_version, as_of,
             rule_version, market_state, source_candidate_count, excluded_count, len(selected), state, reason,
             datetime.now(timezone.utc).isoformat()),
        )
        for rank, item in enumerate(persisted_items, start=1):
            is_selected = rank <= 10 and not bool(item.get("excluded"))
            conn.execute(
                """INSERT INTO strategy_combo_selection_item
                   (run_id,code,name,rank_order,selected,score,score_parts_json,reasons_json,snapshot_json)
                   VALUES(?,?,?,?,?,?,?,?,?)""",
                (run_id, str(item.get("code") or ""), str(item.get("name") or ""), rank,
                 1 if is_selected else 0, float(item["score"]),
                 json.dumps(item.get("score_parts") or {}, ensure_ascii=False, sort_keys=True),
                 json.dumps(item.get("reasons") or [], ensure_ascii=False),
                 json.dumps(item, ensure_ascii=False, sort_keys=True, default=str)),
            )
        now_created = datetime.now(timezone.utc).isoformat()
        for code in sorted(set(previous_ranks) | set(current_ranks)):
            old_rank = previous_ranks.get(code)
            new_rank = current_ranks.get(code)
            if old_rank is None:
                change_type = "entered"
                reason_text = "新进入组合前10名；" + current_reasons.get(code, "")
            elif new_rank is None:
                change_type = "removed"
                reason_text = current_reasons.get(code) or "本次未进入候选范围或未达到前10名"
            elif old_rank != new_rank:
                change_type = "rank_changed"
                reason_text = f"排名由第{old_rank}名调整为第{new_rank}名"
            else:
                continue
            conn.execute(
                """INSERT INTO strategy_combo_selection_change
                   (combination_id,combination_version,from_run_id,to_run_id,code,change_type,
                    previous_rank,new_rank,reason,created_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (combination_id, int(version), previous_run[0] if previous_run else None,
                 run_id, code, change_type, old_rank, new_rank, reason_text, now_created),
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise

    # Mirror the complete server-generated selection result into V2's immutable
    # monitor-pool evidence store. This includes selected, rank-excluded and
    # hard-filtered candidates; the older selection tables remain the source
    # for the existing V1 UI/history during migration.
    monitor_snapshot_id = None
    monitor_snapshot_error = None
    try:
        import os
        import hashlib
        from backend.strategy_v2.infrastructure.monitor_pool_repository import MonitorPoolRepository
        universe_revision = hashlib.sha256(json.dumps({
            "as_of": as_of,
            "candidate_symbols": sorted(
                str(item.get("code") or "").strip()
                for item in persisted_items if str(item.get("code") or "").strip()
            ),
            "selection_rule_hash": rule_version,
            "source": "paper_watchlist.rank_watchlist_candidates",
        }, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
        members = []
        for rank, item in enumerate(persisted_items, start=1):
            code = str(item.get("code") or "").strip()
            if not code:
                continue
            reasons = list(item.get("reasons") or [])
            selected_flag = rank <= 10 and not bool(item.get("excluded"))
            blocked = any(
                ("风控" in str(reason)) or ("市场状态" in str(reason))
                or ("赎回" in str(reason)) or ("到期" in str(reason))
                for reason in reasons
            )
            members.append({
                "symbol": code,
                "membership": "selected" if selected_flag else "blocked" if blocked else "excluded",
                "score": float(item.get("score") or 0.0),
                "rank": rank,
                "reason_code": (
                    "SELECTED_TOP10" if selected_flag else
                    "SELECTION_BLOCKED" if blocked else "SELECTION_FILTERED"
                ),
                "reasons": reasons,
                "evidence": {
                    "name": str(item.get("name") or ""),
                    "score_parts": item.get("score_parts") or {},
                    "selection_snapshot": item,
                    "combination_id": combination_id,
                    "combination_version": int(version),
                    "selection_strategy_id": selection_id,
                    "selection_strategy_version": selection_version,
                    "selection_rule_hash": rule_version,
                    "universe_revision": universe_revision,
                    "market_state": market_state,
                },
            })
        if members:
            monitor_snapshot = MonitorPoolRepository(
                os.getenv("STRATEGY_V2_DB_PATH", "data_cache/strategy_v2.db")
            ).record_snapshot(
                pool_id=f"combination:{combination_id}:v{int(version)}",
                as_of=as_of,
                source="stock_analysis.strategy_selection.run_combination_selection",
                universe_revision=universe_revision,
                members=members,
                run_id=run_id,
            )
            monitor_snapshot_id = monitor_snapshot["pool_snapshot_id"]
        else:
            monitor_snapshot_error = "selection result contained no auditable candidate members"
    except Exception as exc:
        # Never hide a split-brain result: selection is already committed in
        # the legacy store, so expose the failed V2 mirror explicitly.
        monitor_snapshot_error = f"{type(exc).__name__}: {exc}"
    return {
        "run_id": run_id, "combination_id": combination_id, "combination_version": int(version),
        "selection_strategy_id": selection_id, "selection_version": selection_version,
        "as_of": as_of, "rule_version": rule_version, "market_state": market_state,
        "candidate_count": source_candidate_count, "excluded_count": excluded_count, "selected_count": len(selected), "state": state, "reason": reason,
        "monitor_pool_snapshot_id": monitor_snapshot_id,
        "monitor_pool_snapshot_error": monitor_snapshot_error,
        "change_count": len(set(previous_ranks) | set(current_ranks)) - sum(
            1 for code in set(previous_ranks) & set(current_ranks)
            if previous_ranks[code] == current_ranks[code]
        ),
        "items": [{
            "code": str(item.get("code") or ""), "name": str(item.get("name") or ""),
            "rank": rank, "score": float(item["score"]),
            "reasons": list(item.get("reasons") or []),
            "score_parts": item.get("score_parts") or {}, "snapshot": item,
        } for rank, item in enumerate(accepted[:10], start=1)],
    }


def get_combination_selection_pool(combination_id: str, version: int | None = None) -> dict[str, Any]:
    ensure_schema()
    conn = store.connect()
    runs = conn.execute(
        """SELECT run_id,combination_id,combination_version,selection_strategy_id,selection_version,
                  as_of,rule_version,market_state,candidate_count,excluded_count,selected_count,state,reason,created_at
           FROM strategy_combo_selection_run WHERE combination_id=?
             AND (? IS NULL OR combination_version=?)
           ORDER BY created_at DESC LIMIT 30""", (combination_id, version, version),
    ).fetchall()
    history = [{
        "run_id": row[0], "combination_id": row[1], "combination_version": int(row[2]),
        "selection_strategy_id": row[3], "selection_version": int(row[4]), "as_of": row[5],
        "rule_version": row[6], "market_state": row[7],
        "candidate_count": int(row[8]), "excluded_count": int(row[9]), "selected_count": int(row[10]),
        "state": row[11], "reason": row[12], "created_at": row[13],
    } for row in runs]
    current = None
    if runs:
        row = runs[0]
        items = conn.execute(
            """SELECT code,name,rank_order,selected,score,score_parts_json,reasons_json,snapshot_json
               FROM strategy_combo_selection_item WHERE run_id=?
               ORDER BY selected DESC,rank_order""", (row[0],),
        ).fetchall()
        current = {
            "run_id": row[0], "combination_id": row[1], "combination_version": int(row[2]),
            "selection_strategy_id": row[3], "selection_version": int(row[4]),
            "as_of": row[5], "rule_version": row[6], "market_state": row[7],
            "candidate_count": int(row[8]), "excluded_count": int(row[9]),
            "selected_count": int(row[10]), "state": row[11], "reason": row[12], "created_at": row[13],
            "items": [{
                "code": item[0], "name": item[1], "rank": int(item[2]),
                "selected": bool(item[3]), "status": "selected" if bool(item[3]) else "excluded",
                "score": float(item[4]), "score_parts": json.loads(item[5] or "{}"),
                "reasons": json.loads(item[6] or "[]"), "snapshot": json.loads(item[7] or "{}"),
            } for item in items],
            "selected_items": [{
                "code": item[0], "name": item[1], "rank": int(item[2]), "score": float(item[4]),
                "score_parts": json.loads(item[5] or "{}"), "reasons": json.loads(item[6] or "[]"),
                "snapshot": json.loads(item[7] or "{}"),
            } for item in items if bool(item[3])],
            "excluded_items": [{
                "code": item[0], "name": item[1], "rank": int(item[2]), "score": float(item[4]),
                "score_parts": json.loads(item[5] or "{}"), "reasons": json.loads(item[6] or "[]"),
                "snapshot": json.loads(item[7] or "{}"),
            } for item in items if not bool(item[3])],
        }
    change_rows = conn.execute(
        """SELECT change_id,from_run_id,to_run_id,code,change_type,previous_rank,new_rank,reason,created_at
           FROM strategy_combo_selection_change
           WHERE combination_id=? AND (? IS NULL OR combination_version=?)
           ORDER BY created_at DESC,change_id DESC LIMIT 200""",
        (combination_id, version, version),
    ).fetchall()
    changes = [{
        "change_id": int(row[0]), "from_run_id": row[1], "to_run_id": row[2],
        "code": row[3], "change_type": row[4], "previous_rank": row[5],
        "new_rank": row[6], "reason": row[7], "created_at": row[8],
    } for row in change_rows]
    return {"current": current, "history": history, "changes": changes}


def _forward_performance_from_frame(daily, base_price: float, as_of: str) -> dict[str, Any]:
    """Evaluate only completed daily bars strictly after the selection timestamp's date."""
    if base_price <= 0:
        return {"state": "invalid_base_price", "horizons": {}}
    if daily is None or daily.empty or "date" not in daily.columns:
        return {"state": "no_daily_data", "horizons": {}}
    frame = daily.copy()
    frame["date"] = pd.to_datetime(frame["date"], errors="coerce")
    frame = frame.dropna(subset=["date"]).sort_values("date")
    selection_date = pd.Timestamp(as_of).date()
    frame = frame[frame["date"].dt.date > selection_date].reset_index(drop=True)
    horizons: dict[str, Any] = {}
    for days in (1, 3, 5):
        key = f"{days}d"
        window = frame.head(days)
        if len(window) < days:
            horizons[key] = {
                "state": "pending", "available_days": int(len(window)), "required_days": days,
                "close_return_pct": None, "max_return_pct": None, "min_return_pct": None,
            }
            continue
        closes = pd.to_numeric(window["close"], errors="coerce").dropna()
        highs = pd.to_numeric(window["high"], errors="coerce").dropna()
        lows = pd.to_numeric(window["low"], errors="coerce").dropna()
        if len(closes) < days or len(highs) < days or len(lows) < days:
            horizons[key] = {
                "state": "incomplete_data", "available_days": int(len(window)), "required_days": days,
                "close_return_pct": None, "max_return_pct": None, "min_return_pct": None,
            }
            continue
        horizons[key] = {
            "state": "ready", "available_days": days, "required_days": days,
            "start_date": str(window["date"].iloc[0].date()),
            "end_date": str(window["date"].iloc[-1].date()),
            "close_return_pct": round((float(closes.iloc[-1]) / base_price - 1) * 100, 4),
            "max_return_pct": round((float(highs.max()) / base_price - 1) * 100, 4),
            "min_return_pct": round((float(lows.min()) / base_price - 1) * 100, 4),
        }
    return {"state": "ready" if any(x.get("state") == "ready" for x in horizons.values()) else "pending",
            "horizons": horizons}


def _forward_performance(code: str, base_price: float, as_of: str) -> dict[str, Any]:
    """Single-code wrapper retained for focused tests and diagnostics."""
    return _forward_performance_from_frame(store.load_daily("bond", code), base_price, as_of)


def _forward_performance_batch(candidates: list[dict[str, Any]], as_of: str) -> dict[str, dict[str, Any]]:
    """Load all forward daily bars in one indexed query instead of one query per candidate."""
    codes = sorted({str(item.get("code") or "") for item in candidates if item.get("code")})
    if not codes:
        return {}
    selection_date = pd.Timestamp(as_of).date().isoformat()
    placeholders = ",".join("?" for _ in codes)
    conn = store.connect()
    rows = conn.execute(
        f"""SELECT code,date,close,high,low FROM daily_bar
            WHERE asset=? AND code IN ({placeholders}) AND date>?
            ORDER BY code,date""",
        ("bond", *codes, selection_date),
    ).fetchall()
    grouped: dict[str, list[dict[str, Any]]] = {code: [] for code in codes}
    for row in rows:
        grouped.setdefault(str(row[0]), []).append({
            "date": row[1], "close": row[2], "high": row[3], "low": row[4],
        })
    output = {}
    for item in candidates:
        code = str(item.get("code") or "")
        base_price = float(item.get("snapshot", {}).get("price") or 0)
        output[code] = _forward_performance_from_frame(
            pd.DataFrame(grouped.get(code) or []), base_price, as_of
        )
    return output

def review_combination_selection_run(combination_id: str, run_id: str) -> dict[str, Any]:
    ensure_schema()
    conn = store.connect()
    run = conn.execute(
        """SELECT combination_version,as_of,selected_count,state,market_state
           FROM strategy_combo_selection_run WHERE run_id=? AND combination_id=?""",
        (run_id, combination_id),
    ).fetchone()
    if not run:
        raise ValueError("该组合的选债快照不存在")
    rows = conn.execute(
        """SELECT code,selected,rank_order,score,snapshot_json
           FROM strategy_combo_selection_item WHERE run_id=? ORDER BY rank_order""",
        (run_id,),
    ).fetchall()
    candidates = []
    for row in rows:
        snapshot = json.loads(row[4] or "{}")
        candidates.append({
            "code": row[0], "selected": bool(row[1]), "rank": int(row[2]),
            "score": float(row[3]), "snapshot": snapshot,
        })
    forward_map = _forward_performance_batch(candidates, run[1])
    for item in candidates:
        item["forward_performance"] = forward_map.get(item["code"], {"state": "no_daily_data", "horizons": {}})
    selected_rows = [item for item in candidates if item["selected"]]
    performance_summary: dict[str, Any] = {}
    for horizon in ("1d", "3d", "5d"):
        values = [
            item["forward_performance"]["horizons"][horizon]["close_return_pct"]
            for item in selected_rows
            if item["forward_performance"]["horizons"].get(horizon, {}).get("state") == "ready"
        ]
        performance_summary[horizon] = {
            "sample_count": len(values),
            "average_close_return_pct": round(sum(values) / len(values), 4) if values else None,
            "positive_ratio_pct": round(sum(value > 0 for value in values) / len(values) * 100, 2) if values else None,
        }
    return {
        "run_id": run_id, "combination_id": combination_id,
        "combination_version": int(run[0]), "as_of": run[1],
        "selected_count": int(run[2]), "state": run[3], "market_state": run[4],
        "candidates": candidates, "selected_performance_summary": performance_summary,
        "performance_basis": "按选债时点之后的下一个交易日起，使用已落库日线收盘/最高/最低价计算；未满对应交易日数显示待观察",
    }
