"""Command-line worker for durable Strategy V2 backtest jobs.

Run with: python -m backend.strategy_v2.application.backtest_worker
"""
from __future__ import annotations

import argparse
from datetime import datetime
import logging
import os
from infrastructure.persistence.sqlite.paths import strategy_market_database_path
import socket
import threading
import time
import uuid
from typing import Any

from backend.strategy_v2.application.backtest_run_service import BacktestRunService
from backend.strategy_v2.infrastructure.backtest_job_repository import (
    BacktestJobConflict, BacktestJobRepository,
)
from backend.strategy_v2.infrastructure.backtest_run_repository import (
    BacktestRunConflict, BacktestRunError, BacktestRunRepository,
)
from backend.strategy_v2.infrastructure.paper_account_repository import AccountError
from backend.strategy_v2.infrastructure.suite_repository import SuiteRepositoryError


LOGGER = logging.getLogger("strategy_v2.backtest_worker")


def _parse_datetime(value: str | None, field: str) -> datetime | None:
    if value is None:
        return None
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError(f"{field} 必须包含时区")
    return parsed


def _terminal_run_result(runs: BacktestRunRepository, run_id: str) -> dict[str, Any] | None:
    try:
        run = runs.get_run(run_id)
    except BacktestRunError:
        return None
    if run["status"] == "completed":
        return {"status": "succeeded", "run_id": run_id, "report_id": run.get("report_id")}
    if run["status"] == "blocked":
        return {"status": "blocked", "run_id": run_id, "result": run.get("result", {})}
    if run["status"] == "failed":
        return {
            "status": "failed", "run_id": run_id,
            "error_code": run.get("error_code"),
            "error_message": run.get("error_message"),
        }
    return {
        "status": "incomplete", "run_id": run_id,
        "run_status": run["status"],
    }


def process_one_job(
    repository: BacktestJobRepository, *, worker_id: str,
    strategy_database_path: str, market_database_path: str,
    lease_seconds: int = 300,
) -> bool:
    job = repository.claim_next(worker_id=worker_id, lease_seconds=lease_seconds)
    if job is None:
        return False

    job_id = job["job_id"]
    run_id = job["run_id"]
    stop_heartbeat = threading.Event()
    lease_lost = threading.Event()

    def lease_guard() -> None:
        if lease_lost.is_set():
            raise BacktestJobConflict("Worker 已失去任务租约，停止回测")
        repository.assert_lease(job_id, worker_id=worker_id)

    def heartbeat_loop() -> None:
        interval = max(2, min(30, lease_seconds // 3))
        while not stop_heartbeat.wait(interval):
            try:
                repository.heartbeat(
                    job_id, worker_id=worker_id, lease_seconds=lease_seconds,
                )
            except BacktestJobConflict:
                lease_lost.set()
                LOGGER.exception("Lost lease for job %s", job_id)
                return
            except Exception:
                LOGGER.exception("Heartbeat failed for job %s", job_id)

    heartbeat = threading.Thread(
        target=heartbeat_loop, name=f"backtest-heartbeat-{job_id}", daemon=True,
    )
    heartbeat.start()

    try:
        payload = dict(job["payload"])
        start = _parse_datetime(payload.get("start"), "start")
        end = _parse_datetime(payload.get("end"), "end")
        if start is None or end is None:
            raise ValueError("start/end 必须提供")
        out_of_sample_start = _parse_datetime(
            payload.get("out_of_sample_start"), "out_of_sample_start",
        )
        service = BacktestRunService(
            strategy_database_path=strategy_database_path,
            market_database_path=market_database_path,
        )
        lease_guard()
        result = service.run(
            run_id=run_id,
            snapshot_id=payload["snapshot_id"],
            code=str(payload["code"]),
            timeframe=str(payload["timeframe"]),
            start=start,
            end=end,
            account_name=str(payload["account_name"]),
            starting_cash=payload["starting_cash"],
            window_type=str(payload.get("window_type", "in_sample")),
            out_of_sample_start=out_of_sample_start,
            participation_rate=payload.get("participation_rate", 0.05),
            slippage_bps=payload.get("slippage_bps", 5.0),
            fee_rate=payload.get("fee_rate", 0.0005),
            lease_guard=lease_guard,
        )
        run = result["run"]
        state = "succeeded" if run["status"] == "completed" else run["status"]
        if state not in {"succeeded", "blocked", "failed"}:
            state = "failed"
        repository.finish(
            job_id, worker_id=worker_id, status=state,
            result={
                "run_id": run_id, "report_id": run.get("report_id"),
                "run_status": run.get("status"),
            },
            error_code=run.get("error_code"),
            error_message=run.get("error_message"),
        )
        return True
    except Exception as exc:
        # If the process died after the run committed but before the queue ack,
        # reconcile terminal runs. Never re-execute a non-terminal run: that could
        # duplicate account/report side effects.
        existing = _terminal_run_result(
            BacktestRunRepository(strategy_database_path), run_id,
        )
        if existing and existing["status"] in {"succeeded", "blocked", "failed"}:
            try:
                repository.finish(
                    job_id, worker_id=worker_id, status=existing["status"],
                    result=existing,
                    error_code=existing.get("error_code"),
                    error_message=existing.get("error_message"),
                )
            except BacktestJobConflict:
                LOGGER.warning("Job %s lease changed during terminal-run reconciliation", job_id)
            return True

        retryable = not isinstance(
            exc, (ValueError, TypeError, AccountError, SuiteRepositoryError, BacktestRunConflict),
        )
        if existing and existing["status"] == "incomplete":
            retryable = False
            exc = RuntimeError(
                "回测运行已创建但未到达终态；为防止重复账户记账，自动重放已阻止。"
                f" run_id={run_id}, status={existing['run_status']}; 原因: {exc}"
            )
        try:
            repository.fail_or_retry(
                job_id, worker_id=worker_id,
                error_code=type(exc).__name__,
                error_message=str(exc),
                retryable=retryable,
            )
        except BacktestJobConflict:
            LOGGER.warning("Job %s lease changed while recording worker failure", job_id)
        LOGGER.exception("Backtest job %s failed", job_id)
        return True
    finally:
        stop_heartbeat.set()
        heartbeat.join(timeout=2)


def main() -> None:
    parser = argparse.ArgumentParser(description="Strategy V2 durable backtest worker")
    parser.add_argument("--worker-id", default=f"{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:8]}")
    parser.add_argument("--poll-seconds", type=float, default=2.0)
    parser.add_argument("--lease-seconds", type=int, default=300)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    if args.poll_seconds < 0.2:
        parser.error("--poll-seconds must be >= 0.2")
    if not 5 <= args.lease_seconds <= 3600:
        parser.error("--lease-seconds must be between 5 and 3600")

    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    database = os.getenv("STRATEGY_V2_DB_PATH", "data_cache/strategy_v2.db")
    market_database = strategy_market_database_path()
    repository = BacktestJobRepository(database)
    LOGGER.info("Worker %s started", args.worker_id)
    while True:
        processed = process_one_job(
            repository, worker_id=args.worker_id,
            strategy_database_path=database,
            market_database_path=market_database,
            lease_seconds=args.lease_seconds,
        )
        if args.once:
            return
        if not processed:
            time.sleep(args.poll_seconds)


if __name__ == "__main__":
    main()
