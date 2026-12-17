from __future__ import annotations

from application.services.v1_store_service_registry import V1StoreServiceRegistry
from infrastructure.persistence.sqlite.unit_of_work import SQLiteUnitOfWork


class _Repositories:
    def __init__(self):
        self.created = []

    def dynamic_backtest_pools(self):
        repository = object()
        self.created.append(repository)
        return repository


def test_dynamic_pool_service_is_rebuilt_when_database_path_changes(tmp_path):
    database_path = [str(tmp_path / "first.db")]
    repositories = _Repositories()
    uow_paths = []
    registry = V1StoreServiceRegistry(
        repository_factory=repositories,
        database_path=lambda: database_path[0],
        logger=None,
        unit_of_work_factory=lambda: uow_paths.append(database_path[0]),
    )

    first = registry.dynamic_backtest_pools()
    assert first is registry.dynamic_backtest_pools()
    assert first.repository is repositories.created[0]

    database_path[0] = str(tmp_path / "second.db")
    second = registry.dynamic_backtest_pools()

    assert second is not first
    assert second.repository is repositories.created[1]
    assert len(repositories.created) == 2


def test_dynamic_pool_unit_of_work_factory_reads_current_database_path(tmp_path):
    database_path = [str(tmp_path / "first.db")]
    observed = []
    registry = V1StoreServiceRegistry(
        repository_factory=_Repositories(),
        database_path=lambda: database_path[0],
        logger=None,
        unit_of_work_factory=lambda: observed.append(database_path[0]),
    )

    service = registry.dynamic_backtest_pools()
    service.unit_of_work_factory()
    database_path[0] = str(tmp_path / "second.db")
    service.unit_of_work_factory()

    assert observed == [
        str(tmp_path / "first.db"),
        str(tmp_path / "second.db"),
    ]


def test_real_sqlite_unit_of_work_switches_between_isolated_database_files(tmp_path):
    first_path = tmp_path / "v1-first.db"
    second_path = tmp_path / "v1-second.db"
    active_path = [first_path]
    registry = V1StoreServiceRegistry(
        repository_factory=_Repositories(),
        database_path=lambda: str(active_path[0]),
        logger=None,
        unit_of_work_factory=lambda: SQLiteUnitOfWork(active_path[0]),
    )

    first_service = registry.dynamic_backtest_pools()
    with first_service.unit_of_work_factory() as uow:
        uow.connection.execute("CREATE TABLE isolation_probe (value TEXT NOT NULL)")
        uow.connection.execute("INSERT INTO isolation_probe VALUES ('first')")

    active_path[0] = second_path
    second_service = registry.dynamic_backtest_pools()
    assert second_service is not first_service
    with second_service.unit_of_work_factory() as uow:
        uow.connection.execute("CREATE TABLE isolation_probe (value TEXT NOT NULL)")
        uow.connection.execute("INSERT INTO isolation_probe VALUES ('second')")

    with SQLiteUnitOfWork(first_path) as uow:
        assert uow.connection.execute("SELECT value FROM isolation_probe").fetchall() == [("first",)]
    with SQLiteUnitOfWork(second_path) as uow:
        assert uow.connection.execute("SELECT value FROM isolation_probe").fetchall() == [("second",)]

    try:
        with SQLiteUnitOfWork(second_path) as uow:
            uow.connection.execute("INSERT INTO isolation_probe VALUES ('rollback')")
            raise RuntimeError("injected interruption")
    except RuntimeError:
        pass
    with SQLiteUnitOfWork(second_path) as uow:
        values = uow.connection.execute("SELECT value FROM isolation_probe ORDER BY rowid").fetchall()
    assert values == [("second",)]


def test_real_dynamic_pool_repository_and_snapshot_follow_active_database_path(tmp_path):
    from infrastructure.persistence.repositories.v1_dynamic_backtest_pools import (
        SQLiteV1DynamicBacktestPoolRepository,
    )
    from infrastructure.persistence.sqlite import v1_database

    first_path = tmp_path / "dynamic-first.db"
    second_path = tmp_path / "dynamic-second.db"
    active_path = [first_path]

    class RealRepositoryFactory:
        def dynamic_backtest_pools(self):
            return SQLiteV1DynamicBacktestPoolRepository(
                lambda: v1_database.get_connection(str(active_path[0]))
            )

    # Initialize the production V1 schema in both independent files.
    v1_database.get_connection(str(first_path))
    v1_database.get_connection(str(second_path))

    registry = V1StoreServiceRegistry(
        repository_factory=RealRepositoryFactory(),
        database_path=lambda: str(active_path[0]),
        logger=None,
        unit_of_work_factory=lambda: SQLiteUnitOfWork(
            active_path[0], foreign_keys=False,
        ),
    )

    first_service = registry.dynamic_backtest_pools()
    first_service.save_rule(
        "first database pool", {"price": {"min": 1}}, pool_id="shared-pool-id",
    )
    first_connection = v1_database.get_connection(str(first_path))
    first_connection.execute(
        """INSERT INTO bond_profile
           (code,name,status,listing_date,expire_date,rating,issue_scale)
           VALUES('113001','第一只转债','active','2020-01-01','2030-01-01','AA',10)"""
    )
    first_connection.execute(
        """INSERT INTO market_tick(ts,code,price,amount,premium)
           VALUES('2026-12-14 10:00:00','113001',100,100000,5)"""
    )
    # Commit fixture writes before the service opens its independent Unit of Work.
    first_connection.commit()

    first_result = first_service.evaluate(
        "shared-pool-id", "2026-12-14", persist=True,
    )
    assert first_result is not None
    assert first_result["codes"] == ["113001"]
    assert first_result["snapshot_available"] is True
    first_snapshot = first_connection.execute(
        """SELECT codes_json FROM backtest_universe_pool_snapshot
           WHERE pool_id='shared-pool-id' AND snapshot_date='2026-12-14'"""
    ).fetchone()
    assert first_snapshot is not None
    assert first_snapshot[0] == '["113001"]'

    active_path[0] = second_path
    second_service = registry.dynamic_backtest_pools()
    assert second_service is not first_service
    second_service.save_rule(
        "second database pool", {"price": {"min": 1}}, pool_id="shared-pool-id",
    )

    second_connection = v1_database.get_connection(str(second_path))
    second_rule = second_service.repository.get_rule("shared-pool-id")
    assert second_rule["name"] == "second database pool"
    assert second_connection.execute(
        "SELECT COUNT(*) FROM backtest_universe_pool_snapshot"
    ).fetchone()[0] == 0

    first_connection = v1_database.get_connection(str(first_path))
    first_rule = first_service.repository.get_rule("shared-pool-id")
    assert first_rule["name"] == "first database pool"
    assert first_connection.execute(
        "SELECT COUNT(*) FROM backtest_universe_pool_snapshot"
    ).fetchone()[0] == 1



