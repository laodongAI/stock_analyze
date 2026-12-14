# -*- coding: utf-8 -*-
"""策略集数据接入。

- 回放：只读本地沉淀（minute_bar），不触发任何网络请求；
- 实时模拟：LiveMarket 走项目统一的累计取数入口（带 TTL 缓存，盘中自动补缺）。

成交量口径元数据缺失的Bar不能用于模拟成交（沿用 paper_execution 的可信口径闸门）。
"""
from __future__ import annotations

from typing import Any, Callable

import numpy as np
import pandas as pd

from . import store
from .strategy_set_engine import CodeData
from .strategy_set_rules import BAR_MINUTES, INDEX_CODE, build_decision_frame

_META_COLS = ("volume_source", "volume_unit", "volume_mode", "volume_period")


def window_days(count: int = 30, asset: str = "bond") -> list[str]:
    """本地沉淀中最近 count 个有数据的交易日（升序，YYYY-MM-DD）。"""
    rows = store.connect().execute(
        "SELECT DISTINCT substr(dt,1,10) AS d FROM minute_bar WHERE asset=? AND period=? "
        "ORDER BY 1 DESC LIMIT ?", (asset, str(BAR_MINUTES), int(count))).fetchall()
    return sorted(r[0] for r in rows)


def _in_window(frame: pd.DataFrame, days: list[str]) -> pd.DataFrame:
    if frame is None or len(frame) == 0 or not days:
        return pd.DataFrame(columns=["datetime", "open", "high", "low", "close", "volume"])
    stamps = pd.to_datetime(frame["datetime"], errors="coerce")
    return frame[(stamps >= pd.Timestamp(days[0])) & (stamps < pd.Timestamp(days[-1]) + pd.Timedelta(days=1))]


def local_universe(days: list[str], *, max_codes: int = 60, min_days: int = 5,
                   active_only: bool = True) -> list[dict[str, Any]]:
    """窗口内有5分钟沉淀的转债，按成交额排序；附在市状态、正股代码、可信用量占比。"""
    if not days:
        return []
    start, end = days[0], days[-1] + " 23:59:59"
    conn = store.connect()
    rows = conn.execute(
        """SELECT b.code, COUNT(DISTINCT substr(b.dt,1,10)), SUM(b.close*b.volume), COUNT(*),
                  SUM(CASE WHEN b.volume_source IS NULL OR b.volume_source='' THEN 1 ELSE 0 END)
           FROM minute_bar b
           WHERE b.asset='bond' AND b.period=? AND b.dt>=? AND b.dt<=?
           GROUP BY b.code""", (str(BAR_MINUTES), start, end)).fetchall()
    profiles = {r[0]: r for r in conn.execute(
        "SELECT code,name,status,stock_code,listing_date FROM bond_profile")}
    out = []
    for code, n_days, amount, bars, untrusted in rows:
        profile = profiles.get(code)
        status = profile[2] if profile else None
        if active_only and status != "active":
            continue
        if int(n_days) < int(min_days):
            continue
        out.append({"code": str(code), "name": profile[1] if profile else "",
                    "status": status, "stock_code": profile[3] if profile else None,
                    "listing_date": profile[4] if profile else None, "days": int(n_days),
                    "amount": float(amount or 0), "bars": int(bars),
                    "untrusted_bars": int(untrusted or 0)})
    out.sort(key=lambda item: -item["amount"])
    return out[:max(1, int(max_codes))]


def _trusted_meta(frame: pd.DataFrame) -> dict[str, str] | None:
    """取第一行带完整成交量口径元数据的记录。"""
    if frame is None or len(frame) == 0 or not set(_META_COLS).issubset(frame.columns):
        return None
    filled = frame.dropna(subset=list(_META_COLS))
    if filled.empty:
        return None
    row = filled.iloc[0]
    return {c: str(row[c]) for c in _META_COLS}


def make_code_data(code: str, bond_5m: pd.DataFrame, stock_5m: pd.DataFrame | None,
                   index_5m: pd.DataFrame | None, *, name: str = "", listing_date: str | None = None,
                   status: str | None = None, stock_code: str | None = None) -> CodeData | None:
    frame = build_decision_frame(bond_5m, stock_5m, index_5m)
    if frame.empty:
        return None
    return CodeData(code=str(code), frame=frame, listing_date=listing_date, status=status, name=name,
                    stock_code=stock_code, volume_meta=_trusted_meta(bond_5m))


