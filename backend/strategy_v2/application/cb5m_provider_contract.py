"""Typed, fail-closed CB5M market-data and risk-evidence contracts.

A provider is trusted only when its adapter supplies a versioned contract and
source evidence. Legacy SQLite timestamps are deliberately not convertible to
EXCHANGE_EVENT timestamps by this module.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Mapping, Protocol, Sequence


def _utc_timestamp(value: Any, field: str) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    else:
        raise ValueError(f"{field}_missing_or_invalid")
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{field}_must_be_timezone_aware")
    if parsed.utcoffset().total_seconds() != 0:
        raise ValueError(f"{field}_must_be_utc")
    return parsed.astimezone(timezone.utc)


@dataclass(frozen=True, slots=True)
class TrustedCB5MBar:
    symbol: str
    exchange_ts: datetime
    ingested_ts: datetime
    source_provider: str
    source_batch_id: str
    provider_contract_version: str
    provider_evidence_id: str
    open: float
    high: float
    low: float
    close: float
    volume: float
    volume_source: str
    volume_unit: str
    volume_mode: str
    volume_period: str
    completed: bool

    def __post_init__(self) -> None:
        for field in (
            "symbol", "source_provider", "source_batch_id",
            "provider_contract_version", "provider_evidence_id",
            "volume_source", "volume_unit", "volume_mode", "volume_period",
        ):
            value = getattr(self, field)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"BAR_{field.upper()}_MISSING")
        exchange_ts = _utc_timestamp(self.exchange_ts, "exchange_ts")
        ingested_ts = _utc_timestamp(self.ingested_ts, "ingested_ts")
        if ingested_ts < exchange_ts:
            raise ValueError("INGEST_BEFORE_EXCHANGE_EVENT")
        if self.completed is not True:
            raise ValueError("BAR_INCOMPLETE")
        for field in ("open", "high", "low", "close", "volume"):
            value = getattr(self, field)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
                raise ValueError(f"BAR_{field.upper()}_INVALID")

    @classmethod
    def from_mapping(cls, row: Mapping[str, Any]) -> "TrustedCB5MBar":
        if row.get("time_semantics") != "EXCHANGE_EVENT":
            raise ValueError("BAR_TIME_SEMANTICS_UNVERIFIED")
        if row.get("provider_contract_status") != "VERIFIED":
            raise ValueError("PROVIDER_CONTRACT_NOT_VERIFIED")
        required_text = (
            "symbol", "source_provider", "source_batch_id",
            "provider_contract_version", "provider_evidence_id",
            "volume_source", "volume_unit", "volume_mode", "volume_period",
        )
        for field in required_text:
            if not isinstance(row.get(field), str) or not row[field].strip():
                raise ValueError(f"BAR_{field.upper()}_MISSING")
        if row.get("completed") is not True:
            raise ValueError("BAR_INCOMPLETE")
        numbers = {}
        for field in ("open", "high", "low", "close", "volume"):
            value = row.get(field)
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"BAR_{field.upper()}_INVALID")
            numbers[field] = float(value)
        exchange_ts = _utc_timestamp(row.get("exchange_ts"), "exchange_ts")
        ingested_ts = _utc_timestamp(row.get("ingested_ts"), "ingested_ts")
        if ingested_ts < exchange_ts:
            raise ValueError("INGEST_BEFORE_EXCHANGE_EVENT")
        if any(value <= 0 for value in numbers.values()):
            raise ValueError("BAR_NUMERIC_FIELDS_MUST_BE_POSITIVE")
        return cls(
            symbol=row["symbol"],
            exchange_ts=exchange_ts,
            ingested_ts=ingested_ts,
            source_provider=row["source_provider"],
            source_batch_id=row["source_batch_id"],
            provider_contract_version=row["provider_contract_version"],
            provider_evidence_id=row["provider_evidence_id"],
            volume_source=row["volume_source"], volume_unit=row["volume_unit"],
            volume_mode=row["volume_mode"], volume_period=row["volume_period"],
            completed=True, **numbers,
        )


@dataclass(frozen=True, slots=True)
class TrustedCB5MRiskSnapshot:
    assessment_id: str
    status: str
    as_of_exchange_ts: datetime
    provider_contract_version: str
    provider_evidence_id: str
    source_evidence_ids: tuple[str, ...]

    def __post_init__(self) -> None:
        for field in ("assessment_id", "provider_contract_version", "provider_evidence_id"):
            value = getattr(self, field)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"RISK_{field.upper()}_MISSING")
        _utc_timestamp(self.as_of_exchange_ts, "risk_as_of_exchange_ts")
        if not isinstance(self.source_evidence_ids, tuple) or not self.source_evidence_ids:
            raise ValueError("RISK_SOURCE_EVIDENCE_MISSING")
        if not all(isinstance(item, str) and item.strip() for item in self.source_evidence_ids):
            raise ValueError("RISK_SOURCE_EVIDENCE_MISSING")

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "TrustedCB5MRiskSnapshot":
        if value.get("provider_contract_status") != "VERIFIED":
            raise ValueError("RISK_PROVIDER_CONTRACT_NOT_VERIFIED")
        for field in ("assessment_id", "provider_contract_version", "provider_evidence_id"):
            if not isinstance(value.get(field), str) or not value[field].strip():
                raise ValueError(f"RISK_{field.upper()}_MISSING")
        evidence = value.get("source_evidence_ids")
        if not isinstance(evidence, (list, tuple)) or not evidence or not all(
            isinstance(item, str) and item.strip() for item in evidence
        ):
            raise ValueError("RISK_SOURCE_EVIDENCE_MISSING")
        return cls(
            assessment_id=value["assessment_id"], status=str(value.get("status") or "UNKNOWN"),
            as_of_exchange_ts=_utc_timestamp(value.get("as_of_exchange_ts"), "risk_as_of_exchange_ts"),
            provider_contract_version=value["provider_contract_version"],
            provider_evidence_id=value["provider_evidence_id"],
            source_evidence_ids=tuple(evidence),
        )


class CB5MDataProvider(Protocol):
    """Application port; implementations must return versioned trusted evidence."""

    def load_completed_bars(
        self, *, symbol: str, timeframe: str, limit: int,
    ) -> Sequence[TrustedCB5MBar]: ...

    def load_risk_snapshot(self, *, symbol: str, as_of: datetime) -> TrustedCB5MRiskSnapshot: ...

    def load_replay_context(self, task: Mapping[str, Any]) -> Mapping[str, Any] | None: ...


@dataclass(frozen=True, slots=True)
class ProviderUnavailable:
    status: str = "UNKNOWN"
    reason_code: str = "TRUSTED_PROVIDER_NOT_CONFIGURED"
    execution_authorized: bool = False


def vendor_candidate_time_semantics() -> str:
    """EastMoney bar-end label is a vendor candidate, never reviewed EXCHANGE_EVENT."""
    return "VENDOR_BAR_END_CANDIDATE"


def legacy_time_semantics() -> str:
    """Explicit marker for V1 SQLite ts/bar labels; never an exchange timestamp."""
    return "LEGACY_INGEST_ONLY"


__all__ = [
    "TrustedCB5MBar", "TrustedCB5MRiskSnapshot", "CB5MDataProvider",
    "ProviderUnavailable", "legacy_time_semantics", "vendor_candidate_time_semantics",
]
