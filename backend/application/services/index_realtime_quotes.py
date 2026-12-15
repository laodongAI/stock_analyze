"""Application service for live benchmark-index quotes.

The legacy bonds module remains a compatibility facade. Network access, provider
fallback and short-lived caching are injected so this service is deterministic
under tests and does not own persistence.
"""
from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any


class IndexRealtimeQuoteService:
    """Fetch the two benchmark indices with EastMoney -> Sina fallback."""

    def __init__(
        self,
        *,
        request_json: Callable[..., dict[str, Any]],
        hosts: Sequence[str],
        request_token: str,
        sina_quotes: Callable[[list[str]], dict[str, dict[str, Any]]],
        cache: Callable[[str, int, Callable[[], list[dict]]], list[dict]],
        logger: Any,
    ) -> None:
        self._request_json = request_json
        self._hosts = tuple(hosts)
        self._request_token = request_token
        self._sina_quotes = sina_quotes
        self._cache = cache
        self._logger = logger

    def fetch(self) -> list[dict]:
        """Return the legacy [{code,name,price,chg_pct}] quote shape."""
        def load() -> list[dict]:
            params = {
                "secids": "1.000001,0.399006",
                "fields": "f2,f3,f12,f14",
                "ut": self._request_token,
                "fltt": "2",
                "invt": "2",
            }
            try:
                payload = self._request_json(
                    "/api/qt/ulist.np/get", params,
                    hosts=self._hosts, timeout=10,
                )
                rows = (payload.get("data") or {}).get("diff") or []
                return [
                    {
                        "code": row["f12"],
                        "name": row["f14"],
                        "price": float(row["f2"]),
                        "chg_pct": float(row["f3"]),
                    }
                    for row in rows
                ]
            except Exception as exc:
                self._logger.info(
                    "指数实时报价 东财不可用，改用新浪：%s", exc,
                )
                quotes = self._sina_quotes(["sh000001", "sz399006"])
                return [
                    {
                        "code": symbol[2:],
                        "name": quote["name"],
                        "price": quote["price"],
                        "chg_pct": quote["chg_pct"],
                    }
                    for symbol, quote in quotes.items()
                ]

        return self._cache("indices_spot", 10, load)


__all__ = ["IndexRealtimeQuoteService"]
