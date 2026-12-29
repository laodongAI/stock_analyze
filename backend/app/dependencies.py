"""Application composition root for V1 persistence adapters and services."""
from __future__ import annotations

from functools import lru_cache
import threading
from typing import Any, Callable

from application.services.v1_store_service_registry import V1StoreServiceRegistry
from infrastructure.persistence.v1_repository_factory import V1RepositoryFactory
from infrastructure.persistence.sqlite import SQLiteUnitOfWork


def create_v1_store_services(
    *,
    connection_factory: Callable[[], Any],
    database_path: Callable[[], str],
    logger: Any,
    is_trading_day: Callable,
    is_calendar_loaded: Callable,
    last_trading_day: Callable,
    row_to_dict: Callable,
    unit_of_work_factory: Callable[[], Any] | None = None,
) -> V1StoreServiceRegistry:
    """Compose concrete V1 repositories and their application service registry.

    The legacy stock_analysis.store module supplies compatibility callbacks;
    it no longer constructs infrastructure repositories or the service registry.
    """
    repositories = V1RepositoryFactory(
        connection_factory=connection_factory,
        database_path=database_path,
        logger=logger,
        is_trading_day=is_trading_day,
        is_calendar_loaded=is_calendar_loaded,
        last_trading_day=last_trading_day,
        row_to_dict=row_to_dict,
    )
    services = V1StoreServiceRegistry(
        repository_factory=repositories,
        database_path=database_path,
        logger=logger,
        unit_of_work_factory=unit_of_work_factory or (lambda: SQLiteUnitOfWork(
            database_path(), timeout=30, busy_timeout_ms=30000,
            foreign_keys=False,
        )),
    )
    return services






def get_strategy_run_external_broker_repository():
    """Compose append-only external broker evidence on the active V1 run-ledger database."""
    from infrastructure.repositories.strategy_run_external_broker import (
        StrategyRunExternalBrokerRepository,
    )
    from stock_analysis import store

    return StrategyRunExternalBrokerRepository(connection_factory=store.connect)


def get_strategy_run_context_resolver():
    from application.services.strategy_run_context import build_v1_strategy_run_context_resolver

    return build_v1_strategy_run_context_resolver()


def get_v1_external_broker_mapping_service():
    from application.services.strategy_run_context import V1ExternalBrokerMappingService

    return V1ExternalBrokerMappingService(
        context_resolver=get_strategy_run_context_resolver(),
        repository=get_strategy_run_external_broker_repository(),
    )


def get_v1_external_broker_reconciliation_service():
    from application.services.v1_external_broker_reconciliation import V1ExternalBrokerReconciliationService
    from stock_analysis import strategy_run_ledger

    return V1ExternalBrokerReconciliationService(
        evidence_repository=get_strategy_run_external_broker_repository(),
        internal_fill_reader=strategy_run_ledger.list_fills,
    )


def get_v1_strategy_run_review_repository():
    from infrastructure.repositories.strategy_run_review import StrategyRunReviewRepository
    from stock_analysis import store

    return StrategyRunReviewRepository(connection_factory=store.connect)


def get_v1_strategy_run_review_service():
    from application.services.v1_strategy_run_review import V1StrategyRunReviewService
    from stock_analysis import strategy_run_ledger

    evidence_repository = get_strategy_run_external_broker_repository()
    return V1StrategyRunReviewService(
        review_repository=get_v1_strategy_run_review_repository(),
        internal_fill_reader=strategy_run_ledger.list_fills,
        reconciliation_reader=lambda run_id, batch_id: evidence_repository.list_reconciliations(
            run_id=run_id, batch_id=batch_id,
        ),
        context_resolver=get_strategy_run_context_resolver(),
    )


def get_shared_strategy_regression_service():
    """Compose the V1-compatible shared-runtime regression use case."""
    from application.services.shared_strategy_regression import SharedStrategyRegressionService
    from infrastructure.legacy.strategy_regression_gateway import LegacySharedStrategyRegressionGateway
    from stock_analysis.config import BOND_COST

    return SharedStrategyRegressionService(
        LegacySharedStrategyRegressionGateway(), bond_cost=BOND_COST,
    )






def get_oversold_rebound_backtest_service():
    from application.services.oversold_rebound_backtest import OversoldReboundBacktestService
    from stock_analysis import oversold_rebound
    from stock_analysis.bonds import fetch_bond_kline, fetch_index_daily
    from api.v1.helpers import code_error
    from stock_analysis.log import get_logger

    return OversoldReboundBacktestService(
        fetch_bond_bars=fetch_bond_kline, fetch_index_daily=fetch_index_daily,
        strategy=oversold_rebound, validate_code=code_error,
        logger=get_logger("application.oversold_rebound"),
    )


def get_fusion_strategy_backtest_service():
    from application.services.fusion_strategy_backtest import FusionStrategyBacktestService
    from stock_analysis import strategy_fusion
    from stock_analysis.bonds import bond_stock_mapping, fetch_bond_kline
    from stock_analysis.data import fetch_stock_kline
    from stock_analysis.log import get_logger

    return FusionStrategyBacktestService(
        fetch_bond_bars=fetch_bond_kline,
        fetch_stock_bars=fetch_stock_kline,
        bond_stock_mapping=bond_stock_mapping,
        run_backtest=strategy_fusion.run_fusion_backtest,
        logger=get_logger("application.fusion_backtest"),
    )



def get_fusion_portfolio_backtest_service():
    """Compose fusion portfolio and ablation use cases."""
    from application.services.fusion_portfolio_backtest import FusionPortfolioBacktestService
    from stock_analysis import strategy_fusion, paper_watchlist, paper_strategy_presets
    from stock_analysis.bonds import fetch_bond_spot
    from stock_analysis.bonds import bond_stock_mapping, fetch_bond_kline, fetch_index_kline
    from stock_analysis.data import fetch_stock_kline
    from stock_analysis.config import BOND_MINUTE_PARAMS, BOND_COST
    from stock_analysis.portfolio import run_portfolio
    from stock_analysis.log import get_logger

    return FusionPortfolioBacktestService(
        catalog=get_v1_fusion_strategy_catalog_service(),
        fetch_bond_bars=fetch_bond_kline, fetch_stock_bars=fetch_stock_kline,
        fetch_index_bars=fetch_index_kline, bond_stock_mapping=bond_stock_mapping,
        build_signals=strategy_fusion.build_fusion_signals,
        run_portfolio=run_portfolio, run_ablation=strategy_fusion.run_fusion_ablation,
        run_market_regime=strategy_fusion.run_fusion_market_regime_analysis,
        run_regime_matrix=strategy_fusion.run_fusion_regime_combination_matrix,
        run_walk_forward=strategy_fusion.run_fusion_portfolio_walk_forward,
        fetch_spot=fetch_bond_spot, rank_candidates=paper_watchlist.rank_watchlist_candidates,
        presets=paper_strategy_presets.PRESETS,
        minute_params=BOND_MINUTE_PARAMS, bond_cost=BOND_COST,
        logger=get_logger("application.fusion_portfolio_backtest"),
    )



