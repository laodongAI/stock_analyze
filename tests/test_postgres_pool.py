import pytest

from infrastructure.persistence.postgres import PostgresConnectionPool


class FakeConnection:
    def __init__(self):
        self.events = []
        self.closed = False

    def cursor(self):
        return FakeCursor(self)

    def commit(self):
        self.events.append("commit")

    def rollback(self):
        self.events.append("rollback")

    def close(self):
        self.closed = True
        self.events.append("close")


class FakeCursor:
    def __init__(self, connection):
        self.connection = connection
        self.row = None

    def execute(self, statement, params=None):
        self.connection.events.append(("execute", statement))
        if statement == "SELECT 1":
            self.row = (1,)

    def fetchone(self):
        return self.row

    def close(self):
        self.connection.events.append("cursor-close")


class FakePool:
    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.connection = FakeConnection()
        self.opened = False
        self.returned = []

    def open(self, *, wait=True):
        self.opened = True

    def close(self):
        self.opened = False

    def getconn(self):
        return self.connection

    def putconn(self, connection):
        self.returned.append(connection)


def _pool():
    holder = {}

    def factory(**kwargs):
        holder["pool"] = FakePool(**kwargs)
        return holder["pool"]

    adapter = PostgresConnectionPool(
        "postgresql://user:pass@localhost/db",
        min_size=1, max_size=3, pool_factory=factory,
    )
    return adapter, holder


def test_pool_requires_explicit_open_and_returns_connections():
    adapter, holder = _pool()

    with pytest.raises(RuntimeError, match="not open"):
        adapter.getconn()

    adapter.open()
    connection = adapter.getconn()
    adapter.putconn(connection)

    assert holder["pool"].returned == [connection]
    adapter.close()


def test_pool_health_check_rolls_back_read_transaction():
    adapter, holder = _pool()
    adapter.open()

    assert adapter.health_check() is True
    assert "rollback" in holder["pool"].connection.events
    assert holder["pool"].returned == [holder["pool"].connection]

    adapter.close()


def test_pool_unit_of_work_commits_and_returns_connection():
    adapter, holder = _pool()
    adapter.open()

    with adapter.unit_of_work() as uow:
        assert uow.connection is holder["pool"].connection

    assert holder["pool"].connection.events == ["commit"]
    assert holder["pool"].returned == [holder["pool"].connection]
    adapter.close()


def test_pool_configuration_is_validated():
    with pytest.raises(ValueError, match="cannot be empty"):
        PostgresConnectionPool(" ")

    with pytest.raises(ValueError, match="pool size"):
        PostgresConnectionPool(
            "postgresql://localhost/db", min_size=3, max_size=2,
            pool_factory=FakePool,
        )
