"""Application service for convertible-bond realtime snapshots and comparison fallback."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pandas as pd


class BondRealtimeQuoteService:
    """Own realtime quote orchestration while adapters/storage remain injected."""

    def __init__(
        self,
        *,
        is_trading_time: Callable[[], bool],
        local_comparison: Callable[[], pd.DataFrame],
        spot_source: Callable[[], pd.DataFrame],
        spot_from_comparison: Callable[[pd.DataFrame], pd.DataFrame],
        comparison_fetcher: Callable[[], pd.DataFrame],
        ttl: Callable[..., Any],
        spot_history: Any,
        wall_time: Callable[[], float],
        monotonic: Callable[[], float],
        logger: Any,
        sina_comparison: Callable[[], pd.DataFrame],
        tencent_comparison: Callable[[], pd.DataFrame],
        last_good_comparison: Callable[[], tuple[pd.DataFrame | None, float]],
        freshen_local: Callable[[pd.DataFrame], pd.DataFrame],
        source_unavailable_error: type[BaseException],
        spot_ttl: int = 15,
        comparison_ttl: int = 60,
        stale_comparison_max_seconds: float = 600.0,
    ) -> None:
        self._is_trading_time = is_trading_time
        self._local_comparison = local_comparison
        self._spot_source = spot_source
        self._spot_from_comparison = spot_from_comparison
        self._comparison_fetcher = comparison_fetcher
        self._ttl = ttl
        self._spot_history = spot_history
        self._wall_time = wall_time
        self._monotonic = monotonic
        self._logger = logger
        self._sina_comparison = sina_comparison
        self._tencent_comparison = tencent_comparison
        self._last_good_comparison = last_good_comparison
        self._freshen_local = freshen_local
        self._source_unavailable_error = source_unavailable_error
        self._spot_ttl = spot_ttl
        self._comparison_ttl = comparison_ttl
        self._stale_comparison_max_seconds = stale_comparison_max_seconds

    @staticmethod
    def _spot_from_comparison(comp: pd.DataFrame) -> pd.DataFrame:
        """Default legacy conversion retained as a public compatibility seam."""
        frame = comp.rename(columns={"price": "trade", "chg_pct": "changepercent"})
        frame = frame[frame["trade"] > 0][
            ["code", "name", "trade", "changepercent", "open", "high",
             "low", "volume", "amount"]
        ].copy()
        return frame.sort_values("amount", ascending=False).reset_index(drop=True)

    def _convert_spot_from_comparison(self, comp: pd.DataFrame) -> pd.DataFrame:
        """Use the injected legacy adapter so monkeypatch seams remain effective."""
        return self._spot_from_comparison(comp)

    def fetch_bond_spot(self) -> pd.DataFrame:
        """Fetch the legacy spot shape, retaining off-hours and thin-result fallback."""
        def fetch() -> pd.DataFrame:
            if not self._is_trading_time():
                local = self._local_comparison()
                if not local.empty:
                    return self._convert_spot_from_comparison(local)
            try:
                frame = self._spot_source()
            except Exception as exc:
                self._logger.warning(
                    "实时快照抓取失败，回退比价表口径：%s", exc,
                )
                frame = pd.DataFrame()
            if len(frame) < 50:
                frame = self._convert_spot_from_comparison(self._comparison_fetcher())
            else:
                frame = frame.sort_values("amount", ascending=False).reset_index(drop=True)
            # Legacy Sina/AKShare spot frames expose symbol (e.g. sh113xxx),
            # while comparison-derived frames expose code. Normalize only the
            # history key; preserve the public DataFrame columns unchanged.
            if "code" in frame.columns:
                codes = frame["code"].astype(str)
            elif "symbol" in frame.columns:
                codes = frame["symbol"].astype(str).str.replace(r"^(?:sh|sz)", "", regex=True)
            else:
                raise KeyError("bond spot frame must contain code or symbol")
            price_column = "trade" if "trade" in frame.columns else "price"
            if price_column not in frame.columns:
                raise KeyError("bond spot frame must contain trade or price")
            self._spot_history.append((
                self._wall_time(),
                dict(zip(codes, pd.to_numeric(frame[price_column], errors="coerce"), strict=False)),
            ))
            return frame

        return self._ttl("bond_spot", self._spot_ttl, fetch)

    def _fetch_with_fallback(
        self, primary_fetcher: Callable[[], pd.DataFrame],
    ) -> pd.DataFrame:
        try:
            return primary_fetcher()
        except Exception as exc:
            emit = (
                self._logger.info
                if isinstance(exc, self._source_unavailable_error)
                else self._logger.warning
            )
            try:
                rebuilt = self._sina_comparison()
            except Exception as sina_exc:
                emit("比价表抓取失败（%s），新浪重建也失败：%s", str(exc)[:120], sina_exc)
                try:
                    rebuilt = self._tencent_comparison()
                except Exception as tx_exc:
                    emit("新浪、腾讯重建均失败（%s），回退本地副本", str(tx_exc)[:120])
                else:
                    self._logger.info(
                        "东财与新浪比价表均不可用，已用腾讯重建 %d 行", len(rebuilt),
                    )
                    return rebuilt
            else:
                self._logger.info(
                    "东财比价表不可用（%s），已用新浪重建 %d 行",
                    str(exc)[:80], len(rebuilt),
                )
                return rebuilt

            last_good, last_good_at = self._last_good_comparison()
            now = self._monotonic()
            if (
                last_good is not None
                and now - last_good_at < self._stale_comparison_max_seconds
            ):
                emit(
                    "比价表抓取失败，回退 %.0f 分钟前的成功副本：%s",
                    (now - last_good_at) / 60, exc,
                )
                return last_good
            local = self._freshen_local(self._local_comparison())
            if not local.empty:
                emit("比价表抓取失败且无进程内副本，回退本地快照：%s", exc)
                return local
            raise

    def fetch_comparison(
        self, primary_fetcher: Callable[[], pd.DataFrame], *, force: bool = False,
    ) -> pd.DataFrame:
        """Apply the existing 60-second TTL around the full degradation chain."""
        return self._ttl(
            "bond_comparison", self._comparison_ttl,
            lambda: self._fetch_with_fallback(primary_fetcher),
            force=force,
        )


__all__ = ["BondRealtimeQuoteService"]
