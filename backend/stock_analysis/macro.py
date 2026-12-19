# -*- coding: utf-8 -*-
"""宏观模型层：先定「能不能做、做多少」，再交给微观策略决定「什么时候做」。

经济学逻辑（与三份研究文档一致）：
  1. 转债由正股主导，正股由大盘主导 → 宏观市况是微观交易的「贝塔闸门」；
  2. 波动率有均值回复特征：波动高位时尾部风险变大（T0 研究里逆势拉升最差 -9.9%），
     此时应降低仓位而不是提高交易频率；
  3. 选券是横截面问题（估值/债底/信用/流动性/强赎风险），交易是时序问题，
     两者必须分开建模，否则会把「便宜」误当成「马上会涨」。

本模块提供三件事：
  - macro_snapshot()：当前宏观状态（趋势、波动分位/高低点、宽度、建议仓位）；
  - macro_history()：逐日宏观状态序列（严格只用当日及之前数据，供回测过滤，无未来函数）；
  - select_bonds()：宏观加权的多因子选券模型（估值/安全/流动性/动量/规模/强赎）。
"""
from dataclasses import asdict, dataclass

import numpy as np
import pandas as pd

from .bonds import fetch_comparison, fetch_index_daily
from .log import get_logger
from .terms import terms_map

# 模块日志器：info 记录宏观结论，debug 记录逐项因子
log = get_logger("macro")

# 宏观判断用到的两个指数：上证综指（大盘）与创业板指（风险偏好）
INDEX_CODES = ("000001", "399006")

# 信用评级 → 安全分（0~1）：评级越低，债底保护越不可信
RATING_SCORE = {"AAA": 1.0, "AA+": 0.88, "AA": 0.74, "AA-": 0.58, "A+": 0.4, "A": 0.3}


@dataclass(frozen=True)
class MacroSnapshot:
    """宏观状态快照（前端展示 + 微观策略过滤的统一结构）。

    属性:
        as_of: 数据日期（最后一个交易日）。
        trend: 市况标签：risk_on（进攻）/ neutral（中性）/ risk_off（防守）。
        trend_score: 趋势分 0~4（两个指数各自「站上 MA20」「站上 MA60」累加）。
        vol_pct: 当前 20 日已实现波动率在近一年的分位（0~100）。
        vol_zone: 波动区间标签：高波动/中性/低波动。
        vol_high: 波动高位阈值（年化 %，近一年 80 分位）。
        vol_low: 波动低位阈值（年化 %，近一年 20 分位）。
        index_close: 上证收盘价。
        price_high: 上证 20 日压力位（宏观波动高点参考）。
        price_low: 上证 20 日支撑位（宏观波动低点参考）。
        breadth: 全市场转债上涨家数占比（0~1）。
        median_premium: 全市场转股溢价率中位数（%）。
        position_mult: 建议仓位系数（0.25~1.0），微观交易按此缩放。
        notes: 中文结论清单（前端直接展示）。
    """
    as_of: str
    trend: str
    trend_score: int
    vol_pct: float
    vol_zone: str
    vol_high: float
    vol_low: float
    index_close: float
    price_high: float
    price_low: float
    breadth: float
    median_premium: float
    position_mult: float
    notes: list

    def to_dict(self) -> dict:
        """转成 JSON 友好字典（dataclass → dict）。"""
        return asdict(self)


def _rating_score(rating) -> float:
    """信用评级 → 安全分（0~1）；未知/缺失评级返回 NaN，由覆盖率明确披露。

    东财评级字段常带交易所后缀（如 "AAsti"、"AAAsti"、"AA+"），这里按最长前缀匹配，
    避免 "AAsti" 被当成未知评级而丢掉信用因子。
    """
    text = str(rating or "").strip().upper()
    if not text:
        return float("nan")
    for grade in sorted(RATING_SCORE, key=len, reverse=True):
        if text.startswith(grade):
            return RATING_SCORE[grade]
    return float("nan")


