"""Read-only 15m entry diagnostics; legacy bars never become trusted entry evidence."""
from __future__ import annotations

from datetime import datetime
from math import isfinite
from typing import Any, Mapping, Sequence
from zoneinfo import ZoneInfo

_SHANGHAI = ZoneInfo("Asia/Shanghai")
_RULE_VERSION = "CB15M-ENTRY-DIAGNOSTIC-1"


def _finite(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if isfinite(number) else None


def evaluate_cb15m_entry_gate(
    *, market_payload: Mapping[str, Any], code: str,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Calculate observable indicators while keeping authorization fail-closed.

    The current V1 intraday reader provides completed, locally aggregated bars,
    but does not prove vendor contract identity, exchange-event timestamp
    semantics, PIT underlying mapping, or independent bond/account risk evidence.
    Those omissions are surfaced; no indicator combination can override them.
    """
    clock = (now or datetime.now(_SHANGHAI)).astimezone(_SHANGHAI)
    bars = list(market_payload.get("bars") or [])
    completed = [row for row in bars if isinstance(row, Mapping)]
    latest = completed[-1] if completed else {}
    ohlc = latest.get("ohlc") if isinstance(latest.get("ohlc"), (list, tuple)) else []
    indicators = {
        "macd_dif": _finite(latest.get("dif")),
        "macd_dea": _finite(latest.get("dea")),
        "macd_hist": _finite(latest.get("hist")),
        "kdj_k": _finite(latest.get("k")),
        "kdj_d": _finite(latest.get("d")),
        "kdj_j": _finite(latest.get("j")),
        "volume_ratio": _finite(latest.get("ratio")),
        "volume_baseline": _finite(latest.get("baseline")),
    }
    missing = []
    if len(completed) < 34:
        missing.append("34_completed_15m_bars_for_macd")
    if indicators["macd_dif"] is None or indicators["macd_dea"] is None or indicators["macd_hist"] is None:
        missing.append("MACD")
    if any(indicators[key] is None for key in ("kdj_k", "kdj_d", "kdj_j")):
        missing.append("KDJ")
    if indicators["volume_ratio"] is None or indicators["volume_baseline"] is None:
        missing.append("volume_confirmation")
    # Existing V1 reader returns local bar labels, not a vendor-certified event-time contract.
    missing.extend([
        "verified_exchange_event_time",
        "verified_provider_contract",
        "pit_underlying_mapping",
        "time_aligned_verified_underlying_bar",
        "verified_premium_rate",
        "independent_call_status",
        "verified_liquidity_depth",
        "independent_risk_assessment",
        "account_risk_budget",
    ])
    as_of = market_payload.get("as_of") or market_payload.get("checked") or clock.isoformat()
    return {
        "assessment_id": f"cb15m:{code}:{as_of}",
        "as_of": clock.isoformat(),
        "rule_version": _RULE_VERSION,
        "data_status": "PARTIAL" if completed else "UNKNOWN",
        "decision": "UNKNOWN",
        "reason_codes": [
            "PROVIDER_TIME_CONTRACT_UNVERIFIED",
            "UNDERLYING_MAPPING_NOT_PIT_VERIFIED",
            "INDEPENDENT_RISK_EVIDENCE_MISSING",
        ],
        "bar_timestamp": latest.get("time") if latest else None,
        "time_semantics": "LEGACY_BAR_TIME_ONLY",
        "provider": None,
        "source_batch_id": None,
        "freshness_status": "UNKNOWN",
        "ohlcv": {
            "open": _finite(ohlc[0]) if len(ohlc) > 0 else None,
            "close": _finite(ohlc[1]) if len(ohlc) > 1 else None,
            "low": _finite(ohlc[2]) if len(ohlc) > 2 else None,
            "high": _finite(ohlc[3]) if len(ohlc) > 3 else None,
            "volume": _finite(latest.get("volume")),
        },
        "indicators": indicators,
        "market_context": {
            "asset": str(market_payload.get("asset") or "bond"),
            "code": code,
            "period": str(market_payload.get("period") or "15"),
            "basis": str(market_payload.get("basis") or "unknown"),
            "closed_bar_count": len(completed),
            "gap": market_payload.get("gap"),
            "pending": market_payload.get("pending"),
        },
        "bond_risk": {},
        "account_risk": {},
        "evidence_ids": [],
        "missing_fields": sorted(set(missing)),
    }


__all__ = ["evaluate_cb15m_entry_gate"]
