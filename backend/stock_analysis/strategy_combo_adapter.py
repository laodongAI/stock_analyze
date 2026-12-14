# -*- coding: utf-8 -*-
"""Strict compiler for immutable four-part strategy combinations.

This module only compiles supported legacy-derived definitions into a typed plan.
It does not start a Session or enable the legacy global paper ledger: that ledger
is keyed by strategy_id/version and is not safe for independently isolated combos.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from . import strategy_repository
from .strategy_domain import StrategyKind, StrategyLifecycle
from .strategy_set_presets import AccountParams, SelectionParams, StrategySet
from .strategy_set_rules import RuleParams
from .strategy_sell_policy import MacdSellPolicy, compile_sell_policy


_REQUIRED_KINDS = ("selection", "buy", "sell", "risk")
_ALLOWED_LIFECYCLES = {
    StrategyLifecycle.BACKTEST_VALIDATED.value,
    StrategyLifecycle.PAPER_VALIDATING.value,
    StrategyLifecycle.PENDING_APPROVAL.value,
    StrategyLifecycle.APPROVED.value,
}


@dataclass(frozen=True)
class CompiledCombination:
    combination_id: str
    combination_version: int
    strategy_set: StrategySet
    sell_policy: MacdSellPolicy | None
    selection_run_id: str
    runtime_guards: dict[str, float]
    execution_ready: bool
    blockers: tuple[str, ...]


def _version(ref: dict[str, Any], expected_kind: str) -> dict[str, Any]:
    record = strategy_repository.get_version(str(ref.get("strategy_id") or ""),
                                             int(ref.get("version") or 0))
    if not record:
        raise ValueError(f"{expected_kind}策略版本不存在")
    if record["kind"] != expected_kind:
        raise ValueError(f"{expected_kind}策略引用类型不匹配")
    if record["lifecycle"] == StrategyLifecycle.DISABLED.value:
        raise ValueError(f"{expected_kind}策略版本已停用")
    snapshot = record["snapshot"] or {}
    if (snapshot.get("kind") or expected_kind) != expected_kind:
        raise ValueError(f"{expected_kind}策略快照类型不匹配")
    return record


def compile_four_part_combination(combination_id: str, combination_version: int,
                                  selection_run_id: str = "") -> CompiledCombination:
    """Compile only matching, legacy-derived four-part assets; reject lossy mappings."""
    combo = strategy_repository.get_version(combination_id, combination_version)
    if not combo or combo["kind"] != StrategyKind.COMBINATION.value:
        raise ValueError("组合版本不存在或类型错误")
    if combo["lifecycle"] not in _ALLOWED_LIFECYCLES:
        raise ValueError("组合生命周期尚未进入模拟验证/审批阶段")
    definition = (combo["snapshot"] or {}).get("definition") or {}
    refs = definition.get("refs") or {}
    if set(refs) != set(_REQUIRED_KINDS):
        raise ValueError("组合必须精确包含选债、买入、卖出、风控四类策略")
    records = {kind: _version(refs[kind], kind) for kind in _REQUIRED_KINDS}
    payloads = {kind: (records[kind]["snapshot"] or {}).get("definition") or {}
                for kind in _REQUIRED_KINDS}

    # Current engine supports the legacy RuleParams contract. New arbitrary JSON rules
    # must not be silently ignored or partially interpreted.
    legacy_ids = {payloads[k].get("legacy_strategy_id") for k in _REQUIRED_KINDS}
    legacy_versions = {payloads[k].get("legacy_version") for k in _REQUIRED_KINDS}
    if len(legacy_ids) != 1 or None in legacy_ids or legacy_versions != {1}:
        raise ValueError("当前执行适配器仅支持同一旧策略集迁移生成的四类策略版本")
    rules_by_kind = {
        kind: payloads[kind].get("legacy_rules_snapshot")
        for kind in ("buy", "sell")
    }
    if not rules_by_kind["buy"] or not rules_by_kind["sell"]:
        raise ValueError("买入与卖出策略必须保留完整的旧规则快照")
    # Buy and sell assets are independently versioned. Compile entry fields from
    # the buy asset and exit fields from the sell asset; never silently ignore either.
    merged_rules = dict(rules_by_kind["buy"])
    sell_fields = (
        "j_top", "k_top", "green_mode", "require_break_prev_low",
        "exit_on_index_green", "stop_loss_pct", "take_profit_pct",
        "max_hold_bars", "reentry_cooldown_bars", "max_rounds_per_day",
        "force_exit", "habit_morning_high", "habit_late_exit",
    )
    for field in sell_fields:
        if field in rules_by_kind["sell"]:
            merged_rules[field] = rules_by_kind["sell"][field]
    rules = RuleParams.from_dict(merged_rules)
    rules.validate()

    sell_policy = None
    if isinstance(payloads["sell"].get("macd_exit_policy"), dict):
        sell_policy = compile_sell_policy(payloads["sell"])

    selection = payloads["selection"]
    selection_cfg = selection.get("selection") or {}
    selection_rules = selection.get("selection_rules") or {}
    if int(selection.get("target_count") or 0) != 10:
        raise ValueError("选债策略目标数量必须为10")
    weights = selection_rules.get("weights") or selection_cfg.get("weights") or {}
    if not isinstance(weights, dict):
        raise ValueError("选债因子权重格式不合法")
    selection_params = SelectionParams(
        pool_size=10,
        min_amount=float(selection_rules.get("min_amount") or selection_cfg.get("min_amount") or 0),
        min_hist_days=float(selection_rules.get("min_hist_days") or selection_cfg.get("min_hist_days") or 0),
        weights={str(k): float(v) for k, v in weights.items()},
    )

    risk = payloads["risk"]
    account_data = dict(risk.get("account") or {})
    combo_account = dict(definition.get("account") or {})
    if not account_data:
        raise ValueError("风控策略缺少账户参数快照")
    account_data["initial_cash"] = float(combo_account.get(
        "initial_cash", account_data.get("initial_cash", 1_000_000)))
    # Translate percentage-valued combination constraints to the legacy engine's ratios.
    for source, target in (
        ("max_single_position_pct", "max_single_position_ratio"),
        ("max_total_exposure_pct", "max_total_exposure"),
        ("max_trade_loss_pct", "max_trade_risk_ratio"),
    ):
        if source in combo_account:
            account_data[target] = float(combo_account[source]) / 100.0
    allowed_account = set(AccountParams.__dataclass_fields__)
    unknown_account = sorted(set(account_data) - allowed_account)
    if unknown_account:
        raise ValueError(f"当前模拟引擎不支持的账户风控参数：{unknown_account}")
    account = AccountParams(**{
        key: (int(value) if key in ("order_valid_minutes", "lot_size") else float(value))
        for key, value in account_data.items()
    })
    if sell_policy is not None:
        risk_loss_pct = float(account.max_trade_risk_ratio) * 100.0
        if sell_policy.stop_loss_pct > risk_loss_pct + 1e-9:
            raise ValueError(
                f"卖出策略止损上限{sell_policy.stop_loss_pct:.2f}%超过风控策略单笔风险上限{risk_loss_pct:.2f}%"
            )

    risk_rules = dict(risk.get("risk_rules") or {})
    for key in ("stop_loss_pct", "take_profit_pct"):
        if key in risk_rules:
            rules = rules.with_overrides(**{key: float(risk_rules[key])})
    rules.validate()

    # The manual run-scoped executor now uses the isolated ledger and risk preflight.
    # Keep background execution disabled until continuous market subscription, full
    # halt/limit checks, and restart-safe pause/resume are implemented.
    runtime_guards = {
        "max_trade_loss_pct": float(combo_account.get("max_trade_loss_pct", 2)),
        "max_drawdown_pct": float(combo_account.get("max_drawdown_pct", 8)),
        "max_single_position_pct": float(combo_account.get("max_single_position_pct", 15)),
        "max_total_exposure_pct": float(combo_account.get("max_total_exposure_pct", 60)),
    }
    blockers = (
        "当前仅支持人工触发的run_id独立委托与单轮下一Bar撮合，后台执行循环未接通",
        "临停/涨跌停价格边界、成交前完整账户风险重评估和实时行情订阅尚未完成",
        "暂停/恢复、进程重启后的订单与冻结资金一致性恢复尚未完成",
        "行情源尚未提供交易所实时停复牌状态/交易阶段，当前成交规则会失败关闭",
    )
    strategy_set = StrategySet(
        strategy_id=f"combo:{combination_id}",
        name=str(combo["snapshot"].get("name") or combination_id),
        description=str(combo["snapshot"].get("description") or ""),
        regularities="four_part_combination",
        rules=rules,
        selection=selection_params,
        account=account,
    )
    return CompiledCombination(
        combination_id=combination_id,
        combination_version=int(combination_version),
        strategy_set=strategy_set,
        sell_policy=sell_policy,
        selection_run_id=str(selection_run_id or ""),
        runtime_guards=runtime_guards,
        execution_ready=False,
        blockers=blockers,
    )
