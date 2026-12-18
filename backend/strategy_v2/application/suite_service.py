"""Application use cases for immutable strategy suites and approvals."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any


class StrategySuiteService:
    def __init__(self, repository: Any, risk_review: Any) -> None:
        self._repository = repository
        self._risk_review = risk_review

    def list_suites(self, limit: int = 100) -> list[dict[str, Any]]:
        return self._repository.list_suites(limit)

    def create_suite(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        bindings = payload.get("bindings")
        if not isinstance(bindings, Mapping):
            raise ValueError("bindings 必须是包含四类精确版本的对象")
        name = payload.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ValueError("套装名称不能为空")
        return self._repository.create_suite(name, bindings)

    def create_version(self, suite_id: str, payload: Mapping[str, Any]) -> dict[str, Any]:
        bindings = payload.get("bindings")
        if not isinstance(bindings, Mapping):
            raise ValueError("bindings 必须是对象")
        return self._repository.create_version(suite_id, bindings)

    def get_version(self, suite_id: str, version: int) -> dict[str, Any]:
        return self._repository.get_version(suite_id, version)

    def risk_review(self, suite_id: str, version: int,
                    payload: Mapping[str, Any]) -> dict[str, Any]:
        return self._risk_review.review(
            suite_id, version,
            backtest_report_id=payload.get("backtest_report_id"),
        )

    def approve(self, suite_id: str, version: int,
                payload: Mapping[str, Any]) -> dict[str, Any]:
        report_id, actor = payload.get("report_id"), payload.get("actor")
        if not isinstance(report_id, str) or not report_id.strip():
            raise ValueError("report_id 必填")
        if not isinstance(actor, str) or not actor.strip():
            raise ValueError("actor 必须是实际审批人标识")
        return self._repository.approve(suite_id, version, report_id, actor)

    def create_snapshot(self, suite_id: str, version: int,
                        payload: Mapping[str, Any]) -> dict[str, Any]:
        return self._repository.create_snapshot(
            suite_id, version, str(payload.get("approval_id", "")),
        )

    def get_snapshot(self, snapshot_id: str) -> dict[str, Any]:
        return self._repository.get_snapshot(snapshot_id)

    def set_status(self, suite_id: str, payload: Mapping[str, Any]) -> dict[str, Any]:
        status = payload.get("status")
        reason = payload.get("reason", "")
        if status not in {"active", "archived"}:
            raise ValueError("status 必须是 active/archived")
        if not isinstance(reason, str) or len(reason) > 240:
            raise ValueError("reason 必须是240字符以内的说明")
        return self._repository.set_suite_status(suite_id, status, reason)

    def list_events(self, suite_id: str) -> list[dict[str, Any]]:
        return self._repository.list_events(suite_id)


__all__ = ["StrategySuiteService"]
