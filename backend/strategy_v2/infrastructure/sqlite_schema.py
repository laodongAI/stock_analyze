"""Atomic execution helper for SQLite schema initialization."""
from __future__ import annotations

import sqlite3


def execute_schema_transaction(db: sqlite3.Connection, script: str) -> None:
    """Execute a complete DDL script under one writer transaction.

    Unlike sqlite3.Connection.executescript(), this does not implicitly commit
    a caller transaction. sqlite3.complete_statement keeps trigger bodies intact.
    """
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
