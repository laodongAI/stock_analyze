from __future__ import annotations

from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def test_market_indicator_modules_keep_legacy_module_identity():
    from stock_analysis import indicator_cache as legacy_cache
    from stock_analysis import indicators as legacy_indicators
    from domains.market import indicators as canonical_indicators
    from infrastructure.cache import indicator_cache as canonical_cache

    assert legacy_indicators is canonical_indicators
    assert legacy_cache is canonical_cache
    assert legacy_indicators.macd is canonical_indicators.macd
    assert legacy_cache.get_indicators is canonical_cache.get_indicators


def test_indicator_cache_uses_the_single_market_domain_indicator_implementation():
    from infrastructure.cache import indicator_cache
    from domains.market import indicators

    assert indicator_cache.macd is indicators.macd
    assert indicator_cache.kdj is indicators.kdj
    assert indicator_cache.rsi is indicators.rsi


def test_market_domain_and_cache_packages_are_real_source_packages():
    assert (PROJECT_ROOT / "backend" / "domains" / "market" / "indicators.py").is_file()
    assert (PROJECT_ROOT / "backend" / "infrastructure" / "cache" / "indicator_cache.py").is_file()



def test_legacy_cache_and_http_modules_keep_canonical_module_identity():
    from stock_analysis import cache as legacy_cache
    from stock_analysis import http as legacy_http
    from infrastructure.cache import redis_cache
    from infrastructure.market_data import http_client

    assert legacy_cache is redis_cache
    assert legacy_http is http_client
    assert legacy_cache.cache_get is redis_cache.cache_get
    assert legacy_http.http_get is http_client.http_get


def test_legacy_market_provider_modules_keep_canonical_module_identity():
    from stock_analysis import sina_source as legacy_sina
    from stock_analysis import tencent_source as legacy_tencent
    from infrastructure.market_data.providers import sina, tencent

    assert legacy_sina is sina
    assert legacy_tencent is tencent
    assert legacy_sina.bond_quotes is sina.bond_quotes
    assert legacy_tencent.kline is tencent.kline


def test_redis_cache_mac_key_path_stays_at_repository_data_cache():
    from infrastructure.cache import redis_cache

    assert Path(redis_cache._MAC_KEY_FILE) == PROJECT_ROOT / "data_cache" / "cache_mac.key"


def test_legacy_source_guard_is_the_canonical_market_data_guard():
    from stock_analysis import source_guard as legacy_guard
    from infrastructure.market_data import source_guard

    assert legacy_guard is source_guard
    from stock_analysis import store
    assert Path(source_guard.DEFAULT_STATE_FILE) == PROJECT_ROOT / "data_cache" / "source_guard.json"
    assert Path(source_guard.STATE_FILE) == Path(store.DB_PATH).with_name("test_source_guard.json")


def test_sina_and_tencent_adapters_implement_one_market_data_provider_contract():
    from application.ports.market_data import MarketDataProvider
    from infrastructure.market_data.providers.registry import (
        get_market_data_provider,
        list_market_data_providers,
    )

    assert list_market_data_providers() == ("eastmoney", "sina", "tencent")
    for name in list_market_data_providers():
        provider = get_market_data_provider(name)
        assert isinstance(provider, MarketDataProvider)
        assert provider.PROVIDER_NAME == name
        assert callable(provider.minute_window)
        assert callable(provider.daily)
        assert callable(provider.quotes)
        assert callable(provider.stock_quotes)
        assert callable(provider.bond_quotes)
        assert callable(provider.index_quotes)


def test_legacy_observability_and_security_modules_keep_canonical_identity():
    from stock_analysis import log as legacy_log
    from stock_analysis import performance as legacy_performance
    from stock_analysis import secrets as legacy_secrets
    from infrastructure.observability import logging, performance
    from infrastructure.security import secrets

    assert legacy_log is logging
    assert legacy_performance is performance
    assert legacy_secrets is secrets
    assert legacy_log.get_logger is logging.get_logger
    assert legacy_performance.timed is performance.timed
    assert legacy_secrets.encrypt is secrets.encrypt


