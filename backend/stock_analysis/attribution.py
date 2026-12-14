# -*- coding: utf-8 -*-
"""每券联动归因档案：计算转债与正股 / 指数的同期相关系数，判断「这只券主要跟谁动」。

方法论来源：docs/交易方法论总纲.md 第一节 + 第七节待落地 #1。
实证基础：波动规律研究 Q1/Q3（research_8_questions.py 的 corr 计算）。

核心逻辑：
  1) 取转债 / 正股 / 指数（默认上证 000001）的日线收盘价序列
  2) 按交易日对齐 → 算日收益率 → 同期 Pearson 相关
  3) dominant = "stock"（跟正股动）| "index"（跟大盘动）| "both"（弱相关区）

缓存策略：日线每日只更新一次，TTL 30 分钟足够覆盖盘中；
  遇到新债缺历史或正股映射空值时返回 ok=false + 原因，前端跳过归因标签渲染。
"""
import numpy as np
import pandas as pd

from . import store
from .bonds import bond_stock_mapping, fetch_bond_daily, fetch_index_daily
from .data import fetch_stock_kline
from .log import get_logger

log = get_logger("attribution")

# 默认归因窗口（交易日）：60 天 ≈ 一个季度，足够稳定又不至于滞后太久
_DEFAULT_WINDOW = 60
# 最少样本：少于 40 根（约两个月）相关系数噪声太大，标记为样本不足
_MIN_SAMPLES = 40
# 指数代码默认上证（方法论实证）
_DEFAULT_INDEX = "000001"
# TTL：日线变化慢，30 分钟缓存够了，避免每次 quad 请求都跑三次日线对齐
_TTL_SECONDS = 1800
_TTL_FAIL_SECONDS = 300


def _compute_corr(a_ret: pd.Series, b_ret: pd.Series) -> float | None:
    """两个已对齐日收益率序列的 Pearson 相关系数，样本不足/方差为零时返回 None。"""
    if a_ret is None or b_ret is None:
        return None
    mask = a_ret.notna() & b_ret.notna()
    if mask.sum() < _MIN_SAMPLES:
        return None
    x = a_ret[mask].astype(float).to_numpy()
    y = b_ret[mask].astype(float).to_numpy()
    if x.std() == 0 or y.std() == 0:
        return None
    return round(float(np.corrcoef(x, y)[0, 1]), 4)


