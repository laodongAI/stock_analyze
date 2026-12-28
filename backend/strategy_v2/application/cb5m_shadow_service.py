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
    strategy_content_hash: str


class CB5MShadowService:
    """Stateful replay/shadow use case; strategy parameters come only from V2 assets."""

    def __init__(self, repository: SQLiteCB5MStateRepository, strategy_repository: Any) -> None:
        self._repository = repository
        self._strategy_repository = strategy_repository

    def _load_strategy_config(self, identity: CB5MState) -> tuple[CB5MConfig, str]:
        asset = self._strategy_repository.find_asset_by_import_identity(
            "stock_analyze.native", identity.strategy_id,
        )
        if asset is None:
            raise ValueError(f"versioned_cb5m_strategy_not_imported:{identity.strategy_id}")
        if asset.get("status") != "active" or asset.get("strategy_type") != "buy":
            raise ValueError("cb5m_strategy_asset_must_be_active_buy_asset")
        version = self._strategy_repository.get_version(
            str(asset["asset_id"]), identity.strategy_version,
        )
        metadata = version.get("metadata")
        if not isinstance(metadata, dict):
            raise ValueError("cb5m_strategy_metadata_missing")
        config = CB5MConfig.from_mapping(metadata.get("cb5m_config"))
        return config, str(version["content_hash"])

    def get_strategy_config(self, identity: CB5MState) -> tuple[CB5MConfig, str]:
        """Expose the immutable imported config to trusted server-side evaluators."""
        return self._load_strategy_config(identity)

    def get_state(self, identity: CB5MState) -> tuple[CB5MState, int]:
        stored, revision = self._repository.load(identity)
        return (stored or identity), revision

    def advance(
        self,
        identity: CB5MState,
        observation: CB5MObservation,
        *,
        event_metadata: dict[str, Any] | None = None,
    ) -> CB5MShadowResult:
        config, strategy_content_hash = self._load_strategy_config(identity)
        current, revision = self.get_state(identity)
        transition = advance_cb5m_state(current, observation, config)
        if transition.reason_code in {
            "DUPLICATE_BAR", "OUT_OF_ORDER_BAR", "BAR_INDEX_NOT_INCREASING",
            "BAR_NOT_COMPLETED",
        }:
            return CB5MShadowResult(
                current, revision, transition, False, strategy_content_hash,
            )

        event_id = (
            f"{identity.scope_id}:{identity.strategy_id}:{identity.strategy_version}:"
            f"{identity.symbol}:5m:{observation.bar_index}"
        )
        metadata = dict(event_metadata or {})
        metadata["strategy_content_hash"] = strategy_content_hash
        next_revision = self._repository.commit_transition(
            current, transition, expected_revision=revision, event_id=event_id,
            bar_index=observation.bar_index, bar_timestamp=observation.bar_timestamp,
            event_metadata=metadata,
        )
        latest_state, latest_revision = self.get_state(identity)
        return CB5MShadowResult(
            latest_state, latest_revision, transition, True, strategy_content_hash,
        )

    def list_events(self, identity: CB5MState, *, limit: int = 100) -> list[dict[str, Any]]:
        return self._repository.list_events(identity, limit=limit)


__all__ = ["CB5MShadowService", "CB5MShadowResult", "CB5MStateConflict"]