def test_logging_path_stays_at_repository_data_cache():
    from infrastructure.observability import logging

    assert Path(logging.LOG_DIR) == PROJECT_ROOT / "data_cache" / "logs"



def test_eastmoney_scheduler_legacy_path_is_canonical_module_alias():
    from infrastructure.scheduler import eastmoney
    from stock_analysis import eastmoney_scheduler

    assert eastmoney_scheduler is eastmoney
    assert eastmoney_scheduler.SCHEDULER is eastmoney.SCHEDULER

def test_legacy_data_bar_schedule_delegates_to_market_domain():
    from stock_analysis import data
    from domains.market import bar_schedule

    assert data.bar_grid is not bar_schedule.bar_grid
    assert data.bar_grid("2026-12-14", 5) == bar_schedule.bar_grid("2026-12-14", 5)
    assert data.bars_per_day(15) == bar_schedule.bars_per_day(15)

def test_legacy_data_bar_aggregation_delegates_to_market_domain():
    from stock_analysis import data
    from domains.market import bar_aggregation

    frame = __import__("pandas").DataFrame({
        "datetime": __import__("pandas").to_datetime(["2026-12-14 09:35"]),
        "open": [1], "high": [2], "low": [1], "close": [2], "volume": [10],
    })
    assert data.resample_minute_from5(frame, 15).equals(
        bar_aggregation.resample_minute_from5(frame, 15)
    )

def test_legacy_store_ttl_cache_delegates_to_infrastructure():
    from stock_analysis import store
    from infrastructure.cache import local_ttl

    assert store.ttl is local_ttl.ttl
    assert store.ttl_get is local_ttl.ttl_get
    assert store.ttl_age is local_ttl.ttl_age
    assert store.ttl_put is local_ttl.ttl_put
    assert store._ttl_cache is local_ttl._ttl_cache
    assert store._ttl_lock is local_ttl._ttl_lock

def test_legacy_store_connection_delegates_to_v1_infrastructure(monkeypatch):
    from stock_analysis import store
    from infrastructure.persistence.sqlite import v1_database

    sentinel = object()
    captured = {}
    monkeypatch.setattr(store, "DB_PATH", "temporary-store.db")
    def fake_get_connection(path):
        captured["path"] = path
        return sentinel

    monkeypatch.setattr(v1_database, "get_connection", fake_get_connection)
    assert store._local is v1_database._local
    assert store._schema_migration_lock is v1_database._schema_migration_lock
    assert store._conn() is sentinel
    assert captured["path"] == "temporary-store.db"

def test_legacy_store_market_bar_functions_delegate_to_infrastructure_repository():
    from stock_analysis import store
    from infrastructure.persistence.repositories.v1_market_bars import (
        SQLiteV1MarketBarRepository,
    )

    repository = store._get_market_bar_repository()
    assert isinstance(repository, SQLiteV1MarketBarRepository)



def test_legacy_store_facades_use_the_extracted_v1_repositories():
    from stock_analysis import store
    from infrastructure.persistence.repositories.v1_bond_profiles import SQLiteV1BondProfileRepository
    from infrastructure.persistence.repositories.v1_backtest_pools import SQLiteV1BacktestPoolRepository
    from infrastructure.persistence.repositories.v1_fusion_strategies import SQLiteV1FusionStrategyRepository
    from infrastructure.persistence.repositories.v1_market_ticks import SQLiteV1MarketTickRepository
    from infrastructure.persistence.repositories.v1_snapshots import SQLiteV1SnapshotRepository
    from infrastructure.persistence.repositories.v1_sync_state import SQLiteV1SyncStateRepository
    from infrastructure.persistence.repositories.v1_universe import SQLiteV1UniverseRepository

    assert isinstance(store._get_bond_profile_repository(), SQLiteV1BondProfileRepository)
    assert isinstance(store._get_backtest_pool_repository(), SQLiteV1BacktestPoolRepository)
    assert isinstance(store._get_fusion_strategy_repository(), SQLiteV1FusionStrategyRepository)
    assert isinstance(store._get_market_tick_repository(), SQLiteV1MarketTickRepository)
    assert isinstance(store._get_snapshot_repository(), SQLiteV1SnapshotRepository)
    assert isinstance(store._get_sync_state_repository(), SQLiteV1SyncStateRepository)
    assert isinstance(store._get_universe_repository(), SQLiteV1UniverseRepository)