def compute_attribution(
    code: str,
    stock_code: str | None = None,
    index_code: str = _DEFAULT_INDEX,
    window: int = _DEFAULT_WINDOW,
) -> dict:
    """计算单只转债的联动归因档案。

    参数：
        code       转债代码（6 位）
        stock_code 正股代码；None 时内部查 bond_stock_mapping
        index_code 归因用指数，默认上证 000001
        window     日线回看窗口（交易日），默认 60

    返回 dict：
        ok            bool    成功与否（缺正股映射 / 样本不足 / 数据源失败 = false）
        corr_stock    float?  转债-正股日收益同期相关系数
        corr_index    float?  转债-指数日收益同期相关系数
        dominant      str?    "stock" / "index" / "both"（两者都 < 0.3 时标记 both 弱联动）
        n_days        int     对齐后的有效样本数
        as_of         str     最后对齐日期 (YYYY-MM-DD)
        reason        str?    ok=false 时的失败原因
    """
    # ---- 1) 正股代码兜底 ----
    if not stock_code:
        try:
            stock_code = bond_stock_mapping(code).get("stock_code")
        except Exception:
            log.warning("转债 %s 正股映射读取失败", code)
    if not stock_code:
        return {"ok": False, "corr_stock": None, "corr_index": None,
                "dominant": None, "n_days": 0, "as_of": None,
                "reason": "正股映射缺失"}

    # ---- 2) 取三端日线 close ----
    try:
        bond_df = fetch_bond_daily(code)
        index_df = fetch_index_daily(index_code)
        stock_df = fetch_stock_kline(stock_code, "daily")
    except Exception as exc:
        log.warning("归因数据抓取失败 bond=%s stock=%s idx=%s: %s",
                    code, stock_code, index_code, exc)
        return {"ok": False, "reason": f"数据抓取失败: {exc}"}

    for name, df in [("bond", bond_df), ("index", index_df), ("stock", stock_df)]:
        if df is None or df.empty:
            log.info("归因 %s=%s 日线为空", name, code)
            return {"ok": False, "reason": f"{name} 日线为空"}

    # ---- 3) 对齐到同一交易日索引（只保留三者都有数据的日期）----
    def _trim(df: pd.DataFrame) -> pd.Series:
        """只取 [date, close]、按 date 排序、截断到最近 window 根。"""
        out = df[["date", "close"]].copy()
        out["date"] = pd.to_datetime(out["date"]).dt.normalize()
        out = out.sort_values("date").dropna(subset=["close"])
        return out.tail(window).set_index("date")["close"].astype(float)

    bond = _trim(bond_df).rename("bond")
    index = _trim(index_df).rename("index")
    stock = _trim(stock_df).rename("stock")

    # 三端内连接（这一步筛掉任何一端缺数据的交易日）
    merged = pd.concat([bond, index, stock], axis=1, join="inner").dropna()
    if len(merged) < _MIN_SAMPLES:
        return {"ok": False, "corr_stock": None, "corr_index": None,
                "dominant": None, "n_days": len(merged), "as_of": None,
                "reason": f"对齐样本不足 {_MIN_SAMPLES} 天（实 {len(merged)}）"}

    # ---- 4) 日收益率（pct_change 默认除以昨天收盘价，口径正确）----
    merged["bond_ret"] = merged["bond"].pct_change()
    merged["stock_ret"] = merged["stock"].pct_change()
    merged["index_ret"] = merged["index"].pct_change()
    merged = merged.iloc[1:]  # pct_change 第一行 NaN 丢掉

    corr_stock = _compute_corr(merged["bond_ret"], merged["stock_ret"])
    corr_index = _compute_corr(merged["bond_ret"], merged["index_ret"])

    # ---- 5) dominant 判定 ----
    dominant = None
    if corr_stock is not None and corr_index is not None:
        if corr_stock >= 0.3 and corr_stock > corr_index + 0.05:
            dominant = "stock"
        elif corr_index >= 0.3 and corr_index > corr_stock + 0.05:
            dominant = "index"
        else:
            dominant = "both"  # 两者都弱或差不多 → 归入弱联动

    return {
        "ok": True,
        "corr_stock": corr_stock,
        "corr_index": corr_index,
        "dominant": dominant,
        "n_days": len(merged),
        "as_of": merged.index.max().strftime("%Y-%m-%d"),
        "reason": None,
    }


def compute_attribution_cached(
    code: str,
    stock_code: str | None = None,
    index_code: str = _DEFAULT_INDEX,
    window: int = _DEFAULT_WINDOW,
) -> dict:
    """带 TTL 缓存的归因计算入口。成功结果缓存 30 分钟（盘中每券最多算一次）；
    失败结果（数据源瞬断）只缓存 5 分钟——既避免每次请求都重试网络十几秒，
    又能在数据源恢复后快速自愈。"""
    key = f"attribution_{code}"
    cached = store.ttl_get(key)
    if cached is not None:
        return cached
    result = compute_attribution(code, stock_code=stock_code,
                                 index_code=index_code, window=window)
    # store 没有 ttl_set（曾 AttributeError 导致归因缓存永远写不进、每请求重试 14s），
    # 用 read-through 的 ttl() 回写：fn 直接返回已算好的结果
    ttl_secs = _TTL_SECONDS if result.get("ok") else _TTL_FAIL_SECONDS
    store.ttl(key, ttl_secs, lambda: result)
    return result
