"""Fail-closed assembly of CB5M scan prerequisites.

This service deliberately does not infer calendar, instrument mapping, or risk
validity from legacy V1 data. Missing adapters remain UNKNOWN. It is a readiness
probe only; feature evaluation and signal advancement stay separately gated.
"""
from __future__ import annotations

from dataclasses import asdict, is_dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping, Sequence

from backend.strategy_v2.application.cb5m_provider_contract import (
    TrustedCB5MBar,
    TrustedCB5MRiskSnapshot,
)


class CB5MScanReadinessService:
    def __init__(
        self,
        *,
        provider_registry: Any,
        calendar_resolver: Any | None = None,
        instrument_mapper: Any | None = None,
        clock: Callable[[], datetime] | None = None,
        max_bar_age_seconds: int = 420,
        max_risk_age_seconds: int = 420,
    ) -> None:
        self._provider_registry = provider_registry
        self._calendar_resolver = calendar_resolver
        self._instrument_mapper = instrument_mapper
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._max_bar_age_seconds = max_bar_age_seconds
        self._max_risk_age_seconds = max_risk_age_seconds

    @staticmethod
    def _component(status: str, reason_code: str, **fields: Any) -> dict[str, Any]:
        return {"status": status, "reason_code": reason_code, **fields}

    @staticmethod
    def _failure(exc: Exception) -> dict[str, Any]:
        reason = str(exc).strip() or exc.__class__.__name__
        if reason in {"BOND_5M_BAR_STALE", "RISK_SNAPSHOT_STALE_OR_FUTURE"}:
            status = "STALE_ALERT"
        elif reason == "OUTSIDE_TRADING_SESSION":
            status = "CLOSED"
        elif reason.startswith("SERVER_RISK_GATE_"):
            status = "BLOCKED"
        else:
            status = "UNKNOWN"
        return {"status": status, "reason_code": reason}

    @staticmethod
    def _mapping(value: Any) -> Mapping[str, Any]:
        if isinstance(value, Mapping):
            return value
        if is_dataclass(value):
            return asdict(value)
        raise ValueError("EVIDENCE_SHAPE_INVALID")

    def resolve_underlying(self, *, bond_code: str, as_of: datetime) -> Mapping[str, Any]:
        if self._instrument_mapper is None:
            return {"status": "UNKNOWN", "reason_code": "BOND_UNDERLYING_MAPPING_NOT_CONFIGURED"}
        return self._mapping(self._instrument_mapper.resolve_underlying(bond_code=bond_code, as_of=as_of))

    def inspect(
        self, *, bond_code: str, as_of: datetime | None = None,
        candidate_pair: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        now = as_of or self._clock()
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("scan_as_of_must_be_timezone_aware")
        now_utc = now.astimezone(timezone.utc)
        reasons: list[str] = []

        provider = self._provider_registry.get_provider()
        provider_health = self._provider_registry.health()
        if provider is None:
            provider_state = self._component("UNKNOWN", "TRUSTED_PROVIDER_NOT_CONFIGURED")
            bars_state = self._component("UNKNOWN", "TRUSTED_BARS_UNAVAILABLE")
            risk_state = self._component("UNKNOWN", "TRUSTED_RISK_SNAPSHOT_UNAVAILABLE")
            reasons.extend((provider_state["reason_code"], bars_state["reason_code"], risk_state["reason_code"]))
        else:
            provider_status = str(provider_health.get("status") or "UNKNOWN")
            provider_state = self._component(
                provider_status,
                "VENDOR_BAR_END_CANDIDATE_UNVERIFIED"
                if provider_status != "VERIFIED" else "PROVIDER_REGISTERED_WITH_REVIEWED_EVIDENCE",
                provider_id=provider_health.get("provider_id"),
                contract_version=provider_health.get("contract_version"),
                evidence_id=provider_health.get("evidence_id"),
                time_semantics="VENDOR_BAR_END_CANDIDATE" if provider_status != "VERIFIED" else "EXCHANGE_EVENT",
            )
            bars_state, trusted_bars = self._inspect_bars(
                provider, bond_code, now_utc, provider_health, candidate_pair,
            )
            risk_state = self._inspect_risk(
                provider, bond_code, now_utc, trusted_bars, provider_health,
            )
            for state in (bars_state, risk_state):
                if state["status"] != "PASS":
                    reasons.append(state["reason_code"])

        calendar_state = self._inspect_calendar(now_utc)
        mapping_state = self._inspect_mapping(bond_code, now_utc)
        for state in (calendar_state, mapping_state):
            if state["status"] != "PASS":
                reasons.append(state["reason_code"])

        components = {
            "provider": provider_state,
            "bars": bars_state,
            "calendar": calendar_state,
            "instrument_mapping": mapping_state,
            "risk_snapshot": risk_state,
        }
        # Provider authentication is represented by VERIFIED; the remaining
        # evidence components must each be PASS. Do not normalize VERIFIED to
        # PASS because the distinction is part of the provider trust contract.
        ready = (
            components["provider"]["status"] == "VERIFIED"
            and all(
                component["status"] == "PASS"
                for name, component in components.items()
                if name != "provider"
            )
        )
        return {
            "status": "CONTEXT_READY_FEATURE_EVALUATION_NOT_WIRED" if ready else "UNKNOWN",
            "bond_code": bond_code,
            "as_of_utc": now_utc.isoformat(),
            "components": components,
            "reason_codes": list(dict.fromkeys(reasons)),
            "feature_evaluation_wired": False,
            "live_signal_eligible": False,
            "execution_authorized": False,
            "order_submission": False,
        }

    def _inspect_bars(
        self, provider: Any, bond_code: str, now: datetime,
        provider_health: Mapping[str, Any],
        candidate_pair: Mapping[str, Any] | None = None,
    ) -> tuple[dict[str, Any], list[TrustedCB5MBar]]:
        try:
            paired_rows: Mapping[str, Any] = candidate_pair or {}
            if str(provider_health.get("status") or "UNKNOWN") != "VERIFIED":
                if candidate_pair is None:
                    mapping_result = self.resolve_underlying(bond_code=bond_code, as_of=now)
                    underlying = mapping_result.get("underlying_code") or mapping_result.get("observed_underlying_code")
                    paired_rows = provider.load_bond_stock_bars(
                        bond_code=bond_code, underlying_code=underlying, limit=24,
                    )
                raw_bars = paired_rows.get("bond_bars") or []
            else:
                raw_bars = provider.load_completed_bars(symbol=bond_code, timeframe="5m", limit=24)
            if not isinstance(raw_bars, Sequence) or isinstance(raw_bars, (str, bytes)):
                raise ValueError("PROVIDER_BARS_SHAPE_INVALID")
            candidate = str(provider_health.get("status") or "UNKNOWN") != "VERIFIED"
            if candidate:
                bars = [self._mapping(row) for row in raw_bars]
                if len(bars) < 24:
                    raise ValueError("BOND_5M_WINDOW_INCOMPLETE")
                if any(row.get("symbol") != bond_code for row in bars):
                    raise ValueError("BOND_BAR_SYMBOL_MISMATCH")
                if any(row.get("time_semantics") != "VENDOR_BAR_END_CANDIDATE"
                       or row.get("provider_contract_status") != "UNVERIFIED"
                       or row.get("source_provider") != provider_health.get("provider_id")
                       or row.get("provider_contract_version") != provider_health.get("contract_version")
                       for row in bars):
                    raise ValueError("VENDOR_BAR_CANDIDATE_CONTRACT_INVALID")
                times = [self._candidate_ts(row.get("exchange_ts")) for row in bars]
                ingested = [self._candidate_ts(row.get("ingested_ts")) for row in bars]
                if times != sorted(times) or len(set(times)) != len(times):
                    raise ValueError("BOND_BAR_TIME_ORDER_INVALID")
                if any((now - stamp).total_seconds() < -2 for stamp in times):
                    raise ValueError("BOND_BAR_FROM_FUTURE")
                if (now - times[-1]).total_seconds() < 0 or (now - times[-1]).total_seconds() > self._max_bar_age_seconds:
                    raise ValueError("BOND_5M_BAR_STALE")
                if ingested != sorted(ingested) or any(i < t for i, t in zip(ingested, times)):
                    raise ValueError("BOND_BAR_INGEST_TIME_ORDER_INVALID")
                if not self._valid_session_segmented_window(times):
                    raise ValueError("BOND_5M_BAR_GAP_OR_SESSION_BREAK")
                stock_bars = list(paired_rows.get("stock_bars") or [])
                if len(stock_bars) != len(bars):
                    raise ValueError("UNDERLYING_5M_WINDOW_INCOMPLETE")
                for bond_row, stock_row in zip(bars, stock_bars):
                    stock_ts = self._candidate_ts(stock_row.get("exchange_ts"))
                    if stock_ts != self._candidate_ts(bond_row.get("exchange_ts")):
                        raise ValueError("UNDERLYING_5M_BAR_NOT_TIME_ALIGNED")
                    if stock_row.get("time_semantics") != "VENDOR_BAR_END_CANDIDATE":
                        raise ValueError("UNDERLYING_TIME_SEMANTICS_UNVERIFIED")
                    if (
                        stock_row.get("source_provider") != provider_health.get("provider_id")
                        or stock_row.get("provider_contract_version") != provider_health.get("contract_version")
                        or stock_row.get("provider_contract_status") != "UNVERIFIED"
                        or stock_row.get("source_batch_id") != bond_row.get("source_batch_id")
                    ):
                        raise ValueError("UNDERLYING_PROVIDER_IDENTITY_MISMATCH")
                    if stock_row.get("completed") is not True:
                        raise ValueError("UNDERLYING_BAR_INCOMPLETE")
                    stock_ingested = self._candidate_ts(stock_row.get("ingested_ts"))
                    if stock_ingested < stock_ts:
                        raise ValueError("UNDERLYING_INGEST_BEFORE_EVENT")
                stock_times = [self._candidate_ts(row.get("exchange_ts")) for row in stock_bars]
                latest_stock_age = (now - stock_times[-1]).total_seconds()
                if latest_stock_age < 0 or latest_stock_age > self._max_bar_age_seconds:
                    raise ValueError("UNDERLYING_5M_BAR_STALE")
                if not self._valid_session_segmented_window(stock_times):
                    raise ValueError("UNDERLYING_5M_BAR_GAP_OR_SESSION_BREAK")
                return self._component(
                    "UNKNOWN", "VENDOR_BAR_END_CANDIDATE_UNVERIFIED",
                    bar_count=len(bars), latest_exchange_ts=times[-1].isoformat(),
                    source_batch_ids=sorted({str(row.get("source_batch_id")) for row in bars}),
                    stock_bar_count=len(stock_bars),
                    time_semantics="VENDOR_BAR_END_CANDIDATE",
                ), []
            bars = [
                row if isinstance(row, TrustedCB5MBar)
                else TrustedCB5MBar.from_mapping(self._mapping(row))
                for row in raw_bars
            ]
            if len(bars) < 24:
                raise ValueError("BOND_5M_WINDOW_INCOMPLETE")
            if any(bar.symbol != bond_code for bar in bars):
                raise ValueError("BOND_BAR_SYMBOL_MISMATCH")
            if any(
                bar.source_provider != provider_health.get("provider_id")
                or bar.provider_contract_version != provider_health.get("contract_version")
                or bar.provider_evidence_id != provider_health.get("evidence_id")
                for bar in bars
            ):
                raise ValueError("BOND_BAR_PROVIDER_IDENTITY_MISMATCH")
            times = [bar.exchange_ts for bar in bars]
            if times != sorted(times) or len(set(times)) != len(times):
                raise ValueError("BOND_BAR_TIME_ORDER_INVALID")
            if not self._valid_session_segmented_window(times):
                raise ValueError("BOND_5M_BAR_GAP_OR_SESSION_BREAK")
            ingested = [bar.ingested_ts for bar in bars]
            if ingested != sorted(ingested):
                raise ValueError("BOND_BAR_INGEST_TIME_ORDER_INVALID")
            if any((now - bar.exchange_ts).total_seconds() < -2 for bar in bars):
                raise ValueError("BOND_BAR_FROM_FUTURE")
            age = (now - times[-1]).total_seconds()
            if age < 0 or age > self._max_bar_age_seconds:
                raise ValueError("BOND_5M_BAR_STALE")
            return self._component(
                "PASS", "TRUSTED_COMPLETED_BARS_READY",
                bar_count=len(bars), latest_exchange_ts=times[-1].isoformat(),
                source_batch_ids=sorted({bar.source_batch_id for bar in bars}),
            ), bars
        except Exception as exc:
            return self._failure(exc), []

    @staticmethod
    def _candidate_ts(value: Any) -> datetime:
        parsed = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError("BAR_TIMESTAMP_TIMEZONE_MISSING")
        return parsed.astimezone(timezone.utc)

    @classmethod
    def _valid_session_segmented_window(cls, times: Sequence[datetime]) -> bool:
        shanghai = timezone(timedelta(hours=8))
        for left, right in zip(times, times[1:]):
            delta = (right - left).total_seconds()
            left_local, right_local = left.astimezone(shanghai), right.astimezone(shanghai)
            left_morning = left_local.hour < 12
            right_afternoon = right_local.hour >= 13
            if left_morning and right_afternoon:
                if not (left_local.hour == 11 and left_local.minute == 30
                        and right_local.hour == 13 and right_local.minute in {0, 5}):
                    return False
            elif delta != 300:
                return False
        return True

    def _inspect_risk(
        self, provider: Any, bond_code: str, now: datetime,
        bars: list[TrustedCB5MBar], provider_health: Mapping[str, Any],
    ) -> dict[str, Any]:
        if not bars:
            return self._component("UNKNOWN", "RISK_CANNOT_BE_ASSESSED_WITHOUT_TRUSTED_BARS")
        try:
            raw = provider.load_risk_snapshot(symbol=bond_code, as_of=now)
            snapshot = (
                raw if isinstance(raw, TrustedCB5MRiskSnapshot)
                else TrustedCB5MRiskSnapshot.from_mapping(self._mapping(raw))
            )
            if (
                snapshot.provider_contract_version != provider_health.get("contract_version")
                or snapshot.provider_evidence_id != provider_health.get("evidence_id")
            ):
                raise ValueError("RISK_PROVIDER_IDENTITY_MISMATCH")
            age = (now - snapshot.as_of_exchange_ts).total_seconds()
            if age < -2 or age > self._max_risk_age_seconds:
                raise ValueError("RISK_SNAPSHOT_STALE_OR_FUTURE")
            if snapshot.as_of_exchange_ts > bars[-1].exchange_ts:
                raise ValueError("RISK_SNAPSHOT_AFTER_BAR_AS_OF")
            if snapshot.status != "PASS":
                raise ValueError("SERVER_RISK_GATE_" + snapshot.status)
            return self._component(
                "PASS", "TRUSTED_RISK_SNAPSHOT_READY",
                assessment_id=snapshot.assessment_id,
                as_of_exchange_ts=snapshot.as_of_exchange_ts.isoformat(),
                provider_contract_version=snapshot.provider_contract_version,
                provider_evidence_id=snapshot.provider_evidence_id,
                source_evidence_ids=list(snapshot.source_evidence_ids),
            )
        except Exception as exc:
            return self._failure(exc)

    def _inspect_calendar(self, now: datetime) -> dict[str, Any]:
        if self._calendar_resolver is None:
            return self._component("UNKNOWN", "TRADING_CALENDAR_NOT_CONFIGURED")
        try:
            result = self._mapping(self._calendar_resolver.resolve_session(as_of=now))
            if result.get("status") != "VERIFIED":
                return self._component(
                    str(result.get("status") or "UNKNOWN"),
                    str(result.get("reason_code") or "TRADING_CALENDAR_NOT_VERIFIED"),
                )
            required = ("calendar_version", "evidence_id", "session_state", "trading_day", "valid_for_date")
            if any(not result.get(key) for key in required):
                raise ValueError("TRADING_CALENDAR_EVIDENCE_INCOMPLETE")
            local_date = now.astimezone(timezone(timedelta(hours=8))).date().isoformat()
            if str(result["valid_for_date"]) != local_date or str(result["trading_day"]) != local_date:
                raise ValueError("TRADING_CALENDAR_DATE_MISMATCH")
            session_state = str(result["session_state"])
            if session_state not in {"MORNING_SESSION", "AFTERNOON_SESSION"}:
                reason = "OUTSIDE_TRADING_SESSION" if session_state == "CLOSED" else f"SESSION_{session_state}"
                return self._component(
                    "CLOSED", reason,
                    calendar_version=result["calendar_version"],
                    evidence_id=result["evidence_id"],
                    session_state=session_state,
                    trading_day=str(result["trading_day"]),
                )
            return self._component(
                "PASS", "TRADING_CALENDAR_VERIFIED",
                calendar_version=result["calendar_version"],
                evidence_id=result["evidence_id"],
                session_state=session_state,
                trading_day=str(result["trading_day"]),
            )
        except Exception as exc:
            return self._failure(exc)

    def _inspect_mapping(self, bond_code: str, as_of: datetime) -> dict[str, Any]:
        if self._instrument_mapper is None:
            return self._component("UNKNOWN", "BOND_UNDERLYING_MAPPING_NOT_CONFIGURED")
        try:
            result = self._mapping(self._instrument_mapper.resolve_underlying(bond_code=bond_code, as_of=as_of))
            if result.get("status") != "VERIFIED":
                return self._component(
                    str(result.get("status") or "UNKNOWN"),
                    str(result.get("reason_code") or "BOND_UNDERLYING_MAPPING_UNVERIFIED"),
                    observed_underlying_code=result.get("observed_underlying_code"),
                    observed_at=result.get("observed_at"),
                    temporal_quality=result.get("temporal_quality"),
                )
            required = ("bond_code", "underlying_code", "mapping_version", "evidence_id")
            underlying = result.get("underlying_code")
            if result.get("status") != "VERIFIED" or any(not result.get(key) for key in required):
                raise ValueError("BOND_UNDERLYING_MAPPING_UNVERIFIED")
            if result["bond_code"] != bond_code:
                raise ValueError("BOND_UNDERLYING_MAPPING_SYMBOL_MISMATCH")
            if not isinstance(underlying, str) or len(underlying) != 6 or not underlying.isdigit():
                raise ValueError("BOND_UNDERLYING_CODE_INVALID")
            return self._component(
                "PASS", "BOND_UNDERLYING_MAPPING_VERIFIED",
                underlying_code=underlying,
                mapping_version=result["mapping_version"],
                evidence_id=result["evidence_id"],
            )
        except Exception as exc:
            return self._failure(exc)


__all__ = ["CB5MScanReadinessService"]
