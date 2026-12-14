"""Application-owned contracts for V1 migration persistence.

The contracts intentionally describe only the operations required by migration
use cases. SQLite connections, SQL statements, schemas and transaction details
remain implementation concerns of infrastructure adapters.
"""
from __future__ import annotations

from typing import Any, Mapping, Protocol, runtime_checkable


@runtime_checkable
class MigrationManifestPort(Protocol):
    def get(
        self, family: str, source_id: str, version: int
    ) -> dict[str, Any] | None: ...

    def put(
        self,
        family: str,
        source_id: str,
        version: int,
        digest: str,
        targets: Mapping[str, Any],
        status: str,
        detail: Mapping[str, Any],
    ) -> None: ...


@runtime_checkable
class HistoricalArchiveRepositoryPort(Protocol):
    def put_record(
        self, table: str, key: str, payload: dict[str, Any], digest: str
    ) -> None: ...

    def put_link(
        self,
        table: str,
        key: str,
        role: str,
        strategy_id: str | None,
        version: int | None,
        targets: dict[str, Any] | None,
        status: str,
        reason: str = "",
        source_family: str | None = None,
        source_digest: str | None = None,
    ) -> None: ...

    def put_edge(
        self,
        source_table: str,
        source_key: str,
        target_table: str,
        target_key: str,
        relation_type: str,
    ) -> None: ...


@runtime_checkable
class ResearchDefinitionRepositoryPort(Protocol):
    def get(self, source_id: str, version: int = 1) -> dict[str, Any] | None: ...

    def put(self, record: dict[str, Any]) -> dict[str, Any]: ...


__all__ = [
    "HistoricalArchiveRepositoryPort",
    "MigrationManifestPort",
    "ResearchDefinitionRepositoryPort",
]
