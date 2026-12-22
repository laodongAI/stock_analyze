"""Server-owned backtest orchestration; clients submit parameters, never contexts."""
from __future__ import annotations

from datetime import datetime
import hashlib
import json
import logging
import math
import sqlite3
import traceback
import uuid
from typing import Any, Callable, Mapping

from backend.strategy_v2.application.backtest_runner import BacktestRunner
from backend.strategy_v2.application.decision_runtime import DecisionContext, StrategyRuntime
from backend.strategy_v2.infrastructure.backtest_report_repository import BacktestReportRepository
from backend.strategy_v2.infrastructure.backtest_run_repository import (
    BacktestRunConflict, BacktestRunError, BacktestRunRepository,
)
from backend.strategy_v2.infrastructure.paper_account_repository import SQLitePaperAccountRepository
from backend.strategy_v2.infrastructure.suite_repository import SQLiteSuiteRepository
from backend.strategy_v2.infrastructure.strategy_repository import SQLiteStrategyRepository
from backend.strategy_v2.infrastructure.v1_backtest_context_builder import (
    BuiltBacktestInputs, V1BacktestContextBuilder, V1ContextContractError, V1ContextMarketDataError,
    V1ContextRiskStateError,
)
from backend.strategy_v2.infrastructure.v1_backtest_preflight import V1BacktestDataPreflight


logger = logging.getLogger(__name__)