def _index_features(code: str) -> dict:
    """计算单个指数的趋势与波动特征（只用历史数据，天然无未来函数）。

    参数:
        code: 指数代码（000001 / 399006）。
    返回:
        含 close/ma20/ma60/ret20/vol20/vol_pct/price_high/price_low 的字典；
        数据不足 70 根时返回空字典（调用方降级）。
    """
    df = fetch_index_daily(code)
    if df is None or len(df) < 70:
        log.warning("宏观模型：指数 %s 日线不足（%s 根），本次跳过",
                    code, 0 if df is None else len(df))
        return {}
    close = df["close"].astype(float)
    ma20 = close.rolling(20).mean()
    ma60 = close.rolling(60).mean()
    # 20 日已实现波动率（年化 %）：日收益标准差 × sqrt(252)
    vol20 = close.pct_change().rolling(20).std() * np.sqrt(252) * 100
    # 波动分位：当前波动率在最近 250 个交易日中的位置（0~100）
    vol_pct = float((vol20.iloc[-1] >= vol20.tail(250)).mean() * 100) if len(vol20) else 50.0
    return {
        "close": float(close.iloc[-1]),
        "ma20": float(ma20.iloc[-1]) if np.isfinite(ma20.iloc[-1]) else float(close.iloc[-1]),
        "ma60": float(ma60.iloc[-1]) if np.isfinite(ma60.iloc[-1]) else float(close.iloc[-1]),
        "ret20": float(close.iloc[-1] / close.iloc[-21] - 1) if len(close) > 21 else 0.0,
        "vol20": float(vol20.iloc[-1]) if np.isfinite(vol20.iloc[-1]) else 20.0,
        "vol_pct": vol_pct,
        "vol_high": float(vol20.tail(250).quantile(0.8)),
        "vol_low": float(vol20.tail(250).quantile(0.2)),
        "price_high": float(df["high"].tail(20).max()),
        "price_low": float(df["low"].tail(20).min()),
        "date": df["date"].iloc[-1],
    }


def _breadth_and_premium() -> tuple[float, float]:
    """全市场温度：转债上涨家数占比 + 转股溢价率中位数。

    返回:
        (breadth, median_premium)；数据缺失时返回 (0.5, 0.0) 表示中性。
    """
    try:
        comp = fetch_comparison()
    except Exception as exc:
        log.warning("宏观模型：比价表获取失败，市场宽度按中性处理：%s", exc)
        return 0.5, 0.0
    if comp is None or comp.empty:
        return 0.5, 0.0
    chg = pd.to_numeric(comp.get("chg_pct"), errors="coerce")
    premium = pd.to_numeric(comp.get("premium"), errors="coerce")
    breadth = float((chg > 0).mean()) if chg.notna().any() else 0.5
    median_premium = float(premium.median()) if premium.notna().any() else 0.0
    return breadth, median_premium


def _position_mult(trend: str, vol_pct: float) -> float:
    """把「趋势 + 波动」映射成建议仓位系数（不借钱、不加杠杆，上限 1.0）。

    参数:
        trend: risk_on / neutral / risk_off。
        vol_pct: 波动分位 0~100。
    返回:
        仓位系数（0.25 / 0.4 / 0.6 / 1.0）。
    """
    if trend == "risk_off":
        return 0.25
    if vol_pct >= 90:
        return 0.4          # 波动极端高位：即使趋势好也只做小仓
    if trend == "neutral":
        return 0.6
    if vol_pct >= 80:
        return 0.6          # 趋势好但波动偏高：减半
    return 1.0


