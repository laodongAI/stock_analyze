"""Pure sample-size and paper-performance approval gate policy."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def evaluate_approval_gate(
    stats: Mapping[str, Any],
    *,
    min_days: int,
    min_trades: int,
    min_winrate: float,
    min_avg_pnl: float,
) -> dict:
    if not isinstance(stats, Mapping):
        raise ValueError("approval gate stats must be a mapping")
    paper_days = int(stats.get("paper_days", 0) or 0)
    closed_trades = int(stats.get("closed_trades", 0) or 0)
    win_rate = float(stats.get("win_rate") or 0)
    avg_pnl = float(stats.get("avg_pnl") or 0)
    failures = []
    if paper_days < min_days:
        failures.append(f"模拟验证天数不足（{paper_days}/{min_days}）")
    if closed_trades < min_trades:
        failures.append(f"已平仓样本不足（{closed_trades}/{min_trades}）")
    if closed_trades >= min_trades:
        if win_rate < min_winrate:
            failures.append(f"模拟胜率低于下限（{win_rate:.0%} < {min_winrate:.0%}）")
        if avg_pnl < min_avg_pnl:
            failures.append(f"单笔均亏超出下限（{avg_pnl:.4f} < {min_avg_pnl}）")
    return {
        "passed": not failures,
        "fail_reasons": failures,
        "stats": dict(stats),
        "thresholds": {
            "min_days": int(min_days),
            "min_trades": int(min_trades),
            "min_winrate": float(min_winrate),
            "min_avg_pnl": float(min_avg_pnl),
        },
    }


__all__ = ["evaluate_approval_gate"]
