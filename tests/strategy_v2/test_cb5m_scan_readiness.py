from datetime import datetime, timedelta, timezone

from backend.strategy_v2.application.cb5m_provider_registry import CB5MProviderRegistry
from backend.strategy_v2.application.cb5m_scan_readiness import CB5MScanReadinessService


NOW = datetime(2026, 12, 28, 2, 0, tzinfo=timezone.utc)


def _trusted_bar(symbol, timestamp, *, semantics="EXCHANGE_EVENT"):
    return {
        "symbol": symbol,
        "exchange_ts": timestamp,
        "ingested_ts": timestamp + timedelta(seconds=1),
        "source_provider": "reviewed-vendor",
        "source_batch_id": "batch-001",
        "provider_contract_version": "contract-v1",
        "provider_evidence_id": "evidence-001",
        "provider_contract_status": "VERIFIED",
        "time_semantics": semantics,
        "open": 100.0,
        "high": 101.0,
        "low": 99.0,
        "close": 100.5,
        "volume": 10000.0,
        "volume_source": "exchange-trade-aggregate",
        "volume_unit": "CNY",
        "volume_mode": "BAR_DELTA",
        "volume_period": "5m",
        "completed": True,
    }


class _Provider:
    provider_contract_status = "VERIFIED"
    provider_contract_version = "contract-v1"
    provider_evidence_id = "evidence-001"

    def __init__(self, *, bad_semantics=False):
        self.bars = [
            _trusted_bar(
                "123456",
                NOW - timedelta(minutes=5 * (23 - index), seconds=60),
                semantics="LEGACY_BAR_TIME_ONLY" if bad_semantics else "EXCHANGE_EVENT",
            )
            for index in range(24)
        ]

    def load_completed_bars(self, *, symbol, timeframe, limit):
        assert symbol == "123456"
        assert timeframe == "5m"
        return self.bars[-limit:]

    def load_risk_snapshot(self, *, symbol, as_of):
        return {
            "provider_contract_status": "VERIFIED",
            "assessment_id": "risk-001",
            "status": "PASS",
            "as_of_exchange_ts": self.bars[-1]["exchange_ts"] - timedelta(seconds=1),
            "provider_contract_version": "contract-v1",
            "provider_evidence_id": "evidence-001",
            "source_evidence_ids": ["account-1", "quote-1", "holdings-1"],
        }

    def load_replay_context(self, task):
        return None


class _Calendar:
    def resolve_session(self, *, as_of):
        return {
            "status": "VERIFIED",
            "calendar_version": "cn-calendar-v1",
            "evidence_id": "calendar-evidence-1",
            "session_state": "MORNING_SESSION",
            "trading_day": "2026-12-28",
            "valid_for_date": "2026-12-28",
        }


class _Mapper:
    def resolve_underlying(self, *, bond_code, as_of):
        assert bond_code == "123456"
        return {
            "status": "VERIFIED",
            "bond_code": bond_code,
            "underlying_code": "600000",
            "mapping_version": "mapping-v1",
            "evidence_id": "mapping-evidence-1",
        }


def _registry(provider):
    registry = CB5MProviderRegistry({
        "reviewed-vendor": {
            "contract_version": "contract-v1",
            "evidence_id": "evidence-001",
        }
    })
    registry.register_verified(
        provider=provider,
        provider_id="reviewed-vendor",
        contract_version="contract-v1",
        evidence_id="evidence-001",
    )
    return registry


def test_scan_readiness_defaults_unknown_without_provider_or_context_ports():
    registry = CB5MProviderRegistry()
    service = CB5MScanReadinessService(provider_registry=registry, clock=lambda: NOW)

    result = service.inspect(bond_code="123456")

    assert result["status"] == "UNKNOWN"
    assert result["components"]["provider"]["status"] == "UNKNOWN"
    assert result["components"]["calendar"]["reason_code"] == "TRADING_CALENDAR_NOT_CONFIGURED"
    assert result["components"]["instrument_mapping"]["reason_code"] == "BOND_UNDERLYING_MAPPING_NOT_CONFIGURED"
    assert result["live_signal_eligible"] is False
    assert result["execution_authorized"] is False


def test_scan_readiness_requires_calendar_and_underlying_mapping_even_with_provider():
    service = CB5MScanReadinessService(
        provider_registry=_registry(_Provider()),
        clock=lambda: NOW,
    )

    result = service.inspect(bond_code="123456")

    assert result["components"]["provider"]["status"] == "VERIFIED"
    assert result["components"]["bars"]["status"] == "PASS"
    assert result["components"]["risk_snapshot"]["status"] == "PASS"
    assert result["components"]["calendar"]["status"] == "UNKNOWN"
    assert result["components"]["instrument_mapping"]["status"] == "UNKNOWN"
    assert result["status"] == "UNKNOWN"
    assert result["live_signal_eligible"] is False


