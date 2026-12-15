"""Application use cases for validating and submitting immutable-snapshot backtests.

The API layer owns HTTP status mapping; this module owns request invariants,
snapshot freezing, idempotent job creation and delegation to the run engine.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Mapping


class BacktestSubmissionError(ValueError):
    def __init__(self, code: str, message: str, detail: dict[str, Any] | None = None):
        super().__init__(message)
        self.code = code
        self.detail = detail or {"code": code, "message": message}


class BacktestSubmissionService:
    def __init__(self, *, suite_repository: Any, job_repository: Any,
                 run_service: Any) -> None:
        self._suites = suite_repository
        self._jobs = job_repository
        self._runs = run_service

    @staticmethod
    def _datetime(value: Any, field: str) -> datetime:
        if isinstance(value, datetime):
            parsed = value
        elif isinstance(value, str):
            try:
                parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            except ValueError as exc:
                raise ValueError(f"{field} 时间格式无效") from exc
        else:
            raise ValueError(f"{field} 必须是 ISO-8601 时间")
        if parsed.tzinfo is None:
            raise ValueError(f"{field} 必须包含时区")
        return parsed

    @staticmethod
    def _validate_source(payload: Mapping[str, Any], *, require_idempotency: bool,
                         forbidden_message: str = "行情、特征和未来成交 Bar 必须由服务端生成") -> tuple[bool, bool]:
        has_snapshot = payload.get("snapshot_id") is not None
        has_suite = payload.get("suite_id") is not None or payload.get("suite_version") is not None
        if has_snapshot and has_suite:
            raise BacktestSubmissionError("BACKTEST_SNAPSHOT_AMBIGUOUS", "snapshot_id 与 suite_id/suite_version 只能选择一种方式")
        if not has_snapshot and not (
            payload.get("suite_id") is not None and payload.get("suite_version") is not None
        ):
            raise BacktestSubmissionError("BACKTEST_REQUEST_SOURCE_MISSING", "必须提供 snapshot_id 或 suite_id+suite_version")
        forbidden = sorted(set(payload) & {
            "contexts", "features", "future_bars", "future_bars_by_timestamp",
        })
        if forbidden:
            raise BacktestSubmissionError("CLIENT_MARKET_DATA_FORBIDDEN", forbidden_message, {"code": "CLIENT_MARKET_DATA_FORBIDDEN", "message": forbidden_message, "fields": forbidden})
        if require_idempotency and (
            not isinstance(payload.get("idempotency_key"), str)
            or not payload["idempotency_key"].strip()
        ):
            raise BacktestSubmissionError("BACKTEST_IDEMPOTENCY_KEY_REQUIRED", "idempotency_key 必须是非空字符串", "idempotency_key 必须是非空字符串")
        return has_snapshot, has_suite

    def _snapshot(self, payload: Mapping[str, Any], has_snapshot: bool) -> dict[str, Any]:
        if has_snapshot:
            return self._suites.get_snapshot(str(payload["snapshot_id"]).strip())
        suite_id = str(payload["suite_id"]).strip()
        version = payload["suite_version"]
        if not suite_id:
            raise ValueError("suite_id 不能为空")
        if not isinstance(version, int) or isinstance(version, bool) or version < 1:
            raise ValueError("suite_version 必须是正整数")
        return self._suites.create_research_snapshot(suite_id, version)

    def enqueue(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        required = ("code", "timeframe", "start", "end", "account_name",
                    "starting_cash", "idempotency_key")
        missing = [key for key in required if payload.get(key) is None]
        has_snapshot = payload.get("snapshot_id") is not None
        has_suite = payload.get("suite_id") is not None or payload.get("suite_version") is not None
        if not has_snapshot and not (
            payload.get("suite_id") is not None and payload.get("suite_version") is not None
        ):
            missing.append("snapshot_id or suite_id+suite_version")
        if has_snapshot and has_suite:
            raise BacktestSubmissionError(
                "BACKTEST_SNAPSHOT_AMBIGUOUS", "snapshot_id 与 suite_id/suite_version 只能选择一种方式",
                {"code": "BACKTEST_SNAPSHOT_AMBIGUOUS", "message": "snapshot_id 与 suite_id/suite_version 只能选择一种方式"},
            )
        if missing:
            raise BacktestSubmissionError(
                "BACKTEST_JOB_REQUEST_INCOMPLETE", "回测任务请求字段不完整",
                {"code": "BACKTEST_JOB_REQUEST_INCOMPLETE", "missing": missing},
            )
        self._validate_source(payload, require_idempotency=True)
        snapshot = self._snapshot(payload, has_snapshot)
        self._runs._validate_snapshot(snapshot)
        start = self._datetime(payload["start"], "start")
        end = self._datetime(payload["end"], "end")
        if start >= end:
            raise ValueError("回测开始时间必须早于结束时间")
        window_type = str(payload.get("window_type", "in_sample"))
        oos = self._datetime(payload["out_of_sample_start"], "out_of_sample_start") \
            if payload.get("out_of_sample_start") is not None else None
        if window_type == "out_of_sample":
            if oos is None or start < oos:
                raise ValueError("样本外回测必须提供有效的 out_of_sample_start")
        elif window_type != "in_sample" or oos is not None:
            raise ValueError("window_type 或 out_of_sample_start 无效")
        normalized = {
            "snapshot_id": snapshot["snapshot_id"],
            "code": str(payload["code"]).strip(),
            "timeframe": str(payload["timeframe"]),
            "start": start.isoformat(), "end": end.isoformat(),
            "account_name": str(payload["account_name"]).strip(),
            "starting_cash": payload["starting_cash"],
            "window_type": window_type,
            "out_of_sample_start": oos.isoformat() if oos else None,
            "participation_rate": payload.get("participation_rate", 0.05),
            "slippage_bps": payload.get("slippage_bps", 5.0),
            "fee_rate": payload.get("fee_rate", 0.0005),
            "index_code": str(payload["index_code"]).strip()
                if payload.get("index_code") is not None else None,
        }
        if not normalized["code"] or not normalized["account_name"]:
            raise ValueError("code 和 account_name 不能为空")
        return self._jobs.create_job(
            payload=normalized, idempotency_key=payload["idempotency_key"].strip(),
        )

    def run(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        required = ("code", "timeframe", "start", "end", "account_name", "starting_cash")
        missing = [key for key in required if payload.get(key) is None]
        has_snapshot = payload.get("snapshot_id") is not None
        has_suite = payload.get("suite_id") is not None or payload.get("suite_version") is not None
        if not has_snapshot and not (
            payload.get("suite_id") is not None and payload.get("suite_version") is not None
        ):
            missing.append("snapshot_id or suite_id+suite_version")
        if has_snapshot and has_suite:
            raise BacktestSubmissionError(
                "BACKTEST_SNAPSHOT_AMBIGUOUS", "snapshot_id 与 suite_id/suite_version 只能选择一种方式",
                {"code": "BACKTEST_SNAPSHOT_AMBIGUOUS", "message": "snapshot_id 与 suite_id/suite_version 只能选择一种方式"},
            )
        if missing:
            raise BacktestSubmissionError(
                "BACKTEST_REQUEST_INCOMPLETE", "回测请求字段不完整",
                {"code": "BACKTEST_REQUEST_INCOMPLETE", "missing": missing},
            )
        self._validate_source(
            payload, require_idempotency=False,
            forbidden_message="历史行情、特征和未来成交 Bar 必须由服务端只读数据适配器生成",
        )
        return self._runs.run(
            run_id=payload.get("run_id"),
            snapshot_id=str(payload["snapshot_id"]) if has_snapshot else None,
            suite_id=str(payload["suite_id"]) if payload.get("suite_id") is not None else None,
            suite_version=payload.get("suite_version"),
            code=str(payload["code"]), timeframe=str(payload["timeframe"]),
            start=self._datetime(payload["start"], "start"),
            end=self._datetime(payload["end"], "end"),
            account_name=str(payload["account_name"]),
            starting_cash=payload["starting_cash"],
            window_type=str(payload.get("window_type", "in_sample")),
            out_of_sample_start=self._datetime(payload["out_of_sample_start"], "out_of_sample_start")
                if payload.get("out_of_sample_start") is not None else None,
            participation_rate=payload.get("participation_rate", 0.05),
            slippage_bps=payload.get("slippage_bps", 5.0),
            fee_rate=payload.get("fee_rate", 0.0005),
            index_code=str(payload["index_code"]).strip()
                if payload.get("index_code") is not None else None,
        )
