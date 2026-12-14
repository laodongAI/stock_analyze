"""Application-owned transaction boundary shared by all persistence adapters."""
from __future__ import annotations

from typing import Protocol, runtime_checkable


@runtime_checkable
class UnitOfWork(Protocol):
    """A single-database transaction that commits on success and rolls back on error.

    Implementations must own their transaction resource. A Unit of Work must not
    claim atomicity across independent database files or external services.
    """

    def __enter__(self) -> UnitOfWork: ...

    def __exit__(self, exc_type, exc, traceback) -> bool: ...

    def commit(self) -> None: ...

    def rollback(self) -> None: ...


__all__ = ["UnitOfWork"]
