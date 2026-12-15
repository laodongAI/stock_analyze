from application.services.backtest_universe_queries import BacktestUniverseQueryService


class _BondQueries:
    def search_bond_profiles(self, *args):
        return {"items": [{"code": "123001"}]}

    def bond_daily_coverage(self, status):
        return {"status": status, "covered": 10}

    def bond_daily_coverage_range(self, *args):
        return {"complete": True}


class _Pools:
    def list_backtest_universe_codes(self, status):
        return {"codes": ["123001"]}

    def list_backtest_universe_pools(self):
        return [{"pool_id": "pool-1"}]

    def save_backtest_universe_pool(self, name, codes, pool_id):
        return {"pool_id": pool_id or "pool-1", "codes": codes}

    def get_backtest_universe_pool(self, pool_id, as_of_date=None):
        return {"pool_id": pool_id, "as_of_date": as_of_date}

    def list_backtest_universe_pool_snapshots(self, pool_id, start, end):
        return [{"snapshot_date": start, "codes": ["123001"]}]

    def list_bond_daily_trading_dates(self, start, end):
        return [start, end]

    def delete_backtest_universe_pool(self, pool_id):
        return pool_id == "pool-1"


class _Dynamic:
    def save_rule(self, name, filters, pool_id):
        return {"pool_id": pool_id or "dynamic-1", "name": name}

    def evaluate(self, pool_id, snapshot_date, persist):
        return {"pool_id": pool_id, "snapshot_date": snapshot_date, "persist": persist}


def _service():
    from datetime import date
    return BacktestUniverseQueryService(
        bond_queries=_BondQueries(), pool_repository=_Pools(),
        dynamic_pool_service=_Dynamic(), last_trading_day=lambda: date(2026, 12, 14),
    )


def test_backtest_universe_service_routes_queries_to_specific_ports():
    service = _service()
    assert service.search_profiles("123", "active", 1, 20)["items"][0]["code"] == "123001"
    assert service.coverage("active")["covered"] == 10
    assert service.list_codes("active")["codes"] == ["123001"]
    assert service.list_pool_snapshots("pool-1", "2026-01-01", "2026-01-02")[0]["codes"] == ["123001"]


def test_backtest_universe_service_preserves_pool_lifecycle_contracts():
    service = _service()
    assert service.save_dynamic_pool("dynamic", {})["pool_id"] == "dynamic-1"
    assert service.evaluate_dynamic_pool("dynamic-1", "2026-12-14")["persist"] is False
    assert service.save_pool("static", ["123001"])["codes"] == ["123001"]
    assert service.delete_pool("pool-1") is True
    assert service.last_trading_day().isoformat() == "2026-12-14"
