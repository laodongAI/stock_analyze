"""SQLite transaction helpers shared by persistence adapters."""
from __future__ import annotations

import sqlite3
from collections.abc import Callable


def execute_schema_transaction(
    db: sqlite3.Connection,
    script: str,
    *,
    migration: Callable[[sqlite3.Connection], None] | None = None,
) -> None:
    """Apply schema SQL and its compatibility migration in one atomic transaction.

    The caller owns the connection and its lifecycle. This helper owns only
    the BEGIN IMMEDIATE / commit / rollback boundary. The optional migration
    callback runs after the DDL script but before commit, allowing PRAGMA-based
    additive migrations to remain atomic with the base schema.

    Parse statement boundaries character-by-character rather than by line:
    SQLite permits multiple statements on one line, semicolons in quoted
    literals, and trigger bodies containing internal semicolons.
    """
    if db.in_transaction:
        raise sqlite3.ProgrammingError(
            "schema transaction requires a connection with no active transaction"
        )
    db.execute("BEGIN IMMEDIATE")
    statement = ""
    try:
        for character in script:
            statement += character
            if character == ";" and sqlite3.complete_statement(statement):
                sql = statement.strip()
                if sql:
                    db.execute(sql)
                statement = ""
        if statement.strip():
            # A single final statement without a trailing semicolon is valid
            # SQLite input (the migration manifest schema uses this form).
            if not sqlite3.complete_statement(statement + ";"):
                raise sqlite3.OperationalError("incomplete schema SQL statement")
            db.execute(statement)
        if migration is not None:
            migration(db)
        db.commit()
    except BaseException:
        if db.in_transaction:
            db.rollback()
        raise


__all__ = ["execute_schema_transaction"]