def build_dataset(days: list[str] | None = None, *, max_codes: int = 60, codes: list[str] | None = None,
                  min_days: int = 5, progress: Callable[[int, int, str], None] | None = None
                  ) -> tuple[dict[str, CodeData], dict[str, Any]]:
    """回放数据集：窗口内全部特征只来自本地沉淀。返回 (code -> CodeData, 数据说明)。"""
    days = days or window_days(30)
    universe = local_universe(days, max_codes=10 ** 6, min_days=min_days)
    if codes:
        wanted = {str(c) for c in codes}
        universe = [item for item in universe if item["code"] in wanted]
    universe = universe[:max(1, int(max_codes))]
    index_5m = _in_window(store.load_minute("index", INDEX_CODE, str(BAR_MINUTES)), days)
    dataset: dict[str, CodeData] = {}
    skipped: list[dict[str, str]] = []
    total = len(universe)
    for n, item in enumerate(universe):
        code = item["code"]
        try:
            bond_5m = _in_window(store.load_minute("bond", code, str(BAR_MINUTES)), days)
            stock_5m = (_in_window(store.load_minute("stock", item["stock_code"], str(BAR_MINUTES)), days)
                        if item["stock_code"] else None)
            data = make_code_data(code, bond_5m, stock_5m, index_5m, name=item["name"],
                                  listing_date=item["listing_date"], status=item["status"],
                                  stock_code=item["stock_code"])
        except Exception as exc:  # 单券数据异常不影响其它券
            skipped.append({"code": code, "reason": str(exc)[:200]})
            continue
        if data is None:
            skipped.append({"code": code, "reason": "5分钟Bar不足，无法构建决策帧"})
            continue
        if stock_5m is None or len(stock_5m) < 30:
            data.frame.attrs["stock_available"] = False
        dataset[code] = data
        if progress and (n % 10 == 0 or n == total - 1):
            progress(n + 1, total, code)
    with_stock = sum(1 for d in dataset.values() if d.frame.attrs.get("stock_available", True))
    info = {"days": days, "start": days[0] if days else None, "end": days[-1] if days else None,
            "universe": len(universe), "loaded": len(dataset), "with_stock": with_stock,
            "skipped": skipped,
            "untrusted_bars": sum(item["untrusted_bars"] for item in universe if item["code"] in dataset),
            "bars": sum(item["bars"] for item in universe if item["code"] in dataset)}
    return dataset, info


def _code_text(value: Any) -> str:
    """比价表 code 列可能是 int64、float64（列内有 NaN 时被提升为浮点）或文本，统一成6位数字文本。"""
    if isinstance(value, (np.integer, int)):
        return str(int(value)).zfill(6)
    if isinstance(value, (np.floating, float)):
        return str(int(value)).zfill(6) if np.isfinite(value) else ""
    text = str(value).strip()
    return text.zfill(6) if text.isdigit() else text


class LiveMarket:
    """实时模拟的行情来源（可替换：测试用合成数据）。"""

    def index_5m(self) -> pd.DataFrame:
        from . import bonds
        return bonds.fetch_index_kline(INDEX_CODE, str(BAR_MINUTES))

    def bond_5m(self, code: str) -> pd.DataFrame:
        from . import bonds
        return bonds.fetch_bond_kline(str(code), str(BAR_MINUTES))

    def bond_1m(self, code: str) -> pd.DataFrame:
        from . import bonds
        return bonds.fetch_bond_kline(str(code), "1")

    def stock_5m(self, stock_code: str) -> pd.DataFrame:
        from .data import fetch_stock_kline
        return fetch_stock_kline(str(stock_code), str(BAR_MINUTES))

    def candidates(self, limit: int = 40, min_days: int = 3) -> list[dict[str, Any]]:
        """当日候选池：全市场比价表按成交额排序优先，本地沉淀成交额兜底。"""
        from . import bonds
        days = window_days(30)
        rows = local_universe(days, max_codes=10 ** 6, min_days=min_days)
        spot_amount: dict[str, float] = {}
        try:
            spot = bonds.fetch_comparison()
            if spot is not None and len(spot) and {"code", "amount"}.issubset(spot.columns):
                spot_amount = {_code_text(r["code"]): float(r["amount"]) for _, r in spot.iterrows()
                               if pd.notna(r["amount"]) and pd.notna(r["code"])}
        except Exception:
            spot_amount = {}
        for item in rows:
            item["live_amount"] = spot_amount.get(item["code"], item["amount"])
        rows.sort(key=lambda item: -item["live_amount"])
        return rows[:max(1, int(limit))]

    def profile(self, code: str) -> dict[str, Any] | None:
        row = store.connect().execute(
            "SELECT code,name,status,stock_code,listing_date FROM bond_profile WHERE code=?",
            (str(code),)).fetchone()
        if not row:
            return None
        return {"code": row[0], "name": row[1], "status": row[2], "stock_code": row[3],
                "listing_date": row[4]}