def get_bond_sr_query_service():
    from application.services.bond_sr_query import BondSupportResistanceQueryService
    from api.v1.helpers import QUAD_PERIODS
    from stock_analysis.bonds import fetch_bond_kline_tail

    return BondSupportResistanceQueryService(
        fetch_bond_tail=fetch_bond_kline_tail,
        quote_cache=get_quote_response_cache_service(),
        supported_periods=QUAD_PERIODS,
    )


def get_sub_chart_query_service():
    from application.services.sub_chart_query import SubChartQueryService
    from api.v1.helpers import chart_payload, QUAD_MAX_BARS, QUAD_PERIODS
    from stock_analysis.bonds import fetch_index_kline_initial_page
    from stock_analysis.data import fetch_stock_kline_initial_page

    return SubChartQueryService(
        stock_page=fetch_stock_kline_initial_page,
        index_page=fetch_index_kline_initial_page,
        chart_payload=chart_payload,
        max_bars_by_period=QUAD_MAX_BARS,
        supported_periods=QUAD_PERIODS,
    )




def get_portfolio_backtest_service():
    """Compose portfolio backtesting with legacy market, universe and engine adapters."""
    from application.services.portfolio_backtest import PortfolioBacktestService
    from api.v1.helpers import QUAD_PERIODS, _CODE_RE, BARS_PER_YEAR_MIN
    from stock_analysis.bonds import fetch_bond_kline, fetch_index_daily, fetch_index_kline
    from stock_analysis.config import BOND_DAILY_PARAMS, BOND_MINUTE_PARAMS
    from stock_analysis.portfolio import run_portfolio
    from stock_analysis.log import get_logger

    return PortfolioBacktestService(
        supported_periods=QUAD_PERIODS, code_pattern=_CODE_RE,
        daily_params=BOND_DAILY_PARAMS, minute_params=BOND_MINUTE_PARAMS,
        bars_per_year=BARS_PER_YEAR_MIN, fetch_bond_bars=fetch_bond_kline,
        fetch_index_daily=fetch_index_daily, fetch_index_kline=fetch_index_kline,
        run_portfolio=run_portfolio,
        universe_queries=get_backtest_universe_query_service(),
        logger=get_logger("application.portfolio_backtest"),
    )



def get_single_bond_backtest_service():
    """Compose the single-bond backtest use case from legacy data and engine adapters."""
    from application.services.single_bond_backtest import SingleBondBacktestService
    from api.v1.helpers import BARS_PER_YEAR_MIN, QUAD_PERIODS, sig_params, code_error
    from stock_analysis.backtest import run_backtest
    from stock_analysis.bonds import fetch_bond_daily, fetch_bond_kline, fetch_index_daily, fetch_index_kline
    from stock_analysis.config import BOND_COST, BOND_DAILY_PARAMS, BOND_MINUTE_PARAMS
    from stock_analysis.indicators import kdj, macd, rsi
    from stock_analysis.signals import build_signals
    from stock_analysis.log import get_logger

    def record_history(kind, codes, period, metrics, strategy=None, detail=None):
        return get_v1_backtest_history_service().record(
            kind, codes, period, metrics or {}, strategy=strategy, detail=detail,
        )

    return SingleBondBacktestService(
        validate_code=code_error, supported_periods=QUAD_PERIODS,
        daily_params=BOND_DAILY_PARAMS, minute_params=BOND_MINUTE_PARAMS,
        bars_per_year=BARS_PER_YEAR_MIN, cost=BOND_COST,
        fetch_bond_daily=fetch_bond_daily, fetch_bond_kline=fetch_bond_kline,
        fetch_index_kline=fetch_index_kline, fetch_index_daily=fetch_index_daily,
        build_signals=build_signals, run_backtest=run_backtest,
        indicator_macd=macd, indicator_kdj=kdj, indicator_rsi=rsi,
        signal_params=sig_params, record_history=record_history,
        logger=get_logger("application.single_bond_backtest"),
    )



def get_daytrade_backtest_service():
    from application.services.daytrade_backtest import DaytradeBacktestService
    from api.v1.helpers import code_error
    from stock_analysis import selfopt
    from stock_analysis.backtest import run_daytrade_backtest
    from stock_analysis.bonds import (
        bond_stock_mapping, fetch_bond_minute, fetch_index_minute,
    )
    from stock_analysis.config import BOND_COST
    from stock_analysis.data import fetch_stock_kline
    from stock_analysis.log import get_logger
    import pandas as pd

    return DaytradeBacktestService(
        validate_code=code_error, best_variant=selfopt.best_variant,
        variant_kwargs=selfopt.variant_kwargs,
        fetch_bond_minute=fetch_bond_minute,
        fetch_index_minute=fetch_index_minute,
        bond_stock_mapping=bond_stock_mapping, fetch_stock_kline=fetch_stock_kline,
        run_backtest=run_daytrade_backtest, bond_cost=BOND_COST,
        timestamp=lambda value: pd.Timestamp(value).normalize(), is_na=pd.isna,
        logger=get_logger("application.daytrade_backtest"),
    )


def get_quad_tail_query_service():
    """Compose the lightweight four-panel tail query with bounded local readers."""
    from application.services.quad_tail_query import QuadTailQueryService
    from api.v1.helpers import chart_pool, chart_tail
    from stock_analysis.bonds import (
        fetch_comparison, fetch_bond_kline_tail, fetch_index_kline_tail,
    )
    from stock_analysis.data import fetch_stock_kline_tail

    return QuadTailQueryService(
        fetch_comparison=fetch_comparison,
        fetch_bond_tail=fetch_bond_kline_tail,
        fetch_index_tail=fetch_index_kline_tail,
        fetch_stock_tail=fetch_stock_kline_tail,
        chart_tail=chart_tail, chart_pool=chart_pool,
        is_trading_time=get_quote_response_cache_service().is_trading_time,
    )