def macro_snapshot() -> dict:
    """当前宏观状态快照（趋势/波动高低点/宽度/溢价/建议仓位）。

    返回:
        MacroSnapshot 的字典形式；指数数据不足时给出可读的降级说明。
    """
    feats = {code: _index_features(code) for code in INDEX_CODES}
    valid = {k: v for k, v in feats.items() if v}
    if not valid:
        return {"error": "指数日线数据不足，无法生成宏观状态", "as_of": None,
                "trend": "unknown", "notes": ["请先同步指数日线数据"]}
    # 趋势分：每个指数「站上 MA20」「站上 MA60」各 1 分，合计 0~4。
    # 只有部分指数可用时按比例折算到 4 分制，保证阈值语义不受数据缺失影响
    raw_score = 0
    for f in valid.values():
        raw_score += int(f["close"] > f["ma20"]) + int(f["close"] > f["ma60"])
    trend_score = int(round(raw_score / (2 * len(valid)) * 4))
    if trend_score >= 3:
        trend = "risk_on"
    elif trend_score <= 1:
        trend = "risk_off"
    else:
        trend = "neutral"
    # 波动取两个指数的较高分位（更保守：任一指数进入高波动就降仓）
    vol_pct = max(f["vol_pct"] for f in valid.values())
    vol_high = max(f["vol_high"] for f in valid.values())
    vol_low = min(f["vol_low"] for f in valid.values())
    vol_zone = "高波动" if vol_pct >= 80 else ("低波动" if vol_pct <= 20 else "中性")
    breadth, median_premium = _breadth_and_premium()
    main = valid.get("000001") or next(iter(valid.values()))
    mult = _position_mult(trend, vol_pct)
    notes = []
    notes.append("趋势：" + {"risk_on": "双指数站上均线，贝塔环境偏多",
                             "neutral": "指数均线交织，方向不明",
                             "risk_off": "指数跌破均线，贝塔环境偏空"}[trend] +
                 f"（趋势分 {trend_score}/4）")
    notes.append(f"波动：当前处于近一年 {vol_pct:.0f}% 分位（{vol_zone}），"
                 f"高位阈值 {vol_high:.1f}%、低位阈值 {vol_low:.1f}%")
    if vol_zone == "高波动":
        notes.append("微观含义：波动高位不做追涨，只做低吸且仓位减半，止损收紧")
    elif vol_zone == "低波动":
        notes.append("微观含义：波动低位适合区间低吸，突破需放量确认才可信")
    notes.append(f"市场宽度：上涨 {breadth * 100:.0f}%，溢价率中位 {median_premium:.1f}%")
    notes.append(f"建议仓位系数 {mult:.2f}（微观模型按此缩放，禁止加杠杆）")
    snap = MacroSnapshot(
        as_of=str(main["date"])[:10], trend=trend, trend_score=trend_score,
        vol_pct=round(vol_pct, 1), vol_zone=vol_zone,
        vol_high=round(vol_high, 1), vol_low=round(vol_low, 1),
        index_close=round(main["close"], 2),
        price_high=round(main["price_high"], 2), price_low=round(main["price_low"], 2),
        breadth=round(breadth, 3), median_premium=round(median_premium, 2),
        position_mult=mult, notes=notes)
    log.info("宏观状态：趋势=%s(%d/4) 波动=%.0f%%(%s) 宽度=%.0f%% 仓位系数=%.2f",
             trend, trend_score, vol_pct, vol_zone, breadth * 100, mult)
    return snap.to_dict()


def macro_history() -> pd.DataFrame:
    """逐日宏观状态序列（回测过滤用，严格因果：第 t 行只用 t 及之前的数据）。

    返回:
        DataFrame[date, trend_score, risk_on, risk_off, vol_pct, vol_high, vol_extreme,
        position_mult, index_close, price_high, price_low, vol_break]；
        指数数据不足时返回空表（策略应降级为「不做宏观过滤」）。

    说明:
        vol_high/vol_extreme 是「波动区间的高低位」：≥80 分位=偏高、≥90=极端（尾部风险）；
        price_high/price_low 是上证 20 日压力/支撑，「波动高低点」的价格表达；
        vol_break=True 表示上证收盘跌破 20 日支撑（系统性风险，微观应清仓）。
    """
    frames = []
    price_part = None                      # 上证价格高低点（微观策略的参考位）
    for code in INDEX_CODES:
        df = fetch_index_daily(code)
        if df is None or len(df) < 70:
            continue
        close = df["close"].astype(float)
        ma20 = close.rolling(20).mean()
        ma60 = close.rolling(60).mean()
        vol20 = close.pct_change().rolling(20).std() * np.sqrt(252) * 100
        # 历史分位：只与过去 250 天比较（rolling 不包含未来）
        vol_pct = vol20.rolling(250, min_periods=60).apply(
            lambda a: float((a[-1] >= a).mean() * 100), raw=True)
        part = pd.DataFrame({
            "date": pd.to_datetime(df["date"]),
            "score": (close > ma20).astype(int) + (close > ma60).astype(int),
            "vol_pct": vol_pct,
        })
        part = part.drop_duplicates("date").set_index("date")
        # 两个指数按日期对齐后求和（趋势分 0~4），波动取较高者
        frames.append(part.rename(columns={"score": f"score_{code}",
                                           "vol_pct": f"vol_{code}"}))
        if code == "000001":
            # 上证 20 日高低点：shift(1) 后才是「截至昨日的压力/支撑」，避免用当日最高价
            # 反过来判定当日走势（否则等于用当天数据做当天的决策，构成未来函数）
            price_part = pd.DataFrame({
                "date": pd.to_datetime(df["date"]),
                "index_close": close.values,
                "price_high": df["high"].rolling(20, min_periods=5).max().shift(1).values,
                "price_low": df["low"].rolling(20, min_periods=5).min().shift(1).values,
            }).drop_duplicates("date").set_index("date")
    if not frames:
        return pd.DataFrame()
    hist = pd.concat(frames, axis=1).sort_index().ffill()
    score_cols = [c for c in hist.columns if c.startswith("score_")]
    vol_cols = [c for c in hist.columns if c.startswith("vol_")]
    out = pd.DataFrame(index=hist.index)
    # 趋势分统一折算到 0~4：单个指数最多 2 分，缺一个指数时按比例放大，避免「只有上证」
    # 时永远达不到 risk_on 阈值（0/2 与 0/4 应表达同样的弱趋势）
    raw_score = hist[score_cols].sum(axis=1).fillna(0)
    out["trend_score"] = (raw_score / (2 * len(score_cols)) * 4).round().astype(int)
    out["vol_pct"] = hist[vol_cols].max(axis=1)
    out["risk_on"] = out["trend_score"] >= 3
    out["risk_off"] = out["trend_score"] <= 1
    out["vol_high"] = out["vol_pct"] >= 80
    out["vol_extreme"] = out["vol_pct"] >= 90
    out["position_mult"] = [
        _position_mult("risk_off" if r < 2 else ("risk_on" if r >= 3 else "neutral"), v)
        for r, v in zip(out["trend_score"], out["vol_pct"].fillna(50.0), strict=True)]
    if price_part is not None:
        out = out.join(price_part, how="left").ffill()
        # 系统性风险：上证收盘跌破 20 日支撑（微观策略据此清仓，而不是硬扛）
        out["vol_break"] = (out["index_close"] < out["price_low"]).fillna(False)
    else:
        out["index_close"] = np.nan
        out["price_high"] = np.nan
        out["price_low"] = np.nan
        out["vol_break"] = False
    out = out.reset_index()
    log.debug("宏观历史序列：%d 行，最新风险偏好=%s", len(out), out["risk_on"].iloc[-1])
    return out