def test_akshare_code_map_compatibility_is_infrastructure_owned():
    from stock_analysis import data
    from infrastructure.market_data.providers.akshare_compat import _CodeIdMap

    mapping = _CodeIdMap()
    assert data._CodeIdMap is _CodeIdMap
    assert mapping["600001"] == 1
    assert mapping["000001"] == 0
    assert mapping["430047"] == 0



def test_application_market_data_services_use_named_v1_adapters(monkeypatch):
    from stock_analysis import data
    from infrastructure.persistence.repositories.v1_minute_bar_port_adapter import V1MinuteBarRepositoryAdapter
    from infrastructure.persistence.repositories.v1_daily_bar_port_adapter import V1DailyBarRepositoryAdapter
    from infrastructure.persistence.repositories.v1_stock_bar_port_adapter import V1StockBarRepositoryAdapter

    monkeypatch.setattr(data, "_market_sync_service", None)
    monkeypatch.setattr(data, "_stock_daily_sync_service", None)
    monkeypatch.setattr(data, "_stock_kline_history_service", None)

    assert isinstance(
        data._get_market_sync_service().repository,
        V1MinuteBarRepositoryAdapter,
    )
    assert isinstance(
        data._get_stock_daily_sync_service().repository,
        V1DailyBarRepositoryAdapter,
    )
    assert isinstance(
        data._get_stock_kline_history_service().repository,
        V1StockBarRepositoryAdapter,
    )



def test_market_data_application_services_do_not_import_infrastructure_details():
    import ast
    from pathlib import Path

    service_paths = [
        Path(__file__).parents[1] / "backend" / "application" / "services" / name
        for name in [
            "daily_market_data.py", "market_data_sync.py",
            "stock_market_data.py", "stock_daily_sync.py",
            "stock_kline_history.py", "dynamic_backtest_pools.py",
            "universe_sync.py", "bond_profile_sync.py",
            "stock_industry_sync.py", "bond_stock_mapping.py",
        ]
    ]
    forbidden_roots = {"sqlite3", "akshare", "fastapi", "redis", "os", "json", "pathlib"}
    for path in service_paths:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        assert not (imported & forbidden_roots), (
            f"{path.name} imports infrastructure/framework modules: "
            f"{sorted(imported & forbidden_roots)}"
        )
        assert "stock_analysis" not in imported, (
            f"{path.name} must not depend on the legacy Store facade"
        )



def test_legacy_store_facade_contains_no_sql_or_pragma_statements():
    import re
    from pathlib import Path

    store_path = (
        Path(__file__).parents[1] / "backend" / "stock_analysis" / "store.py"
    )
    source = store_path.read_text(encoding="utf-8")
    assert not re.search(
        r"\b(?:SELECT|INSERT|UPDATE|DELETE|CREATE\s+TABLE|ALTER\s+TABLE|PRAGMA)\b",
        source, flags=re.IGNORECASE,
    )



def test_legacy_strategy_selection_facade_contains_no_sql_statements():
    import re
    from pathlib import Path

    selection_path = (
        Path(__file__).parents[1] / "backend" / "stock_analysis"
        / "strategy_selection.py"
    )
    source = selection_path.read_text(encoding="utf-8")
    assert not re.search(
        r"\b(?:SELECT|INSERT|UPDATE|DELETE|CREATE\s+TABLE|ALTER\s+TABLE|PRAGMA)\b",
        source, flags=re.IGNORECASE,
    )