def get_quad_quote_service():
    """Compose the four-panel quote workspace with provider and chart adapters."""
    from application.services.quad_quote_service import QuadQuoteService
    from api.v1.helpers import chart_pool, chart_payload, index_states, sig_params, QUAD_MAX_BARS
    from stock_analysis.attribution import compute_attribution_cached
    from stock_analysis.bonds import (
        bond_stock_mapping, fetch_bond_spot, fetch_bond_kline_initial_page,
        fetch_comparison, fetch_index_kline_initial_page, fetch_sector_daily,
        fetch_stock_industry, match_sector,
    )
    from stock_analysis.data import fetch_stock_kline_initial_page
    from stock_analysis.log import get_logger

    return QuadQuoteService(
        fetch_comparison=fetch_comparison, fetch_bond_spot=fetch_bond_spot,
        bond_stock_mapping=bond_stock_mapping,
        fetch_bond_kline_initial_page=fetch_bond_kline_initial_page,
        fetch_index_kline_initial_page=fetch_index_kline_initial_page,
        fetch_stock_kline_initial_page=fetch_stock_kline_initial_page,
        fetch_stock_industry=fetch_stock_industry,
        fetch_sector_daily=fetch_sector_daily, match_sector=match_sector,
        fetch_attribution=compute_attribution_cached,
        chart_payload=chart_payload, index_states=index_states,
        sig_params=sig_params, chart_pool=chart_pool,
        max_bars_by_period=QUAD_MAX_BARS,
        quote_cache=get_quote_response_cache_service(),
        logger=get_logger("application.quad_quote"),
    )


def get_strategy_lab_backtest_service():
    from application.services.strategy_lab_backtest import StrategyLabBacktestService
    from application.services.strategy_lab_optimization import StrategyLabOptimizationService
    from infrastructure.legacy.strategy_lab_gateway import LegacyStrategyLabGateway
    from stock_analysis import macro, strategy_lab
    from stock_analysis.bonds import (
        bond_stock_mapping, fetch_bond_daily, fetch_bond_kline, fetch_index_kline,
    )
    from stock_analysis.config import BOND_COST
    from stock_analysis.data import fetch_stock_kline
    from stock_analysis.log import get_logger

    registry = LegacyStrategyLabGateway(strategy_lab)
    logger = get_logger("application.strategy_lab_backtest")
    optimization = StrategyLabOptimizationService(
        registry=registry,
        evaluate_parameters=registry.evaluate_parameters,
        cost=BOND_COST,
        event_scanner=registry.scan_event_parameters,
        logger=logger,
    )
    return StrategyLabBacktestService(
        strategy_registry=registry,
        fetch_bond_daily=fetch_bond_daily,
        fetch_bond_kline=fetch_bond_kline,
        fetch_index_kline=fetch_index_kline,
        bond_stock_mapping=bond_stock_mapping,
        fetch_stock_kline=fetch_stock_kline,
        macro_history=macro.macro_history,
        optimization_service=optimization,
        logger=logger,
    )

def get_selection_snapshot_history_service():
    from application.services.selection_snapshot_history import SelectionSnapshotHistoryService
    from stock_analysis import store

    return SelectionSnapshotHistoryService(
        store._service_registry.repository("snapshots", "snapshots"),
    )


def get_v1_store_status():
    """Read the active V1 store status through its path-scoped Application registry."""
    from stock_analysis import store
    return store._service_registry.cached_store_status(100)


def get_v1_fusion_strategy_catalog_service():
    from application.services.v1_fusion_strategy_catalog import V1FusionStrategyCatalogService
    from stock_analysis import store

    return V1FusionStrategyCatalogService(
        store._service_registry.repository("fusion_strategies", "fusion_strategies"),
    )


def get_fusion_strategy_definition_service():
    """Compose fusion definition validation and persistence in the Application boundary."""
    from application.services.fusion_strategy_definition import FusionStrategyDefinitionService
    from stock_analysis import strategy_fusion, paper_strategy_presets
    from stock_analysis.config import BOND_MINUTE_PARAMS

    return FusionStrategyDefinitionService(
        catalog=get_v1_fusion_strategy_catalog_service(),
        validate_config=strategy_fusion.validate_fusion_config,
        default_stop_loss=BOND_MINUTE_PARAMS.stop_loss,
        default_take_profit=BOND_MINUTE_PARAMS.take_profit,
        ensure_research_presets=paper_strategy_presets.ensure_research_presets,
    )


def get_backtest_universe_query_service():
    """Compose backtest universe queries from V1 repositories and dynamic-pool use case."""
    from application.services.backtest_universe_queries import BacktestUniverseQueryService
    from stock_analysis import store

    return BacktestUniverseQueryService(
        bond_queries=store._service_registry.repository("bond_queries", "bond_queries"),
        pool_repository=store._service_registry.repository("backtest_pools", "backtest_pools"),
        dynamic_pool_service=store._service_registry.dynamic_backtest_pools(),
        last_trading_day=store.last_trading_day,
    )


def get_bond_profile_query_service():
    from application.services.bond_profile_queries import BondProfileQueryService
    from stock_analysis import store

    return BondProfileQueryService(
        store._service_registry.repository("bond_profiles", "bond_profiles"),
    )


def get_macd_exit_comparison_service():
    """Compose the multi-timeframe MACD comparison use case."""
    from application.services.macd_exit_comparison import MacdExitComparisonService
    from stock_analysis.bonds import resample_minute_from5
    from stock_analysis.macd_exit_comparison import _complete_higher_bars, run_exit_comparison

    return MacdExitComparisonService(
        backtest_reads=get_v1_backtest_read_service(),
        resample_minute=resample_minute_from5,
        complete_higher_bars=_complete_higher_bars,
        run_comparison=run_exit_comparison,
    )


def get_strategy_set_kline_review_service():
    """Compose the replay K-line review use case from market, ledger and calculation ports."""
    from application.services.strategy_set_kline_review import StrategySetKlineReviewService
    from stock_analysis.indicators import macd, rsi
    from stock_analysis.strategy_set_data import _in_window, make_code_data
    from stock_analysis.strategy_set_rules import BAR_MINUTES, INDEX_CODE

    return StrategySetKlineReviewService(
        market_queries=get_strategy_set_replay_query_service(),
        read_service=get_strategy_set_read_service(),
        bar_minutes=BAR_MINUTES, index_code=INDEX_CODE,
        in_window=_in_window, make_code_data=make_code_data,
        macd=macd, rsi=rsi,
    )


