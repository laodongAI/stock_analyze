"""Composition root for Strategy V2 API dependencies.

Routers call these factories instead of constructing SQLite adapters directly.
The V1 market database and V2 strategy database remain separate settings.
"""
from __future__ import annotations

import os
from infrastructure.persistence.sqlite.paths import strategy_market_database_path
from typing import Any


def strategy_database_path() -> str:
    return os.getenv("STRATEGY_V2_DB_PATH", "data_cache/strategy_v2.db")


def market_database_path() -> str:
    return strategy_market_database_path()


def strategy_repository() -> Any:
    from backend.strategy_v2.infrastructure.strategy_repository import SQLiteStrategyRepository
    return SQLiteStrategyRepository(strategy_database_path())


def suite_repository() -> Any:
    from backend.strategy_v2.infrastructure.suite_repository import SQLiteSuiteRepository
    return SQLiteSuiteRepository(strategy_database_path())


def backtest_report_repository() -> Any:
    from backend.strategy_v2.infrastructure.backtest_report_repository import BacktestReportRepository
    return BacktestReportRepository(strategy_database_path())


def backtest_job_repository() -> Any:
    from backend.strategy_v2.infrastructure.backtest_job_repository import BacktestJobRepository
    return BacktestJobRepository(strategy_database_path())


def backtest_run_repository() -> Any:
    from backend.strategy_v2.infrastructure.backtest_run_repository import BacktestRunRepository
    return BacktestRunRepository(strategy_database_path())


def paper_account_repository() -> Any:
    from backend.strategy_v2.infrastructure.paper_account_repository import SQLitePaperAccountRepository
    return SQLitePaperAccountRepository(strategy_database_path())


def review_report_repository() -> Any:
    from backend.strategy_v2.infrastructure.review_report_repository import ReviewReportRepository
    return ReviewReportRepository(strategy_database_path())


def review_parity_repository() -> Any:
    from backend.strategy_v2.infrastructure.review_parity_repository import ReviewParityRepository
    return ReviewParityRepository(strategy_database_path())


def monitor_pool_repository() -> Any:
    from backend.strategy_v2.infrastructure.monitor_pool_repository import MonitorPoolRepository
    return MonitorPoolRepository(strategy_database_path())


def external_broker_evidence_repository() -> Any:
    from backend.strategy_v2.infrastructure.external_broker_evidence_repository import ExternalBrokerEvidenceRepository
    return ExternalBrokerEvidenceRepository(strategy_database_path())


def v1_eastmoney_deal_reader() -> Any:
    snapshot = os.getenv("V2_BROKER_EVIDENCE_DB_PATH")
    if snapshot is not None:
        if not snapshot.strip():
            raise ValueError("V2 broker evidence path is empty")
        from backend.strategy_v2.infrastructure.broker_deal_snapshot import BrokerSnapshotReader
        return BrokerSnapshotReader(snapshot)
    from backend.strategy_v2.infrastructure.v1_eastmoney_deal_reader import V1EastMoneyDealReader
    return V1EastMoneyDealReader(os.getenv("V1_MARKET_DB_PATH", "data_cache/store.db"))


def v1_backtest_preflight() -> Any:
    from backend.strategy_v2.infrastructure.v1_backtest_preflight import V1BacktestDataPreflight
    return V1BacktestDataPreflight(market_database_path())


def backtest_run_service() -> Any:
    from backend.strategy_v2.application.backtest_run_service import BacktestRunService
    return BacktestRunService(
        strategy_database_path=strategy_database_path(),
        market_database_path=market_database_path(),
    )





def backtest_submission_service() -> Any:
    from backend.strategy_v2.application.backtest_submission import BacktestSubmissionService
    return BacktestSubmissionService(
        suite_repository=suite_repository(),
        job_repository=backtest_job_repository(),
        run_service=backtest_run_service(),
    )


def backtest_timeline_query_service() -> Any:
    from backend.strategy_v2.application.backtest_timeline import BacktestTimelineQueryService
    return BacktestTimelineQueryService(
        run_repository=backtest_run_repository(),
        paper_account_repository=paper_account_repository(),
    )




def backtest_run_replay_kline_service() -> Any:
    from backend.strategy_v2.application.backtest_run_replay_kline import BacktestRunReplayKlineService
    from backend.strategy_v2.application.backtest_replay_indicators import replay_indicators

    return BacktestRunReplayKlineService(
        run_repository=backtest_run_repository(),
        report_repository=backtest_report_repository(),
        replay_indicators=replay_indicators,
    )


