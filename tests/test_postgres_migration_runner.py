from __future__ import annotations

from pathlib import Path

import pytest

from infrastructure.persistence.postgres.migration_runner import (
    PostgresMigrationError,
    PostgresMigrationRunner,
)


class FakeState:
    def __init__(self):
        self.applied = {}
        self.executed = []
        self.fail_statement = None
        self.commits = 0
        self.rollbacks = 0
        self.closed = 0


class FakeCursor:
    def __init__(self, state):
        self.state = state
        self.rows = []

    def execute(self, statement, params=None):
        self.state.executed.append((statement, params))
        if statement == self.state.fail_statement:
            raise RuntimeError("migration SQL failed")
        if statement.startswith("SELECT version, checksum"):
            self.rows = sorted(self.state.applied.items())
        elif statement.startswith("INSERT INTO audit.schema_migrations"):
            version, name, checksum = params
            self.state.applied[int(version)] = checksum
        return self

    def fetchall(self):
        return self.rows

    def close(self):
        pass


class FakeConnection:
    def __init__(self, state):
        self.state = state

    def cursor(self):
        return FakeCursor(self.state)

    def commit(self):
        self.state.commits += 1

    def rollback(self):
        self.state.rollbacks += 1

    def close(self):
        self.state.closed += 1


def _runner(tmp_path: Path, state: FakeState):
    return PostgresMigrationRunner(
        lambda: FakeConnection(state),
        migrations_path=tmp_path,
    )


def test_migrations_apply_in_version_order_and_are_idempotent(tmp_path):
    (tmp_path / "0002_trading.sql").write_text(
        "CREATE SCHEMA IF NOT EXISTS trading;", encoding="utf-8",
    )
    (tmp_path / "0001_market.sql").write_text(
        "CREATE SCHEMA IF NOT EXISTS market;", encoding="utf-8",
    )
    state = FakeState()

    first = _runner(tmp_path, state).apply()
    second = _runner(tmp_path, state).apply()

    assert first == {"applied": [1, 2], "skipped": []}
    assert second == {"applied": [], "skipped": [1, 2]}
    assert state.applied.keys() == {1, 2}
    assert state.closed == 2


def test_applied_migration_checksum_drift_is_rejected(tmp_path):
    (tmp_path / "0001_market.sql").write_text(
        "CREATE SCHEMA IF NOT EXISTS market;", encoding="utf-8",
    )
    state = FakeState()
    state.applied[1] = "0" * 64

    with pytest.raises(PostgresMigrationError, match="checksum changed"):
        _runner(tmp_path, state).apply()

    assert state.closed == 1


def test_failed_migration_rolls_back_and_releases_connection(tmp_path):
    (tmp_path / "0001_fail.sql").write_text("FAIL;", encoding="utf-8")
    state = FakeState()
    state.fail_statement = "FAIL;"

    with pytest.raises(RuntimeError, match="migration SQL failed"):
        _runner(tmp_path, state).apply()

    assert state.rollbacks == 1
    assert state.closed == 1


def test_invalid_migration_filename_is_rejected(tmp_path):
    (tmp_path / "not-a-version.sql").write_text(
        "CREATE SCHEMA IF NOT EXISTS market;", encoding="utf-8",
    )

    with pytest.raises(PostgresMigrationError, match="invalid migration filename"):
        _runner(tmp_path, FakeState()).apply()