def get_strategy_set_read_service():
    """Compose the Application query service over the V1 compatibility adapter."""
    from application.services.strategy_set_read import StrategySetReadService
    from infrastructure.legacy.strategy_set_read_repository import (
        LegacyStrategySetReadRepository, LegacyStrategySetCalendar,
        legacy_strategy_set_evolution_status,
    )
    from stock_analysis import store, strategy_set_presets, strategy_set_store

    return StrategySetReadService(
        LegacyStrategySetReadRepository(strategy_set_store),
        legacy_strategy_set_evolution_status,
        calendar=LegacyStrategySetCalendar(store),
        presets=strategy_set_presets.PRESETS,
    )


@lru_cache(maxsize=1)
def get_quote_response_cache_service():
    """Process-scoped quote response cache policy and legacy TTL adapter."""
    from application.services.quote_response_cache import QuoteResponseCacheService
    from infrastructure.legacy.quote_cache_adapter import LegacyQuoteCacheAdapter
    from stock_analysis import store
    from stock_analysis.log import get_logger

    return QuoteResponseCacheService(
        LegacyQuoteCacheAdapter(store), logger=get_logger("application.quote_cache"),
    )


def create_trading_calendar_provider():
    """Create the Infrastructure AkShare trading-calendar adapter."""
    from infrastructure.market_data.providers.akshare_calendar import AkShareTradingCalendarProvider

    return AkShareTradingCalendarProvider()


def create_industry_mapping_repository(cache_dir: str):
    """Create the Infrastructure JSON industry-mapping repository."""
    from infrastructure.market_data.cache.json_industry_mapping import JsonIndustryMappingRepository

    return JsonIndustryMappingRepository(cache_dir)



def create_bond_stock_mapping_service(*, cache_dir: str, akshare_client: Any):
    """Compose bond-to-stock mapping with its JSON and AkShare adapters."""
    from application.services.bond_stock_mapping import BondStockMappingService
    from infrastructure.market_data.cache.json_bond_stock_mapping import JsonBondStockMappingRepository
    from infrastructure.market_data.providers.akshare_bond_stock_mapping import AkShareBondStockMappingProvider

    return BondStockMappingService(
        repository=JsonBondStockMappingRepository(cache_dir),
        provider=AkShareBondStockMappingProvider(akshare_client),
    )


def create_index_realtime_quote_service(
    *, request_json: Callable, hosts: Any, request_token: str,
    sina_quotes: Callable, cache: Callable, logger: Any,
):
    """Compose the index real-time quote use case from provider callbacks."""
    from application.services.index_realtime_quotes import IndexRealtimeQuoteService

    return IndexRealtimeQuoteService(
        request_json=request_json,
        hosts=hosts,
        request_token=request_token,
        sina_quotes=sina_quotes,
        cache=cache,
        logger=logger,
    )


def create_board_map_provider(*, cache_dir: str, fetch_json: Callable, hosts: Any, ut_list: str, logger: Any):
    """Compose the EastMoney board-map provider and its JSON cache."""
    from infrastructure.market_data.cache.json_board_map import JsonBoardMapCache
    from infrastructure.market_data.providers.eastmoney_board_map import EastMoneyBoardMapProvider

    return EastMoneyBoardMapProvider(
        cache=JsonBoardMapCache(cache_dir),
        fetch_json=fetch_json,
        hosts=hosts,
        ut_list=ut_list,
        logger=logger,
    )


def create_bond_profile_sync_service(*, repository: Any, logger: Any):
    """Compose the V1 bond-profile sync use case with its EastMoney adapter."""
    from application.services.bond_profile_sync import BondProfileSyncService
    from infrastructure.market_data.providers.eastmoney_bond_profiles import EastMoneyBondProfileProvider

    return BondProfileSyncService(
        repository=repository,
        provider=EastMoneyBondProfileProvider(),
        logger=logger,
    )


def create_stock_industry_sync_service(
    *,
    scope_provider: Callable,
    retry_call: Callable,
    cache_dir: str,
    profile_repository: Any,
    logger: Any,
):
    """Compose stock-industry synchronization with Infrastructure adapters."""
    from application.services.stock_industry_sync import StockIndustrySyncService
    from infrastructure.market_data.cache.json_industry_mapping import JsonIndustryMappingRepository
    from infrastructure.market_data.http_client import http_get_json
    from infrastructure.market_data.providers.eastmoney_stock_industry import EastMoneyStockIndustryProvider

    provider = EastMoneyStockIndustryProvider(
        lambda url, **kwargs: retry_call(
            lambda: http_get_json(url, **kwargs)
        )
    )
    return StockIndustrySyncService(
        scope_provider=scope_provider,
        industry_provider=provider,
        mapping_repository=JsonIndustryMappingRepository(cache_dir),
        profile_repository=profile_repository,
        logger=logger,
    )


