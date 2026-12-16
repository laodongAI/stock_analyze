"""Versioned PostgreSQL schema migration runner.

Migration files must each contain exactly one PostgreSQL statement. The runner
tracks immutable checksums, serializes concurrent runners with an advisory lock,
and commits one migration at a time so failures are restartable.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any, Callable

ConnectionFactory = Callable[[], Any]
ConnectionReleaser = Callable[[Any], None]
_MIGRATION_NAME = re.compile(r"^(\d{4})_([a-z0-9_]+)\.sql$")
_LOCK_KEY = 2026121601


class PostgresMigrationError(RuntimeError):
    """A migration is invalid, has drifted, or could not be applied."""


class PostgresMigrationRunner:
    def __init__(
        self,
        connection_factory: ConnectionFactory,
        *,
        connection_releaser: ConnectionReleaser | None = None,
        migrations_path: str | Path | None = None,
    ) -> None:
        self._connection_factory = connection_factory
        self._connection_releaser = connection_releaser
        self._migrations_path = (
            Path(migrations_path) if migrations_path is not None
            else Path(__file__).with_name("migrations")
        )

    @staticmethod
    def _execute(connection: Any, statement: str, params: tuple | None = None):
        cursor = connection.cursor()
        try:
            cursor.execute(statement, params) if params is not None else cursor.execute(statement)
            return cursor
        except BaseException:
            cursor.close()
            raise

    def _release(self, connection: Any) -> None:
        if self._connection_releaser is not None:
            self._connection_releaser(connection)
        else:
            connection.close()

    def _load_migrations(self) -> list[tuple[int, str, str, str]]:
        if not self._migrations_path.is_dir():
            raise PostgresMigrationError(
                f"PostgreSQL migrations directory does not exist: {self._migrations_path}"
            )
        migrations = []
        seen_versions = set()
        for path in sorted(self._migrations_path.glob("*.sql")):
            match = _MIGRATION_NAME.fullmatch(path.name)
            if not match:
                raise PostgresMigrationError(f"invalid migration filename: {path.name}")
            version = int(match.group(1))
            if version in seen_versions:
                raise PostgresMigrationError(f"duplicate migration version: {version}")
            seen_versions.add(version)
            sql = path.read_text(encoding="utf-8").strip()
            if not sql:
                raise PostgresMigrationError(f"empty migration: {path.name}")
            if ";" in sql.rstrip(";"):
                raise PostgresMigrationError(
                    f"migration must contain one SQL statement: {path.name}"
                )
            checksum = hashlib.sha256(sql.encode("utf-8")).hexdigest()
            migrations.append((version, path.name, checksum, sql))
        return migrations

    def apply(self) -> dict[str, Any]:
        migrations = self._load_migrations()
        connection = self._connection_factory()
        if connection is None:
            raise PostgresMigrationError("PostgreSQL connection factory returned no connection")
        lock_acquired = False
        applied_now: list[int] = []
        skipped: list[int] = []
        try:
            cursor = self._execute(connection, "CREATE SCHEMA IF NOT EXISTS audit")
            cursor.close()
            cursor = self._execute(
                connection,
                """CREATE TABLE IF NOT EXISTS audit.schema_migrations (
                    version INTEGER PRIMARY KEY,
                    name TEXT NOT NULL UNIQUE,
                    checksum CHAR(64) NOT NULL,
                    applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )""",
            )
            cursor.close()
            connection.commit()

            cursor = self._execute(connection, "SELECT pg_advisory_lock(%s)", (_LOCK_KEY,))
            cursor.close()
            lock_acquired = True

            cursor = self._execute(
                connection,
                "SELECT version, checksum FROM audit.schema_migrations ORDER BY version",
            )
            applied = {int(version): str(checksum).strip() for version, checksum in cursor.fetchall()}
            cursor.close()

            for version, name, checksum, sql in migrations:
                existing = applied.get(version)
                if existing is not None:
                    if existing != checksum:
                        raise PostgresMigrationError(
                            f"applied migration checksum changed: {name}"
                        )
                    skipped.append(version)
                    continue
                try:
                    cursor = self._execute(connection, "SELECT pg_advisory_xact_lock(%s)", (_LOCK_KEY,))
                    cursor.close()
                    cursor = self._execute(connection, sql)
                    cursor.close()
                    cursor = self._execute(
                        connection,
                        """INSERT INTO audit.schema_migrations(version,name,checksum)
                           VALUES (%s,%s,%s)""",
                        (version, name, checksum),
                    )
                    cursor.close()
                    connection.commit()
                    applied_now.append(version)
                except BaseException:
                    connection.rollback()
                    raise
            return {"applied": applied_now, "skipped": skipped}
        finally:
            if lock_acquired:
                try:
                    cursor = self._execute(
                        connection, "SELECT pg_advisory_unlock(%s)", (_LOCK_KEY,),
                    )
                    cursor.close()
                    connection.commit()
                except BaseException:
                    connection.rollback()
            self._release(connection)



def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Apply checksum-verified PostgreSQL schema migrations.",
    )
    parser.add_argument(
        "--dsn", default=os.environ.get("SA_POSTGRES_DSN"),
        help="PostgreSQL DSN (defaults to SA_POSTGRES_DSN).",
    )
    parser.add_argument("--migrations-path")
    args = parser.parse_args(argv)
    if not args.dsn:
        parser.error("provide --dsn or set SA_POSTGRES_DSN")

    from .pool import PostgresConnectionPool

    pool = PostgresConnectionPool(args.dsn)
    pool.open()
    try:
        runner = PostgresMigrationRunner(
            pool.getconn,
            connection_releaser=pool.putconn,
            migrations_path=args.migrations_path,
        )
        print(json.dumps(runner.apply(), ensure_ascii=False))
    finally:
        pool.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = ["PostgresMigrationError", "PostgresMigrationRunner", "main"]