class BacktestRunService:
    """Validate an approved snapshot, preflight V1 data, build PIT inputs and execute."""

    def __init__(
        self,
        strategy_database_path: str = "data_cache/strategy_v2.db",
        market_database_path: str = "data_cache/store.db",
        *,
        preflight: V1BacktestDataPreflight | None = None,
        context_builder: V1BacktestContextBuilder | None = None,
    ) -> None:
        self.strategy_database_path = strategy_database_path
        self.market_database_path = market_database_path
        self.suites = SQLiteSuiteRepository(strategy_database_path)
        self.strategies = SQLiteStrategyRepository(strategy_database_path)
        self.accounts = SQLitePaperAccountRepository(strategy_database_path)
        self.reports = BacktestReportRepository(strategy_database_path)
        self.runs = BacktestRunRepository(strategy_database_path)
        self.preflight = preflight or V1BacktestDataPreflight(market_database_path)
        self.context_builder = context_builder or V1BacktestContextBuilder(market_database_path)

    @staticmethod
    def _validate_snapshot(snapshot: Mapping[str, Any]) -> None:
        snapshot_type = snapshot.get("snapshot_type", "approved")
        if snapshot_type == "research":
            if snapshot.get("approval_id") is not None or snapshot.get("risk_report") is not None:
                raise ValueError("研究快照不得伪装成已审批快照")
        else:
            approval_id = snapshot.get("approval_id")
            risk_report = snapshot.get("risk_report")
            if not isinstance(approval_id, str) or not approval_id.strip():
                raise ValueError("生产回测必须绑定经过审批的套装快照")
            if not isinstance(risk_report, Mapping) or risk_report.get("status") != "passed":
                raise ValueError("套装快照缺少已通过的服务端风险预审报告")
            checks = risk_report.get("checks", [])
            holdout_check = next(
                (item for item in checks if isinstance(item, Mapping) and item.get("code") == "BACKTEST_OOS_AFTER_FREEZE"),
                None,
            ) if isinstance(checks, list) else None
            if not isinstance(holdout_check, Mapping) or holdout_check.get("passed") is not True:
                raise ValueError("生产快照缺少版本冻结后的样本外证据")
        if not snapshot.get("suite_hash") or not snapshot.get("snapshot_hash"):
            raise ValueError("套装快照缺少哈希证据")

    def run(
        self,
        *,
        snapshot_id: str | None = None,
        suite_id: str | None = None,
        suite_version: int | None = None,
        code: str,
        timeframe: str,
        start: datetime,
        end: datetime,
        account_name: str,
        starting_cash: float,
        window_type: str = "in_sample",
        out_of_sample_start: datetime | None = None,
        participation_rate: float = 0.05,
        slippage_bps: float = 5.0,
        fee_rate: float = 0.0005,
        index_code: str | None = None,
        run_id: str | None = None,
        lease_guard: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        if run_id is not None and not isinstance(run_id, str):
            raise ValueError("run_id 必须是字符串")
        if run_id is not None and not run_id.strip():
            raise ValueError("run_id 不能为空字符串")
        run_id = run_id or str(uuid.uuid4())
        try:
            self.runs.get_run(run_id)
        except BacktestRunError:
            pass
        else:
            raise BacktestRunConflict(f"run_id 已存在: {run_id}")
        if not isinstance(code, str) or not code.strip():
            raise ValueError("可转债代码不能为空")
        if not isinstance(account_name, str) or not account_name.strip():
            raise ValueError("模拟账户名称不能为空")
        if (not isinstance(starting_cash, (int, float)) or isinstance(starting_cash, bool)
                or not math.isfinite(float(starting_cash)) or starting_cash <= 0):
            raise ValueError("初始资金必须是有限正数")
        for field, value in (
            ("participation_rate", participation_rate),
            ("slippage_bps", slippage_bps), ("fee_rate", fee_rate),
        ):
            if (not isinstance(value, (int, float)) or isinstance(value, bool)
                    or not math.isfinite(float(value))):
                raise ValueError(f"{field} 必须是有限数值")
        if (not 0 < participation_rate <= 1 or slippage_bps < 0
                or slippage_bps >= 10000 or fee_rate < 0 or fee_rate >= 1):
            raise ValueError("成交参与率必须在 (0,1]，滑点必须在 [0,10000)，手续费率必须在 [0,1)")
        if snapshot_id is not None and (not isinstance(snapshot_id, str) or not snapshot_id.strip()):
            raise ValueError("snapshot_id 不能为空字符串")
        if snapshot_id is None:
            if not isinstance(suite_id, str) or not suite_id.strip():
                raise ValueError("必须提供 snapshot_id 或 suite_id/suite_version")
            if not isinstance(suite_version, int) or isinstance(suite_version, bool) or suite_version < 1:
                raise ValueError("研究回测必须提供正整数 suite_version")
        elif suite_id is not None or suite_version is not None:
            raise ValueError("snapshot_id 与 suite_id/suite_version 不能同时提供")
        if start.tzinfo is None or end.tzinfo is None or start >= end:
            raise ValueError("回测开始/结束时间必须有时区且开始早于结束")
        if window_type not in {"in_sample", "out_of_sample"}:
            raise ValueError("window_type 必须是 in_sample 或 out_of_sample")
        if window_type == "out_of_sample":
            if out_of_sample_start is None or out_of_sample_start.tzinfo is None:
                raise ValueError("样本外回测必须提供带时区的 out_of_sample_start")
            if start < out_of_sample_start:
                raise ValueError("样本外回测 start 不得早于 out_of_sample_start")
        elif out_of_sample_start is not None:
            raise ValueError("样本内回测不能设置 out_of_sample_start")

        if snapshot_id is None:
            snapshot = self.suites.create_research_snapshot(suite_id, suite_version)
            snapshot_id = snapshot["snapshot_id"]
        else:
            snapshot = self.suites.get_snapshot(snapshot_id)
        self._validate_snapshot(snapshot)
        snapshot_dependencies = snapshot.get("dependencies", {})
        strategy_expressions = None
        if isinstance(snapshot_dependencies, Mapping):
            uses_60m = any(
                "60m" in (
                    dependency.get("metadata", {}).get("native_contract", {}).get("required_timeframes", [])
                    if isinstance(dependency, Mapping)
                    and isinstance(dependency.get("metadata"), Mapping)
                    and isinstance(dependency.get("metadata", {}).get("native_contract"), Mapping)
                    else []
                )
                for dependency in snapshot_dependencies.values()
            )
            if uses_60m:
                if set(snapshot_dependencies) != {"selection", "buy", "sell", "risk"}:
                    raise ValueError("多周期策略快照必须包含完整四类策略表达式")
                strategy_expressions = {
                    kind: snapshot_dependencies[kind]["expression"]
                    for kind in ("selection", "buy", "sell", "risk")
                }
        suite_version_record = self.suites.get_version(snapshot["suite_id"], snapshot["suite_version"])
        suite_frozen_at = datetime.fromisoformat(
            str(suite_version_record["created_at"]).replace("Z", "+00:00")
        )
        if window_type == "out_of_sample" and out_of_sample_start <= suite_frozen_at:
            raise ValueError("样本外起始时间必须晚于不可变套装版本冻结时间")
        if lease_guard is not None:
            lease_guard()
        try:
            preflight = self.preflight.inspect(
                code=code.strip(), timeframe=timeframe, start=start, end=end,
            )
        except (OSError, sqlite3.Error) as exc:
            # A failed inspection is an environment/data-access failure, not a
            # strategy rejection and not proof that the market data is ready.
            # Persist a failed run so operators can distinguish this from a
            # structured readiness blocker. Never expose the host DB path.
            failure_code = (
                "V1_PREFLIGHT_DATABASE_ERROR"
                if isinstance(exc, sqlite3.Error)
                else "V1_PREFLIGHT_ENVIRONMENT_ERROR"
            )
            diagnostic = {
                "ready": False,
                "database": "configured market database",
                "blockers": [{
                    "code": failure_code,
                    "message": "无法读取或检查配置的 V1 历史行情数据库",
                }],
            }
            failure_request = {
                "code": code.strip(), "timeframe": timeframe,
                "start": start.isoformat(), "end": end.isoformat(),
                "window_type": window_type,
                "out_of_sample_start": out_of_sample_start.isoformat() if out_of_sample_start else None,
                "preflight_ready": False,
                "preflight_blockers": diagnostic["blockers"],
                "preflight_summary": diagnostic,
            }
            self.runs.create_run(
                run_id=run_id, snapshot_id=snapshot_id, suite_hash=snapshot["suite_hash"],
                request=failure_request,
            )
            failed = self.runs.transition(
                run_id, "failed", error_code=failure_code,
                error_message="V1 preflight could not access or inspect the configured market database",
                result={"reason": failure_code, "preflight": diagnostic},
            )
            return {"run": failed, "preflight": diagnostic, "status": "failed"}
        if lease_guard is not None:
            lease_guard()
        # Do not disclose host filesystem paths in the API result or persisted evidence.
        preflight["database"] = "configured market database"
        request_base = {
            "code": code.strip(), "timeframe": timeframe,
            "start": start.isoformat(), "end": end.isoformat(),
            "account_name": account_name, "starting_cash": starting_cash,
            "window_type": window_type,
            "out_of_sample_start": out_of_sample_start.isoformat() if out_of_sample_start else None,
            "participation_rate": participation_rate, "slippage_bps": slippage_bps,
            "fee_rate": fee_rate, "index_code": index_code,
            "preflight_ready": bool(preflight.get("ready")),
            "preflight_blockers": preflight.get("blockers", []),
            "preflight_summary": preflight,
        }
        if not preflight.get("ready"):
            self.runs.create_run(
                run_id=run_id, snapshot_id=snapshot_id, suite_hash=snapshot["suite_hash"],
                request=request_base,
            )
            blocked = self.runs.transition(
                run_id, "blocked",
                result={"reason": "V1_DATA_PREFLIGHT_BLOCKED", "preflight": preflight},
            )
            return {"run": blocked, "preflight": preflight, "status": "blocked"}

        if lease_guard is not None:
            lease_guard()
        try:
            built = self.context_builder.build(
                bond_code=code.strip(), timeframe=timeframe, start=start, end=end,
                run_id=run_id, snapshot_id=snapshot_id, index_code=index_code,
                strategy_expressions=strategy_expressions,
            )
        except Exception as exc:
            # Keep context construction fail-closed, but persist an operator-usable
            # category. Never persist raw OS/SQLite exception text: it can contain
            # host paths or database details. Domain errors retain bounded messages.
            if isinstance(exc, sqlite3.Error):
                failure_code = "V1_CONTEXT_DATABASE_ERROR"
                safe_message = "读取 V1 历史行情数据库失败"
            elif isinstance(exc, OSError):
                failure_code = "V1_CONTEXT_ENVIRONMENT_ERROR"
                safe_message = "V1 历史行情数据文件或运行环境不可访问"
            elif isinstance(exc, V1ContextMarketDataError):
                failure_code = "V1_CONTEXT_MARKET_DATA_ERROR"
                safe_message = str(exc)[:500]
            elif isinstance(exc, V1ContextContractError):
                failure_code = "V1_CONTEXT_CONTRACT_ERROR"
                safe_message = str(exc)[:500]
            elif isinstance(exc, V1ContextRiskStateError):
                failure_code = "V1_CONTEXT_RISK_STATE_ERROR"
                safe_message = str(exc)[:500]
            else:
                failure_code = "V1_CONTEXT_UNEXPECTED_ERROR"
                safe_message = "构建时点上下文时发生未分类异常，请检查服务端诊断日志"
            diagnostic_id = uuid.uuid4().hex
            frames = traceback.extract_tb(exc.__traceback__)
            safe_frames = [
                {
                    "file": frame.filename.replace("\\", "/").rsplit("/", 1)[-1],
                    "line": int(frame.lineno),
                    "function": frame.name,
                }
                for frame in frames[-12:]
            ]
            trace_digest = hashlib.sha256(
                json.dumps(safe_frames, sort_keys=True, separators=(",", ":")).encode("utf-8")
            ).hexdigest()
            origin = safe_frames[-1] if safe_frames else {
                "file": "unknown", "line": 0, "function": "unknown",
            }
            diagnostic = {
                "diagnostic_id": diagnostic_id,
                "diagnostic_phase": "V1BacktestContextBuilder.build",
                "diagnostic_source": (
                    f"{origin['file']}:{origin['line']}:{origin['function']}"
                ),
                "diagnostic_exception_type": type(exc).__name__,
                "diagnostic_stack": safe_frames,
                "diagnostic_stack_sha256": trace_digest,
            }
            logger.error(
                "V1 context builder failure diagnostic_id=%s run_id=%s snapshot_id=%s "
                "failure_code=%s exception_type=%s traceback_sha256=%s source=%s stack=%s",
                diagnostic_id, run_id, snapshot_id, failure_code, type(exc).__name__,
                trace_digest, diagnostic["diagnostic_source"], safe_frames,
            )
            self.runs.create_run(
                run_id=run_id, snapshot_id=snapshot_id, suite_hash=snapshot["suite_hash"],
                request=request_base,
            )
            failed = self.runs.transition(
                run_id, "failed", error_code=failure_code,
                error_message=safe_message,
                result={
                    "reason": failure_code,
                    "diagnostic_error_type": type(exc).__name__,
                    **diagnostic,
                },
            )
            return {"run": failed, "preflight": preflight, "status": "failed"}

        context_contract_error = None
        if not isinstance(built, BuiltBacktestInputs):
            context_contract_error = "上下文构建器未返回 BuiltBacktestInputs"
        elif not built.contexts:
            context_contract_error = "指定回测区间没有可执行的已完成 Bar 上下文"
        else:
            previous_stamp = None
            for context in built.contexts:
                if not isinstance(context, DecisionContext):
                    context_contract_error = "回测上下文包含非 DecisionContext 对象"
                    break
                stamp = context.bar_timestamp
                if (
                    context.run_id != run_id
                    or context.snapshot_id != snapshot_id
                    or context.symbol != code.strip()
                    or context.timeframe != timeframe
                    or context.closed_bar is not True
                    or not isinstance(stamp, datetime)
                    or stamp.tzinfo is None
                    or context.as_of.tzinfo is None
                    or context.as_of != stamp
                    or stamp < start
                    or stamp > end
                    or (previous_stamp is not None and stamp <= previous_stamp)
                ):
                    context_contract_error = "回测上下文的 run/snapshot/标的/周期/时间顺序绑定不一致"
                    break
                metadata = context.features.get("__meta__", {})
                if (
                    not isinstance(metadata, Mapping)
                    or metadata.get("bar_timestamp") != stamp.isoformat()
                    or metadata.get("as_of") != context.as_of.isoformat()
                    or metadata.get("closed_bar") is not True
                ):
                    context_contract_error = "回测上下文特征元数据与 Bar 时间或完成状态不一致"
                    break
                previous_stamp = stamp
        if context_contract_error:
            self.runs.create_run(
                run_id=run_id, snapshot_id=snapshot_id, suite_hash=snapshot["suite_hash"],
                request=request_base,
            )
            failed = self.runs.transition(
                run_id, "failed", error_code="V1_CONTEXT_CONTRACT_ERROR",
                error_message=context_contract_error,
                result={"reason": "V1_CONTEXT_CONTRACT_ERROR"},
            )
            return {"run": failed, "preflight": preflight, "status": "failed"}

        feature_revisions = sorted({
            str(context.features.get("__meta__", {}).get("source_revision", ""))
            for context in built.contexts
        })
        run_request = {
            **request_base,
            "context_count": len(built.contexts),
            "first_bar": min(item.bar_timestamp for item in built.contexts).isoformat(),
            "last_bar": max(item.bar_timestamp for item in built.contexts).isoformat(),
            "feature_revisions": feature_revisions,
            "provenance": dict(built.provenance),
        }
        self.runs.create_run(
            run_id=run_id, snapshot_id=snapshot_id, suite_hash=snapshot["suite_hash"],
            request=run_request,
        )
        runner = BacktestRunner(
            self.suites, self.accounts, self.reports,
            StrategyRuntime(self.strategies, self.suites),
        )
        try:
            result = runner.run(
                run_id=run_id, snapshot_id=snapshot_id, account_name=account_name,
                starting_cash=starting_cash, contexts=built.contexts,
                future_bars_by_timestamp=built.future_bars_by_timestamp,
                future_bars_by_symbol_timestamp=built.future_bars_by_symbol_timestamp,
                window_type=window_type, out_of_sample_start=out_of_sample_start,
                participation_rate=participation_rate, slippage_bps=slippage_bps,
                fee_rate=fee_rate, run_already_created=True,
                data_provenance={**dict(built.provenance), "preflight": preflight},
                lease_guard=lease_guard,
            )
        except Exception as exc:
            current = self.runs.get_run(run_id)
            if current["status"] in {"created", "running"}:
                self.runs.transition(
                    run_id, "failed", error_code=type(exc).__name__,
                    error_message=str(exc)[:1000],
                )
            raise
        return {
            "status": result.report["status"],
            "run": self.runs.get_run(run_id),
            "report": result.report,
            "account": result.account,
            "decisions": list(result.decisions),
            "preflight": preflight,
            "provenance": dict(built.provenance),
        }