def create_market_data_services(
    *,
    store: Any,
    providers: dict[str, Any],
    accumulate_minute: Callable,
    cache_dir: str,
    fetch_params: Any,
    logger: Any,
    normalizer: Callable,
    ensure_patch: Callable,
    before_request: Callable,
    after_request: Callable,
    bounded_call: Callable,
    scheduled_sources: tuple[str, ...],
    eastmoney_kline: Callable,
    stock_secid: Callable,
    now: Callable,
    monotonic: Callable,
    sleep: Callable,
    gap_cooldown: dict,
    gap_cooldown_seconds: float,
    busy_retry_seconds: float,
    source_unavailable_type: type[BaseException],
    source_busy_type: type[BaseException],
    eastmoney_source: str,
    sina_source: str,
    resample_minute: Callable,
    resample_weekly: Callable,
):
    """Compose the process-scoped market-data application services.

    This is the only place that wires V1 persistence adapters, external
    providers, cache implementations and market-data use cases together.
    """
    import akshare as ak

    from application.services.daily_market_data import DailyMarketDataService
    from application.services.market_data_service_registry import MarketDataServiceRegistry
    from application.services.market_data_sync import MarketDataSyncService
    from application.services.stock_daily_sync import StockDailySyncService
    from application.services.stock_kline_history import StockKlineHistoryService
    from application.services.stock_market_data import StockMarketDataService
    from infrastructure.market_data.cache.csv_daily_history import CsvDailyHistoryCache
    from infrastructure.market_data.providers.akshare_daily import AkShareDailyProvider
    from infrastructure.market_data.retry import MarketDataRetryExecutor
    from infrastructure.market_data.providers.registry import get_market_data_provider
    from infrastructure.persistence.repositories.v1_daily_bar_port_adapter import V1DailyBarRepositoryAdapter
    from infrastructure.persistence.repositories.v1_minute_bar_port_adapter import V1MinuteBarRepositoryAdapter
    from infrastructure.persistence.repositories.v1_stock_bar_port_adapter import V1StockBarRepositoryAdapter

    providers = providers or {
        name: get_market_data_provider(name)
        for name in ("eastmoney", "sina", "tencent")
    }
    akshare_daily = AkShareDailyProvider(ak)
    retry_executor = MarketDataRetryExecutor(
        ensure_patch=ensure_patch,
        before_request=before_request,
        after_request=after_request,
        source_unavailable_type=source_unavailable_type,
        scheduled_sources=scheduled_sources,
        bounded_call=bounded_call,
        sleep=sleep,
        logger=logger,
    )

    def akshare_daily_fetch(symbol: str, start: str, end: str):
        return akshare_daily.fetch_daily(symbol, start, end)

    def akshare_sina_daily(symbol: str):
        return akshare_daily.fetch_sina_daily(symbol)

    def akshare_sina_stock_daily(symbol: str):
        return akshare_daily.fetch_sina_stock_daily(
            symbol, providers["sina"].stock_symbol,
        )

    def akshare_index_daily():
        return akshare_daily.fetch_index_daily()

    def eastmoney_stock_daily(symbol: str):
        return eastmoney_kline(stock_secid(symbol), "101")

    def tencent_stock_daily(symbol: str):
        frame = providers["tencent"].kline(
            providers["tencent"].stock_symbol(symbol),
            240,
            providers["tencent"].MAX_BARS,
        )
        frame = frame.rename(columns={"datetime": "date"})
        frame["date"] = frame["date"].dt.normalize()
        return frame[["date", "open", "high", "low", "close", "volume"]]

    minute_repository = V1MinuteBarRepositoryAdapter(
        market_bars=store._get_market_bar_repository(),
        ttl=store.ttl,
        is_trading_time=store.is_trading_time,
        is_trading_day=store.is_trading_day,
        last_trading_day=store.last_trading_day,
    )
    market_sync = MarketDataSyncService(
        repository=minute_repository,
        fetch_params=fetch_params,
        normalizer=normalizer,
        source_unavailable_types=(source_unavailable_type,),
        source_busy_types=(source_busy_type,),
        logger=logger,
        now=now,
        monotonic=monotonic,
        gap_cooldown=gap_cooldown,
        gap_cooldown_seconds=gap_cooldown_seconds,
        busy_retry_seconds=busy_retry_seconds,
    )
    daily = DailyMarketDataService(
        cache=CsvDailyHistoryCache(cache_dir),
        eastmoney_daily=akshare_daily_fetch,
        sina_daily=akshare_sina_daily,
        index_daily=akshare_index_daily,
        eastmoney_stock_daily=eastmoney_stock_daily,
        sina_stock_daily=akshare_sina_stock_daily,
        tencent_stock_daily=tencent_stock_daily,
        retry_call=retry_executor.call,
        normalizer=normalizer,
        eastmoney_source=eastmoney_source,
        sina_source=sina_source,
        logger=logger,
    )
    stock_minute = StockMarketDataService(
        providers=providers,
        accumulate_minute=accumulate_minute,
        logger=logger,
    )
    stock_history = StockKlineHistoryService(
        repository=V1StockBarRepositoryAdapter(
            market_bars=store._get_market_bar_repository(),
        ),
        resample_minute=resample_minute,
        resample_weekly=resample_weekly,
    )
    stock_daily_sync = StockDailySyncService(
        repository=V1DailyBarRepositoryAdapter(
            market_bars=store._get_market_bar_repository(),
            universe=store._get_universe_repository(),
            last_trading_day=store.last_trading_day,
        ),
        fetch_eastmoney=lambda symbol, beg, end: eastmoney_kline(
            stock_secid(symbol), "101", fq="1", beg=beg, end=end,
        ),
        fetch_fallback=daily.stock_daily,
        normalizer=normalizer,
        logger=logger,
        sleep=sleep,
    )
    return MarketDataServiceRegistry(
        market_sync=market_sync,
        daily=daily,
        stock_minute=stock_minute,
        stock_kline_history=stock_history,
        stock_daily_sync=stock_daily_sync,
        akshare_daily_provider=akshare_daily,
        retry_executor=retry_executor,
    )











def get_v1_backtest_read_service() -> Any:
    """Resolve the V1 backtest-evidence query service."""
    from application.services.v1_backtest_reads import V1BacktestReadService
    from stock_analysis import store

    return V1BacktestReadService(
        store._service_registry.backtest_read_repository(),
        market_bars=store._service_registry.repository("market_bars", "market_bars"),
    )


def get_v1_bond_universe_query_service() -> Any:
    """Resolve the V1 bond-universe query service through the active repository registry."""
    from application.services.bond_universe_query import BondUniverseQueryService
    from stock_analysis import store

    repository = store._service_registry.repository("universe", "universe")
    return BondUniverseQueryService(repository)


def get_v1_backtest_history_service() -> Any:
    """Resolve the V1 backtest-history Application service."""
    from application.services.backtest_history import BacktestHistoryService
    from stock_analysis import store

    return BacktestHistoryService(store._service_registry.backtest_history_repository())


def get_v1_bond_terms_repository() -> Any:
    """Resolve the active V1 bond-terms repository."""
    from stock_analysis import store

    return store._service_registry.bond_terms_repository()


def get_strategy_set_replay_query_service() -> Any:
    """Compose replay queries with the active V1 market repository and ledger reader."""
    from application.services.strategy_set_replay_query import StrategySetReplayQueryService
    from stock_analysis import store, strategy_run_ledger

    return StrategySetReplayQueryService(
        market_bars=store._service_registry.repository("market_bars", "market_bars"),
        list_run_fills=strategy_run_ledger.list_fills,
        bond_profiles=store._service_registry.repository("bond_profiles", "bond_profiles"),
    )


def get_alert_history_query_service() -> Any:
    """Resolve the active V1 alert-history query service from the store registry."""
    from application.services.alert_history import AlertHistoryQueryService
    from stock_analysis import store

    return AlertHistoryQueryService(store._service_registry.alert_history_repository())


