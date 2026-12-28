"""Application use case for replaying one CB5M observation into shadow state."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from backend.strategy_v2.domain.cb5m_state_machine import (
    CB5MConfig, CB5MObservation, CB5MState, CB5MTransition, advance_cb5m_state,
)
from backend.strategy_v2.infrastructure.cb5m_state_repository import (
    CB5MStateConflict, SQLiteCB5MStateRepository,
)


@dataclass(frozen=True, slots=True)
class CB5MShadowResult:
    state: CB5MState
    revision: int
    transition: CB5MTransition
    persisted: bool


class CB5MShadowService:
    """Stateful replay/shadow application service; never calls an execution adapter."""

    def __init__(self, repository: SQLiteCB5MStateRepository) -> None:
        self._repository = repository

    def get_state(self, identity: CB5MState) -> tuple[CB5MState, int]:
        stored, revision = self._repository.load(identity)
        return (stored or identity), revision

    def advance(
        self,
        identity: CB5MState,
        observation: CB5MObservation,
        *,
        config: CB5MConfig = CB5MConfig(),
        event_metadata: dict[str, Any] | None = None,
    ) -> CB5MShadowResult:
        current, revision = self.get_state(identity)
        transition = advance_cb5m_state(current, observation, config)
        if transition.reason_code in {
            "DUPLICATE_BAR", "OUT_OF_ORDER_BAR", "BAR_INDEX_NOT_INCREASING",
            "BAR_NOT_COMPLETED",
        }:
            return CB5MShadowResult(current, revision, transition, False)

        event_id = (
            f"{identity.scope_id}:{identity.strategy_id}:{identity.strategy_version}:"
            f"{identity.symbol}:5m:{observation.bar_index}"
        )
        next_revision = self._repository.commit_transition(
            current, transition, expected_revision=revision, event_id=event_id,
            bar_index=observation.bar_index, bar_timestamp=observation.bar_timestamp,
            event_metadata=event_metadata,
        )
        latest_state, latest_revision = self.get_state(identity)
        return CB5MShadowResult(latest_state, latest_revision, transition, True)

    def list_events(self, identity: CB5MState, *, limit: int = 100) -> list[dict[str, Any]]:
        return self._repository.list_events(identity, limit=limit)


__all__ = ["CB5MShadowService", "CB5MShadowResult", "CB5MStateConflict"]
