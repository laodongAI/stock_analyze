"""Application use case for paper-strategy degradation monitoring."""
from __future__ import annotations

import json
import math
import uuid
from datetime import datetime, timezone
from typing import Any


class FusionPaperDegradationService:
    def __init__(self, repository: Any) -> None:
        self._repository = repository

    def evaluate_once(
        self, min_samples: int = 20, window: int = 50,
        win_rate_tolerance: float = 0.10,
        avg_return_tolerance: float = 0.005,
    ) -> dict:
        min_samples, window = int(min_samples), int(window)
        if min_samples < 5 or window < min_samples or window > 500:
            raise ValueError("退化监控要求5<=min_samples<=window<=500")
        if not 0 <= win_rate_tolerance <= 1 or not 0 <= avg_return_tolerance <= 1:
            raise ValueError("退化容忍带必须在0到1之间")
        rows = self._repository.list_closed_paper_positions_for_degradation()
        groups: dict[tuple, list] = {}
        for row in rows:
            key = (row[0], int(row[1]), row[3], row[4], row[2])
            groups.setdefault(key, []).append(row)
        pending_alerts: list[tuple[dict, tuple]] = []
        skipped = 0
        evaluated_at = datetime.now(timezone.utc).isoformat()
        z = 1.96
        for (strategy_id, version, regime, variant_key, code), trades in groups.items():
            sample = trades[:window]
            n = len(sample)
            if n < min_samples:
                skipped += 1
                continue
            approval = self._repository.get_degradation_approval_evidence(
                strategy_id, version, regime, variant_key,
            )
            if not approval:
                skipped += 1
                continue
            try:
                evidence = json.loads(approval[0] or "{}")
            except (TypeError, ValueError):
                skipped += 1
                continue
            baseline = evidence.get("oos_baseline") or evidence
            returns = [
                float(row[7]) / (float(row[5]) * int(row[6]))
                for row in sample if int(row[6]) > 0 and float(row[5]) > 0
            ]
            if len(returns) < min_samples:
                skipped += 1
                continue
            wins = sum(value > 0 for value in returns)
            win_rate = wins / len(returns)
            n = len(returns)
            denom = 1 + z*z/n
            center = (win_rate + z*z/(2*n)) / denom
            margin = z * math.sqrt(win_rate*(1-win_rate)/n + z*z/(4*n*n)) / denom
            win_lower, win_upper = center-margin, center+margin
            mean_return = sum(returns)/n
            variance = sum((value-mean_return)**2 for value in returns)/(n-1)
            return_margin = z * math.sqrt(variance/n)
            return_lower, return_upper = mean_return-return_margin, mean_return+return_margin
            window_start = str(sample[-1][8])
            window_end = str(sample[0][8])
            metrics = []
            baseline_win = baseline.get("oos_win_rate", baseline.get("win_rate"))
            if baseline_win is not None:
                baseline_win = float(baseline_win)
                if not 0 <= baseline_win <= 1:
                    raise ValueError("审批证据中的OOS胜率必须是0到1之间的小数")
                if win_rate < baseline_win-win_rate_tolerance and win_upper < baseline_win:
                    metrics.append((
                        "win_rate", win_rate, baseline_win, win_lower, win_upper,
                        "滚动胜率低于OOS基准且95% Wilson上界仍未达到基准",
                    ))
            baseline_return = baseline.get(
                "oos_avg_return_pct", baseline.get("avg_return_pct"),
            )
            if baseline_return is not None:
                baseline_return = float(baseline_return)
                if mean_return < baseline_return-avg_return_tolerance and return_upper < baseline_return:
                    metrics.append((
                        "avg_return_pct", mean_return, baseline_return,
                        return_lower, return_upper,
                        "滚动费用后平均收益低于OOS基准且95%置信上界仍未达到基准",
                    ))
            for metric, observed, base, lower, upper, reason in metrics:
                alert_id = uuid.uuid4().hex
                pending_alerts.append(({
                    "alert_id": alert_id, "strategy_id": strategy_id,
                    "version": version, "regime": regime, "variant_key": variant_key,
                    "code": code, "sample_count": n, "metric": metric,
                    "observed": observed, "baseline": base,
                    "confidence_interval": [lower, upper], "reason": reason,
                }, (
                    alert_id, strategy_id, version, regime, variant_key, code,
                    window_start, window_end, n, metric, observed, base,
                    lower, upper, reason, evaluated_at,
                )))
        inserted_flags = self._repository.insert_paper_degradation_alerts(
            [values for _, values in pending_alerts]
        )
        created = [
            alert for (alert, _), inserted in zip(pending_alerts, inserted_flags)
            if inserted
        ]
        return {
            "evaluated_groups": len(groups), "alerts_created": created,
            "alerts_count": len(created), "skipped": skipped,
            "policy": "只告警，不自动切换策略或修改审批状态",
        }

    def list_alerts(self, strategy_id: str | None = None, limit: int = 100) -> dict:
        rows = self._repository.list_paper_degradation_alert_rows(strategy_id, limit)
        fields = (
            "alert_id", "strategy_id", "strategy_version", "market_regime",
            "variant_key", "code", "window_start", "window_end", "sample_count",
            "metric", "observed_value", "baseline_value", "confidence_lower",
            "confidence_upper", "reason", "evaluated_at",
        )
        return {"alerts": [dict(zip(fields, row)) for row in rows]}


__all__ = ["FusionPaperDegradationService"]
