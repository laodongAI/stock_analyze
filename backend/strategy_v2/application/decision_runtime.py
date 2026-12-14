"""Shared deterministic decision runtime for historical backtests and paper trading."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
import math
from typing import Any, Mapping

from backend.strategy_v2.domain.builtin_nodes import BUILTIN_NODE_REGISTRY
from backend.strategy_v2.domain.expressions import EvaluationContext, ExpressionEvaluator, TruthValue
from backend.strategy_v2.domain.type_checker import ExpressionTypeChecker
from backend.strategy_v2.infrastructure.strategy_repository import SQLiteStrategyRepository
from backend.strategy_v2.infrastructure.suite_repository import SQLiteSuiteRepository


class SignalType(str, Enum):
    BUY = "BUY"
    SELL = "SELL"
    REDUCE = "REDUCE"
    HOLD = "HOLD"
    BLOCKED = "BLOCKED"


@dataclass(frozen=True, slots=True)
class DecisionContext:
    run_id: str
    snapshot_id: str
    symbol: str
    timeframe: str
    as_of: datetime
    bar_timestamp: datetime
    closed_bar: bool
    features: Mapping[str, Any]
    position_quantity: int = 0
    available_cash: float = 0.0
    risk_state: Mapping[str, Any] = field(default_factory=dict)
    execution_mode: str = "paper"


@dataclass(frozen=True, slots=True)
class DecisionResult:
    signal: SignalType
    reason_code: str
    reason: str
    run_id: str
    snapshot_id: str
    symbol: str
    timeframe: str
    bar_timestamp: datetime
    strategy_bindings: Mapping[str, Mapping[str, Any]]
    evidence: Mapping[str, Any]


class StrategyRuntime:
    """Evaluate a frozen suite snapshot; never resolves mutable latest aliases."""

    def __init__(self, strategy_repository: SQLiteStrategyRepository,
                 suite_repository: SQLiteSuiteRepository) -> None:
        self.strategy_repository = strategy_repository
        self.suite_repository = suite_repository
        self.evaluator = ExpressionEvaluator(BUILTIN_NODE_REGISTRY)
        self.type_checker = ExpressionTypeChecker(BUILTIN_NODE_REGISTRY)

    def evaluate(self, context: DecisionContext) -> DecisionResult:
        def result(signal: SignalType, code: str, reason: str,
                   bindings: Mapping[str, Mapping[str, Any]] | None = None,
                   evidence: Mapping[str, Any] | None = None) -> DecisionResult:
            return DecisionResult(signal, code, reason, context.run_id, context.snapshot_id,
                context.symbol, context.timeframe, context.bar_timestamp,
                bindings or {}, evidence or {})

        if not context.run_id or not context.snapshot_id or not context.symbol or not context.timeframe:
            return result(SignalType.BLOCKED, "CONTEXT_INCOMPLETE", "运行上下文缺少 run/snapshot/symbol/timeframe")
        if context.as_of.tzinfo is None or context.bar_timestamp.tzinfo is None:
            return result(SignalType.BLOCKED, "TIMEZONE_MISSING", "决策时间和 Bar 时间必须包含时区")
        if context.bar_timestamp > context.as_of:
            return result(SignalType.BLOCKED, "FUTURE_BAR", "Bar 时间晚于决策 as_of")
        if not context.closed_bar:
            return result(SignalType.BLOCKED, "BAR_NOT_CLOSED", "仅允许已完成 Bar 触发决策")
        metadata = context.features.get("__meta__", {})
        if not isinstance(metadata, Mapping) or metadata.get("closed_bar") is not True:
            return result(SignalType.BLOCKED, "FEATURE_PROVENANCE_MISSING", "特征快照未证明 Bar 已完成")
        if (metadata.get("fresh") is not True or metadata.get("validity") != "valid"
                or metadata.get("warmup_complete") is not True
                or not metadata.get("source") or not metadata.get("source_revision")
                or not metadata.get("price_basis")):
            return result(SignalType.BLOCKED, "FEATURE_QUALITY_BLOCKED", "特征新鲜度、预热或数据来源质量未通过")
        if metadata.get("timeframe") not in {None, context.timeframe}:
            return result(SignalType.BLOCKED, "FEATURE_TIMEFRAME_MISMATCH", "特征周期与决策周期不一致")
        if metadata.get("bar_timestamp") != context.bar_timestamp.isoformat():
            return result(SignalType.BLOCKED, "FEATURE_BAR_MISMATCH", "特征时间戳与决策 Bar 不一致")
        if metadata.get("as_of") != context.as_of.isoformat():
            return result(SignalType.BLOCKED, "FEATURE_AS_OF_MISMATCH", "特征 as_of 与决策上下文不一致")

        try:
            snapshot = self.suite_repository.get_snapshot(context.snapshot_id)
        except Exception as exc:
            return result(SignalType.BLOCKED, "SUITE_SNAPSHOT_INVALID", f"套装快照不可用: {exc}")
        if snapshot.get("snapshot_type") == "research" and context.execution_mode != "backtest":
            return result(
                SignalType.BLOCKED, "RESEARCH_SNAPSHOT_NOT_EXECUTABLE",
                "研究快照仅允许历史回测，不允许模拟盘/实时执行",
            )
        if snapshot.get("snapshot_type") != "research":
            risk_report = snapshot.get("risk_report", {})
            checks = risk_report.get("checks", []) if isinstance(risk_report, Mapping) else []
            holdout_check = next(
                (item for item in checks if isinstance(item, Mapping) and item.get("code") == "BACKTEST_OOS_AFTER_FREEZE"),
                None,
            ) if isinstance(checks, list) else None
            if not isinstance(holdout_check, Mapping) or holdout_check.get("passed") is not True:
                return result(
                    SignalType.BLOCKED, "APPROVAL_HOLDOUT_EVIDENCE_INVALID",
                    "生产快照缺少版本冻结后的样本外证据，禁止执行",
                )
        if context.execution_mode not in {"paper", "backtest"}:
            return result(SignalType.BLOCKED, "EXECUTION_MODE_INVALID", "未知策略执行模式")
        bindings = snapshot.get("bindings", {})
        if set(bindings) != {"selection", "buy", "sell", "risk"}:
            return result(SignalType.BLOCKED, "SUITE_BINDINGS_INCOMPLETE", "套装快照未绑定完整四类策略")
        versions: dict[str, Mapping[str, Any]] = {}
        for kind, binding in bindings.items():
            try:
                version = self.strategy_repository.get_version(binding["asset_id"], binding["version"])
            except Exception as exc:
                return result(SignalType.BLOCKED, "STRATEGY_VERSION_MISSING", f"{kind} 策略版本不可用: {exc}", bindings)
            if version["content_hash"] != binding["content_hash"]:
                return result(SignalType.BLOCKED, "STRATEGY_HASH_MISMATCH", f"{kind} 策略版本哈希不匹配", bindings)
            validation = self.type_checker.validate(version["expression"])
            if not validation.valid:
                return result(SignalType.BLOCKED, "STRATEGY_VALIDATION_FAILED", f"{kind} 策略静态校验失败", bindings,
                              {"issues": [issue.code for issue in validation.issues]})
            versions[kind] = version
            if version["metadata"].get("migration_status") == "blocked_until_native_evaluator":
                contract = version["metadata"].get("native_contract", {})
                parity = contract.get("parity", {}) if isinstance(contract, Mapping) else {}
                return result(
                    SignalType.BLOCKED,
                    "NATIVE_CONTRACT_EXECUTOR_UNAVAILABLE",
                    f"{kind} 策略已迁入原生契约，但专用执行器/逐笔等价验证尚未完成",
                    bindings,
                    {
                        "strategy_type": kind,
                        "contract_type": contract.get("contract_type") if isinstance(contract, Mapping) else None,
                        "parity": dict(parity) if isinstance(parity, Mapping) else {},
                        "migration_status": version["metadata"].get("migration_status"),
                    },
                )

        feature_validity = metadata.get("feature_validity", {})
        if not isinstance(feature_validity, Mapping):
            return result(SignalType.BLOCKED, "FEATURE_VALIDITY_MISSING", "缺少逐特征质量元数据", bindings)
        required_features = {
            key
            for kind in ("selection", "buy", "sell", "risk")
            for key in (
                list(versions[kind]["dependencies"].get("feature_dependencies", []))
                + list(versions[kind]["dependencies"].get("contract_dependencies", {}).get("required_features", []))
            )
        }
        invalid_features = sorted(key for key in required_features if feature_validity.get(key) is not True)
        if invalid_features:
            return result(SignalType.BLOCKED, "FEATURE_VALIDITY_BLOCKED",
                          "策略依赖特征未通过质量校验: " + ", ".join(invalid_features), bindings)
        evaluation_context = EvaluationContext(
            features=context.features, as_of=context.as_of.isoformat(), timeframe=context.timeframe,
        )
        try:
            evaluations = {
                kind: self.evaluator.evaluate(versions[kind]["expression"], evaluation_context)
                for kind in ("selection", "buy", "sell", "risk")
            }
        except Exception as exc:
            return result(SignalType.BLOCKED, "EVALUATION_ERROR",
                          f"策略表达式运行异常，已阻断执行: {type(exc).__name__}: {exc}", bindings)
        truth = {kind: item.truth for kind, item in evaluations.items()}
        evidence = {
            "truth": {kind: value.value for kind, value in truth.items()},
            "reasons": {kind: item.reason for kind, item in evaluations.items()},
            "suite_hash": snapshot["suite_hash"],
            "risk_report_hash": snapshot["risk_report_hash"],
            "approval_id": snapshot["approval_id"],
            "bar_timestamp": context.bar_timestamp.isoformat(),
            "as_of": context.as_of.isoformat(),
        }
        risk_policy = versions["risk"]["metadata"].get("risk_policy", {})
        risk_state_blockers: list[dict[str, Any]] = []
        estimated_loss_breach = False
        for field, policy_key in (
            ("estimated_loss_pct", "max_trade_loss_pct"),
            ("single_bond_position_pct", "max_single_bond_position_pct"),
            ("total_position_pct", "max_total_position_pct"),
            ("portfolio_drawdown_pct", "max_portfolio_drawdown_pct"),
        ):
            observed = context.risk_state.get(field)
            limit = risk_policy.get(policy_key) if isinstance(risk_policy, Mapping) else None
            valid = (
                isinstance(observed, (int, float)) and not isinstance(observed, bool)
                and math.isfinite(float(observed))
                and isinstance(limit, (int, float)) and not isinstance(limit, bool)
                and math.isfinite(float(limit))
            )
            if not valid:
                risk_state_blockers.append({
                    "field": field, "observed": observed, "limit": limit,
                    "reason": "missing_or_invalid",
                })
            elif float(observed) > float(limit):
                risk_state_blockers.append({
                    "field": field, "observed": observed, "limit": limit,
                    "reason": "limit_exceeded",
                })
                if field == "estimated_loss_pct":
                    estimated_loss_breach = True
        evidence["risk_state_blockers"] = risk_state_blockers

        # Risk limits must never prevent an existing position from being reduced.
        # A hard single-trade loss breach becomes an emergency exit, even when the
        # discretionary sell expression has not fired yet.
        stop_triggered = context.risk_state.get("stop_triggered") is True
        evidence["stop_triggered"] = stop_triggered
        if context.position_quantity > 0 and (stop_triggered or estimated_loss_breach):
            return result(
                SignalType.SELL, "MAX_TRADE_LOSS_EXIT",
                "持仓触及策略止损价或单笔风险达到硬上限，触发强制退出",
                bindings, evidence,
            )
        if context.position_quantity > 0 and truth["sell"] is TruthValue.TRUE:
            return result(
                SignalType.SELL, "SELL_RULE_MATCH",
                "卖出策略触发；退出信号不受选债结果或开仓风控阻断",
                bindings, evidence,
            )
        if truth["risk"] is not TruthValue.TRUE:
            return result(SignalType.BLOCKED, "RISK_RULE_BLOCKED",
                          "风控策略未明确通过（FALSE/UNKNOWN 均阻断新开仓）", bindings, evidence)
        if risk_state_blockers:
            evidence["risk_state_blocker"] = risk_state_blockers[0]
            return result(SignalType.BLOCKED, "RISK_LIMIT_BLOCKED",
                          "风险状态缺失或超过套装硬限额，禁止新开仓", bindings, evidence)
        if truth["selection"] is not TruthValue.TRUE:
            return result(SignalType.HOLD, "NOT_SELECTED", "选债策略未明确选中当前标的", bindings, evidence)
        if truth["buy"] is TruthValue.UNKNOWN or truth["sell"] is TruthValue.UNKNOWN:
            return result(SignalType.BLOCKED, "TRADE_RULE_UNKNOWN", "买入或卖出策略输入不可用", bindings, evidence)
        if truth["buy"] is TruthValue.TRUE and truth["sell"] is TruthValue.TRUE:
            return result(SignalType.BLOCKED, "SIGNAL_CONFLICT", "买入与卖出条件同时满足，阻断执行", bindings, evidence)
        if context.position_quantity <= 0 and truth["buy"] is TruthValue.TRUE:
            if context.available_cash <= 0:
                return result(SignalType.BLOCKED, "INSUFFICIENT_CASH", "可用资金不足", bindings, evidence)
            return result(SignalType.BUY, "BUY_RULE_MATCH", "选债、买入和风控策略均通过", bindings, evidence)
        return result(SignalType.HOLD, "NO_ACTION", "当前 Bar 无可执行交易信号", bindings, evidence)
