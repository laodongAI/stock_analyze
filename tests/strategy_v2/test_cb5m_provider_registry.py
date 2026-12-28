import pytest

from backend.strategy_v2.application.cb5m_provider_registry import CB5MProviderRegistry


class _Provider:
    provider_contract_status = "VERIFIED"
    provider_contract_version = "vendor-contract-v1"
    provider_evidence_id = "reviewed-evidence-1"

    def load_completed_bars(self, *, symbol, timeframe, limit):
        return ()

    def load_risk_snapshot(self, *, symbol, as_of):
        raise NotImplementedError

    def load_replay_context(self, task):
        return None


def test_registry_defaults_to_unknown_and_not_eligible():
    registry = CB5MProviderRegistry()
    health = registry.health()
    assert health["status"] == "UNKNOWN"
    assert health["reason_code"] == "TRUSTED_PROVIDER_NOT_CONFIGURED"
    assert health["live_signal_eligible"] is False
    assert health["replay_worker_eligible"] is False
    assert registry.get_provider() is None


def test_registry_rejects_unverified_provider():
    registry = CB5MProviderRegistry()

    class Unverified(_Provider):
        provider_contract_status = "UNVERIFIED"

    with pytest.raises(ValueError, match="contract_not_verified"):
        registry.register_verified(
            provider=Unverified(), provider_id="vendor",
            contract_version="vendor-contract-v1", evidence_id="reviewed-evidence-1",
        )
    assert registry.health()["status"] == "UNKNOWN"


def test_registry_requires_matching_contract_and_evidence():
    registry = CB5MProviderRegistry()
    with pytest.raises(ValueError, match="version_mismatch"):
        registry.register_verified(
            provider=_Provider(), provider_id="vendor",
            contract_version="vendor-contract-v2", evidence_id="reviewed-evidence-1",
        )
    with pytest.raises(ValueError, match="evidence_id_mismatch"):
        registry.register_verified(
            provider=_Provider(), provider_id="vendor",
            contract_version="vendor-contract-v1", evidence_id="unreviewed",
        )
    assert registry.get_provider() is None


def test_registry_registers_only_explicitly_verified_provider():
    registry = CB5MProviderRegistry()
    provider = _Provider()
    registry.register_verified(
        provider=provider, provider_id="reviewed-vendor",
        contract_version="vendor-contract-v1", evidence_id="reviewed-evidence-1",
    )
    health = registry.health()
    assert registry.get_provider() is provider
    assert health["status"] == "VERIFIED"
    assert health["live_signal_eligible"] is False
    assert health["live_scan_status"] == "NOT_WIRED"
    assert health["replay_worker_eligible"] is True
    assert health["evidence_id"] == "reviewed-evidence-1"


def test_registry_unregister_returns_to_unknown():
    registry = CB5MProviderRegistry()
    registry.register_verified(
        provider=_Provider(), provider_id="reviewed-vendor",
        contract_version="vendor-contract-v1", evidence_id="reviewed-evidence-1",
    )
    registry.unregister()
    assert registry.get_provider() is None
    assert registry.health()["status"] == "UNKNOWN"
