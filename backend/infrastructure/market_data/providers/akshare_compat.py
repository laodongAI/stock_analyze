"""Compatibility patches for version-sensitive AkShare private code maps."""
from __future__ import annotations

import logging


def patch_code_id_map(logger: logging.Logger) -> None:
    """Patch AkShare's private A-share market map lazily and fail soft on upgrades."""
    try:
        import akshare.stock_feature.stock_hist_em as em
        em.code_id_map_em = lambda: _CodeIdMap()
        import akshare.stock.stock_ask_bid_em as ab
        ab.__dict__["__code_id_map_em"] = lambda: _CodeIdMap()
        import akshare.stock.stock_info_em as info
        info.code_id_map_em = lambda: _CodeIdMap()
        logger.debug("akshare code_id_map 补丁已生效")
    except Exception as exc:
        logger.warning(
            "akshare code_id_map 补丁失败（版本不匹配时个股名称可能缺失，功能不受影响）：%s",
            exc,
        )


class _CodeIdMap(dict):
    """Infer market IDs for symbols omitted by AkShare's truncated code list."""

    def __missing__(self, symbol):
        return 1 if str(symbol).startswith(("6", "9", "5")) else 0


__all__ = ["patch_code_id_map"]