def backtest_review_parity_service() -> Any:
    from backend.strategy_v2.application.backtest_review_parity import BacktestReviewParityService
    from backend.strategy_v2.application.review_parity_service import ReviewParityUnavailable

    return BacktestReviewParityService(
        run_repository=backtest_run_repository(),
        report_repository=backtest_report_repository(),
        parity_service=review_parity_service(),
        parity_repository=review_parity_repository(),
        unavailable_error=ReviewParityUnavailable,
    )



def external_broker_evidence_ingestion_service() -> Any:
    from backend.strategy_v2.application.external_broker_ingestion import ExternalBrokerEvidenceIngestionService
    from backend.strategy_v2.application.eastmoney_deal_adapter import normalize_eastmoney_deals

    return ExternalBrokerEvidenceIngestionService(
        run_repository=backtest_run_repository(),
        paper_account_repository=paper_account_repository(),
        report_repository=backtest_report_repository(),
        evidence_repository=external_broker_evidence_repository(),
        deal_reader=v1_eastmoney_deal_reader(),
        normalize_deals=normalize_eastmoney_deals,
    )



def external_broker_run_reconciliation_service() -> Any:
    from backend.strategy_v2.application.external_reconciliation import ExternalBrokerRunReconciliationService
    from backend.strategy_v2.application.trade_reconstructor import rebuild_round_trips

    return ExternalBrokerRunReconciliationService(
        run_repository=backtest_run_repository(),
        evidence_repository=external_broker_evidence_repository(),
        paper_account_repository=paper_account_repository(),
        rebuild_round_trips=rebuild_round_trips,
    )



def strategy_suite_service() -> Any:
    from backend.strategy_v2.application.suite_service import StrategySuiteService
    return StrategySuiteService(
        repository=suite_repository(),
        risk_review=risk_review_service(),
    )


def native_backtest_review_service() -> Any:
    """Compose evidence-verified native review generation from Application use cases."""
    from backend.strategy_v2.application.native_backtest_review import NativeBacktestReviewService
    from backend.strategy_v2.application.native_review import NativeReviewUnavailable
    from backend.strategy_v2.application.trade_reconstructor import (
        TradeReconstructionError, rebuild_round_trips,
        compare_round_trip_reconstructions,
    )

    return NativeBacktestReviewService(
        run_repository=backtest_run_repository(),
        backtest_report_repository=backtest_report_repository(),
        paper_account_repository=paper_account_repository(),
        context_builder=native_review_context_builder(),
        calculation_service=native_review_calculation_service(),
        review_repository=review_report_repository(),
        strategy_repository=strategy_repository(),
        rebuild_round_trips=rebuild_round_trips,
        compare_round_trip_reconstructions=compare_round_trip_reconstructions,
        unavailable_error=NativeReviewUnavailable,
        reconstruction_error=TradeReconstructionError,
    )



def strategy_catalog_read_service() -> Any:
    from backend.strategy_v2.application.catalog_service import StrategyCatalogService
    from backend.strategy_v2.domain.builtin_nodes import BUILTIN_NODE_REGISTRY
    from backend.strategy_v2.domain.type_checker import DEFAULT_FEATURE_TYPES

    from pathlib import Path
    from backend.strategy_v2.infrastructure.strategy_repository import SQLiteStrategyRepository

    path = strategy_database_path()
    return StrategyCatalogService(
        repository=SQLiteStrategyRepository(path, initialize=False) if Path(path).is_file() else None,
        node_registry=BUILTIN_NODE_REGISTRY,
        feature_types=DEFAULT_FEATURE_TYPES,
    )


def strategy_catalog_service() -> Any:
    from backend.strategy_v2.application.catalog_service import StrategyCatalogService
    from backend.strategy_v2.domain.builtin_nodes import BUILTIN_NODE_REGISTRY
    from backend.strategy_v2.domain.type_checker import DEFAULT_FEATURE_TYPES

    return StrategyCatalogService(
        repository=strategy_repository(),
        node_registry=BUILTIN_NODE_REGISTRY,
        feature_types=DEFAULT_FEATURE_TYPES,
    )


def risk_review_service() -> Any:
    from backend.strategy_v2.application.risk_review import RiskReviewService
    return RiskReviewService(suite_repository(), backtest_report_repository().get_report)


def native_review_calculation_service() -> Any:
    from backend.strategy_v2.application.native_review import V2NativeReviewCalculationService
    return V2NativeReviewCalculationService()


def native_review_context_builder() -> Any:
    from backend.strategy_v2.application.native_review import V2NativeReviewContextBuilder
    return V2NativeReviewContextBuilder()


def market_snapshot_repository() -> Any:
    from backend.strategy_v2.infrastructure.market_snapshot_repository import MarketSnapshotRepository
    return MarketSnapshotRepository(strategy_database_path())


