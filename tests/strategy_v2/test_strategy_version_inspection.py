from __future__ import annotations

from backend.strategy_v2.api.router import diff_strategy_versions, get_strategy_dependency_graph
from backend.strategy_v2.domain.builtin_nodes import BUILTIN_NODE_REGISTRY
from backend.strategy_v2.domain.type_checker import ExpressionTypeChecker
from backend.strategy_v2.infrastructure.strategy_repository import SQLiteStrategyRepository


def _expression(threshold: float, feature: str = "macd_hist"):
    return {"type": "operator", "op": "AND", "args": [
        {"type": "operator", "op": "EQ", "args": [
            {"type": "feature", "key": "bond_rating"},
            {"type": "literal", "value": "AA"},
        ]},
        {"type": "node", "node_id": f"indicator.{feature}.gt" if feature == "macd_hist" else f"indicator.{feature}.lt", "version": 1,
         "params": {"threshold": threshold}},
    ]}


def test_version_diff_and_dependency_graph_include_required_timeframes(tmp_path, monkeypatch):
    path = str(tmp_path / "strategy-v2.db")
    monkeypatch.setenv("STRATEGY_V2_DB_PATH", path)
    repository = SQLiteStrategyRepository(path)
    checker = ExpressionTypeChecker(BUILTIN_NODE_REGISTRY)
    first_expression = _expression(0)
    first_validation = checker.validate(first_expression).as_dict()
    first = repository.create_asset(
        name="test buy", strategy_type="buy", expression=first_expression,
        validation=first_validation, metadata={"editor": "test"},
    )
    second_expression = _expression(20.2, "kdj_j")
    second_validation = checker.validate(second_expression).as_dict()
    second = repository.create_version(
        first["asset_id"], expression=second_expression,
        validation=second_validation, metadata={"editor": "test", "reviewed": True},
    )
    diff = diff_strategy_versions(first["asset_id"], 2, compare_to=1)
    assert diff["from_hash"] == first["content_hash"]
    assert diff["to_hash"] == second["content_hash"]
    assert any(item["path"].endswith("threshold") for item in diff["changes"])
    assert diff["dependencies"]["added"]["required_timeframes"] == []
    assert diff["dependencies"]["added"]["feature_dependencies"] == ["kdj_j"]
    assert diff["dependencies"]["removed"]["feature_dependencies"] == ["macd_hist"]
    assert diff["dependencies"]["added"]["node_dependencies"] == [{"node_id": "indicator.kdj_j.lt", "version": 1}]
    assert diff["dependencies"]["removed"]["node_dependencies"] == [{"node_id": "indicator.macd_hist.gt", "version": 1}]
    graph = get_strategy_dependency_graph(first["asset_id"], version=1)
    kinds = {node["kind"] for node in graph["nodes"]}
    assert {"strategy", "node", "feature", "timeframe"}.issubset(kinds)

def _strategy_schema_worker(database_path, result_queue):
    try:
        from backend.strategy_v2.infrastructure.strategy_repository import SQLiteStrategyRepository
        repository = SQLiteStrategyRepository(database_path)
        with repository._connect() as db:
            columns = {
                row["name"] for row in db.execute("PRAGMA table_info(strategy_versions)")
            }
            legacy_rows = db.execute(
                "SELECT COUNT(*) FROM strategy_versions WHERE asset_id='legacy-asset'"
            ).fetchone()[0]
        result_queue.put(("ok", "parent_version" in columns, legacy_rows))
    except Exception as exc:
        result_queue.put(("error", type(exc).__name__, str(exc)[:200]))


def test_strategy_version_parent_migration_is_safe_across_workers(tmp_path):
    import multiprocessing
    import sqlite3

    path = str(tmp_path / "legacy-strategy-repository.sqlite")
    with sqlite3.connect(path) as db:
        db.executescript("""
            CREATE TABLE strategy_assets(
              asset_id TEXT PRIMARY KEY,name TEXT NOT NULL,strategy_type TEXT NOT NULL,
              description TEXT NOT NULL DEFAULT '',status TEXT NOT NULL DEFAULT 'active',
              created_at TEXT NOT NULL,updated_at TEXT NOT NULL);
            CREATE TABLE strategy_versions(
              asset_id TEXT NOT NULL REFERENCES strategy_assets(asset_id),
              version INTEGER NOT NULL CHECK(version>0),expression_json TEXT NOT NULL,
              metadata_json TEXT NOT NULL,dependency_json TEXT NOT NULL,
              content_hash TEXT NOT NULL,created_at TEXT NOT NULL,
              PRIMARY KEY(asset_id,version),UNIQUE(asset_id,content_hash));
            INSERT INTO strategy_assets VALUES(
              'legacy-asset','legacy','buy','','active','t0','t0');
            INSERT INTO strategy_versions VALUES(
              'legacy-asset',1,'{}','{}','{}','legacy-hash','t0');
        """)
    context = multiprocessing.get_context("spawn")
    result_queue = context.Queue()
    workers = [
        context.Process(target=_strategy_schema_worker, args=(path, result_queue))
        for _ in range(6)
    ]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(60)
        assert not worker.is_alive(), "strategy repository migration worker timed out"
        assert worker.exitcode == 0
    results = [result_queue.get(timeout=5) for _ in workers]
    assert all(result == ("ok", True, 1) for result in results), results
    with sqlite3.connect(path) as db:
        assert db.execute(
            "SELECT asset_id,version,expression_json FROM strategy_versions"
        ).fetchone() == ("legacy-asset", 1, "{}")

