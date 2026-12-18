"""Declarative V1 intraday contracts; parity is intentionally conservative."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

ValueType = Literal["number", "boolean", "category"]
BarState = Literal["completed", "forming", "phase_dependent"]
Parity = Literal["equivalent", "different", "not_proven", "v1_only"]


@dataclass(frozen=True, slots=True)
class NativeFeatureContract:
    feature_id: str
    semantic_version: str
    asset_scope: tuple[str, ...]
    input_timeframe: str
    output_timeframe: str
    value_type: ValueType
    unit: str
    formula: str
    window_semantics: str
    input_bar_state: BarState
    output_bar_state: BarState
    warmup_bars: int
    missing_policy: str
    required_metadata: tuple[str, ...]
    parity: Parity
    implementation_ref: str

    def __post_init__(self) -> None:
        if not self.feature_id or not self.semantic_version:
            raise ValueError("feature_contract_identity_required")
        if not self.asset_scope or any(
            asset not in {"bond", "stock", "index", "sector"} for asset in self.asset_scope
        ):
            raise ValueError(f"feature_contract_asset_scope_invalid:{self.feature_id}")
        if self.input_timeframe not in {"1m", "5m", "15m", "30m", "1d"}:
            raise ValueError(f"feature_contract_input_timeframe_invalid:{self.feature_id}")
        if self.output_timeframe not in {"1m", "5m", "15m", "30m", "1d"}:
            raise ValueError(f"feature_contract_output_timeframe_invalid:{self.feature_id}")
        if self.value_type not in {"number", "boolean", "category"}:
            raise ValueError(f"feature_contract_value_type_invalid:{self.feature_id}")
        if self.input_bar_state not in {"completed", "forming", "phase_dependent"}:
            raise ValueError(f"feature_contract_input_state_invalid:{self.feature_id}")
        if self.output_bar_state not in {"completed", "forming", "phase_dependent"}:
            raise ValueError(f"feature_contract_output_state_invalid:{self.feature_id}")
        if self.warmup_bars < 1:
            raise ValueError(f"feature_contract_warmup_invalid:{self.feature_id}")
        if self.parity not in {"equivalent", "different", "not_proven", "v1_only"}:
            raise ValueError(f"feature_contract_parity_invalid:{self.feature_id}")
        if not self.formula or not self.window_semantics or not self.implementation_ref:
            raise ValueError(f"feature_contract_semantics_missing:{self.feature_id}")


_BOND = ("bond",)
_META = ("source", "source_revision", "price_basis", "as_of", "bar_timestamp")


def _contract(
    feature_id: str, *, input_tf: str, output_tf: str = "15m",
    unit: str = "asset_price", formula: str, window: str,
    input_state: BarState = "completed", output_state: BarState = "completed",
    warmup: int = 1, missing: str = "invalid", parity: Parity = "not_proven",
    implementation: str = "native_price_features.aggregate_completed_15m_from_5m",
) -> NativeFeatureContract:
    return NativeFeatureContract(
        feature_id, "1.0.0", _BOND, input_tf, output_tf, "number", unit,
        formula, window, input_state, output_state, warmup, missing, _META,
        parity, implementation,
    )


# V1 bucket-end aggregation uses Asia/Shanghai time: timestamp - 1 second,
# floor to 15m, then +15m. The implementation emits when bucket_end <= as_of.
# It does not currently verify that all three expected 5m members exist.
_CONTRACTS = [
    _contract("v1.bond.15m.open", input_tf="5m", formula="first available 5m open",
              window="Chronological first observed member; missing members are not synthesized."),
    _contract("v1.bond.15m.high", input_tf="5m", formula="max(available 5m highs)",
              window="All observed members assigned to the 15m bucket."),
    _contract("v1.bond.15m.low", input_tf="5m", formula="min(available 5m lows)",
              window="All observed members assigned to the 15m bucket."),
    _contract("v1.bond.15m.close", input_tf="5m", formula="last available 5m close",
              window="Chronological last observed member; output timestamp is bucket end."),
    _contract("v1.bond.15m.volume", input_tf="5m", unit="source_volume",
              formula="sum(available 5m volume)", window="Observed members only; source unit inherited.",
              missing="unknown"),
    _contract("v1.bond.c15.ret", input_tf="15m", formula="close / open - 1",
              window="Current completed 15m bar; decimal ratio."),
    _contract("v1.bond.c15.mid", input_tf="15m", formula="(open + close) / 2",
              window="Current completed 15m bar."),
    _contract("v1.bond.c15.ma5", input_tf="15m", formula="mean(close[-5:])",
              window="Last five completed 15m closes including current.", warmup=5),
    _contract("v1.bond.c15.ma20", input_tf="15m", formula="mean(close[-20:])",
              window="Last twenty completed 15m closes including current.", warmup=20),
    _contract("v1.bond.c15.breakout_high", input_tf="15m",
              formula="max(high[-9:-1])",
              window="Prior eight completed 15m bars; current bar excluded.", warmup=9),
    _contract("v1.bond.c15.low_prev", input_tf="15m", formula="low[-2]",
              window="Immediately previous completed 15m bar.", warmup=2),
    _contract("v1.bond.c15.age", input_tf="15m", output_tf="5m", unit="minutes",
              formula="(decision_as_of - completed_15m_bucket_end) / 60 seconds",
              window="Age evaluated at the 5m decision time."),
]

# V1 forming KDJ uses /3 smoothing, not the V2 completed-bar EMA(span=5)
# FeatureSpec. PRE/POST include the observed partial 15m bucket; AT uses the
# just-completed bucket. No forming bucket is inserted into completed history.
for name, formula, output_state in (
    ("j15l", "J=3*K-2*D; K/D use V1 /3 recurrence", "phase_dependent"),
    ("k15l", "K=prev_K+(RSV-prev_K)/3", "phase_dependent"),
    ("d15l", "D=prev_D+(K-prev_D)/3", "phase_dependent"),
    ("c15.j", "completed J=3*K-2*D using V1 /3 recurrence", "completed"),
    ("c15.k", "completed K using V1 /3 recurrence", "completed"),
    ("c15.d", "completed D using V1 /3 recurrence", "completed"),
):
    _CONTRACTS.append(_contract(
        f"v1.bond.{name}", input_tf="5m", unit="indicator_points",
        formula=formula,
        window="RSV over current bucket plus prior eight completed 15m bars; PRE/POST use partial OHLC.",
        output_state=output_state, warmup=9, missing="unknown", parity="different",
        implementation="native_forming_kdj.derive_v1_forming_15m_kdj",
    ))

# Current volume is numerator only. Denominators use prior same-HHMM bars,
# falling back to the prior 20 bars; these are not V2 current-inclusive ratios.
for name, timeframe in (("vr5", "5m"), ("c15.vr", "15m")):
    _CONTRACTS.append(_contract(
        f"v1.bond.{name}", input_tf=timeframe, output_tf=timeframe,
        unit="dimensionless_ratio",
        formula="current_volume / median(prior_same_HHMM_volumes[-5:])",
        window="At least two prior same-slot observations; else prior-20 median when at least eight exist. Current volume is numerator only.",
        warmup=9, missing="unknown", parity="v1_only",
        implementation="native_price_features._v1_volume_ratios",
    ))

NATIVE_FEATURE_CONTRACTS: dict[str, NativeFeatureContract] = {
    item.feature_id: item for item in _CONTRACTS
}


def get_native_feature_contract(feature_id: str) -> NativeFeatureContract:
    try:
        return NATIVE_FEATURE_CONTRACTS[feature_id]
    except KeyError as exc:
        raise KeyError(f"native_feature_contract_not_found:{feature_id}") from exc


def native_feature_contract_manifest() -> tuple[NativeFeatureContract, ...]:
    return tuple(_CONTRACTS)


__all__ = [
    "NativeFeatureContract", "NATIVE_FEATURE_CONTRACTS",
    "get_native_feature_contract", "native_feature_contract_manifest",
]
