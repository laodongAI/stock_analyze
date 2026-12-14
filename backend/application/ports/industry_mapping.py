"""Port for the local security-to-industry reference mapping."""
from __future__ import annotations

from typing import Protocol, runtime_checkable


@runtime_checkable
class IndustryMappingRepository(Protocol):
    def load_mapping(self) -> dict[str, str]: ...
    def save_mapping(self, mapping: dict[str, str]) -> None: ...


__all__ = ["IndustryMappingRepository"]
