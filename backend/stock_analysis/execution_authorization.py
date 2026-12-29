"""Fail-closed authorization guard for live broker order submission.

All flags default to false. Environment variables are intentionally read at
runtime so deployments can keep live execution disabled without database writes.
This module does not grant authorization or provide a UI to enable it.
"""
from __future__ import annotations

import os
from typing import Any


_FLAG_NAMES = (
    "feature_evaluation_wired",
    "live_signal_eligible",
    "execution_authorized",
    "order_submission",
)


def _enabled(name: str) -> bool:
    """Only an explicit true-like environment value enables a flag."""
    return os.getenv(name.upper(), "").strip().lower() in {"1", "true", "yes", "on"}


def authorization_snapshot() -> dict[str, Any]:
    """Return the effective execution flags and whether live submission is allowed."""
    flags = {name: _enabled(name) for name in _FLAG_NAMES}
    blockers = []
    if not flags["execution_authorized"]:
        blockers.append("execution_authorized=false")
    if not flags["order_submission"]:
        blockers.append("order_submission=false")
    return {
        "flags": flags,
        "live_submission_allowed": not blockers,
        "blockers": blockers,
        "policy": "FAIL_CLOSED",
        "source": "environment",
    }


def require_live_submission(*, signal_driven: bool = False) -> None:
    """Reject live submission unless independent authorization switches are enabled.

    Strategy-originated orders additionally require feature evaluation and live
    signal eligibility. Human-originated orders still require execution and
    order-submission authorization.
    """
    state = authorization_snapshot()
    blockers = list(state["blockers"])
    if signal_driven:
        flags = state["flags"]
        if not flags["feature_evaluation_wired"]:
            blockers.append("feature_evaluation_wired=false")
        if not flags["live_signal_eligible"]:
            blockers.append("live_signal_eligible=false")
    if blockers:
        raise ValueError(
            "真实委托执行授权未开放，订单未提交；阻断项：" + "、".join(blockers)
        )
