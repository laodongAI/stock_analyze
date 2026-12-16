"""PostgreSQL transaction-scoped Unit of Work adapter.

The adapter depends only on the DB-API connection contract. The composition root
injects a pooled connection factory and, when applicable, a pool release callback.
It owns exactly one PostgreSQL transaction and never coordinates SQLite/Redis or
other external resources.
"""
from __future__ import annotations

from typing import Any, Callable

ConnectionFactory = Callable[[], Any]
ConnectionReleaser = Callable[[Any], None]


class PostgresUnitOfWork:
    """Own one PostgreSQL connection lease and its transaction lifecycle."""

    def __init__(
        self,
        connection_factory: ConnectionFactory,
        *,
        connection_releaser: ConnectionReleaser | None = None,
    ) -> None:
        self._connection_factory = connection_factory
        self._connection_releaser = connection_releaser
        self._connection: Any | None = None

    @property
    def connection(self) -> Any:
        if self._connection is None:
            raise RuntimeError("PostgreSQL Unit of Work is not active")
        return self._connection

    def __enter__(self) -> "PostgresUnitOfWork":
        if self._connection is not None:
            raise RuntimeError("PostgreSQL Unit of Work cannot be entered twice")
        connection = self._connection_factory()
        if connection is None:
            raise RuntimeError("PostgreSQL connection factory returned no connection")
        self._connection = connection
        return self

    def commit(self) -> None:
        self.connection.commit()

    def rollback(self) -> None:
        self.connection.rollback()

    def _release(self, connection: Any) -> None:
        if self._connection_releaser is not None:
            self._connection_releaser(connection)
        else:
            connection.close()

    def __exit__(self, exc_type, exc, traceback) -> bool:
        connection = self.connection
        try:
            if exc_type is not None:
                connection.rollback()
            else:
                try:
                    connection.commit()
                except BaseException:
                    # A failed COMMIT can leave the connection in an aborted
                    # transaction. Roll back before returning it to the pool.
                    try:
                        connection.rollback()
                    except BaseException:
                        pass
                    raise
        finally:
            self._connection = None
            self._release(connection)
        return False


__all__ = ["PostgresUnitOfWork"]