def test_store_compatibility_facade_rebuilds_dynamic_pool_service_on_db_path_change(
    tmp_path, monkeypatch,
):
    from stock_analysis import store

    registry = V1StoreServiceRegistry(
        repository_factory=_Repositories(),
        database_path=lambda: store.DB_PATH,
        logger=None,
        unit_of_work_factory=lambda: None,
    )
    monkeypatch.setattr(store, "_service_registry", registry)
    monkeypatch.setattr(store, "DB_PATH", str(tmp_path / "first.db"))

    first = store._get_dynamic_backtest_pool_service()
    assert first is store._get_dynamic_backtest_pool_service()

    monkeypatch.setattr(store, "DB_PATH", str(tmp_path / "second.db"))
    second = store._get_dynamic_backtest_pool_service()

    assert second is not first



def test_repository_registry_reuses_unscoped_adapters_and_rebuilds_path_scoped_ones(tmp_path):
    database_path = [str(tmp_path / "first.db")]
    registry = V1StoreServiceRegistry(
        repository_factory=_Repositories(),
        database_path=lambda: database_path[0],
        logger=None,
        unit_of_work_factory=lambda: None,
    )
    created = []

    def factory():
        value = object()
        created.append(value)
        return value

    shared_first = registry.repository("shared", factory)
    assert registry.repository("shared", factory) is shared_first

    path_first = registry.repository("path-bound", factory, path_scoped=True)
    assert registry.repository("path-bound", factory, path_scoped=True) is path_first

    database_path[0] = str(tmp_path / "second.db")
    assert registry.repository("shared", factory) is shared_first
    path_second = registry.repository("path-bound", factory, path_scoped=True)

    assert path_second is not path_first
    assert created == [shared_first, path_first, path_second]



def test_v1_store_composition_is_owned_by_application_root(tmp_path):
    from app.dependencies import create_v1_store_services
    from application.services.v1_store_service_registry import V1StoreServiceRegistry

    database_path = str(tmp_path / "composition.db")
    services = create_v1_store_services(
        connection_factory=lambda: None,
        database_path=lambda: database_path,
        logger=None,
        is_trading_day=lambda day: True,
        is_calendar_loaded=lambda: True,
        last_trading_day=lambda now=None: None,
        row_to_dict=lambda columns, row: {},
        unit_of_work_factory=lambda: None,
    )

    assert isinstance(services, V1StoreServiceRegistry)
    assert services.repository("universe", "universe") is services.repository(
        "universe", "universe",
    )


def test_trading_calendar_loader_is_owned_and_cached_by_application_registry():
    class RepositoryFactory:
        pass

    registry = V1StoreServiceRegistry(
        repository_factory=RepositoryFactory(),
        database_path=lambda: "store.db",
        logger=None,
        unit_of_work_factory=lambda: None,
    )
    provider = object()
    build_holidays = lambda frame: set()
    first = registry.trading_calendar_loader(
        provider=provider, build_holiday_dates=build_holidays,
    )
    same = registry.trading_calendar_loader(
        provider=provider, build_holiday_dates=build_holidays,
    )
    replacement_provider = object()
    replacement_builder = lambda frame: {"ignored"}
    second = registry.trading_calendar_loader(
        provider=replacement_provider, build_holiday_dates=replacement_builder,
    )

    assert first is same
    assert second is not first
    assert first._provider is provider
    assert first._build_holiday_dates is build_holidays
    assert second._provider is replacement_provider
    assert second._build_holiday_dates is replacement_builder



def test_store_status_cache_is_scoped_to_active_database_path(tmp_path):
    paths = [str(tmp_path / "first.db")]
    created = []

    class StatusRepository:
        def __init__(self, path):
            self.path = path
            self.calls = 0

        def status(self):
            self.calls += 1
            return {"database": self.path, "calls": self.calls}

    class RepositoryFactory:
        def store_status(self, path, retain_days):
            repository = StatusRepository(path)
            created.append(repository)
            return repository

    registry = V1StoreServiceRegistry(
        repository_factory=RepositoryFactory(),
        database_path=lambda: paths[0],
        logger=None,
        unit_of_work_factory=lambda: None,
    )

    first = registry.cached_store_status(100)
    assert registry.cached_store_status(100) is first
    assert len(created) == 1

    paths[0] = str(tmp_path / "second.db")
    second = registry.cached_store_status(100)
    assert second["database"] == paths[0]
    assert second is not first
    assert len(created) == 2
