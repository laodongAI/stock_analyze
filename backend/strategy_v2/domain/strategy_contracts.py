"""Validated, versioned contracts for V2 selection, entry, exit and risk assets."""
from __future__ import annotations

import math
from typing import Any, Mapping

CONTRACT_SCHEMA_VERSION = 1
CONTRACT_TYPES = {
    "selection": "selection_scoring",
    "buy": "entry_state_machine",
    "sell": "exit_state_machine",
    "risk": "risk_policy",
}


class StrategyContractError(ValueError):
    pass


def _finite_number(value: Any, field: str, *, minimum: float | None = None,
                   maximum: float | None = None) -> float:
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(float(value)):
        raise StrategyContractError(f"{field} 必须是有限数值")
    result = float(value)
    if minimum is not None and result < minimum:
        raise StrategyContractError(f"{field} 不能小于 {minimum}")
    if maximum is not None and result > maximum:
        raise StrategyContractError(f"{field} 不能大于 {maximum}")
    return result


def validate_native_contract(strategy_type: str, contract: Mapping[str, Any]) -> dict[str, Any]:
    if strategy_type not in CONTRACT_TYPES:
        raise StrategyContractError(f"不支持的策略类型: {strategy_type}")
    if not isinstance(contract, Mapping):
        raise StrategyContractError("strategy contract 必须是对象")
    if contract.get("schema_version") != CONTRACT_SCHEMA_VERSION:
        raise StrategyContractError("strategy contract schema_version 不匹配")
    if contract.get("contract_type") != CONTRACT_TYPES[strategy_type]:
        raise StrategyContractError("strategy contract 类型与资产类型不一致")
    source = contract.get("source")
    source_version = source.get("version") if isinstance(source, Mapping) else None
    if (not isinstance(source, Mapping) or not source.get("strategy_id")
            or not isinstance(source_version, int) or isinstance(source_version, bool)
            or source_version < 1):
        raise StrategyContractError("缺少精确的 V1 来源身份或正整数版本")
    mappings = contract.get("rule_mappings")
    if not isinstance(mappings, list):
        raise StrategyContractError("rule_mappings 必须是数组")
    for index, item in enumerate(mappings):
        if not isinstance(item, Mapping) or item.get("status") not in {"exact", "different", "unsupported"}:
            raise StrategyContractError(f"rule_mappings[{index}] 状态无效")
        if not item.get("source_path") or "source_value" not in item:
            raise StrategyContractError(f"rule_mappings[{index}] 缺少源规则证据")
    parity = contract.get("parity")
    if not isinstance(parity, Mapping) or parity.get("status") not in {"not_proven", "proven"}:
        raise StrategyContractError("parity 状态无效")
    if parity.get("status") != "proven" and int(parity.get("exact", -1)) != 0:
        raise StrategyContractError("未完成逐项行为验证时 exact 必须为 0")
    required_features = contract.get("required_features", [])
    required_timeframes = contract.get("required_timeframes", [])
    if (not isinstance(required_features, list)
            or any(not isinstance(item, str) or not item for item in required_features)):
        raise StrategyContractError("required_features 必须是非空字符串数组")
    if (not isinstance(required_timeframes, list)
            or any(not isinstance(item, str) or not item for item in required_timeframes)):
        raise StrategyContractError("required_timeframes 必须是字符串数组")

    if strategy_type == "selection":
        if contract.get("target_count") != 10:
            raise StrategyContractError("选债目标必须为 10 只")
        factors = contract.get("score_factors")
        if not isinstance(factors, list) or not factors:
            raise StrategyContractError("选债评分因子不能为空")
        names: set[str] = set()
        total_weight = 0.0
        for item in factors:
            if not isinstance(item, Mapping) or not isinstance(item.get("factor"), str):
                raise StrategyContractError("评分因子结构无效")
            if item["factor"] in names:
                raise StrategyContractError("评分因子不能重复")
            names.add(item["factor"])
            total_weight += _finite_number(item.get("weight"), "score_factor.weight", minimum=0.0)
        if total_weight <= 0:
            raise StrategyContractError("评分因子权重合计必须大于 0")
        filters = contract.get("filters")
        if not isinstance(filters, Mapping):
            raise StrategyContractError("选债 filters 必须是对象")
        for key, value in filters.items():
            if value is None:
                continue
            if key == "require_stock_linkage":
                if not isinstance(value, bool):
                    raise StrategyContractError("filters.require_stock_linkage 必须是布尔值")
            else:
                _finite_number(value, f"filters.{key}", minimum=0.0)
        evidence = contract.get("required_evidence")
        if not isinstance(evidence, list) or not {
            "candidate_universe", "factor_values", "factor_scores",
            "exclusion_reasons", "selected_top_10", "market_snapshot_id",
        }.issubset(set(evidence)):
            raise StrategyContractError("选债结果必须包含候选、评分、排除理由、前十名和行情快照证据")

    elif strategy_type == "buy":
        phases = contract.get("phases")
        if not isinstance(phases, list) or not phases or any(x not in {"PRE", "AT", "POST"} for x in phases):
            raise StrategyContractError("买入相位必须是 PRE/AT/POST")
        if not {"5m", "15m"}.issubset(set(contract.get("timeframes") or [])):
            raise StrategyContractError("买入策略必须支持 5m 和 15m")
        if contract.get("signal_bar_policy") != "completed_bar_only":
            raise StrategyContractError("买入信号只能使用已完成 Bar")
        if contract.get("fill_policy") != "next_executable_bar_only":
            raise StrategyContractError("买入成交必须发生在下一可执行 Bar")
        parameters = contract.get("parameters")
        if not isinstance(parameters, Mapping):
            raise StrategyContractError("买入参数必须是对象")
        tranches = contract.get("tranches")
        if not isinstance(tranches, (list, tuple)) or not tranches:
            raise StrategyContractError("分批建仓配置不能为空")
        total = 0.0
        for item in tranches:
            if not isinstance(item, (list, tuple)) or len(item) != 2:
                raise StrategyContractError("分批建仓项必须是(比例,名称)")
            total += _finite_number(item[0], "tranche.ratio", minimum=0.0)
        if total > 1.0 + 1e-9:
            raise StrategyContractError("分批建仓比例合计不能超过 100%")

    elif strategy_type == "sell":
        if not {"5m", "15m", "30m"}.issubset(set(contract.get("timeframes") or [])):
            raise StrategyContractError("卖出策略必须保留 5m/15m/30m 周期")
        if not contract.get("priority") or not contract.get("states"):
            raise StrategyContractError("卖出状态机必须声明退出优先级和状态")
        if not isinstance(contract.get("parameters"), Mapping):
            raise StrategyContractError("卖出参数必须是对象")

    elif strategy_type == "risk":
        limits = contract.get("limits")
        if not isinstance(limits, Mapping):
            raise StrategyContractError("风控 limits 必须是对象")
        _finite_number(limits.get("max_trade_loss_pct"), "max_trade_loss_pct", minimum=0.0, maximum=2.0)
        _finite_number(limits.get("max_single_position_pct"), "max_single_position_pct", minimum=0.0, maximum=100.0)
        _finite_number(limits.get("max_total_exposure_pct"), "max_total_exposure_pct", minimum=0.0, maximum=100.0)
        _finite_number(limits.get("max_participation"), "max_participation", minimum=0.0, maximum=1.0)
        if limits.get("max_daily_loss_pct") is not None:
            _finite_number(limits.get("max_daily_loss_pct"), "max_daily_loss_pct", minimum=0.0, maximum=100.0)
        _finite_number(limits.get("order_valid_minutes"), "order_valid_minutes", minimum=1.0)
        _finite_number(limits.get("lot_size"), "lot_size", minimum=1.0)
        state_fields = contract.get("required_state_fields")
        if (not isinstance(state_fields, list)
                or any(not isinstance(item, str) or not item for item in state_fields)):
            raise StrategyContractError("required_state_fields 必须是字符串数组")
        if contract.get("missing_data_policy") != "block_new_entry_allow_risk_reduction":
            raise StrategyContractError("风控缺失数据策略必须阻断新开仓并允许风险退出")

    return {
        "valid": True,
        "strategy_type": strategy_type,
        "contract_type": CONTRACT_TYPES[strategy_type],
        "schema_version": CONTRACT_SCHEMA_VERSION,
        "rule_count": len(mappings),
        "exact_count": int(parity.get("exact", 0)),
        "different_count": int(parity.get("different", 0)),
        "unsupported_count": int(parity.get("unsupported", 0)),
        "parity_status": str(parity.get("status")),
    }
