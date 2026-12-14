"""EastMoney industry-board listing provider with stale-cache protection."""
from __future__ import annotations

import logging
import time
from collections.abc import Callable
from datetime import datetime
from typing import Any


class EastMoneyBoardMapProvider:
    def __init__(
        self,
        cache,
        fetch_json: Callable[..., dict[str, Any]],
        hosts: list[str] | tuple[str, ...],
        ut_list: str,
        logger: logging.Logger | None = None,
        now: Callable[[], datetime] | None = None,
        monotonic: Callable[[], float] = time.monotonic,
    ):
        self.cache = cache
        self.fetch_json = fetch_json
        self.hosts = hosts
        self.ut_list = ut_list
        self.logger = logger or logging.getLogger(__name__)
        self.now = now or datetime.now
        self.monotonic = monotonic
        self._fail_until = 0.0

    def _fetch_page(self, page: int, timeout: float) -> list[dict]:
        params = {
            "pn": str(page), "pz": "100", "po": "1", "np": "1",
            "ut": self.ut_list, "fltt": "2", "invt": "2",
            "fid": "f3", "fs": "m:90 t:2 f:!50", "fields": "f12,f14",
        }
        payload = self.fetch_json(
            "/api/qt/clist/get", params, hosts=self.hosts, timeout=timeout,
        )
        return (payload.get("data") or {}).get("diff") or []

    def get_map(self) -> dict[str, str]:
        stale = None
        try:
            payload = self.cache.load()
            if payload:
                codes = payload.get("codes")
                if payload.get("date") == self.now().strftime("%Y-%m-%d") and codes:
                    return codes
                stale = codes
        except Exception:
            stale = None

        now_mono = self.monotonic()
        if stale and now_mono < self._fail_until:
            return stale

        rows = []
        try:
            for page in range(1, 8):
                diff = self._fetch_page(page, 4.0 if stale else 15.0)
                if not diff:
                    break
                rows.extend(diff)
        except Exception as exc:
            if stale:
                self._fail_until = now_mono + 300.0
                self.logger.warning(
                    "板块映射刷新失败，回退磁盘缓存（%d 个）并冷却 300s：%s",
                    len(stale), exc,
                )
                return stale
            raise
        if not rows and stale:
            return stale
        codes = {row["f14"]: row["f12"] for row in rows}
        today = self.now().strftime("%Y-%m-%d")
        self.cache.save({
            "date": today, "names": list(codes), "codes": codes,
        })
        return codes


__all__ = ["EastMoneyBoardMapProvider"]
