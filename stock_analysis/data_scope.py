# -*- coding: utf-8 -*-
"""可转债驱动的数据采集范围。

默认数据域只包含当前有效可转债关联的正股及其行业板块。
历史档案仍保留在 bond_profile，但不得自动扩张当前行情采集范围。
"""
from __future__ import annotations

from datetime import date
from typing import Any

from . import store


def effective_bond_stock_scope(as_of: date | None = None) -> dict[str, Any]:
    """返回当前有效可转债、去重正股及已知行业。

    有效口径：档案状态 active、未摘牌、尚未到期、已到上市日。
    stock_code 为空的转债保留在 bonds 中，但不会产生正股采集目标。
    不使用历史 delisted 档案扩张股票/板块同步范围。
    """
    as_of = as_of or date.today()
    day = as_of.isoformat()
    rows = store.connect().execute(
        """
        SELECT code, stock_code, industry
          FROM bond_profile
         WHERE lower(coalesce(status, 'active')) = 'active'
           AND (delist_date IS NULL OR trim(delist_date) = '')
           AND (listing_date IS NULL OR trim(listing_date) = '' OR date(listing_date) <= date(?))
           AND (expire_date IS NULL OR trim(expire_date) = '' OR date(expire_date) >= date(?))
         ORDER BY code
        """,
        (day, day),
    ).fetchall()
    bonds: list[str] = []
    stocks: set[str] = set()
    industries: dict[str, str] = {}
    unmapped_bonds: list[str] = []
    for code, stock_code, industry in rows:
        bond = str(code or "").zfill(6)
        stock_raw = str(stock_code or "").strip()
        if not bond:
            continue
        bonds.append(bond)
        if not stock_raw or stock_raw == "000000":
            unmapped_bonds.append(bond)
            continue
        stock = stock_raw.zfill(6)
        stocks.add(stock)
        value = str(industry or "").strip()
        if value and value != "未知":
            industries[stock] = value
    return {
        "as_of": day,
        "source": "bond_profile",
        "bond_codes": sorted(set(bonds)),
        "unmapped_bond_codes": sorted(set(unmapped_bonds)),
        "unmapped_bond_count": len(set(unmapped_bonds)),
        "stock_codes": sorted(stocks),
        "stock_industries": industries,
        "bond_count": len(set(bonds)),
        "stock_count": len(stocks),
    }


def effective_sector_scope(as_of: date | None = None) -> dict[str, Any]:
    """从有效可转债关联正股推导行业板块集合，不扫描全市场板块成分股。"""
    scope = effective_bond_stock_scope(as_of)
    sectors = sorted(set(scope["stock_industries"].values()))
    unmapped = sorted(set(scope["stock_codes"]) - set(scope["stock_industries"]))
    return {
        "as_of": scope["as_of"],
        "source": scope["source"],
        "bond_count": scope["bond_count"],
        "unmapped_bond_codes": scope["unmapped_bond_codes"],
        "unmapped_bond_count": scope["unmapped_bond_count"],
        "stock_count": scope["stock_count"],
        "mapped_stock_count": len(scope["stock_industries"]),
        "unmapped_stock_codes": unmapped,
        "unmapped_stock_count": len(unmapped),
        "sector_names": sectors,
        "sector_count": len(sectors),
    }