def test_legacy_data_fetch_minute_reuses_application_service(monkeypatch):
    from stock_analysis import data

    class Provider:
        def stock_symbol(self, symbol):
            return symbol

        def minute_window(self, asset, symbol, period, beg, end):
            import pandas as pd
            return pd.DataFrame({
                "datetime": pd.to_datetime(["2026-12-14 09:35"]),
                "open": [1], "high": [1], "low": [1], "close": [1],
                "volume": [100],
            })

    calls = []

    def accumulate(asset, symbol, period, fetch_window, page_limit=None):
        calls.append((asset, symbol, period, page_limit))
        return fetch_window("20261214", "20261214")

    monkeypatch.setattr(data, "_stock_market_data_service", None)
    monkeypatch.setattr(data, "_eastmoney_provider", Provider())
    monkeypatch.setattr(data, "_sina", Provider())
    monkeypatch.setattr(data, "_tencent", Provider())
    monkeypatch.setattr(data, "accumulate_minute", accumulate)

    first = data._get_stock_market_data_service()
    assert data._get_stock_market_data_service() is first

    one = data.fetch_minute("600000", "5", page_limit=200)
    two = data.fetch_minute("600001", "15", page_limit=300)

    assert not one.empty
    assert not two.empty
    assert calls == [
        ("stock", "600000", "5", 200),
        ("stock", "600001", "15", 300),
    ]
    assert data._get_stock_market_data_service() is first


def test_market_data_compatibility_module_contains_no_service_or_adapter_assembly():
    import ast

    source_path = PROJECT_ROOT / "backend" / "stock_analysis" / "data.py"
    tree = ast.parse(source_path.read_text(encoding="utf-8"))
    forbidden_imports = {
        "application.services.market_data_sync",
        "application.services.daily_market_data",
        "application.services.stock_market_data",
        "application.services.stock_daily_sync",
        "application.services.stock_kline_history",
        "infrastructure.persistence.repositories.v1_minute_bar_port_adapter",
        "infrastructure.persistence.repositories.v1_daily_bar_port_adapter",
        "infrastructure.persistence.repositories.v1_stock_bar_port_adapter",
        "infrastructure.market_data.cache.csv_daily_history",
        "infrastructure.market_data.providers.akshare_daily",
    }
    imports = {
        node.module
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module
    }
    assert not (imports & forbidden_imports)


def test_market_data_service_registry_is_composed_outside_legacy_data_module():
    from application.services.market_data_service_registry import MarketDataServiceRegistry
    from app import dependencies

    assert callable(dependencies.create_market_data_services)
    assert hasattr(MarketDataServiceRegistry, "__slots__")


def test_legacy_store_facade_does_not_import_concrete_repository_classes():
    import ast

    source_path = PROJECT_ROOT / "backend" / "stock_analysis" / "store.py"
    tree = ast.parse(source_path.read_text(encoding="utf-8"))
    repository_imports = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            if node.module.startswith("infrastructure.persistence.repositories."):
                repository_imports.append(node.module)
    assert repository_imports == []


def test_bond_compatibility_module_delegates_infrastructure_adapter_construction():
    import ast

    source_path = PROJECT_ROOT / "backend" / "stock_analysis" / "bonds.py"
    tree = ast.parse(source_path.read_text(encoding="utf-8"))
    forbidden = {
        "infrastructure.market_data.cache.json_industry_mapping",
        "infrastructure.market_data.cache.json_board_map",
        "infrastructure.market_data.cache.json_bond_stock_mapping",
        "infrastructure.market_data.providers.eastmoney_stock_industry",
        "infrastructure.market_data.providers.eastmoney_board_map",
        "infrastructure.market_data.providers.eastmoney_bond_profiles",
        "infrastructure.market_data.providers.akshare_bond_stock_mapping",
        "infrastructure.market_data.providers.akshare_bonds",
        "infrastructure.market_data.http_client",
        "infrastructure.market_data.source_guard",
        "infrastructure.persistence.repositories.v1_daily_bar_port_adapter",
        "infrastructure.persistence.repositories.v1_stock_bar_port_adapter",
    }
    imports = {
        node.module
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module
    }
    assert not (imports & forbidden)



