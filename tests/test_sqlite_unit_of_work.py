from __future__ import annotations

import sqlite3

import pytest

from backend.strategy_v2.application.ports.unit_of_work import UnitOfWork
from application.ports.unit_of_work import ConnectionUnitOfWork
from infrastructure.persistence.sqlite import (
    SQLiteBorrowedConnectionUnitOfWork,
    SQLiteUnitOfWork,
    connect_sqlite,
)


def test_sqlite_unit_of_work_commits_all_writes_on_success(tmp_path):
    database = tmp_path / "unit-of-work.db"

    with SQLiteUnitOfWork(database, busy_timeout_ms=3000) as unit_of_work:
        assert isinstance(unit_of_work, UnitOfWork)
        unit_of_work.connection.execute(
            "CREATE TABLE ledger(value TEXT NOT NULL)"
        )
        unit_of_work.connection.execute(
            "INSERT INTO ledger(value) VALUES ('committed')"
        )

    with connect_sqlite(database, row_factory=None) as connection:
        assert connection.execute("SELECT value FROM ledger").fetchall() == [
            ("committed",)
        ]


def test_sqlite_unit_of_work_rolls_back_every_write_on_error(tmp_path):
    database = tmp_path / "rollback.db"
    with connect_sqlite(database, row_factory=None) as connection:
        connection.execute("CREATE TABLE ledger(value TEXT NOT NULL)")

    with pytest.raises(RuntimeError, match="abort transaction"):
        with SQLiteUnitOfWork(database, foreign_keys=False) as unit_of_work:
            unit_of_work.connection.execute(
                "INSERT INTO ledger(value) VALUES ('must-rollback')"
            )
            raise RuntimeError("abort transaction")

    with connect_sqlite(database, row_factory=None) as connection:
        assert connection.execute("SELECT COUNT(*) FROM ledger").fetchone()[0] == 0


def test_sqlite_unit_of_work_rejects_invalid_begin_mode_and_double_entry(tmp_path):
    with pytest.raises(ValueError):
        SQLiteUnitOfWork(tmp_path / "invalid.db", begin_mode="DROP TABLE")

    unit_of_work = SQLiteUnitOfWork(tmp_path / "valid.db")
    with unit_of_work:
        with pytest.raises(RuntimeError, match="cannot be entered twice"):
            unit_of_work.__enter__()

    with pytest.raises(RuntimeError, match="not active"):
        _ = unit_of_work.connection


def test_sqlite_unit_of_work_rollback_method_is_explicit_and_safe(tmp_path):
    database = tmp_path / "explicit-rollback.db"
    with connect_sqlite(database, row_factory=None) as connection:
        connection.execute("CREATE TABLE ledger(value TEXT NOT NULL)")

    with SQLiteUnitOfWork(database) as unit_of_work:
        unit_of_work.connection.execute(
            "INSERT INTO ledger(value) VALUES ('rolled-back')"
        )
        unit_of_work.rollback()

    with connect_sqlite(database, row_factory=None) as connection:
        assert connection.execute("SELECT COUNT(*) FROM ledger").fetchone()[0] == 0



def test_sqlite_unit_of_work_exposes_connection_aware_application_contract(tmp_path):
    unit_of_work = SQLiteUnitOfWork(tmp_path / "connection-contract.db")
    assert isinstance(unit_of_work, UnitOfWork)
    assert isinstance(unit_of_work, ConnectionUnitOfWork)
    with unit_of_work as active:
        assert active.connection.in_transaction is True



def test_borrowed_connection_unit_of_work_commits_and_rolls_back_without_closing():
    connection = sqlite3.connect(":memory:")
    connection.execute("CREATE TABLE ledger(value TEXT NOT NULL)")
    unit_of_work = SQLiteBorrowedConnectionUnitOfWork(lambda: connection)
    assert isinstance(unit_of_work, ConnectionUnitOfWork)

    with unit_of_work as active:
        active.connection.execute("INSERT INTO ledger VALUES ('committed')")
    assert connection.execute("SELECT value FROM ledger").fetchall() == [
        ("committed",),
    ]

    with pytest.raises(RuntimeError, match="abort borrowed transaction"):
        with unit_of_work as active:
            active.connection.execute("INSERT INTO ledger VALUES ('rolled-back')")
            raise RuntimeError("abort borrowed transaction")
    assert connection.execute("SELECT value FROM ledger").fetchall() == [
        ("committed",),
    ]
    connection.close()


def test_sqlite_unit_of_work_rolls_back_when_commit_fails(tmp_path):
    database = tmp_path / "commit-failure.db"
    with connect_sqlite(database, isolation_level=None, row_factory=None) as connection:
        connection.execute("PRAGMA foreign_keys=ON")
        connection.executescript("""
            CREATE TABLE parent(id INTEGER PRIMARY KEY);
            CREATE TABLE child(
                parent_id INTEGER,
                FOREIGN KEY(parent_id) REFERENCES parent(id)
                    DEFERRABLE INITIALLY DEFERRED
            );
        """)

    with pytest.raises(sqlite3.IntegrityError):
        with SQLiteUnitOfWork(database, foreign_keys=True) as unit:
            unit.connection.execute("INSERT INTO child(parent_id) VALUES (404)")

    with connect_sqlite(database, row_factory=None) as connection:
        assert connection.execute("SELECT COUNT(*) FROM child").fetchone()[0] == 0


def test_borrowed_unit_of_work_rolls_back_when_commit_fails():
    connection = sqlite3.connect(":memory:")
    connection.execute("PRAGMA foreign_keys=ON")
    connection.executescript("""
        CREATE TABLE parent(id INTEGER PRIMARY KEY);
        CREATE TABLE child(
            parent_id INTEGER,
            FOREIGN KEY(parent_id) REFERENCES parent(id)
                DEFERRABLE INITIALLY DEFERRED
        );
    """)
    unit = SQLiteBorrowedConnectionUnitOfWork(lambda: connection)

    with pytest.raises(sqlite3.IntegrityError):
        with unit as active:
            active.connection.execute("INSERT INTO child(parent_id) VALUES (404)")

    assert connection.in_transaction is False
    assert connection.execute("SELECT COUNT(*) FROM child").fetchone()[0] == 0
    connection.close()


def test_sqlite_unit_of_work_serializes_concurrent_writers_without_lost_rows(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    import threading

    database = tmp_path / "concurrent-writers.db"
    with SQLiteUnitOfWork(database, busy_timeout_ms=30000) as unit:
        unit.connection.execute(
            "CREATE TABLE ledger(writer_id INTEGER NOT NULL, sequence INTEGER NOT NULL, "
            "PRIMARY KEY(writer_id, sequence))"
        )

    workers = 8
    rows_per_worker = 40
    barrier = threading.Barrier(workers)

    def write_batch(writer_id):
        barrier.wait(timeout=10)
        with SQLiteUnitOfWork(database, busy_timeout_ms=30000) as unit:
            unit.connection.executemany(
                "INSERT INTO ledger(writer_id, sequence) VALUES (?, ?)",
                [(writer_id, sequence) for sequence in range(rows_per_worker)],
            )

    with ThreadPoolExecutor(max_workers=workers) as executor:
        list(executor.map(write_batch, range(workers)))

    with connect_sqlite(database, row_factory=None) as connection:
        assert connection.execute("SELECT COUNT(*) FROM ledger").fetchone()[0] == (
            workers * rows_per_worker
        )
        assert connection.execute(
            "SELECT COUNT(DISTINCT writer_id) FROM ledger"
        ).fetchone()[0] == workers
