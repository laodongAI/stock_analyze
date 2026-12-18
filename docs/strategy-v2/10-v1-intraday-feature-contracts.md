# V1 intraday native feature contracts

Date: 2026-12-18

This document records V1 intraday feature semantics that must remain distinct
from generic V2 indicator FeatureSpecs. The accompanying registry is descriptive
metadata; it does not prove V1/V2 parity.

## Completed 15-minute aggregation

The current aggregate_completed_15m_from_5m implementation uses Asia/Shanghai
time and the V1 bucket-end convention:

1. Treat each 5m bar timestamp as its interval end.
2. Subtract one second, floor to a 15-minute boundary, then add 15 minutes.
3. Include buckets whose calculated end is no later than as_of.
4. Aggregate observed members using first open, maximum high, minimum low,
   last close and summed volume.

**Known validation gap:** the implementation filters forming/future bars and
checks ordering, but does not require exactly three 5m members per 15m bucket
or verify the expected timestamp sequence. A bucket may therefore be labelled
completed even if one or more source bars are absent. The contract remains
not_proven. Before changing this behavior, compare the exact V1 aggregator and
decide whether missing source bars should reject the bucket or make it unknown.

## V1 completed 15m price structure

- c15_ret = close / open - 1; current completed 15m bar.
- c15_mid = (open + close) / 2; current completed 15m bar.
- c15_ma5 / c15_ma20 = trailing completed 15m closes including current.
- c15_breakout_high = max(high[-9:-1]); prior eight bars, current excluded.
- c15_low_prev = low[-2]; immediately previous completed bar.
- c15_age = minutes from bucket end to 5m decision as_of.

Breakout high and previous low are not interchangeable with rolling windows
that include the current bar.

## Forming 15m KDJ

V1 forming KDJ is evaluated at each completed 5m decision point:

- AT: the current 15m bucket has just completed; calculate from completed history.
- PRE / POST: use prior completed 15m KDJ state plus the observed partial current
  15m bucket OHLC.
- RSV uses the current bucket and prior eight completed 15m bars.
- V1 smoothing is K = prev_K + (RSV - prev_K) / 3,
  D = prev_D + (K - prev_D) / 3, and J = 3*K - 2*D.
- The forming bucket is never inserted into completed-history state.

This recurrence differs from V2's standard completed-bar KDJ FeatureSpec
(EMA span 5, adjust=False). j15l/k15l/d15l and c15_j/c15_k/c15_d must not be
aliased to generic V2 kdj_j/k/d until a separately versioned migration proves
the intended semantics.

## Same-clock-slot volume ratios

V1 vr5 and c15_vr use current volume only as numerator. Their denominator uses
prior same-HHMM observations (up to five, median; minimum two), falling back to
the median of the prior 20 bars when at least eight are available. Untrusted
volume yields unknown. This differs from V2 volume_ratio's current-inclusive
rolling mean.

## Registry and verification boundary

- backend/strategy_v2/application/native_feature_contracts.py contains immutable
  descriptors for the above feature families.
- tests/strategy_v2/test_native_feature_contracts.py covers registry identity,
  state distinctions, and denominator semantics.
- Registry metadata is not a substitute for formula Golden Vectors or V1
  same-input replay. Parity remains conservative until those comparisons run.
