from __future__ import annotations

import pytest

from infrastructure.persistence.postgres import PostgresUnitOfWork


class FakeConnection:
    def __init__(self, *, commit_error: Exception | None = None):
        self.events: list[str] = []
        self.commit_error = commit_error
        self.closed = False

    def commit(self):
        self.events.append("commit")
        if self.commit_error:
            raise self.commit_error

    def rollback(self):
        self.events.append("rollback")

    def close(self):
        self.events.append("close")
        self.closed = True


def test_uow_commits_and_closes_owned_connection():
    connection = FakeConnection()

    with PostgresUnitOfWork(lambda: connection) as uow:
        assert uow.connection is connection

    assert connection.events == ["commit", "close"]
    assert connection.closed


def test_uow_rolls_back_on_application_error():
    connection = FakeConnection()

    with pytest.raises(ValueError):
        with PostgresUnitOfWork(lambda: connection):
            raise ValueError("abort")

    assert connection.events == ["rollback", "close"]


def test_uow_returns_pooled_connection_through_releaser():
    connection = FakeConnection()
    released = []

    with PostgresUnitOfWork(
        lambda: connection,
        connection_releaser=released.append,
    ) as uow:
        assert uow.connection is connection

    assert connection.events == ["commit"]
    assert released == [connection]
    assert not connection.closed


def test_uow_rolls_back_when_commit_fails_then_releases_connection():
    connection = FakeConnection(commit_error=RuntimeError("commit failed"))

    with pytest.raises(RuntimeError, match="commit failed"):
        with PostgresUnitOfWork(lambda: connection):
            pass

    assert connection.events == ["commit", "rollback", "close"]


def test_connection_is_not_accessible_outside_context():
    uow = PostgresUnitOfWork(lambda: FakeConnection())

    with pytest.raises(RuntimeError, match="not active"):
        _ = uow.connection


def test_uow_cannot_be_entered_twice():
    connection = FakeConnection()
    uow = PostgresUnitOfWork(lambda: connection)

    with uow:
        with pytest.raises(RuntimeError, match="cannot be entered twice"):
            uow.__enter__()
