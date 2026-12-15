"""Application use cases for importing broker fills and binding external orders."""
from __future__ import annotations

from typing import Any, Mapping

from backend.strategy_v2.application.errors import (
    BacktestRunError, AccountError, ExternalBrokerEvidenceError,
)
from backend.strategy_v2.application.eastmoney_deal_adapter import EastMoneyDealMappingError
)


class ExternalBrokerIngestionError(ValueError):
    def __init__(self, message: str, status_code: int = 422):
        super().__init__(message)
        self.status_code = status_code


class ExternalBrokerEvidenceIngestionService:
    def __init__(
        self, *, run_repository: Any, paper_account_repository: Any,
        report_repository: Any, evidence_repository: Any,
        deal_reader: Any, normalize_deals: Any,
    ):
        self.runs = run_repository
        self.accounts = paper_account_repository
        self.reports = report_repository
        self.evidence = evidence_repository
        self.reader = deal_reader
        self.normalize = normalize_deals

    @staticmethod
    def _mapping_by_order(mappings: list[dict]) -> dict:
        return {
            item["external_order_id"]: {
                "run_id": item["run_id"], "snapshot_id": item["snapshot_id"],
                "timeframe": item["timeframe"], "strategy_version": item["strategy_version"],
                "v2_account_id": item["v2_account_id"], "v2_order_id": item["v2_order_id"],
            }
            for item in mappings
        }

    def create_order_mapping(self, payload: Mapping[str, Any]) -> dict:
        source = str(payload.get("source") or "eastmoney").strip().lower()
        if source != "eastmoney":
            raise ExternalBrokerIngestionError("当前仅支持 eastmoney 成交来源")
        external_account_id = str(payload.get("external_account_id") or "").strip()
        external_order_id = str(payload.get("external_order_id") or "").strip()
        v2_account_id = str(payload.get("v2_account_id") or "").strip()
        v2_order_id = str(payload.get("v2_order_id") or "").strip()
        run_id = str(payload.get("run_id") or "").strip()
        timeframe = str(payload.get("timeframe") or "").strip()
        if not all((external_account_id, external_order_id, v2_order_id, run_id, timeframe)):
            raise ExternalBrokerIngestionError("券商账户、券商委托号、V2委托号、运行ID和周期均必填")
        try:
            run = self.runs.get_run(run_id)
            if run.get("status") not in {"completed", "blocked"}:
                raise ExternalBrokerIngestionError("只能绑定已完成或已阻断且已持久化的 V2 运行实例", 409)
            run_account_id = str(run.get("account_id") or "")
            if not run_account_id:
                raise ExternalBrokerIngestionError("运行实例没有关联持久化模拟账户", 409)
            if v2_account_id and run_account_id != v2_account_id:
                raise ExternalBrokerIngestionError("V2账户与运行实例绑定账户不一致", 409)
            v2_account_id = run_account_id
            v2_order = self.accounts.get_order(v2_order_id)
            if (v2_order.get("account_id") != v2_account_id or v2_order.get("run_id") != run_id
                    or v2_order.get("snapshot_id") != run.get("snapshot_id")):
                raise ExternalBrokerIngestionError("V2委托不属于指定账户、运行实例或选债快照", 409)
            if v2_order.get("strategy_version") != str(payload.get("strategy_version") or ""):
                raise ExternalBrokerIngestionError("策略版本与 V2 原始委托不一致", 409)
            report = (self.reports.get_report(run.get("report_id")) if run.get("report_id") else None)
            reconstruction = report.get("trade_reconstruction") if isinstance(report, Mapping) else None
            report_timeframe = reconstruction.get("timeframe") if isinstance(reconstruction, Mapping) else None
            if report_timeframe and report_timeframe != timeframe:
                raise ExternalBrokerIngestionError("周期与 V2 回测报告交易重建周期不一致", 409)
            return self.evidence.create_order_mapping({
                "source": source, "external_account_id": external_account_id,
                "external_order_id": external_order_id, "v2_account_id": v2_account_id,
                "v2_order_id": v2_order_id, "run_id": run_id,
                "snapshot_id": str(run.get("snapshot_id") or ""), "timeframe": timeframe,
                "strategy_version": str(v2_order.get("strategy_version") or ""),
            })
        except ExternalBrokerIngestionError:
            raise
        except (BacktestRunError, AccountError) as exc:
            raise ExternalBrokerIngestionError(str(exc), 404) from exc
        except ExternalBrokerEvidenceError as exc:
            raise ExternalBrokerIngestionError(str(exc), 409) from exc
        except Exception as exc:
            raise ExternalBrokerIngestionError(str(exc), 409) from exc

    def ingest_deals(self, payload: Mapping[str, Any]) -> dict:
        account_id = str(payload.get("external_account_id") or "").strip()
        timezone_name = str(payload.get("timezone") or "").strip()
        rows = payload.get("rows")
        if not account_id or not isinstance(rows, list):
            raise ExternalBrokerIngestionError("external_account_id 和 rows 列表必填")
        mappings = self.evidence.list_order_mappings(source="eastmoney", external_account_id=account_id)
        normalized = self.normalize(
            rows, account_id=account_id, timezone_name=timezone_name,
            order_mapping=self._mapping_by_order(mappings),
        )
        try:
            persisted = self.evidence.persist_candidates(
                source="eastmoney", external_account_id=account_id,
                candidates=normalized["candidates"],
            )
        except (EastMoneyDealMappingError, ExternalBrokerEvidenceError) as exc:
            raise ExternalBrokerIngestionError(str(exc), 422) from exc
        return {
            "ok": True,
            "normalization": {
                key: normalized[key] for key in (
                    "source", "account_id", "timezone", "candidate_count",
                    "accounting_eligible_count", "blocked_count", "limitations",
                )
            },
            "persistence": persisted, "candidates": normalized["candidates"],
        }

    def sync_from_ocr(self, payload: Mapping[str, Any]) -> dict:
        account_id = str(payload.get("external_account_id") or "").strip()
        timezone_name = str(payload.get("timezone") or "").strip()
        if not account_id:
            raise ExternalBrokerIngestionError("external_account_id 必填")
        loaded = self.reader.load_deals(limit=payload.get("limit", 2000))
        mappings = self.evidence.list_order_mappings(source="eastmoney", external_account_id=account_id)
        normalized = self.normalize(
            loaded["rows"], account_id=account_id, timezone_name=timezone_name,
            order_mapping=self._mapping_by_order(mappings),
        )
        try:
            persisted = self.evidence.persist_candidates(
                source="eastmoney", external_account_id=account_id,
                candidates=normalized["candidates"],
            )
        except (EastMoneyDealMappingError, ExternalBrokerEvidenceError) as exc:
            raise ExternalBrokerIngestionError(str(exc), 422) from exc
        return {
            "ok": True, "source": loaded["source"], "database": loaded["database"],
            "ocr_rows": loaded["row_count"],
            "missing_deal_id_count": loaded["missing_deal_id_count"],
            "normalization": {
                key: normalized[key] for key in (
                    "candidate_count", "accounting_eligible_count", "blocked_count", "limitations",
                )
            },
            "persistence": persisted, "candidates": normalized["candidates"],
        }


__all__ = ["ExternalBrokerIngestionError", "ExternalBrokerEvidenceIngestionService"]
