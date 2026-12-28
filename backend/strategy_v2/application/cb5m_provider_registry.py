"""Fail-closed registry for authenticated CB5M market-data providers.

No vendor adapter is registered by default. Registration is an explicit
composition-time action backed by a reviewed provider contract/evidence record;
HTTP clients cannot register or upgrade providers.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from threading import RLock
from typing import Any, Mapping


@dataclass(frozen=True, slots=True)
class CB5MProviderHealth:
    status: str
    provider_id: str | None
    contract_version: str | None
    evidence_id: str | None
    checked_at_utc: str
    reason_code: str
    live_signal_eligible: bool
    live_scan_status: str
    replay_worker_eligible: bool


class CB5MProviderRegistry:
    """Process-local provider registry; absent/unverified providers stay UNKNOWN."""

    def __init__(self, approved_contracts: Mapping[str, Mapping[str, str]] | None = None) -> None:
        self._lock = RLock()
        self._approved_contracts = {
            str(provider_id): {
                "contract_version": str(contract.get("contract_version") or ""),
                "evidence_id": str(contract.get("evidence_id") or ""),
            }
            for provider_id, contract in (approved_contracts or {}).items()
        }
        for provider_id, contract in self._approved_contracts.items():
            if not provider_id or not contract["contract_version"] or not contract["evidence_id"]:
                raise ValueError("cb5m_approved_provider_contract_incomplete")
        self._provider: Any | None = None
        self._provider_id: str | None = None
        self._contract_version: str | None = None
        self._evidence_id: str | None = None
        self._contract_status = "UNKNOWN"

    def register_verified(
        self, *, provider: Any, provider_id: str,
        contract_version: str, evidence_id: str,
    ) -> None:
        for name, value in (
            ("provider_id", provider_id),
            ("contract_version", contract_version),
            ("evidence_id", evidence_id),
        ):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"cb5m_provider_{name}_required")
        approved = self._approved_contracts.get(provider_id)
        if approved is None:
            raise ValueError("cb5m_provider_not_in_approved_contract_catalog")
        if approved["contract_version"] != contract_version or approved["evidence_id"] != evidence_id:
            raise ValueError("cb5m_provider_approval_evidence_mismatch")
        if getattr(provider, "provider_contract_status", None) != "VERIFIED":
            raise ValueError("cb5m_provider_contract_not_verified")
        if getattr(provider, "provider_contract_version", None) != contract_version:
            raise ValueError("cb5m_provider_contract_version_mismatch")
        if getattr(provider, "provider_evidence_id", None) != evidence_id:
            raise ValueError("cb5m_provider_evidence_id_mismatch")
        required = ("load_completed_bars", "load_risk_snapshot", "load_replay_context")
        missing = [name for name in required if not callable(getattr(provider, name, None))]
        if missing:
            raise ValueError("cb5m_provider_methods_missing:" + ",".join(missing))
        with self._lock:
            self._provider = provider
            self._provider_id = provider_id
            self._contract_version = contract_version
            self._evidence_id = evidence_id
            self._contract_status = "VERIFIED"

    def register_candidate(
        self, *, provider: Any, provider_id: str, contract_version: str,
    ) -> None:
        """Register a vendor-time candidate for Shadow diagnostics only.

        This does not create approval evidence and cannot enable replay or live signals.
        """
        for name, value in (("provider_id", provider_id), ("contract_version", contract_version)):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"cb5m_provider_{name}_required")
        required = ("load_completed_bars", "load_bond_stock_bars", "load_risk_snapshot", "load_replay_context")
        missing = [name for name in required if not callable(getattr(provider, name, None))]
        if missing:
            raise ValueError("cb5m_provider_methods_missing:" + ",".join(missing))
        if getattr(provider, "provider_contract_status", None) != "UNVERIFIED":
            raise ValueError("cb5m_candidate_provider_must_remain_unverified")
        with self._lock:
            self._provider = provider
            self._provider_id = provider_id
            self._contract_version = contract_version
            self._evidence_id = None
            self._contract_status = "UNVERIFIED"

    def unregister(self) -> None:
        with self._lock:
            self._provider = None
            self._provider_id = None
            self._contract_version = None
            self._evidence_id = None
            self._contract_status = "UNKNOWN"

    def get_provider(self) -> Any | None:
        with self._lock:
            return self._provider

    def health(self) -> dict[str, Any]:
        with self._lock:
            configured = self._provider is not None
            result = CB5MProviderHealth(
                status=self._contract_status if configured else "UNKNOWN",
                provider_id=self._provider_id,
                contract_version=self._contract_version,
                evidence_id=self._evidence_id,
                checked_at_utc=datetime.now(timezone.utc).isoformat(),
                reason_code=(
                    "VENDOR_BAR_END_CANDIDATE_UNVERIFIED"
                    if configured and self._contract_status != "VERIFIED"
                    else "PROVIDER_REGISTERED_WITH_REVIEWED_EVIDENCE"
                    if configured else "TRUSTED_PROVIDER_NOT_CONFIGURED"
                ),
                # The current HTTP scan route still deliberately probes legacy V1 bars.
                # A verified adapter alone does not authorize live scan until the
                # route is composed through that adapter and its risk/calendar context.
                live_signal_eligible=False,
                live_scan_status="NOT_WIRED" if configured else "UNKNOWN",
                replay_worker_eligible=configured and self._contract_status == "VERIFIED",
            )
        return asdict(result)


__all__ = ["CB5MProviderHealth", "CB5MProviderRegistry"]
