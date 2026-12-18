"""Evidence-based suite risk pre-review; never trusts a client-supplied valid flag."""
from __future__ import annotations

from datetime import datetime, timezone
import math
from typing import Any, Callable, Mapping

from backend.strategy_v2.infrastructure.suite_repository import SQLiteSuiteRepository


BacktestReportLoader = Callable[[str], Mapping[str, Any] | None]


class RiskReviewService:
    REQUIRED_RISK_FEATURES = frozenset({
        "is_suspended", "is_redeem_risk", "bond_amount", "remaining_years",
    })

    def __init__(self, repository: SQLiteSuiteRepository,
                 backtest_report_loader: BacktestReportLoader | None = None) -> None:
        self.repository = repository
        self.backtest_report_loader = backtest_report_loader

    def review(self, suite_id: str, version: int, *, backtest_report_id: str | None = None) -> dict[str, Any]:
        suite = self.repository.get_version(suite_id, version)
        deps = suite["dependencies"]
        checks: list[dict[str, Any]] = []
        blockers: list[str] = []
        warnings: list[str] = []

        def check(code: str, passed: bool, detail: str, *, blocking: bool = True) -> None:
            checks.append({"code": code, "passed": bool(passed), "detail": detail,
                           "severity": "blocker" if blocking and not passed else "warning" if not passed else "info"})
            if not passed:
                (blockers if blocking else warnings).append(code)

        for kind in ("selection", "buy", "sell", "risk"):
            item = deps.get(kind, {})
            validation = item.get("metadata", {}).get("validation", {})
            check(f"{kind.upper()}_STATIC_VALIDATION",
                  isinstance(validation, Mapping) and validation.get("valid") is True,
                  f"{kind} 策略必须具有服务端静态校验报告")
            check(f"{kind.upper()}_CONTENT_HASH",
                  bool(item.get("content_hash")) and item.get("version", 0) >= 1,
                  f"{kind} 策略绑定必须固定版本和内容哈希")

        selection_config = deps.get("selection", {}).get("metadata", {}).get("selection_config", {})
        target_count = selection_config.get("target_count") if isinstance(selection_config, Mapping) else None
        check("SELECTION_TARGET_COUNT",
              isinstance(target_count, int) and not isinstance(target_count, bool) and 1 <= target_count <= 50,
              "选债策略必须明确配置 1..50 只目标标的（默认 10）")

        risk = deps.get("risk", {})
        risk_features = set(risk.get("dependencies", {}).get("feature_dependencies", []))
        missing_controls = sorted(self.REQUIRED_RISK_FEATURES - risk_features)
        check("RISK_CONTROL_FEATURES", not missing_controls,
              "风险策略必须覆盖停牌、强赎、成交额和剩余期限；缺少：" + ", ".join(missing_controls))

        policy = risk.get("metadata", {}).get("risk_policy", {})
        if not isinstance(policy, Mapping):
            policy = {}
        limits = {
            "max_trade_loss_pct": (0.0, 2.0),
            "stop_loss_pct": (0.0, 2.0),
            "max_single_bond_position_pct": (0.0, 30.0),
            "max_total_position_pct": (0.0, 80.0),
            "max_portfolio_drawdown_pct": (0.0, 10.0),
        }
        for field, (lower, upper) in limits.items():
            value = policy.get(field)
            valid = isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value)) and lower < float(value) <= upper
            check(f"RISK_LIMIT_{field.upper()}", valid,
                  f"{field} 必须大于 {lower:g}% 且不超过 {upper:g}%（当前值：{value!r}）")

        stop_loss = policy.get("stop_loss_pct")
        max_trade_loss = policy.get("max_trade_loss_pct")
        stop_loss_consistent = (
            isinstance(stop_loss, (int, float)) and not isinstance(stop_loss, bool)
            and isinstance(max_trade_loss, (int, float)) and not isinstance(max_trade_loss, bool)
            and math.isfinite(float(stop_loss)) and math.isfinite(float(max_trade_loss))
            and float(stop_loss) <= float(max_trade_loss)
        )
        check("RISK_STOP_LOSS_WITHIN_TRADE_LIMIT", stop_loss_consistent,
              "止损比例必须有效，且不得高于单笔最大亏损上限")

        backtest_report = None
        if backtest_report_id and self.backtest_report_loader:
            backtest_report = self.backtest_report_loader(backtest_report_id)
        check("BACKTEST_EVIDENCE", isinstance(backtest_report, Mapping),
              "需要可由服务端读取、可校验哈希的样本外回测报告")
        if isinstance(backtest_report, Mapping):
            check("BACKTEST_SUITE_BINDING", backtest_report.get("suite_hash") == suite["content_hash"],
                  "回测报告必须引用完全相同的套装版本哈希")
            check("BACKTEST_STATUS", backtest_report.get("status") == "passed",
                  "回测报告必须通过服务端回归门禁")
            provenance = backtest_report.get("data_provenance", {})
            check(
                "BACKTEST_POINT_IN_TIME_PROVENANCE",
                isinstance(provenance, Mapping)
                and provenance.get("read_only") is True
                and provenance.get("point_in_time") is True,
                "回测必须具有服务端只读、逐时点数据构建证据",
            )
            preflight = provenance.get("preflight", {}) if isinstance(provenance, Mapping) else {}
            check(
                "BACKTEST_DATA_PREFLIGHT_READY",
                isinstance(preflight, Mapping) and preflight.get("ready") is True,
                "回测报告必须关联通过的数据结构与覆盖预检",
            )
            check("BACKTEST_OUT_OF_SAMPLE", backtest_report.get("out_of_sample") is True,
                  "必须包含样本外验证")
            oos_freeze_valid = False
            try:
                frozen_at = datetime.fromisoformat(str(suite["created_at"]).replace("Z", "+00:00"))
                report_frozen_at = datetime.fromisoformat(
                    str(backtest_report["suite_version_created_at"]).replace("Z", "+00:00")
                )
                oos_start = datetime.fromisoformat(
                    str(backtest_report["out_of_sample_start"]).replace("Z", "+00:00")
                )
                window_start = datetime.fromisoformat(
                    str(backtest_report["window_start"]).replace("Z", "+00:00")
                )
                window_end = datetime.fromisoformat(
                    str(backtest_report["window_end"]).replace("Z", "+00:00")
                )
                oos_freeze_valid = (
                    frozen_at.tzinfo is not None and report_frozen_at.tzinfo is not None
                    and oos_start.tzinfo is not None and window_start.tzinfo is not None
                    and window_end.tzinfo is not None
                    and report_frozen_at == frozen_at
                    and oos_start > frozen_at
                    and window_start >= oos_start
                    and window_end >= window_start
                    and backtest_report.get("window_type") == "out_of_sample"
                )
            except (KeyError, TypeError, ValueError):
                oos_freeze_valid = False
            check("BACKTEST_OOS_AFTER_FREEZE", oos_freeze_valid,
                  "样本外区间必须严格晚于该不可变套装版本冻结时间，且报告窗口不得越界")
            sample_count = backtest_report.get("sample_count", 0)
            check("BACKTEST_SAMPLE_SIZE", isinstance(sample_count, int) and sample_count >= 100,
                  "样本外有效样本数不得少于 100")
            metrics = backtest_report.get("metrics", {})
            if not isinstance(metrics, Mapping):
                metrics = {}
            check("BACKTEST_LEDGER_RECONCILIATION", metrics.get("ledger_balanced") is True,
                  "回测账户资金、持仓和账本必须对平")
            sample_count = backtest_report.get("sample_count", 0)
            check(
                "BACKTEST_ACCOUNT_STATE_EVIDENCE_SCHEMA",
                backtest_report.get("account_state_evidence_schema_version") == 1,
                "回测报告必须包含账户状态快照证据版本",
            )
            check(
                "BACKTEST_ACCOUNT_STATE_SNAPSHOTS",
                metrics.get("account_state_snapshot_count") == sample_count
                and metrics.get("account_state_snapshot_ready_count") == sample_count
                and metrics.get("account_state_snapshot_degraded_count") == 0,
                "每个回测 Bar 都必须具有可信账户快照；缺失/降级快照禁止套装通过风险预审",
            )
            curve_revision = metrics.get("account_equity_curve_revision")
            check(
                "BACKTEST_ACCOUNT_EQUITY_CURVE",
                metrics.get("account_equity_curve_ready") is True
                and metrics.get("account_equity_curve_snapshot_count") == sample_count
                and metrics.get("account_equity_curve_ready_count") == sample_count
                and isinstance(curve_revision, str) and len(curve_revision) == 64,
                "每个回测 Bar 必须绑定可信、持久化且带 SHA-256 revision 的账户净值/回撤曲线",
            )
            check(
                "BACKTEST_FIFO_LOT_RECONCILIATION",
                metrics.get("fifo_lots_balanced") is True
                and isinstance(metrics.get("fifo_reconciliation"), Mapping)
                and metrics["fifo_reconciliation"].get("balanced") is True,
                "FIFO lot 剩余数量、卖出分配与账户持仓必须对平",
            )
            max_drawdown = metrics.get("max_drawdown_pct")
            max_drawdown_limit = policy.get("max_portfolio_drawdown_pct")
            check("BACKTEST_MAX_DRAWDOWN",
                  isinstance(max_drawdown, (int, float)) and not isinstance(max_drawdown, bool)
                  and isinstance(max_drawdown_limit, (int, float))
                  and float(max_drawdown) <= float(max_drawdown_limit),
                  "回测最大回撤必须在套装风险上限内")
            max_trade_loss = metrics.get("max_trade_loss_pct")
            max_trade_loss_limit = policy.get("max_trade_loss_pct")
            check("BACKTEST_MAX_TRADE_LOSS",
                  isinstance(max_trade_loss, (int, float)) and not isinstance(max_trade_loss, bool)
                  and isinstance(max_trade_loss_limit, (int, float))
                  and float(max_trade_loss) <= float(max_trade_loss_limit),
                  "回测单笔最大亏损必须在套装风险上限内")
            execution_model = backtest_report.get("execution_model", {})
            check("BACKTEST_NEXT_BAR_EXECUTION",
                  isinstance(execution_model, Mapping)
                  and execution_model.get("fill_rule") == "next_executable_bar_only",
                  "回测必须使用信号 Bar 之后的下一可执行 Bar 成交")
            report_hash = backtest_report.get("report_hash")
            check("BACKTEST_REPORT_HASH", isinstance(report_hash, str) and len(report_hash) == 64,
                  "回测报告必须包含 SHA-256 报告哈希")

        status = "passed" if not blockers else "blocked"
        report = {
            "status": status,
            "suite_hash": suite["content_hash"],
            "checks": checks,
            "blockers": blockers,
            "warnings": warnings,
            "risk_policy": dict(policy),
            "backtest_report_id": backtest_report_id,
            "reviewed_at": datetime.now(timezone.utc).isoformat(),
            "review_engine": "strategy-v2-risk-review-1",
        }
        return self.repository.save_risk_report(suite_id, version, report)