def test_akshare_bond_provider_owns_renamed_api_compatibility():
    from infrastructure.market_data.providers.akshare_bonds import AkShareBondProvider

    class FakeAkShare:
        def bond_zh_hs_cov_spot(self):
            return "spot"

        def bond_zh_hs_cov_min(self, **kwargs):
            return ("minute", kwargs)

        def bond_zh_hs_cov_daily(self, **kwargs):
            return ("daily", kwargs)

        def stock_bid_ask_em(self, **kwargs):
            return ("bid_ask", kwargs)

    provider = AkShareBondProvider(FakeAkShare())
    assert provider.realtime_spot() == "spot"
    assert provider.minute_history(symbol="sh110001", period="5") == (
        "minute", {"symbol": "sh110001", "period": "5"},
    )
    assert provider.daily_history(symbol="sh110001") == (
        "daily", {"symbol": "sh110001"},
    )
    assert provider.stock_bid_ask(symbol="600000") == (
        "bid_ask", {"symbol": "600000"},
    )


def test_bond_compatibility_module_does_not_import_akshare_directly():
    import ast

    source_path = PROJECT_ROOT / "backend" / "stock_analysis" / "bonds.py"
    tree = ast.parse(source_path.read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
    assert "akshare" not in imported



def test_strategy_set_rules_are_owned_by_strategy_domain():
    import ast

    from stock_analysis import strategy_set_rules as compatibility
    from domains.strategy import legacy_strategy_set_rules as canonical

    assert compatibility is canonical
    assert compatibility.RuleParams is canonical.RuleParams
    source = (
        PROJECT_ROOT / "backend" / "domains" / "strategy"
        / "legacy_strategy_set_rules.py"
    )
    tree = ast.parse(source.read_text(encoding="utf-8"))
    imported_roots = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported_roots.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported_roots.add(node.module.split(".")[0])
    assert "stock_analysis" not in imported_roots
    assert "infrastructure" not in imported_roots



def test_strategy_set_engine_and_review_are_application_services():
    from stock_analysis import strategy_set_engine as legacy_engine
    from stock_analysis import strategy_set_review as legacy_review
    from application.services import legacy_strategy_set_engine, legacy_strategy_set_review

    assert legacy_engine is legacy_strategy_set_engine
    assert legacy_review is legacy_strategy_set_review
    assert legacy_engine.Session is legacy_strategy_set_engine.Session
    assert legacy_review.build_review is legacy_strategy_set_review.build_review


def test_paper_execution_rules_are_strategy_domain_owned():
    from stock_analysis import paper_execution as compatibility
    from domains.strategy import paper_execution as canonical

    assert compatibility is canonical
    assert compatibility.calculate_bar_fill is canonical.calculate_bar_fill


def test_strategy_set_application_services_do_not_import_persistence_adapters():
    import ast

    paths = [
        PROJECT_ROOT / "backend" / "application" / "services"
        / "legacy_strategy_set_engine.py",
        PROJECT_ROOT / "backend" / "application" / "services"
        / "legacy_strategy_set_review.py",
    ]
    for path in paths:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module)
        assert not any(name.startswith("infrastructure.persistence") for name in imported)
        assert "stock_analysis.strategy_set_store" not in imported



def test_strategy_set_presets_reuse_canonical_domain_models():
    from stock_analysis import strategy_set_presets as presets
    from domains.strategy.legacy_strategy_set import (
        AccountParams, SelectionParams, StrategySet,
    )

    assert presets.StrategySet is StrategySet
    assert presets.SelectionParams is SelectionParams
    assert presets.AccountParams is AccountParams
    assert presets.PRESETS
    assert all(isinstance(item, StrategySet) for item in presets.PRESETS)



