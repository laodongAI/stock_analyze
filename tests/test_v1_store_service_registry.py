from __future__ import annotations

from application.services.v1_store_service_registry import V1StoreServiceRegistry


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
