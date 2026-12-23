"""Shared deterministic decision runtime for historical backtests and paper trading."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
import math
from typing import Any, Mapping, Sequence

from backend.strategy_v2.application.native_decision_pipeline import evaluate_native_strategy_decision
from backend.strategy_v2.domain.strategy_contracts import validate_native_contract
from backend.strategy_v2.domain.builtin_nodes import BUILTIN_NODE_REGISTRY
from backend.strategy_v2.domain.expressions import EvaluationContext, ExpressionEvaluator, TruthValue
from backend.strategy_v2.domain.type_checker import ExpressionTypeChecker
from backend.strategy_v2.infrastructure.strategy_repository import SQLiteStrategyRepository
from backend.strategy_v2.infrastructure.suite_repository import SQLiteSuiteRepository
from backend.strategy_v2.domain.account_state import AccountStateSnapshot
from backend.strategy_v2.domain.bar_signal_state import BarSignalState, advance_bar_signal_state
from backend.strategy_v2.infrastructure.bar_signal_state_repository import (
    SQLiteBarSignalStateRepository, SignalStateConflict,
)


class SignalType(str, Enum):
    BUY = "BUY"
    SELL = "SELL"
    REDUCE = "REDUCE"
    HOLD = "HOLD"
    BLOCKED = "BLOCKED"


def _timestamp_matches_instant(raw_value: Any, expected: datetime) -> bool:
    if isinstance(raw_value, datetime):
        candidate = raw_value
    elif isinstance(raw_value, str) and raw_value:
        try:
            candidate = datetime.fromisoformat(raw_value.replace("Z", "+00:00"))
        except ValueError:
            return False
    else:
        return False
    return (
        candidate.tzinfo is not None
        and candidate.utcoffset() is not None
        and expected.tzinfo is not None
        and expected.utcoffset() is not None
        and candidate == expected
    )


def _explicit_feature_timeframe_issues(
    validations: Mapping[str, Any],
    feature_provenance: Mapping[str, Any],
    *,
    as_of: datetime,
    decision_bar_timestamp: datetime | None = None,
) -> list[str]:
    """Verify concrete timeframe and point-in-time provenance for each feature.

    Generic request-timeframe features remain governed by the primary decision
    context. Explicit multi-timeframe FeatureSpecs must match their own source
    snapshot and may never carry a future or timezone-naive bar timestamp.
    """
    issues: list[str] = []
    decision_timestamp = decision_bar_timestamp or as_of
    supported = {"1m", "5m", "15m", "30m", "60m", "1d", "daily"}
    for validation in validations.values():
        for contract in validation.feature_contracts:
            key = contract.get("input_key")
            timeframes = tuple(contract.get("input_timeframes") or ())
            explicit = [value for value in timeframes if value in supported]
            if len(explicit) != 1:
                continue
            expected = explicit[0]
            provenance = feature_provenance.get(key)
            if not isinstance(provenance, Mapping):
                issues.append(f"provenance_missing:{key}")
                continue
            actual = provenance.get("timeframe")
            if actual != expected:
                issues.append(f"timeframe_mismatch:{key}:expected={expected}:actual={actual}")
                continue
            raw_timestamp = provenance.get("bar_timestamp")
            if not isinstance(raw_timestamp, str) or not raw_timestamp:
                issues.append(f"timestamp_missing:{key}")
                continue
            try:
                stamp = datetime.fromisoformat(raw_timestamp.replace("Z", "+00:00"))
            except ValueError:
                issues.append(f"timestamp_invalid:{key}")
                continue
            if stamp.tzinfo is None or stamp.utcoffset() is None:
                issues.append(f"timestamp_timezone_missing:{key}")
            elif stamp > as_of:
                issues.append(f"future_feature_bar:{key}")
            elif stamp > decision_timestamp:
                issues.append(f"feature_after_primary_decision_bar:{key}")
            elif contract.get("series_offset") == -1 and stamp >= decision_timestamp:
                issues.append(f"previous_feature_timestamp_not_before_decision_bar:{key}")
    return issues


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
    market_snapshot_id: str | None = None
    candidate_universe: Sequence[Mapping[str, Any]] = ()
    candidate_universe_snapshot_id: str | None = None
    account_id: str | None = None
    account_state_snapshot: AccountStateSnapshot | None = None
    bar_index: int | None = None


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
                 suite_repository: SQLiteSuiteRepository,
                 bar_signal_states: SQLiteBarSignalStateRepository | None = None) -> None:
        self.strategy_repository = strategy_repository
        self.suite_repository = suite_repository
        database_path = getattr(strategy_repository, "database_path", ":memory:")
        self.bar_signal_states = bar_signal_states or SQLiteBarSignalStateRepository(database_path)
        self.evaluator = ExpressionEvaluator(BUILTIN_NODE_REGISTRY)
        self.type_checker = ExpressionTypeChecker(BUILTIN_NODE_REGISTRY)

    @staticmethod
    def _account_snapshot_blocker(context: DecisionContext) -> str | None:
        snapshot = context.account_state_snapshot
        if snapshot is None:
            return "账户状态快照缺失，禁止新增仓位"
        if not context.account_id:
            return "决策上下文缺少账户标识，无法绑定账户状态快照"
        if snapshot.account_id != context.account_id:
            return "账户状态快照与当前账户不匹配"
        if snapshot.as_of != context.as_of:
            return "账户状态快照与决策 as_of 不一致"
        current = next((item for item in snapshot.positions if item.symbol == context.symbol), None)
        quantity = 0 if current is None else current.quantity
        if quantity != context.position_quantity:
            return "账户状态快照持仓数量与决策上下文不一致"
        if abs(snapshot.available_cash - context.available_cash) > 1e-6:
            return "账户状态快照可用资金与决策上下文不一致"
        if not snapshot.can_increase_risk:
            return "账户状态快照质量不足，禁止新增仓位"
        return None

    def _advance_signal_state(self, context: DecisionContext, kind: str,
                              binding: Mapping[str, Any], version: Mapping[str, Any],
                              truth: bool | None) -> tuple[bool, str]:
        if context.bar_index is None:
            return (kind == "sell"), (
                "bar_index_missing_exit_bypass" if kind == "sell" else "bar_index_missing"
            )
        try:
            metadata = version.get("metadata", {})
            policy = metadata.get("bar_signal_policy", {}) if isinstance(metadata, Mapping) else {}
            policy = policy if isinstance(policy, Mapping) else {}
            confirm_bars = policy.get("confirm_bars", 1)
            cooldown_bars = policy.get("cooldown_bars", 0)
            state = BarSignalState(
                str(binding["asset_id"]), int(binding["version"]), context.symbol,
                context.timeframe, kind,
                scope_id=f"{context.execution_mode}:{context.account_id or 'unbound'}:{context.run_id}",
            )
            persisted, revision = self.bar_signal_states.load(state)
            current = persisted or state
            transition = advance_bar_signal_state(
                current, bar_timestamp=context.bar_timestamp, bar_index=context.bar_index,
                truth=truth, confirm_bars=confirm_bars, cooldown_bars=cooldown_bars,
            )
            if transition.state != current:
                self.bar_signal_states.save(transition.state, expected_revision=revision)
            return transition.triggered, transition.reason
        except SignalStateConflict:
            return (kind == "sell"), (
                "state_revision_conflict_exit_bypass" if kind == "sell" else "state_revision_conflict"
            )
        except (TypeError, ValueError, KeyError):
            return (kind == "sell"), (
                "state_contract_invalid_exit_bypass" if kind == "sell" else "state_contract_invalid"
            )
        except Exception:
            return (kind == "sell"), (
                "state_storage_unavailable_exit_bypass" if kind == "sell" else "state_storage_unavailable"
            )

    def evaluate(self, context: DecisionContext) -> DecisionResult:
        def result(signal: SignalType, code: str, reason: str,
                   bindings: Mapping[str, Mapping[str, Any]] | None = None,
                   evidence: Mapping[str, Any] | None = None) -> DecisionResult:
            return DecisionResult(signal, code, reason, context.run_id, context.snapshot_id,
                context.symbol, context.timeframe, context.bar_timestamp,
                bindings or {}, evidence or {})

        if not context.run_id or not context.snapshot_id or not context.symbol or not context.timeframe:
            return result(SignalType.BLOCKED, "CONTEXT_INCOMPLETE", "运行上下文缺少 run/snapshot/symbol/timeframe")
        # Preserve the canonical native stop-loss reason when completed-bar
        # features are trustworthy. Emergency bypass is reserved for unusable
        # feature snapshots, where it is safer to reduce risk than to block exit.
        metadata = context.features.get("__meta__", {})
        feature_snapshot_trusted = (
            isinstance(metadata, Mapping)
            and context.closed_bar is True
            and metadata.get("closed_bar") is True
            and metadata.get("fresh") is True
            and metadata.get("validity") in {"valid", "partial"}
            and metadata.get("warmup_complete") is True
            and bool(metadata.get("source"))
            and bool(metadata.get("source_revision"))
            and bool(metadata.get("price_basis"))
            and metadata.get("timeframe") in {None, context.timeframe}
            and context.as_of.tzinfo is not None
            and context.bar_timestamp.tzinfo is not None
            and context.bar_timestamp <= context.as_of
            and _timestamp_matches_instant(metadata.get("bar_timestamp"), context.bar_timestamp)
            and _timestamp_matches_instant(metadata.get("as_of"), context.as_of)
        )
        if (
            context.position_quantity > 0
            and context.risk_state.get("stop_triggered") is True
            and not feature_snapshot_trusted
        ):
            return result(
                SignalType.SELL, "RISK_EMERGENCY_EXIT_FEATURE_BYPASS",
                "账户风控已触发强制退出；特征快照不可用，绕过特征评估以优先降低风险",
                evidence={"stop_triggered": True, "feature_snapshot_bypassed": True},
            )
        if context.position_quantity > 0 and not feature_snapshot_trusted:
            try:
                emergency_snapshot = self.suite_repository.get_snapshot(context.snapshot_id)
                emergency_binding = emergency_snapshot.get("bindings", {}).get("risk", {})
                emergency_version = self.strategy_repository.get_version(
                    emergency_binding["asset_id"], emergency_binding["version"],
                )
                emergency_metadata = emergency_version.get("metadata", {})
                emergency_contract = (
                    emergency_metadata.get("native_contract")
                    if isinstance(emergency_metadata, Mapping) else None
                )
                if (
                    emergency_version.get("content_hash") == emergency_binding.get("content_hash")
                    and isinstance(emergency_contract, Mapping)
                ):
                    validate_native_contract("risk", emergency_contract)
                    emergency_limits = emergency_contract.get("limits", {})
                    loss_limit = emergency_limits.get("max_trade_loss_pct") if isinstance(emergency_limits, Mapping) else None
                    estimated_loss = context.risk_state.get("estimated_loss_pct")
                    if (
                        isinstance(loss_limit, (int, float)) and not isinstance(loss_limit, bool)
                        and isinstance(estimated_loss, (int, float)) and not isinstance(estimated_loss, bool)
                        and math.isfinite(float(loss_limit)) and math.isfinite(float(estimated_loss))
                        and float(estimated_loss) >= float(loss_limit)
                    ):
                        return result(
                            SignalType.SELL, "RISK_POLICY_EMERGENCY_EXIT_FEATURE_BYPASS",
                            "账本标记亏损达到冻结风险版本的单笔上限；行情特征和策略 parity 门禁不得阻止风险退出",
                            emergency_snapshot.get("bindings", {}),
                            {"estimated_loss_pct": float(estimated_loss),
                             "max_trade_loss_pct": float(loss_limit),
                             "feature_snapshot_bypassed": True},
                        )
            except Exception:
                pass
        if context.as_of.tzinfo is None or context.bar_timestamp.tzinfo is None:
            return result(SignalType.BLOCKED, "TIMEZONE_MISSING", "决策时间和 Bar 时间必须包含时区")
        if context.bar_timestamp > context.as_of:
            return result(SignalType.BLOCKED, "FUTURE_BAR", "Bar 时间晚于决策 as_of")
        if not context.closed_bar:
            return result(SignalType.BLOCKED, "BAR_NOT_CLOSED", "仅允许已完成 Bar 触发决策")
        metadata = context.features.get("__meta__", {})
        if not isinstance(metadata, Mapping) or metadata.get("closed_bar") is not True:
            return result(SignalType.BLOCKED, "FEATURE_PROVENANCE_MISSING", "特征快照未证明 Bar 已完成")
        aggregate_quality_failed = (
            metadata.get("fresh") is not True
            or metadata.get("validity") not in {"valid", "partial"}
            or metadata.get("warmup_complete") is not True
        )
        if (
            (aggregate_quality_failed and context.position_quantity <= 0)
            or not metadata.get("source") or not metadata.get("source_revision")
            or not metadata.get("price_basis")
        ):
            return result(SignalType.BLOCKED, "FEATURE_QUALITY_BLOCKED", "特征新鲜度、预热或数据来源质量未通过")
        if metadata.get("timeframe") not in {None, context.timeframe}:
            return result(SignalType.BLOCKED, "FEATURE_TIMEFRAME_MISMATCH", "特征周期与决策周期不一致")
        if not _timestamp_matches_instant(metadata.get("bar_timestamp"), context.bar_timestamp):
            return result(SignalType.BLOCKED, "FEATURE_BAR_MISMATCH", "特征时间戳与决策 Bar 不一致")
        if not _timestamp_matches_instant(metadata.get("as_of"), context.as_of):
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
        validations: dict[str, Any] = {}
        native_contracts: dict[str, Mapping[str, Any]] = {}
        for kind, binding in bindings.items():
            try:
                version = self.strategy_repository.get_version(binding["asset_id"], binding["version"])
            except Exception as exc:
                return result(SignalType.BLOCKED, "STRATEGY_VERSION_MISSING", f"{kind} 策略版本不可用: {exc}", bindings)
            if version["content_hash"] != binding["content_hash"]:
                return result(SignalType.BLOCKED, "STRATEGY_HASH_MISMATCH", f"{kind} 策略版本哈希不匹配", bindings)
            validation = self.type_checker.validate(version["expression"])
            stored_node_contract_hash = version.get("dependencies", {}).get("node_contract_manifest_hash")
            if stored_node_contract_hash is None and context.execution_mode != "backtest":
                return result(
                    SignalType.BLOCKED, "NODE_CONTRACT_BINDING_MISSING",
                    f"{kind} 策略版本未绑定节点合同清单，必须创建带节点合同哈希的新策略版本",
                    bindings,
                )
            if (stored_node_contract_hash is not None
                    and stored_node_contract_hash != validation.node_contract_manifest_hash):
                return result(
                    SignalType.BLOCKED, "NODE_CONTRACT_VERSION_MISMATCH",
                    f"{kind} 策略引用的节点合同哈希与当前注册表不一致，必须提升节点/策略版本",
                    bindings,
                    {"stored_node_contract_manifest_hash": stored_node_contract_hash,
                     "current_node_contract_manifest_hash": validation.node_contract_manifest_hash},
                )
            if not validation.valid:
                return result(SignalType.BLOCKED, "STRATEGY_VALIDATION_FAILED", f"{kind} 策略静态校验失败", bindings,
                              {"issues": [issue.code for issue in validation.issues]})
            versions[kind] = version
            validations[kind] = validation
            version_metadata = version.get("metadata", {})
            contract = version_metadata.get("native_contract") if isinstance(version_metadata, Mapping) else None
            if contract is not None:
                try:
                    validate_native_contract(kind, contract)
                except (TypeError, ValueError) as exc:
                    return result(
                        SignalType.BLOCKED, "NATIVE_CONTRACT_INVALID",
                        f"{kind} 原生策略契约校验失败: {exc}", bindings,
                    )
                parity = contract.get("parity", {}) if isinstance(contract, Mapping) else {}
                gate = contract.get("execution_gate", {}) if isinstance(contract, Mapping) else {}
                rule_mappings = contract.get("rule_mappings", []) if isinstance(contract, Mapping) else []
                ready = (
                    version_metadata.get("native_evaluator_ready") is True
                    and isinstance(parity, Mapping) and parity.get("status") == "proven"
                    and isinstance(parity.get("exact"), int)
                    and not isinstance(parity.get("exact"), bool)
                    and len(rule_mappings) > 0
                    and all(
                        isinstance(item, Mapping) and item.get("status") == "exact"
                        for item in rule_mappings
                    )
                    and parity.get("exact") == len(rule_mappings)
                    and isinstance(parity.get("different"), int)
                    and not isinstance(parity.get("different"), bool)
                    and parity.get("different") == 0
                    and isinstance(parity.get("unsupported"), int)
                    and not isinstance(parity.get("unsupported"), bool)
                    and parity.get("unsupported") == 0
                    and isinstance(gate, Mapping) and gate.get("status") == "approved"
                )
                if not ready:
                    return result(
                        SignalType.BLOCKED,
                        "NATIVE_CONTRACT_PARITY_NOT_PROVEN",
                        f"{kind} 原生执行器尚未通过该精确版本的同输入 parity 和执行门禁",
                        bindings,
                        {
                            "strategy_type": kind,
                            "contract_type": contract.get("contract_type"),
                            "parity": dict(parity) if isinstance(parity, Mapping) else {},
                            "execution_gate": dict(gate) if isinstance(gate, Mapping) else {},
                            "native_evaluator_ready": version_metadata.get("native_evaluator_ready") is True,
                        },
                    )
                native_contracts[kind] = contract
            elif version_metadata.get("migration_status") == "blocked_until_native_evaluator":
                return result(
                    SignalType.BLOCKED, "NATIVE_CONTRACT_EXECUTOR_UNAVAILABLE",
                    f"{kind} 策略迁移状态要求原生执行器，但版本缺少 native_contract",
                    bindings,
                )

        if native_contracts and set(native_contracts) != {"selection", "buy", "sell", "risk"}:
            return result(
                SignalType.BLOCKED, "MIXED_NATIVE_AND_EXPRESSION_SUITE",
                "四类策略必须统一使用已验收的原生契约执行器，禁止混合执行",
                bindings,
            )

        feature_validity = metadata.get("feature_validity", {})
        feature_fresh = metadata.get("feature_fresh", {})
        feature_warmup = metadata.get("feature_warmup_complete", {})
        if not all(isinstance(item, Mapping) for item in (
            feature_validity, feature_fresh, feature_warmup,
        )):
            return result(
                SignalType.BLOCKED, "FEATURE_QUALITY_METADATA_MISSING",
                "缺少逐特征有效性、新鲜度或预热质量元数据", bindings,
            )
        required_kinds = ("sell",) if context.position_quantity > 0 else (
            "selection", "buy", "sell", "risk",
        )
        required_features = {
            key
            for kind in required_kinds
            for key in (
                list(validations[kind].feature_dependencies)
                + list(versions[kind]["dependencies"].get("feature_dependencies", []))
                + list(versions[kind]["dependencies"].get("contract_dependencies", {}).get("required_features", []))
                + (
                    list(native_contracts.get(kind, {}).get("required_features", []))
                    if kind in {"buy", "sell"} else []
                )
            )
        }
        invalid_features = sorted(
            key for key in required_features
            if feature_validity.get(key) is not True
            or feature_fresh.get(key) is not True
            or feature_warmup.get(key) is not True
        )
        if invalid_features:
            return result(
                SignalType.BLOCKED, "FEATURE_QUALITY_BLOCKED",
                "策略依赖特征未通过有效性、新鲜度或预热校验: "
                + ", ".join(invalid_features), bindings,
            )
        feature_provenance = metadata.get("feature_provenance", {})
        if not isinstance(feature_provenance, Mapping):
            feature_provenance = {}
        timeframe_validations = (
            {"sell": validations["sell"]}
            if context.position_quantity > 0 else validations
        )
        timeframe_issues = _explicit_feature_timeframe_issues(
            timeframe_validations, feature_provenance, as_of=context.as_of,
            decision_bar_timestamp=context.bar_timestamp,
        )
        if timeframe_issues:
            return result(
                SignalType.BLOCKED, "FEATURE_TIMEFRAME_CONTRACT_BLOCKED",
                "多周期特征来源周期或时间戳不符合 FeatureSpec: " + "; ".join(timeframe_issues),
                bindings, {"feature_timeframe_issues": timeframe_issues},
            )
        if native_contracts and context.position_quantity <= 0:
            if (
                not context.market_snapshot_id
                or not context.candidate_universe
                or context.candidate_universe_snapshot_id != context.market_snapshot_id
            ):
                return result(
                    SignalType.BLOCKED, "CANDIDATE_UNIVERSE_SNAPSHOT_MISMATCH",
                    "原生组合执行必须提供与本次决策相同 market_snapshot_id 的完整候选池",
                    bindings,
                )
            native_state = dict(context.risk_state)
            native_state["has_position"] = context.position_quantity > 0
            native_state["available_cash"] = context.available_cash
            if "filled_stage" not in native_state:
                exposure = native_state.get("single_bond_position_pct")
                if (isinstance(exposure, (int, float)) and not isinstance(exposure, bool)
                        and math.isfinite(float(exposure))):
                    exposure_pct = max(0.0, float(exposure))
                    native_state["filled_stage"] = (
                        3 if exposure_pct >= 29.5 else
                        2 if exposure_pct >= 19.5 else
                        1 if exposure_pct >= 9.5 else 0
                    )
                    native_state["filled_exposure_pct"] = exposure_pct
                else:
                    native_state["filled_stage"] = 0
                    native_state.setdefault("filled_exposure_pct", 0.0)
            try:
                native_decision = evaluate_native_strategy_decision(
                    native_contracts, context.candidate_universe,
                    symbol=context.symbol, snapshot_id=context.market_snapshot_id,
                    features=context.features, state=native_state,
                    risk_state=native_state,
                )
            except Exception as exc:
                return result(
                    SignalType.BLOCKED, "NATIVE_DECISION_ERROR",
                    f"原生四策略执行异常，已阻断: {type(exc).__name__}: {exc}",
                    bindings, {"error": str(exc)},
                )
            action = str(native_decision.get("action") or "BLOCKED")
            signal_map = {
                "BUY": SignalType.BUY, "EXIT": SignalType.SELL,
                "REDUCE": SignalType.REDUCE, "HOLD": SignalType.HOLD,
                "BLOCKED": SignalType.BLOCKED,
            }
            signal = signal_map.get(action, SignalType.BLOCKED)
            native_reason_code = str(native_decision.get("reason_code") or "NATIVE_DECISION")
            if signal is SignalType.BUY:
                snapshot_blocker = self._account_snapshot_blocker(context)
                if snapshot_blocker:
                    return result(SignalType.BLOCKED, "ACCOUNT_STATE_NOT_READY",
                                  snapshot_blocker, bindings, {"native_decision": native_decision})
                confirmed, state_reason = self._advance_signal_state(
                    context, "buy", bindings["buy"], versions["buy"], True,
                )
                if not confirmed:
                    state_signal = SignalType.BLOCKED if state_reason in {
                        "bar_index_missing", "state_revision_conflict", "state_contract_invalid",
                        "state_storage_unavailable",
                    } else SignalType.HOLD
                    return result(state_signal, "BUY_BAR_" + state_reason.upper(),
                                  "买入信号尚未满足连续 Bar 确认或状态不可用",
                                  bindings, {"native_decision": native_decision, "bar_state": state_reason})
            elif signal in {SignalType.SELL, SignalType.REDUCE} and native_reason_code != "MAX_TRADE_LOSS_EXIT":
                confirmed, state_reason = self._advance_signal_state(
                    context, "sell", bindings["sell"], versions["sell"], True,
                )
                if not confirmed:
                    state_signal = SignalType.BLOCKED if state_reason in {
                        "bar_index_missing", "state_revision_conflict", "state_contract_invalid",
                    } else SignalType.HOLD
                    return result(state_signal, "SELL_BAR_" + state_reason.upper(),
                                  "卖出信号尚未满足连续 Bar 确认或状态不可用",
                                  bindings, {"native_decision": native_decision, "bar_state": state_reason})
            else:
                for kind in ("buy", "sell"):
                    self._advance_signal_state(context, kind, bindings[kind], versions[kind], False)
            if signal is SignalType.BUY and context.available_cash <= 0:
                return result(
                    SignalType.BLOCKED, "INSUFFICIENT_CASH",
                    "原生买入信号通过，但可用资金不足", bindings,
                    {"native_decision": native_decision},
                )
            if signal in {SignalType.SELL, SignalType.REDUCE} and context.position_quantity <= 0:
                return result(
                    SignalType.BLOCKED, "EXIT_WITHOUT_POSITION",
                    "原生卖出执行器返回退出信号，但账户没有可退出持仓",
                    bindings, {"native_decision": native_decision},
                )
            return result(
                signal, str(native_decision.get("reason_code") or "NATIVE_DECISION"),
                "原生选债、买入、卖出和风控执行器完成同一冻结快照评估",
                bindings,
                {
                    "suite_hash": snapshot["suite_hash"],
                    "risk_report_hash": snapshot["risk_report_hash"],
                    "approval_id": snapshot["approval_id"],
                    "bar_timestamp": context.bar_timestamp.isoformat(),
                    "as_of": context.as_of.isoformat(),
                    "native_decision": native_decision,
                    "market_snapshot_id": context.market_snapshot_id,
                    "candidate_universe_snapshot_id": context.candidate_universe_snapshot_id,
                },
            )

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
        buy_snapshot_blocker = (
            self._account_snapshot_blocker(context)
            if context.position_quantity <= 0 and truth["buy"] is TruthValue.TRUE else None
        )
        if context.position_quantity <= 0 and truth["buy"] is TruthValue.TRUE:
            buy_confirmed = False
            buy_state_reason = (
                "account_state_not_ready" if buy_snapshot_blocker else "deferred_until_risk_gate"
            )
        else:
            buy_confirmed, buy_state_reason = self._advance_signal_state(
                context, "buy", bindings["buy"], versions["buy"],
                False if context.position_quantity > 0 else (
                    False if truth["buy"] is TruthValue.FALSE
                    else None if truth["buy"] is TruthValue.UNKNOWN else False
                ),
            )
        sell_confirmed, sell_state_reason = self._advance_signal_state(
            context, "sell", bindings["sell"], versions["sell"],
            True if truth["sell"] is TruthValue.TRUE else False if truth["sell"] is TruthValue.FALSE else None,
        )
        evidence = {
            "truth": {kind: value.value for kind, value in truth.items()},
            "reasons": {kind: item.reason for kind, item in evaluations.items()},
            "suite_hash": snapshot["suite_hash"],
            "risk_report_hash": snapshot["risk_report_hash"],
            "approval_id": snapshot["approval_id"],
            "bar_timestamp": context.bar_timestamp.isoformat(),
            "as_of": context.as_of.isoformat(),
            "account_state_snapshot": (
                {
                    "snapshot_id": context.account_state_snapshot.snapshot_id,
                    "quality_status": context.account_state_snapshot.quality_status,
                    "can_increase_risk": context.account_state_snapshot.can_increase_risk,
                    "equity_curve_revision": context.account_state_snapshot.equity_curve_revision,
                } if context.account_state_snapshot else None
            ),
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
        evidence["bar_signal_state"] = {
            "buy": buy_state_reason, "sell": sell_state_reason,
            "bar_index": context.bar_index,
        }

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
        if context.position_quantity > 0 and sell_confirmed:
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
            if buy_snapshot_blocker:
                return result(SignalType.BLOCKED, "ACCOUNT_STATE_NOT_READY",
                              buy_snapshot_blocker, bindings, evidence)
            buy_confirmed, buy_state_reason = self._advance_signal_state(
                context, "buy", bindings["buy"], versions["buy"], True,
            )
            evidence["bar_signal_state"]["buy"] = buy_state_reason
            if context.bar_index is None or buy_state_reason in {
                "state_revision_conflict", "state_contract_invalid", "state_storage_unavailable",
            }:
                return result(SignalType.BLOCKED, "BUY_BAR_STATE_UNAVAILABLE",
                              "买入连续 Bar 状态不可用，禁止新增仓位", bindings, evidence)
            if not buy_confirmed:
                return result(SignalType.HOLD, "BUY_BAR_CONFIRMING",
                              "买入条件尚未达到策略版本要求的连续 Bar 数", bindings, evidence)
            if context.available_cash <= 0:
                return result(SignalType.BLOCKED, "INSUFFICIENT_CASH", "可用资金不足", bindings, evidence)
            return result(SignalType.BUY, "BUY_RULE_MATCH", "选债、买入和风控策略均通过", bindings, evidence)
        return result(SignalType.HOLD, "NO_ACTION", "当前 Bar 无可执行交易信号", bindings, evidence)
