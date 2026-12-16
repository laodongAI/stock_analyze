"""Lifecycle-managed psycopg connection pool adapter."""
from __future__ import annotations

from typing import Any, Callable

from .migration_runner import PostgresMigrationRunner
from .unit_of_work import PostgresUnitOfWork


class PostgresConnectionPool:
    """Own a psycopg pool and expose injected DB-API transaction factories."""

    def __init__(
        self,
        conninfo: str,
        *,
        min_size: int = 1,
        max_size: int = 10,
        timeout: float = 5.0,
        pool_factory: Callable[..., Any] | None = None,
    ) -> None:
        if not conninfo.strip():
            raise ValueError("PostgreSQL connection string cannot be empty")
        if min_size < 1 or max_size < min_size:
            raise ValueError("PostgreSQL pool size must satisfy 1 <= min_size <= max_size")
        if timeout <= 0:
            raise ValueError("PostgreSQL pool timeout must be positive")
        if pool_factory is None:
            try:
                from psycopg_pool import ConnectionPool
            except ImportError as exc:
                raise RuntimeError(
                    "PostgreSQL support requires the optional dependency "
                    "psycopg[binary,pool]; install the postgres project extra"
                ) from exc
            pool_factory = ConnectionPool
        self._pool = pool_factory(
            conninfo=conninfo,
            min_size=min_size,
            max_size=max_size,
            timeout=timeout,
            kwargs={"autocommit": False},
            open=False,
        )
        self._opened = False

    def open(self, *, wait: bool = True) -> None:
        if self._opened:
            return
        self._pool.open(wait=wait)
        self._opened = True

    def close(self) -> None:
        if self._opened:
            self._pool.close()
            self._opened = False

    def getconn(self):
        if not self._opened:
            raise RuntimeError("PostgreSQL connection pool is not open")
        return self._pool.getconn()

    def putconn(self, connection: Any) -> None:
        if self._opened:
            self._pool.putconn(connection)
        else:
            connection.close()

    def unit_of_work(self) -> PostgresUnitOfWork:
        return PostgresUnitOfWork(
            self.getconn,
            connection_releaser=self.putconn,
        )

    def migration_runner(self) -> PostgresMigrationRunner:
        return PostgresMigrationRunner(
            self.getconn,
            connection_releaser=self.putconn,
        )

    def health_check(self) -> bool:
        connection = self.getconn()
        try:
            try:
                cursor = connection.cursor()
                try:
                    cursor.execute("SELECT 1")
                    row = cursor.fetchone()
                finally:
                    cursor.close()
                connection.rollback()
                return bool(row and row[0] == 1)
            except BaseException:
                try:
                    connection.rollback()
                except BaseException:
                    pass
                raise
        finally:
            self.putconn(connection)


__all__ = ["PostgresConnectionPool"]
