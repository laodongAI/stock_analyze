from application.services.strategy_set_read import StrategySetReadService


class _Repository:
    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        def call(*args, **kwargs):
            self.calls.append((name, args, kwargs))
            if name == "list_recent_backtest_ids":
                return []
            if name == "paper_enabled_versions":
                return []
            if name == "trading_days_with_trades":
                return []
            if name == "list_trades":
                return [{"trade_id": "t1"}]
            if name == "trade_metrics":
                return {"trades": 1, "pnl": 10}
            if name == "list_versions":
                return [{
                    "strategy_id": "s1", "version": 1, "name": "demo",
                    "description": "fixture", "definition": {"regularities": "test"},
                    "origin": "native", "created_at": "2026-01-01",
                    "parent_version": None, "reason": "test", "change_summary": "test",
                }]
            if name == "list_run_configs":
                return []
            if name == "get_review":
                return {"review_id": "r1"}
            if name == "latest_review":
                return {"review_id": "r2"}
            if name == "list_reviews":
                return [{"review_id": "r2"}]
            if name == "list_iterations":
                return [{"iteration_id": "i1"}]
            if name == "get_iteration":
                return {"iteration_id": args[0]}
            return None
        return call


def test_strategy_set_trade_query_preserves_paper_summary_contract():
    repository = _Repository()
    service = StrategySetReadService(repository, lambda: {})
    result = service.trades("paper", "s1", 1, "2026-01-01", 100)
    assert result == {
        "ok": True, "source": "paper", "trades": [{"trade_id": "t1"}],
        "summary": {"trades": 1, "pnl": 10},
    }


def test_strategy_set_review_and_iteration_queries_keep_existing_shapes():
    repository = _Repository()
    service = StrategySetReadService(repository, lambda: {"running": False})
    assert service.review("s1", 1, "2026-01-01")["review"]["review_id"] == "r1"
    assert service.iterations("s1")["status"] == {"running": False}
    assert service.iteration("i1")["iteration_id"] == "i1"


class _Calendar:
    def exchange_local_datetime(self, value=None):
        from datetime import datetime
        return value or datetime(2026, 12, 15, 10, 0)

    def is_trading_time(self, value=None):
        return True

    def is_trading_day(self, value):
        return True


def test_strategy_set_overview_uses_calendar_and_repository_ports():
    repository = _Repository()
    service = StrategySetReadService(
        repository, lambda: {}, calendar=_Calendar(), presets=(),
    )
    result = service.overview({"sessions": []}, {"available": True})
    assert result["ok"] is True
    assert result["node_clock"]["market_open"] is True
    assert result["as_of"] == "2026-12-15T10:00:00"


def test_strategy_set_compare_uses_repository_reads_without_router_sql():
    repository = _Repository()
    service = StrategySetReadService(repository, lambda: {})
    result = service.compare()
    assert result["ok"] is True
    assert result["rows"][0]["strategy_id"] == "s1"
    assert result["rows"][0]["paper"]["days"] == 0