def initialize_v1_strategy_set_presets() -> dict[str, Any]:
    """Run the V1 built-in preset initialization use case against the V1 store."""
    from application.services.strategy_set_preset_initializer import (
        initialize_builtin_strategy_set_presets,
    )
    from infrastructure.persistence.repositories import v1_strategy_set_store
    from stock_analysis.strategy_set_presets import PRESETS

    return initialize_builtin_strategy_set_presets(v1_strategy_set_store, PRESETS)


def market_data_source_policy() -> tuple[Any, Any, type[BaseException]]:
    """Expose source priority labels and source-unavailable error at the composition boundary."""
    from infrastructure.market_data.source_guard import CRITICAL, EASTMONEY, SourceUnavailableError

    return CRITICAL, EASTMONEY, SourceUnavailableError


def create_akshare_bond_provider(client: Any | None = None) -> Any:
    """Create the Infrastructure adapter for AKShare bond and stock APIs."""
    if client is None:
        import akshare as client
    from infrastructure.market_data.providers.akshare_bonds import AkShareBondProvider

    return AkShareBondProvider(client)


def create_bond_market_data_providers() -> tuple[Any, Any]:
    """Create the process-scoped Sina and Tencent Infrastructure adapters."""
    from infrastructure.market_data.providers.registry import get_market_data_provider

    return get_market_data_provider("sina"), get_market_data_provider("tencent")


def market_data_http_get() -> Callable:
    from infrastructure.market_data.http_client import http_get

    return http_get


def create_bond_domain_service(service_name: str, **dependencies: Any) -> Any:
    """Compose a bond-domain Application service from explicit dependencies."""
    services = {
        "bond_minute_history": ("application.services.bond_minute_history", "BondMinuteHistoryService"),
        "bond_daily_history": ("application.services.bond_daily_history", "BondDailyHistoryService"),
        "index_daily_history": ("application.services.index_daily_history", "IndexDailyHistoryService"),
        "market_kline_history": ("application.services.stock_kline_history", "MarketKlineHistoryService"),
        "sector_market_data": ("application.services.sector_market_data", "SectorMarketDataService"),
        "bond_realtime_quotes": ("application.services.bond_realtime_quotes", "BondRealtimeQuoteService"),
    }
    try:
        module_name, class_name = services[service_name]
    except KeyError as exc:
        raise ValueError(f"unsupported bond application service: {service_name}") from exc
    from importlib import import_module

    service_type = getattr(import_module(module_name), class_name)
    return service_type(**dependencies)


def create_v1_daily_bar_repository_adapter(**dependencies: Any) -> Any:
    """Compose the V1 daily-bar port adapter at the application boundary."""
    from infrastructure.persistence.repositories.v1_daily_bar_port_adapter import V1DailyBarRepositoryAdapter

    return V1DailyBarRepositoryAdapter(**dependencies)


def create_v1_stock_bar_repository_adapter(**dependencies: Any) -> Any:
    """Compose the V1 stock-bar port adapter at the application boundary."""
    from infrastructure.persistence.repositories.v1_stock_bar_port_adapter import V1StockBarRepositoryAdapter

    return V1StockBarRepositoryAdapter(**dependencies)


__all__ = [
    "create_v1_store_services", "create_market_data_services",
    "get_quote_response_cache_service", "get_shared_strategy_regression_service",
    "get_strategy_set_read_service", "get_strategy_set_kline_review_service",
    "get_macd_exit_comparison_service", "get_bond_profile_query_service", "get_backtest_universe_query_service", "get_v1_fusion_strategy_catalog_service",
    "get_quad_tail_query_service",
    "get_selection_snapshot_history_service", "get_v1_store_status",
    "get_strategy_lab_backtest_service", "get_quad_quote_service", "get_daytrade_backtest_service", "get_single_bond_backtest_service", "get_portfolio_backtest_service", "get_sub_chart_query_service", "get_bond_sr_query_service", "get_fusion_strategy_backtest_service", "get_fusion_portfolio_backtest_service", "get_oversold_rebound_backtest_service",
    "initialize_v1_strategy_set_presets", "get_alert_history_query_service", "get_strategy_set_replay_query_service", "get_v1_bond_terms_repository", "get_v1_backtest_history_service", "get_v1_bond_universe_query_service", "get_v1_backtest_read_service",
    "create_trading_calendar_provider", "create_industry_mapping_repository",
    "create_bond_profile_sync_service", "create_stock_industry_sync_service",
    "create_board_map_provider", "create_bond_stock_mapping_service",
    "create_index_realtime_quote_service", "create_bond_market_data_providers",
    "create_bond_domain_service", "create_akshare_bond_provider",
    "market_data_source_policy",
    "create_v1_daily_bar_repository_adapter",
    "create_v1_stock_bar_repository_adapter",
    "get_bond_detail_query_service", "get_market_data_services",
    "get_bond_realtime_quote_service", "get_market_kline_history_service",
    "get_fusion_paper_entry_decision_service", "get_fusion_paper_execution_service",
    "get_manual_paper_ledger_repository", "get_manual_paper_matching_service",
    "get_strategy_run_external_broker_repository", "get_strategy_run_context_resolver",
    "get_v1_external_broker_mapping_service", "get_v1_external_broker_reconciliation_service",
    "get_v1_strategy_run_review_repository", "get_v1_strategy_run_review_service",
    "get_fusion_paper_worker_service", "get_fusion_paper_ledger_repository",
    "get_fusion_paper_degradation_service",
]


@lru_cache(maxsize=3)
def get_bond_detail_query_service():
    """Compose the bond detail chart query use case from market and indicator ports."""
    from application.services.bond_detail_query import BondDetailQueryService
    from stock_analysis.bonds import bond_stock_mapping, fetch_bond_kline, fetch_stock_spot
    from stock_analysis.data import fetch_stock_kline
    from stock_analysis.config import BOND_DAILY_PARAMS, BOND_MINUTE_PARAMS
    from stock_analysis.indicators import kdj, macd
    from stock_analysis.signals import build_signals
    from stock_analysis.log import get_logger
    from api.v1.helpers import index_states

    return BondDetailQueryService(
        fetch_bond_kline=fetch_bond_kline,
        fetch_stock_spot=fetch_stock_spot,
        bond_stock_mapping=bond_stock_mapping,
        fetch_stock_kline=fetch_stock_kline,
        daily_params=BOND_DAILY_PARAMS,
        minute_params=BOND_MINUTE_PARAMS,
        build_signals=build_signals,
        macd=macd,
        kdj=kdj,
        index_states=index_states,
        cache_age=get_quote_response_cache_service().age,
        logger=get_logger("application.bond_detail_query"),
    )

