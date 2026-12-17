# -*- coding: utf-8 -*-
"""Legacy strategy-set adapter into typed selection/buy/sell/risk assets.

This is a lossless, read-only-source migration: rs_* definitions are never modified.
Imported assets remain RESEARCH and cannot be paper-enabled or approved implicitly.
"""
from __future__ import annotations

from typing import Any

from . import strategy_repository, strategy_set_presets
from .strategy_domain import StrategyKind, StrategyLifecycle, StrategyVersion


def _asset(strategy_id: str, kind: StrategyKind, name: str, description: str,
           definition: dict[str, Any]) -> dict[str, Any]:
    existing = strategy_repository.get_version(strategy_id, 1)
    if existing:
        if existing.get("kind") != kind.value:
            raise ValueError(f"迁移目标ID类型冲突：{strategy_id}")
        snapshot = existing.get("snapshot") or {}
        if snapshot.get("definition") != definition or snapshot.get("parameters") != {}:
            raise ValueError(f"迁移目标已存在但V1源规则快照不一致：{strategy_id}@v1")
        return {"strategy_id": strategy_id, "version": 1, "created": False,
                "kind": kind.value, "digest": existing["digest"]}
    saved = strategy_repository.create_version(
        StrategyVersion(
            strategy_id=strategy_id, version=1, kind=kind,
            lifecycle=StrategyLifecycle.RESEARCH,
            definition=definition, parameters={},
        ),
        name=name, description=description, actor="legacy-migration",
        reason="从strategy_set_presets导入；原rs_*策略集保持不变",
    )
    return {"strategy_id": strategy_id, "version": 1, "created": True,
            "kind": kind.value, "digest": saved["digest"]}


def migrate_strategy_set_presets() -> dict[str, Any]:
    """Import all six built-in strategy sets as 24 separately versioned typed assets."""
    results = []
    for preset in strategy_set_presets.PRESETS:
        source = preset.to_definition()
        rules = dict(source.get("rules") or {})
        selection = dict(source.get("selection") or {})
        account = dict(source.get("account") or {})
        base = preset.strategy_id
        common = {
            "legacy_source": "strategy_set_presets",
            "legacy_strategy_id": base,
            "legacy_version": 1,
            "regularities": preset.regularities,
        }
        results.append(_asset(
            f"{base}.selection", StrategyKind.SELECTION,
            f"{preset.name} · 选债", preset.description,
            {**common, "target_count": 10, "legacy_pool_size": int(selection.get("pool_size", 8)),
             "selection": selection, "factors": {
                 "opening_15m_strength": True, "prior_2day_price_volume": True,
                 "macd_acceleration": True, "kdj_bottom_turn": True,
                 "higher_high_higher_low": True, "stock_bond_relative_strength": True,
                 "second_bottom_confirmation": False, "market_regime": False,
             }, "market_states": ["bull", "range"], "selection_rules": {
                 "min_amount": selection.get("min_amount"),
                 "min_hist_days": selection.get("min_hist_days"),
                 "weights": selection.get("weights", {}),
             }},
        ))
        buy_keys = (
            "entry_style", "entry_phases", "j_bottom", "j_decel", "j_decel_drop",
            "k_bottom_max", "vol_ratio_min", "require_above_ma20", "require_stock_strong",
            "require_stock_entry", "stock_strong_day_ret", "gate_mode", "gate_vol_ratio",
            "no_buy_before", "last_entry", "tranches", "panic_drop_pct",
            "panic_vol_ratio", "panic_confirm_vol_ratio", "habit_window_minutes",
            "habit_afternoon_buy",
        )
        sell_keys = (
            "j_top", "k_top", "green_mode", "require_break_prev_low",
            "exit_on_index_green", "stop_loss_pct", "take_profit_pct",
            "max_hold_bars", "reentry_cooldown_bars", "max_rounds_per_day",
            "force_exit", "habit_morning_high", "habit_late_exit",
        )
        results.append(_asset(
            f"{base}.buy", StrategyKind.BUY, f"{preset.name} · 买入",
            "由旧策略集入场规则拆分；保留原规则参数及来源指纹",
            {**common, "timeframe": "5m+15m", "entry_rules": {k: rules[k] for k in buy_keys if k in rules},
             "legacy_rules_snapshot": rules},
        ))
        results.append(_asset(
            f"{base}.sell", StrategyKind.SELL, f"{preset.name} · 卖出",
            "由旧策略集退出规则拆分；保留原规则参数及来源指纹",
            {**common, "timeframe": "5m+15m", "exit_rules": {k: rules[k] for k in sell_keys if k in rules},
             "legacy_rules_snapshot": rules},
        ))
        risk_keys = ("stop_loss_pct", "take_profit_pct", "max_daily_loss_ratio",
                     "max_trade_risk_ratio", "max_single_position_ratio",
                     "max_total_exposure", "max_participation", "order_valid_minutes", "lot_size")
        results.append(_asset(
            f"{base}.risk", StrategyKind.RISK, f"{preset.name} · 风控",
            "由旧策略集账户参数及交易风险规则拆分；不自动授予交易权限",
            {**common, "account": account,
             "risk_rules": {k: account[k] for k in risk_keys if k in account},
             "risk_rules_from_entry_engine": {
                 k: rules[k] for k in ("stop_loss_pct", "take_profit_pct", "max_hold_bars")
                 if k in rules
             }},
        ))
    return {
        "created": sum(bool(x["created"]) for x in results),
        "total": len(results),
        "assets": results,
        "approval_granted": False,
        "paper_enabled": False,
        "note": "只导入六套策略集的规则快照；旧策略集和模拟账本未修改，导入资产仍处于research状态。",
    }