def point_in_time_bond_metadata_resolver() -> Any:
    """Compose a read-only resolver over observed V1 profile/event/tick history."""
    from backend.strategy_v2.infrastructure.v1_point_in_time_metadata import (
        V1PointInTimeBondMetadataResolver,
    )
    return V1PointInTimeBondMetadataResolver(market_database_path())


def candidate_universe_snapshot_builder(metadata_resolver: Any, *, top_n: int = 10) -> Any:
    """Compose the real V1 MTF loader; metadata remains an explicit point-in-time port."""
    from backend.strategy_v2.application.candidate_universe_snapshot import CandidateUniverseSnapshotBuilder
    from backend.strategy_v2.infrastructure.v1_candidate_feature_loader import V1AlignedCandidateFeatureLoader
    from backend.strategy_v2.infrastructure.v1_market_data_adapter import V1SQLiteMarketDataAdapter

    index_code = os.getenv("STRATEGY_V2_MARKET_INDEX_CODE", "399006")
    loader = V1AlignedCandidateFeatureLoader(
        V1SQLiteMarketDataAdapter(market_database_path()),
        index_code=index_code,
    )
    return CandidateUniverseSnapshotBuilder(
        feature_loader=loader,
        metadata_resolver=metadata_resolver,
        top_n=top_n,
        snapshot_repository=market_snapshot_repository(),
    )


def v1_paper_context_builder() -> Any:
    from backend.strategy_v2.infrastructure.v1_paper_context_builder import V1PaperContextBuilder
    return V1PaperContextBuilder(market_database_path())


def realtime_paper_adapter() -> Any:
    from backend.strategy_v2.application.decision_runtime import StrategyRuntime
    from backend.strategy_v2.application.execution_model import NextBarExecutionModel
    from backend.strategy_v2.application.unified_engine import (
        RealtimePaperAdapter, UnifiedExecutionEngine,
    )
    engine = UnifiedExecutionEngine(
        StrategyRuntime(strategy_repository(), suite_repository()),
        NextBarExecutionModel(),
        paper_account_repository(),
    )
    return RealtimePaperAdapter(engine)


def paper_worker_repository() -> Any:
    from backend.strategy_v2.infrastructure.paper_worker_repository import PaperWorkerRepository
    return PaperWorkerRepository(strategy_database_path())


def paper_worker_processor() -> Any:
    from backend.strategy_v2.application.paper_worker import StrategyV2PaperTaskProcessor
    from backend.strategy_v2.infrastructure.suite_repository import SQLiteSuiteRepository
    return StrategyV2PaperTaskProcessor(
        decision_service=paper_decision_service(),
        suite_repository=SQLiteSuiteRepository(strategy_database_path()),
        strategy_repository=strategy_repository(),
    )


def paper_worker(*, worker_id: str, lease_seconds: int = 30) -> Any:
    from backend.strategy_v2.application.paper_worker import PaperWorker
    return PaperWorker(
        repository=paper_worker_repository(),
        processor=paper_worker_processor(),
        worker_id=worker_id,
        lease_seconds=lease_seconds,
    )


def paper_decision_service() -> Any:
    from backend.strategy_v2.application.paper_decision_service import PaperDecisionService
    return PaperDecisionService(
        context_builder=v1_paper_context_builder(),
        paper_adapter=realtime_paper_adapter(),
        candidate_snapshot_repository=market_snapshot_repository(),
    )



def cb5m_state_repository() -> Any:
    from backend.strategy_v2.infrastructure.cb5m_state_repository import SQLiteCB5MStateRepository
    return SQLiteCB5MStateRepository(strategy_database_path())


def cb5m_shadow_service() -> Any:
    from backend.strategy_v2.application.cb5m_shadow_service import CB5MShadowService
    return CB5MShadowService(cb5m_state_repository(), strategy_repository())

def cb5m_shadow_ledger() -> Any:
    from backend.strategy_v2.infrastructure.cb5m_shadow_ledger import CB5MShadowLedger
    return CB5MShadowLedger(strategy_database_path())


def cb5m_shadow_market_data_probe() -> Any:
    from backend.strategy_v2.infrastructure.v1_market_data_adapter import V1SQLiteMarketDataAdapter
    from backend.strategy_v2.infrastructure.cb5m_shadow_market_data_probe import CB5MShadowMarketDataProbe
    return CB5MShadowMarketDataProbe(
        V1SQLiteMarketDataAdapter(market_database_path(), minute_label="close")
    )


_cb5m_provider_registry_instance: Any | None = None


def cb5m_market_data_provider() -> Any:
    """EastMoney 5m bars are candidates only; no review evidence is manufactured."""
    from backend.strategy_v2.infrastructure.cb5m_market_data_provider import CB5MMarketDataProvider
    from infrastructure.market_data.providers import eastmoney
    return CB5MMarketDataProvider(eastmoney.provider)


