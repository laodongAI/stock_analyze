from __future__ import annotations

from pathlib import Path


def test_strategy_v2_composition_keeps_v1_and_v2_databases_separate(monkeypatch, tmp_path):
    from app import strategy_v2_composition as composition

    strategy_path = str(tmp_path / "strategy-v2.db")
    market_path = str(tmp_path / "store-v1.db")
    monkeypatch.setenv("STRATEGY_V2_DB_PATH", strategy_path)
    monkeypatch.setenv("V1_MARKET_DB_PATH", market_path)

    strategy_repository = composition.strategy_repository()
    suite_repository = composition.suite_repository()
    preflight = composition.v1_backtest_preflight()

    assert strategy_repository.database_path == str(Path(strategy_path).resolve())
    assert suite_repository.database_path == str(Path(strategy_path).resolve())
    assert preflight.database_path == str(Path(market_path).resolve())
    assert strategy_repository.database_path != preflight.database_path


def test_strategy_v2_router_does_not_construct_infrastructure_repositories():
    import ast
    from pathlib import Path

    path = (
        Path(__file__).parents[1] / "backend" / "api" / "v1" / "routers"
        / "strategy_v2.py"
    )
    tree = ast.parse(path.read_text(encoding="utf-8"))
    concrete_names = {
        "SQLiteStrategyRepository", "SQLiteSuiteRepository",
        "BacktestReportRepository", "BacktestJobRepository",
        "BacktestRunRepository", "SQLitePaperAccountRepository",
        "ReviewReportRepository", "ReviewParityRepository",
        "MonitorPoolRepository", "ExternalBrokerEvidenceRepository",
        "V1EastMoneyDealReader", "V1BacktestDataPreflight",
    }
    calls = [
        node.func.id for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    ]
    assert not (concrete_names & set(calls))



def test_read_only_strategy_catalog_does_not_initialize_strategy_database(monkeypatch, tmp_path):
    from app.strategy_v2_composition import strategy_catalog_read_service

    database_path = tmp_path / "not-created" / "strategy-v2.db"
    monkeypatch.setenv("STRATEGY_V2_DB_PATH", str(database_path))
    service = strategy_catalog_read_service()
    assert service.list_nodes()["nodes"]
    assert service.list_features()["features"]
    assert not database_path.exists()