def test_alert_history_repository_and_application_query_preserve_empty_table_contract(tmp_path):
    import sqlite3

    from application.services.alert_history import AlertHistoryQueryService
    from infrastructure.persistence.repositories.v1_alert_history import (
        SQLiteV1AlertHistoryRepository,
    )

    connection = sqlite3.connect(":memory:")
    repository = SQLiteV1AlertHistoryRepository(
        lambda: connection,
        lambda columns, row: dict(zip(columns, row, strict=True)),
        tmp_path,
    )
    service = AlertHistoryQueryService(repository)
    assert service.execute()["items"] == []

    connection.execute(
        "CREATE TABLE recent_alert (id INTEGER PRIMARY KEY, pushed_at TEXT, "
        "code TEXT, name TEXT, kind TEXT, detail TEXT, dedup_extra TEXT)"
    )
    connection.executemany(
        "INSERT INTO recent_alert(pushed_at,code,name,kind,detail) VALUES(?,?,?,?,?)",
        [
            ("2026-12-15 10:00:00", "110001", "A", "signal", "x"),
            ("2026-12-15 10:01:00", "110002", "B", "risk", "y"),
        ],
    )
    all_rows = service.execute(limit=100)["items"]
    assert [row["code"] for row in all_rows] == ["110002", "110001"]
    assert all(row["snapshot_status"] == "missing" for row in all_rows)
    assert service.execute(code="110001")["items"][0]["name"] == "A"
    assert len(service.execute(limit=0)["items"]) == 1


def test_strategy_set_replay_query_service_uses_repository_and_legacy_period_fallback():
    import pandas as pd

    from application.services.strategy_set_replay_query import StrategySetReplayQueryService

    calls = []
    frame = pd.DataFrame({"datetime": pd.to_datetime(["2026-12-15 10:00:00"])})

    class MarketBars:
        def load_minute(self, asset, code, period):
            calls.append((asset, code, period))
            return frame if period == "5m" else pd.DataFrame()

    service = StrategySetReplayQueryService(
        MarketBars(), lambda run_id, limit=2000: [{"run_id": run_id, "limit": limit}],
    )
    assert service.bond_five_minute_bars("110001").equals(frame)
    assert calls == [("bond", "110001", "5"), ("bond", "110001", "5m")]
    assert service.run_fills("run-1") == [{"run_id": "run-1", "limit": 2000}]



def test_v1_backtest_history_repository_and_application_service_roundtrip():
    import sqlite3

    from application.services.backtest_history import BacktestHistoryService
    from infrastructure.persistence.repositories.v1_backtest_history import (
        SQLiteV1BacktestHistoryRepository,
    )

    connection = sqlite3.connect(":memory:")
    repository = SQLiteV1BacktestHistoryRepository(lambda: connection)
    service = BacktestHistoryService(repository)
    service.record(
        "intraday", "110001,110002", "5m",
        {"total_return": 0.12, "max_drawdown": -0.04, "win_rate": 0.6,
         "trades": 5, "sharpe": 1.2},
        strategy="test-strategy", detail={"range": ["2026-12-01", "2026-12-15"]},
    )
    rows = service.list_recent(50)
    assert len(rows) == 1
    assert rows[0]["kind"] == "intraday" and rows[0]["codes"] == "110001,110002"
    detail = service.get(rows[0]["id"])
    assert detail["report"]["range"] == ["2026-12-01", "2026-12-15"]
    assert detail["total_ret"] == 0.12

    connection.execute(
        "UPDATE backtest_run SET detail_json='not-json' WHERE id=?", (rows[0]["id"],)
    )
    corrupted = service.get(rows[0]["id"])
    assert corrupted["report"] == {}
    assert corrupted["report_integrity"] == "invalid_json"



def test_bond_universe_query_service_delegates_to_repository():
    import pandas as pd

    from application.services.bond_universe_query import BondUniverseQueryService

    expected = pd.DataFrame({"code": ["110001"], "name": ["测试转债"]})

    class Repository:
        def load_universe(self):
            return expected

    assert BondUniverseQueryService(Repository()).load().equals(expected)



