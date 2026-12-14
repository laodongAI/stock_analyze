"""SQLite transaction helpers shared by persistence adapters."""
from __future__ import annotations

import sqlite3


def execute_schema_transaction(db: sqlite3.Connection, script: str) -> None:
    """Execute a DDL script atomically without executescript's implicit commit.

    The caller owns the connection and its lifecycle. This helper owns only
    the BEGIN IMMEDIATE / commit / rollback boundary for the supplied script.
    """
    if db.in_transaction:
        raise sqlite3.ProgrammingError(
            "schema transaction requires a connection with no active transaction"
        )
    db.execute("BEGIN IMMEDIATE")
    statement = ""
    try:
        for line in script.splitlines(keepends=True):
            statement += line
            if sqlite3.complete_statement(statement):
                sql = statement.strip()
                if sql:
                    db.execute(sql)
                statement = ""
        if statement.strip():
            raise sqlite3.OperationalError("incomplete schema SQL statement")
        db.commit()
    except BaseException:
        if db.in_transaction:
            db.rollback()
        raise


__all__ = ["execute_schema_transaction"]
