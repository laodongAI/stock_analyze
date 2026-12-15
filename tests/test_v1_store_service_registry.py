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
