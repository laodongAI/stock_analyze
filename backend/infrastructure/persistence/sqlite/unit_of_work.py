"""Transaction-scoped SQLite Unit of Work.

A unit of work owns exactly one connection and one transaction. It is scoped to
one physical database file; it is not a distributed transaction coordinator.
Repositories may use its connection to compose multiple writes atomically.
"""
from __future__ import annotations

import sqlite3
from os import PathLike
from typing import Callable, Literal

from .connection import connect_sqlite

BeginMode = Literal["DEFERRED", "IMMEDIATE", "EXCLUSIVE"]


class SQLiteUnitOfWork:
    """Own one SQLite connection and commit/rollback its transaction on exit."""

    def __init__(
        self,
        database: str | PathLike[str],
        *,
        begin_mode: BeginMode = "IMMEDIATE",
        timeout: float = 5.0,
        busy_timeout_ms: int | None = None,
        foreign_keys: bool = True,
    ) -> None:
        if begin_mode not in {"DEFERRED", "IMMEDIATE", "EXCLUSIVE"}:
            raise ValueError("unsupported SQLite transaction begin mode")
        self.database = database
        self.begin_mode = begin_mode
        self.timeout = timeout
        self.busy_timeout_ms = busy_timeout_ms
        self.foreign_keys = foreign_keys
        self._connection: sqlite3.Connection | None = None

    @property
    def connection(self) -> sqlite3.Connection:
        if self._connection is None:
            raise RuntimeError("SQLite Unit of Work is not active")
        return self._connection

    def __enter__(self) -> "SQLiteUnitOfWork":
        if self._connection is not None:
            raise RuntimeError("SQLite Unit of Work cannot be entered twice")
        connection = connect_sqlite(
            self.database,
            timeout=self.timeout,
            isolation_level=None,
            row_factory=None,
            busy_timeout_ms=self.busy_timeout_ms,
            foreign_keys=self.foreign_keys,
            uri=str(self.database).startswith("file:"),
        )
        try:
            connection.execute(f"BEGIN {self.begin_mode}")
        except BaseException:
            connection.close()
            raise
        self._connection = connection
        return self

    def commit(self) -> None:
        if not self.connection.in_transaction:
            raise sqlite3.ProgrammingError("SQLite Unit of Work has no active transaction")
        self.connection.commit()

    def rollback(self) -> None:
        if self.connection.in_transaction:
            self.connection.rollback()

    def __exit__(self, exc_type, exc, traceback) -> bool:
        connection = self.connection
        try:
            if exc_type is not None:
                if connection.in_transaction:
                    connection.rollback()
            elif connection.in_transaction:
                try:
                    connection.commit()
                except BaseException:
                    # A deferred constraint or I/O error can make COMMIT fail
                    # while the transaction is still active. Roll it back
                    # explicitly before releasing the owned connection.
                    if connection.in_transaction:
                        connection.rollback()
                    raise
        finally:
            connection.close()
            self._connection = None
        return False


class SQLiteBorrowedConnectionUnitOfWork:
    """Own a transaction while the injected connection factory owns lifecycle."""

    def __init__(
        self,
        connection_factory: Callable[[], sqlite3.Connection],
        *,
        begin_mode: BeginMode = "IMMEDIATE",
    ) -> None:
        if begin_mode not in {"DEFERRED", "IMMEDIATE", "EXCLUSIVE"}:
            raise ValueError("unsupported SQLite transaction begin mode")
        self._connection_factory = connection_factory
        self.begin_mode = begin_mode
        self._connection: sqlite3.Connection | None = None

    @property
    def connection(self) -> sqlite3.Connection:
        if self._connection is None:
            raise RuntimeError("SQLite borrowed Unit of Work is not active")
        return self._connection

    def __enter__(self) -> "SQLiteBorrowedConnectionUnitOfWork":
        if self._connection is not None:
            raise RuntimeError("SQLite Unit of Work cannot be entered twice")
        connection = self._connection_factory()
        if connection.in_transaction:
            raise sqlite3.ProgrammingError(
                "borrowed connection already has an active transaction"
            )
        connection.execute(f"BEGIN {self.begin_mode}")
        self._connection = connection
        return self

    def commit(self) -> None:
        if not self.connection.in_transaction:
            raise sqlite3.ProgrammingError(
                "SQLite borrowed Unit of Work has no active transaction"
            )
        self.connection.commit()

    def rollback(self) -> None:
        if self.connection.in_transaction:
            self.connection.rollback()

    def __exit__(self, exc_type, exc, traceback) -> bool:
        connection = self.connection
        try:
            if exc_type is not None:
                if connection.in_transaction:
                    connection.rollback()
            elif connection.in_transaction:
                try:
                    connection.commit()
                except BaseException:
                    if connection.in_transaction:
                        connection.rollback()
                    raise
        finally:
            self._connection = None
        return False


__all__ = [
    "BeginMode", "SQLiteUnitOfWork", "SQLiteBorrowedConnectionUnitOfWork",
]
