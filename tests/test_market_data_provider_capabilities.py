"""Conservative capability declarations for registered market-data adapters."""
from __future__ import annotations

from dataclasses import FrozenInstanceError

import pytest

from infrastructure.market_data.providers.registry import (
    get_market_data_provider_spec,
    list_market_data_providers,
    list_market_data_provider_specs,
)


def test_every_registered_provider_has_exactly_one_immutable_spec():
    names = list_market_data_providers()
    specs = list_market_data_provider_specs()
    assert tuple(spec.provider_id for spec in specs) == names
    assert len({spec.provider_id for spec in specs}) == len(names)
    with pytest.raises(FrozenInstanceError):
        specs[0].max_history_bars = 1


@pytest.mark.parametrize(
    ("provider_id", "max_bars", "amount_in_bars", "intervals"),
    (
        ("eastmoney", 5000, False, (1, 5, 15, 30, 60)),
        ("sina", 1970, True, (1, 5, 15, 30, 60)),
        ("tencent", 800, False, (1, 5, 15, 30, 60)),
    ),
)
def test_provider_spec_matches_inspected_adapter_limits_and_fields(
    provider_id, max_bars, amount_in_bars, intervals,
):
    spec = get_market_data_provider_spec(provider_id)
    assert spec.max_history_bars == max_bars
    assert spec.amount_in_bars is amount_in_bars
    assert spec.minute_intervals == intervals
    assert spec.supports_daily_bars
    assert spec.canonical_volume_unit == "lot"
    assert spec.timestamp_timezone == "Asia/Shanghai"
    assert spec.bar_timestamp_semantics == "bar_end"


@pytest.mark.parametrize("provider_id", ("eastmoney", "sina", "tencent"))
def test_unverified_runtime_and_microstructure_capabilities_fail_closed(provider_id):
    spec = get_market_data_provider_spec(provider_id)
    assert spec.verification == "static_code"
    assert spec.live_availability == "not_runtime_verified"
    assert spec.completed_bar_status == "not_provided"
    assert {"l1", "l2", "trades", "order_events", "order_cancellations"}.isdisjoint(
        spec.data_granularities
    )
    assert {"l1", "l2", "trades", "order_events", "order_cancellations"}.issubset(
        spec.unsupported_granularities
    )


def test_unknown_provider_capability_is_rejected():
    with pytest.raises(ValueError, match="unknown market-data provider capability"):
        get_market_data_provider_spec("unknown")