_market_data_services_registry = None
_market_data_services_lock = threading.RLock()


def get_market_data_services(force: bool = False):
    """Own process-scoped market-data service composition and cache lifecycle."""
    global _market_data_services_registry
    with _market_data_services_lock:
        if force or _market_data_services_registry is None:
            import time
            from infrastructure.market_data.source_guard import (
                EAST_HIS, EAST_LIST, EASTMONEY, SINA,
                SourceBusyError, SourceUnavailableError,
            )
            from stock_analysis import data, store
            from stock_analysis.config import FETCH_PARAMS

            _market_data_services_registry = create_market_data_services(
                store=store,
                providers={
                    "eastmoney": data._eastmoney_provider,
                    "sina": data._sina,
                    "tencent": data._tencent,
                },
                accumulate_minute=data.accumulate_minute,
                cache_dir=data.CACHE_DIR,
                fetch_params=FETCH_PARAMS,
                logger=data.log,
                normalizer=data.normalize_ohlc,
                eastmoney_kline=data.em_kline,
                stock_secid=data.stock_secid,
                now=data._now,
                monotonic=time.monotonic,
                sleep=time.sleep,
                gap_cooldown=data._gap_cooldown,
                gap_cooldown_seconds=data.GAP_COOLDOWN_SEC,
                busy_retry_seconds=data.BUSY_RETRY_SEC,
                source_unavailable_type=SourceUnavailableError,
                source_busy_type=SourceBusyError,
                ensure_patch=data.ensure_akshare_patch,
                before_request=data.before_request,
                after_request=data.after_request,
                bounded_call=data._call_bounded,
                scheduled_sources=(EAST_HIS, EAST_LIST),
                eastmoney_source=EASTMONEY,
                sina_source=SINA,
                resample_minute=data.resample_minute_from5,
                resample_weekly=data.resample_weekly,
            )
        return _market_data_services_registry


def get_bond_realtime_quote_service():
    """Compose the V1 bond realtime quote/fallback policy at the application boundary."""
    import time
    from application.services.bond_realtime_quotes import BondRealtimeQuoteService
    from stock_analysis import bonds, store

    return BondRealtimeQuoteService(
        is_trading_time=store.is_trading_time,
        local_comparison=bonds._local_comparison,
        spot_source=bonds._fetch_bond_spot_source,
        spot_from_comparison=bonds._spot_from_comparison,
        comparison_fetcher=bonds.fetch_comparison,
        ttl=store.ttl,
        spot_history=bonds._spot_history,
        wall_time=time.time,
        monotonic=time.monotonic,
        logger=bonds.log,
        sina_comparison=bonds._fetch_sina_comparison,
        tencent_comparison=bonds._fetch_tencent_comparison,
        last_good_comparison=lambda: (bonds._last_good_comp, bonds._last_good_comp_at),
        freshen_local=bonds._freshen_if_stale,
        source_unavailable_error=bonds.SourceUnavailableError,
        spot_ttl=bonds.SPOT_TTL,
        comparison_ttl=bonds.COMPARISON_TTL,
        stale_comparison_max_seconds=bonds._STALE_COMP_MAX_SEC,
    )


@lru_cache(maxsize=3)
def get_market_kline_history_service(asset: str):
    """Compose the shared cursor-based K-line history service for one asset."""
    from application.services.stock_kline_history import MarketKlineHistoryService
    from infrastructure.persistence.repositories.v1_stock_bar_port_adapter import V1StockBarRepositoryAdapter
    from stock_analysis import store
    from stock_analysis.data import resample_minute_from5, resample_weekly

    if asset not in ("bond", "stock", "index"):
        raise ValueError(f"unsupported market history asset: {asset}")
    repository = V1StockBarRepositoryAdapter(
        market_bars=store._get_market_bar_repository(),
        load_daily_page=lambda *args, **kwargs: store.load_daily_page(*args, **kwargs),
        load_minute_page=lambda *args, **kwargs: store.load_minute_page(*args, **kwargs),
    )
    return MarketKlineHistoryService(
        repository=repository,
        resample_minute=resample_minute_from5,
        resample_weekly=resample_weekly,
        asset=asset,
        merge_native_aggregates=(asset == "bond"),
        weekly_cursor_mode="before_day",
        minute_source_limit=5000,
        daily_source_limit=5000,
    )


def get_fusion_paper_entry_decision_service():
    """Compose the Application-owned paper entry decision use case."""
    from application.services.fusion_paper_entry_decision import FusionPaperEntryDecisionService
    from stock_analysis import paper_methods, paper_strategy_runtime

    return FusionPaperEntryDecisionService(
        evaluate_strategy=paper_strategy_runtime.evaluate_paper_strategy,
        target_position_ratio=paper_strategy_runtime.target_position_ratio,
        evaluate_entry_capacity=paper_methods.evaluate_entry_capacity,
    )


def get_fusion_paper_execution_service():
    """Compose fusion-paper Application commands over the V1 ledger repository."""
    from application.services.fusion_paper_execution import FusionPaperExecutionService
    from infrastructure.legacy.fusion_paper_execution_gateway import LegacyFusionPaperExecutionGateway

    return FusionPaperExecutionService(
        LegacyFusionPaperExecutionGateway(get_fusion_paper_ledger_repository())
    )


def get_manual_paper_ledger_repository():
    """Compose the V1 manual-paper ledger and its FIFO protection adapter."""
    from infrastructure.repositories.manual_paper_ledger import ManualPaperLedgerRepository
    from infrastructure.repositories.manual_paper_stop_protection import ManualPaperStopProtectionRepository
    from stock_analysis import store

    return ManualPaperLedgerRepository(
        connection_factory=lambda: store.connect(),
        stop_protection_repository=ManualPaperStopProtectionRepository(),
    )


def get_manual_paper_matching_service():
    """Compose manual-paper matching from the V1 ledger and market-data adapters."""
    from application.services.manual_paper_matching import ManualPaperMatchingService
    from stock_analysis import store
    from stock_analysis.config import BOND_COST

    return ManualPaperMatchingService(
        ledger_repository=get_manual_paper_ledger_repository(),
        market_bar_reader=lambda code, period: store.load_minute("bond", str(code), str(period)),
        volume_validator=store.validate_minute_volume_metadata,
        cost_model=BOND_COST,
    )