def _pct_rank(series: pd.Series, ascending: bool = True) -> pd.Series:
    """横截面百分位（0~100，NaN 记 50 分），用于把不同量纲的因子统一到可比分数。

    参数:
        series: 因子原始值。
        ascending: True=数值越大分越高；False=数值越小分越高（如双低、溢价）。
    返回:
        0~100 的分数序列。
    """
    ranked = series.rank(pct=True, ascending=ascending, na_option="keep") * 100
    return ranked.fillna(50.0)


def select_bonds(top_n: int = 10, macro: dict | None = None,
                 profile: str = "adaptive") -> dict:
    """宏观加权的多因子选券模型（横截面选券，不判断买点）。

    因子与经济学含义:
        价值：双低（价格 + 溢价率）越低，股债性价比越好；
        安全：信用评级 + 纯债溢价率越低，债底保护越强；
        流动性：成交额越大，冲击成本越低（T+0 进出的前提）；
        动量：正股当日强度，转债上涨的领先/同步来源（研究：正股主导）；
        规模：当前字段为条款档案发行规模，2~50 亿暂作适中区间代理；不可误称剩余规模；
        强赎：有强赎公告/接近触发价的直接剔除（上行空间被封顶）。
    宏观调节: risk_off 提高价值/安全权重、压低动量；risk_on 反之。

    参数:
        top_n: 返回前 N 只（1~50）。
        macro: 宏观快照；缺省自动调用 macro_snapshot()。
        profile: adaptive（宏观自适应）/ value（价值优先）/ defensive（防守优先）/
                 momentum（正股动量）；所有模式只排序候选，不生成买入信号。
    返回:
        {as_of, macro, weights, rows:[{code,name,score,factors,reasons,...}]}。
    """
    macro = macro or macro_snapshot()
    trend = macro.get("trend", "neutral")
    profiles = {
        "adaptive": None,
        "value": {"value": 0.35, "safety": 0.25, "liquidity": 0.20,
                  "momentum": 0.10, "size": 0.10},
        "defensive": {"value": 0.25, "safety": 0.35, "liquidity": 0.25,
                      "momentum": 0.05, "size": 0.10},
        "momentum": {"value": 0.10, "safety": 0.10, "liquidity": 0.15,
                     "momentum": 0.50, "size": 0.15},
    }
    if profile not in profiles:
        raise ValueError("选券模式仅支持 adaptive/value/defensive/momentum")
    if profile == "adaptive":
        if trend == "risk_off":
            weights = {"value": 0.35, "safety": 0.30, "liquidity": 0.20,
                       "momentum": 0.05, "size": 0.10}
        elif trend == "risk_on":
            weights = {"value": 0.20, "safety": 0.15, "liquidity": 0.20,
                       "momentum": 0.30, "size": 0.15}
        else:
            weights = {"value": 0.28, "safety": 0.22, "liquidity": 0.20,
                       "momentum": 0.17, "size": 0.13}
    else:
        weights = profiles[profile]
    comp = fetch_comparison()
    if comp is None or comp.empty:
        return {"error": "比价表数据不可用，无法选券", "macro": macro}
    tmap = terms_map()
    df = comp.copy()
    # 代码统一成 6 位字符串：比价表本地沉淀里 code 是 int64，而条款表主键是 TEXT，
    # 不归一会导致 terms_map 全部取不到（评级/债底/强赎判断全部失效）
    df["code"] = df["code"].astype(str).str.zfill(6)
    for col in ("price", "premium", "convert_value", "amount", "stock_chg"):
        if col not in df.columns:
            df[col] = np.nan
        df[col] = pd.to_numeric(df[col], errors="coerce")
    # 价值与流动性是选券基础数据；缺失时不使用横截面中位数伪造完整度。
    df = df[df["price"].notna() & (df["price"] > 0)
            & df["premium"].notna() & df["amount"].notna()].copy()
    if df.empty:
        return {"error": "缺少有效价格、转股溢价率或成交额数据，无法形成可信候选池",
                "macro": macro, "profile": profile}
    # 强赎硬过滤：已公告强赎或现价接近触发价（≥ 触发价的 95%）直接剔除。
    # 用 map 一次性取值（避免逐行 df.loc 过滤的 O(n²) 开销）
    trig_series = pd.to_numeric(
        df["code"].map(lambda c: (tmap.get(c) or {}).get("redeem_trig_price")), errors="coerce")
    notice_series = df["code"].map(lambda c: bool((tmap.get(c) or {}).get("redeem_notice_date")))
    near_trig = (trig_series > 0) & (df["price"] >= trig_series * 0.95)
    kill_switch = notice_series.fillna(False) | near_trig.fillna(False)
    df = df[~kill_switch].copy()
    if df.empty:
        return {"error": "全部有效标的触发强赎风险过滤，暂无可选标的",
                "macro": macro, "profile": profile}
    # ---- 因子打分（0~100，全部横截面口径，避免量纲差异）----
    df["double_low"] = df["price"] + df["premium"]
    df["f_value"] = _pct_rank(df["double_low"], ascending=False)
    rating = df["code"].map(lambda c: _rating_score((tmap.get(c) or {}).get("rating")))
    floor_pen = df["code"].map(lambda c: (tmap.get(c) or {}).get("floor_premium"))
    floor_pen = pd.to_numeric(floor_pen, errors="coerce")
    floor_score = _pct_rank(floor_pen, ascending=False).where(floor_pen.notna())
    df["f_safety"] = (rating * 60 + floor_score * 0.4).where(rating.notna() & floor_pen.notna())
    df["f_liquidity"] = _pct_rank(df["amount"]).where(df["amount"].notna())
    df["f_momentum"] = _pct_rank(df["stock_chg"]).where(df["stock_chg"].notna())
    scale = df["code"].map(lambda c: (tmap.get(c) or {}).get("issue_scale"))
    scale = pd.to_numeric(scale, errors="coerce")
    # 2~50 亿元作为适中规模区间；区间外平滑扣分，不把 20 亿设成唯一最优点。
    df["f_size"] = np.where(
        scale.between(2, 50), 100.0,
        np.where(scale < 2, (scale / 2 * 100).clip(0, 100),
                 (100 - (scale - 50) / 50 * 100).clip(0, 100)))
    df["f_size"] = pd.Series(df["f_size"], index=df.index).where(scale.notna(), np.nan)
    factor_cols = ["f_value", "f_safety", "f_liquidity", "f_momentum", "f_size"]
    df["coverage"] = df[factor_cols].notna().mean(axis=1)
    # 缺失因子不按中性分填充；按实际覆盖因子重归一，再用覆盖率折扣总分。
    weighted = sum(df[f"f_{k}"].fillna(0) * w for k, w in weights.items())
    available_weight = sum(df[f"f_{k}"].notna() * w for k, w in weights.items())
    df["score"] = (weighted / available_weight.replace(0, np.nan) * df["coverage"]).fillna(0)
    df = df.sort_values("score", ascending=False).head(max(1, min(int(top_n), 50)))
    rows = []
    for _, r in df.iterrows():
        t = tmap.get(r["code"]) or {}
        notes = []
        if r["f_value"] >= 70:
            notes.append("双低靠前（股债性价比高）")
        if r["f_safety"] >= 70:
            notes.append("评级/债底保护强")
        if r["f_liquidity"] >= 70:
            notes.append("成交活跃，冲击成本低")
        if r["f_momentum"] >= 70:
            notes.append("正股当日强势")
        if r["f_size"] >= 70:
            notes.append("剩余规模适中，弹性与流动性平衡")
        # 将总分的实际因子来源随候选快照保存，避免只展示一个“共振数量”却看不到来源。
        source_labels = {
            "value": "双低价值", "safety": "评级/债底",
            "liquidity": "成交流动性", "momentum": "正股动量", "size": "发行规模",
        }
        available_weight = sum(
            float(weights[k]) for k in weights if pd.notna(r.get(f"f_{k}"))
        )
        resonance_sources = []
        for factor_key, factor_weight in weights.items():
            factor_score = r.get(f"f_{factor_key}")
            if pd.isna(factor_score) or float(factor_weight) <= 0:
                continue
            contribution = (
                float(factor_score) * float(factor_weight) / available_weight
                * float(r["coverage"]) if available_weight > 0 else 0.0
            )
            resonance_sources.append({
                "key": factor_key, "label": source_labels.get(factor_key, factor_key),
                "score": round(float(factor_score), 1),
                "weight": round(float(factor_weight), 4),
                "contribution": round(contribution, 2),
            })
        rows.append({
            "code": r["code"], "name": r.get("name"), "score": round(float(r["score"]), 1),
            "price": round(float(r["price"]), 3),
            "premium": None if pd.isna(r["premium"]) else round(float(r["premium"]), 2),
            "double_low": round(float(r["double_low"]), 2),
            "amount": None if pd.isna(r["amount"]) else round(float(r["amount"]) / 1e8, 2),
            "stock_chg": None if pd.isna(r["stock_chg"]) else round(float(r["stock_chg"]), 2),
            "rating": t.get("rating"), "issue_scale": t.get("issue_scale"),
            "factors": {k: (round(float(r[f"f_{k}"]), 1)
                            if pd.notna(r[f"f_{k}"]) else None) for k in weights},
            "data_coverage": round(float(r["coverage"]), 2),
            "resonance_count": len(resonance_sources),
            "resonance_sources": resonance_sources,
            "strategy_fit": (["价值防守", "波段低吸"] if profile in ("value", "defensive")
                             else ["日线趋势", "正股联动"] if profile == "momentum"
                             else ["按市况自适应"]),
            "reasons": notes,
        })
    log.info("宏观选券完成：%d 只入选，宏观趋势=%s", len(rows), trend)
    return {"as_of": macro.get("as_of"), "macro": macro, "profile": profile,
            "weights": weights, "rows": rows}


def micro_advice(macro: dict | None = None) -> dict:
    """把宏观状态翻译成微观交易约束（给 T0/波段模型与前端提示用）。

    参数:
        macro: 宏观快照；缺省自动生成。
    返回:
        {position_mult, allow_chase, stop_tighten, notes}。
        其中 allow_chase=False 表示禁止追涨（只能低吸），stop_tighten=True 表示止损收紧。
    """
    macro = macro or macro_snapshot()
    trend = macro.get("trend", "neutral")
    vol_zone = macro.get("vol_zone", "中性")
    mult = float(macro.get("position_mult", 0.6))
    notes = []
    allow_chase = trend == "risk_on" and vol_zone != "高波动"
    stop_tighten = trend == "risk_off" or vol_zone == "高波动"
    if not allow_chase:
        notes.append("禁止追涨：只在分时均价下方低吸")
    if stop_tighten:
        notes.append("止损收紧：结构一破立即离场，不扛单")
    if mult < 1.0:
        notes.append(f"仓位按 {mult:.0%} 执行")
    if trend == "risk_off":
        notes.append("防守市况：以日内快进快出为主，不留隔夜")
    return {"position_mult": mult, "allow_chase": allow_chase,
            "stop_tighten": stop_tighten, "notes": notes}
