from app.postgres import create_postgres_pool_from_environment


class FakeDriverPool:
    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.opened = False
        self.closed = False

    def open(self, wait=True):
        self.opened = True

    def close(self):
        self.closed = True

    def getconn(self):
        raise AssertionError("connection acquisition is not part of this test")

    def putconn(self, connection):
        raise AssertionError("connection release is not part of this test")


def test_postgres_pool_is_not_created_without_dsn():
    assert create_postgres_pool_from_environment({}) is None


def test_postgres_pool_uses_environment_configuration_and_remains_closed_until_lifespan():
    instances = []

    def factory(**kwargs):
        instance = FakeDriverPool(**kwargs)
        instances.append(instance)
        return instance

    pool = create_postgres_pool_from_environment(
        {
            "SA_POSTGRES_DSN": "postgresql://localhost/stock_analyze",
            "SA_POSTGRES_POOL_MIN_SIZE": "2",
            "SA_POSTGRES_POOL_MAX_SIZE": "8",
            "SA_POSTGRES_POOL_TIMEOUT": "7.5",
        },
        pool_factory=factory,
    )

    assert pool is not None
    assert len(instances) == 1
    assert instances[0].kwargs["min_size"] == 2
    assert instances[0].kwargs["max_size"] == 8
    assert instances[0].kwargs["timeout"] == 7.5
    assert instances[0].kwargs["open"] is False
    assert instances[0].opened is False
