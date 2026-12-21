"""Infrastructure adapter that loads and aligns candidate bond/stock/index MTF data."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Mapping, Sequence

from backend.strategy_v2.application.cross_asset_alignment import CrossAssetAlignmentPolicy
from backend.strategy_v2.application.native_market_feature_provider import (
    NativeMarketFeatureProvider,
)
from backend.strategy_v2.infrastructure.v1_market_data_adapter import (
    V1SQLiteMarketDataAdapter,
)


class V1AlignedCandidateFeatureLoader:
    """Build strict bond/stock/index 5m/15m/30m/60m snapshots for one bond.

    The loader is intentionally stateless. The resulting aligned snapshot carries
    each source revision and timestamp; a caller must bind all results to one
    market_snapshot_id. No current-universe/profile fallback is performed here.
    """

    def __init__(
        self,
        market_data: V1SQLiteMarketDataAdapter,
        *,
        index_code: str,
        history_limit: int = 5000,
        policies: Mapping[str, CrossAssetAlignmentPolicy] | None = None,
    ) -> None:
        if not index_code or not str(index_code).strip():
            raise ValueError("candidate_index_code_required")
        self.index_code = str(index_code).strip()
        self.provider = NativeMarketFeatureProvider(
            market_data, history_limit=history_limit,
        )
        self.policies = dict(policies or {})

    def load_many(self, members: Sequence[Mapping[str, Any]], as_of: datetime):
        """Prefetch the whole universe's unique bond/stock/index histories in batches.

        Shared stocks and the benchmark index are queried once per timeframe,
        regardless of how many bonds map to them. The request cache is scoped by
        as_of, timeframe, source revision and history limit.
        """
        if as_of.tzinfo is None or as_of.utcoffset() is None:
            raise ValueError("candidate_feature_as_of_timezone_missing")
        market_data = self.provider.market_data
        prefetch = getattr(market_data, "prefetch_indicator_requests", None)
        if callable(prefetch):
            bonds = sorted({str(item.get("code") or "").strip() for item in members
                            if isinstance(item, Mapping) and str(item.get("code") or "").strip()})
            stocks = sorted({str(item.get("stock_code") or "").strip() for item in members
                             if isinstance(item, Mapping) and str(item.get("stock_code") or "").strip()})
            for asset, codes in (("bond", bonds), ("stock", stocks), ("index", [self.index_code])):
                if codes:
                    prefetch(asset=asset, codes=codes,
                             timeframes=("5m", "15m", "30m", "60m"),
                             as_of=as_of, limit=self.provider.history_limit)
        results: dict[str, Any] = {}
        for item in members:
            if not isinstance(item, Mapping):
                continue
            bond_code = str(item.get("code") or "").strip()
            if not bond_code or not str(item.get("stock_code") or "").strip():
                continue
            try:
                results[bond_code] = self(item, as_of)
            except Exception as exc:
                # Preserve per-bond failure evidence without discarding successful
                # shared-stock/index reads for the rest of the universe.
                results[bond_code] = exc
        return results

    def __call__(self, member: Mapping[str, Any], as_of: datetime):
        if as_of.tzinfo is None or as_of.utcoffset() is None:
            raise ValueError("candidate_feature_as_of_timezone_missing")
        bond_code = str(member.get("code") or "").strip()
        stock_code = str(member.get("stock_code") or "").strip()
        if not bond_code or not stock_code:
            raise ValueError("candidate_bond_or_asof_stock_mapping_missing")
        symbols = {
            "bond": bond_code,
            "stock": stock_code,
            "index": self.index_code,
        }
        return self.provider.build_multi_timeframe_aligned(
            symbols=symbols,
            as_of=as_of,
            timeframes=("5m", "15m", "30m", "60m"),
            policies=self.policies or None,
            anchor_asset="bond",
        )


__all__ = ["V1AlignedCandidateFeatureLoader"]