def migrate_strategy_sets_and_build_combinations() -> dict[str, Any]:
    """Import six legacy presets as 24 typed assets and build six draft combinations.

    This operation is idempotent and does not enable approval, paper execution,
    engine startup, or account creation. Source preset versions remain unchanged.
    """
    from . import strategy_repository

    imported = migrate_strategy_set_presets()
    combinations = []
    for preset in strategy_set_presets.PRESETS:
        base = preset.strategy_id
        combo_id = f"{base}.combo"
        existing = strategy_repository.get_version(combo_id, 1)
        refs = {
            kind: {"strategy_id": f"{base}.{kind}", "version": 1}
            for kind in ("selection", "buy", "sell", "risk")
        }
        account = preset.account
        account_config = {
            "initial_cash": float(account.initial_cash),
            "max_single_position_pct": float(account.max_single_position_ratio) * 100.0,
            "max_total_exposure_pct": float(account.max_total_exposure) * 100.0,
            "max_trade_loss_pct": min(2.0, float(account.max_trade_risk_ratio) * 100.0),
            "max_drawdown_pct": 8.0,
        }
        execution = {
            "max_participation": float(account.max_participation),
            "order_valid_minutes": int(account.order_valid_minutes),
            "lot_size": int(account.lot_size),
            "legacy_source": "strategy_set_presets",
            "legacy_strategy_id": base,
            "legacy_version": 1,
            "migration_status": "draft_requires_rule_parity",
        }
        if existing:
            definition = (existing.get("snapshot") or {}).get("definition") or {}
            if (definition.get("refs") != refs
                    or definition.get("account") != account_config
                    or definition.get("execution") != execution):
                raise ValueError(f"组合迁移目标已存在但引用不一致或执行参数不一致: {combo_id}@v1")
            combinations.append({
                "strategy_id": combo_id, "version": 1, "created": False,
                "lifecycle": existing.get("lifecycle"), "refs": refs,
            })
            continue
        created = strategy_repository.create_four_part_combination_version(
            combination_id=combo_id,
            name=f"{preset.name} · V2组合",
            description=(
                f"由V1策略集 {base}@v1 拆分迁移；规律：{preset.regularities}。"
                "当前为研究草稿，必须完成V1/V2规则逐项对照和回测后才能申请审批。"
            ),
            version=1,
            refs=refs,
            account=account_config,
            execution=execution,
            actor="legacy-migration",
            reason="V1六套策略预设迁移并创建四策略组合草稿",
        )
        combinations.append({
            "strategy_id": combo_id, "version": 1, "created": True,
            "lifecycle": created.get("lifecycle"), "refs": refs,
        })
    return {
        "assets": imported,
        "combinations": combinations,
        "combination_created": sum(bool(item["created"]) for item in combinations),
        "approval_granted": False,
        "paper_enabled": False,
        "engine_started": False,
        "note": "仅创建研究资产和草稿组合；未创建模拟账户、未启动引擎、未授予审批权限。",
    }
