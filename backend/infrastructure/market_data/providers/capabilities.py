"""Conservative, machine-readable capabilities for registered market-data adapters.

These declarations describe inspected adapter code, not live provider availability.
They must be upgraded only with repeatable runtime evidence.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping


@dataclass(frozen=True, slots=True)
class ProviderCapabilitySpec:
    provider_id: str
    adapter_contract_version: str
    assets: tuple[str, ...]
    minute_intervals: tuple[int, ...]
    supports_daily_bars: bool
    max_history_bars: int
    history_mode: str
    data_granularities: tuple[str, ...]
    bar_fields: tuple[str, ...]
    quote_fields: tuple[str, ...]
    amount_in_bars: bool
    canonical_volume_unit: str
    low_level_kline_volume_unit: str
    quote_volume_unit: str
    amount_unit: str
    timestamp_timezone: str
    bar_timestamp_semantics: str
    completed_bar_status: str
    adjustment_modes: tuple[str, ...]
    live_availability: str
    verification: str
    unsupported_granularities: tuple[str, ...] = ("l1", "l2", "trades", "order_events", "order_cancellations")

    def supports_interval(self, interval_min: int) -> bool:
        return interval_min in self.minute_intervals


_COMMON_ASSETS = ("stock", "bond", "index")
_COMMON_BAR_FIELDS = ("timestamp", "open", "high", "low", "close", "volume")
_COMMON_QUOTE_FIELDS = ("symbol", "price", "prev_close", "change_pct")
_COMMON_GRANULARITIES = ("bars", "quote_snapshot")

# The timeframe declarations mirror adapter code paths. max_history_bars is a
# per-request cap, not proof that the provider has that much history available.
_PROVIDER_CAPABILITIES: Mapping[str, ProviderCapabilitySpec] = {
    "eastmoney": ProviderCapabilitySpec(
        provider_id="eastmoney", adapter_contract_version="1",
        assets=_COMMON_ASSETS, minute_intervals=(1, 5, 15, 30, 60),
        supports_daily_bars=True, max_history_bars=5000,
        history_mode="date_window_for_kline; recent_trends_window_for_1m",
        data_granularities=_COMMON_GRANULARITIES,
        bar_fields=_COMMON_BAR_FIELDS, quote_fields=_COMMON_QUOTE_FIELDS,
        amount_in_bars=False, canonical_volume_unit="lot",
        low_level_kline_volume_unit="lot", quote_volume_unit="lot",
        amount_unit="CNY", timestamp_timezone="Asia/Shanghai",
        bar_timestamp_semantics="bar_end", completed_bar_status="not_provided",
        adjustment_modes=("provider_default",), live_availability="not_runtime_verified",
        verification="static_code",
    ),
    "sina": ProviderCapabilitySpec(
        provider_id="sina", adapter_contract_version="1",
        assets=_COMMON_ASSETS, minute_intervals=(1, 5, 15, 30, 60),
        supports_daily_bars=True, max_history_bars=1970,
        history_mode="recent_n_bars_then_local_date_filter",
        data_granularities=_COMMON_GRANULARITIES,
        bar_fields=_COMMON_BAR_FIELDS + ("amount",), quote_fields=_COMMON_QUOTE_FIELDS,
        amount_in_bars=True, canonical_volume_unit="lot",
        low_level_kline_volume_unit="provider_native", quote_volume_unit="provider_native",
        amount_unit="CNY", timestamp_timezone="Asia/Shanghai",
        bar_timestamp_semantics="bar_end", completed_bar_status="not_provided",
        adjustment_modes=("provider_default",), live_availability="not_runtime_verified",
        verification="static_code",
    ),
    "tencent": ProviderCapabilitySpec(
        provider_id="tencent", adapter_contract_version="1",
        assets=_COMMON_ASSETS, minute_intervals=(1, 5, 15, 30, 60),
        supports_daily_bars=True, max_history_bars=800,
        history_mode="recent_n_bars_then_local_date_filter",
        data_granularities=_COMMON_GRANULARITIES,
        bar_fields=_COMMON_BAR_FIELDS, quote_fields=_COMMON_QUOTE_FIELDS,
        amount_in_bars=False, canonical_volume_unit="lot",
        low_level_kline_volume_unit="lot", quote_volume_unit="lot",
        amount_unit="CNY", timestamp_timezone="Asia/Shanghai",
        bar_timestamp_semantics="bar_end", completed_bar_status="not_provided",
        adjustment_modes=("provider_default",), live_availability="not_runtime_verified",
        verification="static_code",
    ),
}


def get_provider_capability(provider_id: str) -> ProviderCapabilitySpec:
    """Return the immutable capability declaration for a registered provider."""
    try:
        return _PROVIDER_CAPABILITIES[provider_id]
    except KeyError as exc:
        raise ValueError(f"unknown market-data provider capability: {provider_id}") from exc


def list_provider_capabilities() -> tuple[ProviderCapabilitySpec, ...]:
    """Return capability declarations in stable registry order."""
    return tuple(_PROVIDER_CAPABILITIES.values())


def validate_provider_capability_registry(provider_names: tuple[str, ...]) -> None:
    """Fail closed if a provider lacks a declaration or declarations drift."""
    declared = tuple(_PROVIDER_CAPABILITIES)
    if declared != provider_names:
        missing = sorted(set(provider_names) - set(declared))
        stale = sorted(set(declared) - set(provider_names))
        raise ValueError(f"provider capability registry mismatch: missing={missing}, stale={stale}")
    for provider_id, spec in _PROVIDER_CAPABILITIES.items():
        if provider_id != spec.provider_id:
            raise ValueError(f"provider capability key mismatch: {provider_id}")
        if spec.max_history_bars <= 0 or not spec.minute_intervals:
            raise ValueError(f"invalid history/timeframe capability: {provider_id}")
        if spec.completed_bar_status != "not_provided":
            raise ValueError(f"completed-bar status requires runtime evidence: {provider_id}")
        if spec.verification != "static_code" or spec.live_availability != "not_runtime_verified":
            raise ValueError(f"unverified provider cannot claim runtime verification: {provider_id}")
        if any(level in spec.data_granularities for level in ("l1", "l2", "trades", "order_events")):
            raise ValueError(f"unsupported microstructure capability declared: {provider_id}")


__all__ = [
    "ProviderCapabilitySpec", "get_provider_capability",
    "list_provider_capabilities", "validate_provider_capability_registry",
]