def get_fusion_paper_worker_service():
    """Compose Application worker use cases over V1 market and ledger adapters."""
    from application.services.fusion_paper_workers import FusionPaperWorkerService
    from infrastructure.legacy.fusion_paper_worker_gateway import LegacyFusionPaperWorkerGateway

    return FusionPaperWorkerService(
        LegacyFusionPaperWorkerGateway(get_fusion_paper_ledger_repository()),
        entry_decision_service=get_fusion_paper_entry_decision_service(),
    )


def get_fusion_paper_ledger_repository():
    """Return the V1 fusion-paper ledger repository from the composition root."""
    from infrastructure.repositories.fusion_paper_ledger import FusionPaperLedgerRepository
    from stock_analysis import store

    return FusionPaperLedgerRepository(connection_factory=lambda: store.connect())


def get_fusion_paper_degradation_service():
    """Compose paper degradation monitoring with the V1 ledger repository."""
    from application.services.fusion_paper_degradation import FusionPaperDegradationService
    from infrastructure.repositories.fusion_paper_ledger import FusionPaperLedgerRepository
    from stock_analysis import store

    repository = FusionPaperLedgerRepository(
        connection_factory=lambda: store.connect()
    )
    return FusionPaperDegradationService(repository)


__all__ = [
    "create_v1_store_services", "create_market_data_services",
    "get_quote_response_cache_service", "get_shared_strategy_regression_service",
    "get_strategy_set_read_service", "get_strategy_set_kline_review_service",
    "get_macd_exit_comparison_service", "get_bond_profile_query_service", "get_backtest_universe_query_service", "get_v1_fusion_strategy_catalog_service",
    "get_selection_snapshot_history_service", "get_v1_store_status",
    "get_strategy_lab_backtest_service", "get_quad_quote_service", "get_daytrade_backtest_service", "get_single_bond_backtest_service", "get_portfolio_backtest_service", "get_sub_chart_query_service", "get_bond_sr_query_service", "get_fusion_strategy_backtest_service", "get_fusion_portfolio_backtest_service", "get_oversold_rebound_backtest_service",
    "initialize_v1_strategy_set_presets", "get_alert_history_query_service", "get_strategy_set_replay_query_service", "get_v1_bond_terms_repository", "get_v1_backtest_history_service", "get_v1_bond_universe_query_service", "get_v1_backtest_read_service",
    "create_trading_calendar_provider", "create_industry_mapping_repository",
    "create_bond_profile_sync_service", "create_stock_industry_sync_service",
    "create_board_map_provider", "create_bond_stock_mapping_service",
    "create_index_realtime_quote_service", "create_bond_market_data_providers",
    "create_bond_domain_service", "create_akshare_bond_provider",
    "get_fusion_paper_execution_service", "get_fusion_paper_worker_service", "get_manual_paper_matching_service", "get_fusion_paper_degradation_service", "get_fusion_paper_ledger_repository",
    "get_strategy_run_external_broker_repository", "get_strategy_run_context_resolver",
    "get_v1_external_broker_mapping_service", "get_v1_external_broker_reconciliation_service",
    "get_v1_strategy_run_review_repository", "get_v1_strategy_run_review_service",
    "market_data_source_policy",
    "create_v1_daily_bar_repository_adapter",
    "create_v1_stock_bar_repository_adapter",
]

def get_postgres_pool_dependency(request):
    """Resolve the lifespan-owned PostgreSQL pool for injected adapters."""
    from app.postgres import get_postgres_pool

    return get_postgres_pool(request)


def get_postgres_unit_of_work_dependency(request):
    """Create one PostgreSQL transaction scope from the application pool."""
    from app.postgres import get_postgres_unit_of_work

    return get_postgres_unit_of_work(request)


def get_candidate_query():
    from functools import partial
    from infrastructure.repositories.risk_candidates import candidates

    return partial(candidates, get_risk_advisor().reader)


def get_tick_query():
    from functools import partial
    from infrastructure.repositories.intraday_reader import latest_tick

    return partial(latest_tick, get_risk_advisor().reader)


def get_intraday_query():
    from functools import partial
    from infrastructure.repositories.intraday_reader import intraday_inputs

    return partial(intraday_inputs, get_risk_advisor().reader)


def get_intraday_macd_query():
    from functools import partial
    from infrastructure.repositories.intraday_reader import intraday_macd_inputs

    return partial(intraday_macd_inputs, get_risk_advisor().reader)


def get_advisor_sources():
    from functools import partial
    from infrastructure.market_data.providers.advisor_sources import depth, disclosures
    from infrastructure.repositories.advisor_context import profile_links
    from stock_analysis.bonds import fetch_sector_minute

    reader = get_risk_advisor().reader

    def refresh_sector(code, period):
        sector = profile_links(reader, code)["industry"]
        if not sector:
            raise ValueError("缺少板块映射")
        bars = fetch_sector_minute(sector, period)
        return {"sector": sector, "updated": not bars.empty}

    return {"depth": partial(depth, reader), "disclosures": partial(disclosures, reader),
            "sector": refresh_sector}


def get_structure_query():
    from functools import partial
    from infrastructure.repositories.structure_reader import structure_inputs

    return partial(structure_inputs, get_risk_advisor().reader)


def get_market_data_health():
    from application.services.market_data_health import market_data_health
    from stock_analysis import market_sync

    status = market_sync.status()
    market_data_health.set_runtime_state(
        "market_tick",
        running=bool(status.get("thread_alive")),
        # last_ts is the local market_tick persistence timestamp, not an exchange
        # event or completed-bar timestamp. Keep last_bar_timestamp UNKNOWN.
        last_success_at=status.get("last_ts"),
        error=status.get("error"),
        provider_id="market_tick_sync",
    )
    return market_data_health


def get_risk_advisor():
    from application.services.risk_advisor import RiskAdvisor
    from infrastructure.repositories.risk_reader import RiskReader
    from stock_analysis import store
    from stock_analysis.config import BOND_COST
    from app.strategy_v2_composition import market_database_path, strategy_database_path

    reader = RiskReader(store.DB_PATH, strategy_database_path(), market_database_path())
    market_health = get_market_data_health()
    return RiskAdvisor(reader, BOND_COST.commission, BOND_COST.slippage, market_health=market_health)