def cb5m_provider_registry() -> Any:
    """Return the process-local registry with the vendor candidate explicitly unverified."""
    global _cb5m_provider_registry_instance
    if _cb5m_provider_registry_instance is None:
        from backend.strategy_v2.application.cb5m_provider_registry import CB5MProviderRegistry
        _cb5m_provider_registry_instance = CB5MProviderRegistry()
        _cb5m_provider_registry_instance.register_candidate(
            provider=cb5m_market_data_provider(),
            provider_id="eastmoney",
            contract_version="eastmoney-5m-vendor-bar-end-candidate-v1",
        )
    return _cb5m_provider_registry_instance


def cb5m_scan_readiness_service() -> Any:
    """Compose CB5M prerequisites with fail-closed, evidence-backed resolvers."""
    from backend.strategy_v2.application.cb5m_scan_readiness import CB5MScanReadinessService
    from backend.strategy_v2.application.cb5m_trading_calendar_resolver import CB5MTradingCalendarResolver
    from backend.strategy_v2.application.cb5m_bond_underlying_resolver import CB5MBondUnderlyingResolver
    from backend.strategy_v2.infrastructure.v1_bond_profile_mapping_history import (
        V1BondProfileMappingHistoryAdapter,
    )

    # AkShare date-only calendar remains untrusted. V1 profile history is reused
    # read-only for observed-at diagnostics, but the resolver returns PARTIAL until
    # business-valid-from/to and approved provenance are available.
    history = V1BondProfileMappingHistoryAdapter(market_database_path())
    return CB5MScanReadinessService(
        provider_registry=cb5m_provider_registry(),
        calendar_resolver=CB5MTradingCalendarResolver(source=None),
        instrument_mapper=CB5MBondUnderlyingResolver(history_repository=history),
    )


def cb5m_replay_task_repository() -> Any:
    from backend.strategy_v2.infrastructure.cb5m_replay_task_repository import CB5MReplayTaskRepository
    return CB5MReplayTaskRepository(strategy_database_path())


def cb5m_shadow_pipeline() -> Any:
    from backend.strategy_v2.application.cb5m_shadow_pipeline import CB5MShadowPipeline
    return CB5MShadowPipeline(
        cb5m_shadow_service(), cb5m_shadow_ledger(), cb5m_replay_task_repository(),
    )


def cb5m_replay_scheduler() -> Any:
    from backend.strategy_v2.application.cb5m_replay_scheduler import CB5MReplayScheduler
    return CB5MReplayScheduler(cb5m_replay_task_repository(), cb5m_shadow_pipeline())





def review_parity_service() -> Any:
    from backend.strategy_v2.application.review_parity_service import ReviewParityService
    return ReviewParityService()


def strategy_evidence_query_service() -> Any:
    """Compose cross-repository strategy evidence queries at the application boundary."""
    from backend.strategy_v2.application.evidence_query_service import StrategyEvidenceQueryService

    return StrategyEvidenceQueryService(
        runs=backtest_run_repository(),
        reviews=review_report_repository(),
        parity=review_parity_repository(),
        reports=backtest_report_repository(),
        paper_accounts=paper_account_repository(),
        broker_evidence=external_broker_evidence_repository(),
        monitor_pools=monitor_pool_repository(),
    )


__all__ = [
    "strategy_database_path", "market_database_path", "strategy_repository",
    "suite_repository", "backtest_report_repository", "backtest_job_repository",
    "backtest_run_repository", "paper_account_repository", "review_report_repository",
    "review_parity_repository", "monitor_pool_repository",
    "external_broker_evidence_repository", "v1_eastmoney_deal_reader",
    "v1_backtest_preflight", "backtest_run_service", "backtest_submission_service", "backtest_timeline_query_service", "native_backtest_review_service", "strategy_suite_service", "external_broker_run_reconciliation_service", "external_broker_evidence_ingestion_service", "backtest_review_parity_service", "backtest_run_replay_kline_service", "risk_review_service",
    "strategy_catalog_service", "strategy_catalog_read_service",
    "native_review_calculation_service", "native_review_context_builder",
    "candidate_universe_snapshot_builder", "market_snapshot_repository", "point_in_time_bond_metadata_resolver", "v1_paper_context_builder",
    "realtime_paper_adapter", "paper_decision_service", "paper_worker_repository",
    "paper_worker_processor", "paper_worker", "cb5m_state_repository", "cb5m_shadow_service",
    "cb5m_shadow_ledger", "cb5m_shadow_market_data_probe", "cb5m_shadow_pipeline",
    "cb5m_market_data_provider",
    "cb5m_replay_task_repository", "cb5m_replay_scheduler", "cb5m_provider_registry", "cb5m_scan_readiness_service",
    "review_parity_service", "strategy_evidence_query_service",
]