def test_scan_readiness_rejects_legacy_bar_time_semantics():
    service = CB5MScanReadinessService(
        provider_registry=_registry(_Provider(bad_semantics=True)),
        calendar_resolver=_Calendar(),
        instrument_mapper=_Mapper(),
        clock=lambda: NOW,
    )

    result = service.inspect(bond_code="123456")

    assert result["components"]["bars"]["status"] == "UNKNOWN"
    assert result["components"]["bars"]["reason_code"] == "BAR_TIME_SEMANTICS_UNVERIFIED"
    assert result["status"] == "UNKNOWN"
    assert result["execution_authorized"] is False


def test_scan_readiness_never_authorizes_execution_even_when_context_is_ready():
    service = CB5MScanReadinessService(
        provider_registry=_registry(_Provider()),
        calendar_resolver=_Calendar(),
        instrument_mapper=_Mapper(),
        clock=lambda: NOW,
    )

    result = service.inspect(bond_code="123456")

    assert result["status"] == "CONTEXT_READY_FEATURE_EVALUATION_NOT_WIRED"
    assert result["components"]["provider"]["status"] == "VERIFIED"
    assert all(
        component["status"] == "PASS"
        for name, component in result["components"].items()
        if name != "provider"
    )
    assert result["feature_evaluation_wired"] is False
    assert result["live_signal_eligible"] is False
    assert result["execution_authorized"] is False
    assert result["order_submission"] is False



def test_scan_readiness_rejects_bar_evidence_from_another_registered_provider():
    provider = _Provider()
    provider.bars[0]["provider_evidence_id"] = "unapproved-evidence"
    service = CB5MScanReadinessService(
        provider_registry=_registry(provider),
        calendar_resolver=_Calendar(),
        instrument_mapper=_Mapper(),
        clock=lambda: NOW,
    )

    result = service.inspect(bond_code="123456")

    assert result["components"]["bars"]["status"] == "UNKNOWN"
    assert result["components"]["bars"]["reason_code"] == "BOND_BAR_PROVIDER_IDENTITY_MISMATCH"
    assert result["execution_authorized"] is False



def test_scan_readiness_marks_old_completed_bar_as_stale_alert():
    provider = _Provider()
    for bar in provider.bars:
        bar["exchange_ts"] -= timedelta(minutes=9)
        bar["ingested_ts"] -= timedelta(minutes=9)
    service = CB5MScanReadinessService(
        provider_registry=_registry(provider),
        calendar_resolver=_Calendar(),
        instrument_mapper=_Mapper(),
        clock=lambda: NOW,
    )

    result = service.inspect(bond_code="123456")

    assert result["components"]["bars"]["status"] == "STALE_ALERT"
    assert result["components"]["bars"]["reason_code"] == "BOND_5M_BAR_STALE"
    assert result["live_signal_eligible"] is False


def test_scan_readiness_treats_closed_session_as_closed_not_market_data_outage():
    class ClosedCalendar(_Calendar):
        def resolve_session(self, *, as_of):
            result = super().resolve_session(as_of=as_of)
            result["session_state"] = "CLOSED"
            return result

    service = CB5MScanReadinessService(
        provider_registry=_registry(_Provider()),
        calendar_resolver=ClosedCalendar(),
        instrument_mapper=_Mapper(),
        clock=lambda: NOW,
    )

    result = service.inspect(bond_code="123456")

    assert result["components"]["calendar"]["status"] == "CLOSED"
    assert result["components"]["calendar"]["reason_code"] == "OUTSIDE_TRADING_SESSION"
    assert result["status"] == "UNKNOWN"
    assert result["live_signal_eligible"] is False


def test_scan_readiness_preserves_lunch_break_as_closed_not_data_outage():
    class LunchCalendar(_Calendar):
        def resolve_session(self, *, as_of):
            result = super().resolve_session(as_of=as_of)
            result["session_state"] = "LUNCH_BREAK"
            return result

    service = CB5MScanReadinessService(
        provider_registry=_registry(_Provider()),
        calendar_resolver=LunchCalendar(),
        instrument_mapper=_Mapper(),
        clock=lambda: NOW,
    )
    result = service.inspect(bond_code="123456")
    assert result["components"]["calendar"]["status"] == "CLOSED"
    assert result["components"]["calendar"]["reason_code"] == "SESSION_LUNCH_BREAK"
    assert result["components"]["calendar"]["session_state"] == "LUNCH_BREAK"
    assert result["live_signal_eligible"] is False
