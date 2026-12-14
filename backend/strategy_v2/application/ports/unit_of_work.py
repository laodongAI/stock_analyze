"""Application contract for transaction-scoped units of work."""
from __future__ import annotations

from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class UnitOfWork(Protocol):
    """A transaction boundary that commits on success and rolls back on error."""

    @property
    def connection(self) -> Any: ...

    def __enter__(self) -> UnitOfWork: ...

    def __exit__(self, exc_type, exc, traceback) -> bool: ...

    def commit(self) -> None: ...

    def rollback(self) -> None: ...


__all__ = ["UnitOfWork"]