def test_v1_backtest_read_repository_owns_legacy_fusion_queries():
    import sqlite3

    from application.services.v1_backtest_reads import V1BacktestReadService
    from infrastructure.persistence.repositories.v1_backtest_reads import (
        SQLiteV1BacktestReadRepository,
    )

    connection = sqlite3.connect(":memory:")
    connection.executescript("""
        CREATE TABLE fusion_paper_event(
            strategy_id TEXT, strategy_version INTEGER, code TEXT,
            event_type TEXT, pnl REAL, occurred_at TEXT, payload_json TEXT
        );
        CREATE TABLE fusion_paper_order(
            order_id TEXT, strategy_id TEXT, strategy_version INTEGER,
            code TEXT, side TEXT, signal_at TEXT
        );
        CREATE TABLE fusion_paper_fill(
            order_id TEXT, bar_at TEXT, price REAL, quantity INTEGER, fee REAL, slippage REAL
        );
        CREATE TABLE fusion_live_approval(strategy_id TEXT, approved INTEGER);
        CREATE TABLE bond_profile(code TEXT, listing_date TEXT, status TEXT, name TEXT);
        CREATE TABLE fusion_paper_method_config(
            strategy_id TEXT, strategy_version INTEGER, initial_cash REAL,
            max_position_quantity INTEGER, max_single_position_ratio REAL,
            max_total_exposure REAL, max_daily_loss_ratio REAL, max_trade_risk_ratio REAL
        );
    """)
    connection.execute(
        "INSERT INTO fusion_paper_event VALUES(?,?,?,?,?,?,?)",
        ("s1", 2, "110001", "exit", 125.5, "2026-12-15T10:00:00Z", "{}"),
    )
    connection.execute(
        "INSERT INTO fusion_paper_event VALUES(?,?,?,?,?,?,?)",
        ("s1", 2, "110001", "signal", None, "2026-12-15T10:01:00Z", '{"decision":{"action":"BUY"}}'),
    )
    connection.execute(
        "INSERT INTO fusion_paper_order VALUES(?,?,?,?,?,?)",
        ("o1", "s1", 2, "110001", "BUY", "2026-12-15T10:01:00Z"),
    )
    connection.execute(
        "INSERT INTO fusion_paper_fill VALUES(?,?,?,?,?,?)",
        ("o1", "2026-12-15T10:02:00Z", 130.5, 100, 0.65, 0.001),
    )
    connection.execute("INSERT INTO fusion_live_approval VALUES('s1',1)")
    connection.execute(
        "INSERT INTO bond_profile VALUES('110001','2020-01-01','active','测试转债')"
    )
    connection.execute(
        "INSERT INTO fusion_paper_method_config VALUES('s1',2,100000,500,0.2,0.6,0.03,0.02)"
    )

    service = V1BacktestReadService(SQLiteV1BacktestReadRepository(lambda: connection))
    assert service.paper_exit_summary("s1") == (1, 125.5)
    fills = service.list_paper_fills(
        "s1", 2, "110001", "2026-12-15T09:00:00Z", "2026-12-15T11:00:00Z",
    )
    assert fills[0][0] == "BUY" and fills[0][4] == 100
    assert service.paper_exit_summary_for_code(
        "s1", 2, "110001", "2026-12-15T09:00:00Z", "2026-12-15T11:00:00Z",
    ) == (125.5, 1)
    signals = service.list_paper_signals(
        "s1", 2, "110001", "2026-12-15T09:00:00Z", "2026-12-15T11:00:00Z",
    )
    assert len(signals) == 1 and signals[0][0] == "signal"
    assert service.list_approved_strategy_ids() == ["s1"]
    assert service.get_bond_profile("110001") == ("2020-01-01", "active")
    assert service.get_bond_name("110001") == "测试转债"
    assert service.get_paper_method_config("s1", 2)[0] == 100000


def test_backtest_api_router_contains_no_inline_sql():
    import ast
    from pathlib import Path

    path = Path(__file__).parents[1] / "backend" / "api" / "v1" / "routers" / "backtest.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    calls = [
        node.func.attr for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    ]
    assert not ({"execute", "executemany", "executescript"} & set(calls))
