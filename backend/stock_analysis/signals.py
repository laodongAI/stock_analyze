"""口述规则的信号化：

1. 筑底：下跌减速 -> 加速反弹，且处于底部区域（多周期通用）
2. 滞涨/滞跌：价格横盘但 MACD/KDJ 仍在翻转 -> 潜在反转
3. 放量突破：突破整理区高点 + 成交量放大，确认反弹启动
4. 大盘过滤：大盘 MACD 金叉状态（DIF 在 DEA 上）才允许个股做多
5. 趋势：高低点不断抬高则持有，跌破前低退出
"""
import pandas as pd

from .config import SignalParams
from domains.market.indicators import macd, kdj, rsi


def market_filter(index_df: pd.DataFrame) -> pd.Series:
    m = macd(index_df["close"])
    return (m["dif"] > m["dea"]).rename("market_ok")


def market_momentum(index_min_df: pd.DataFrame) -> pd.Series:
    """大盘同周期 MACD 动量（分钟级拐点过滤）：hist 较 5 根前改善=1，恶化=-1。

    实证：底部拐点叠加"大盘15分钟 MACD 同向改善"过滤后，
    持有1根胜率 55%→78%（本地沉淀数据回测）。
    """
    m = macd(index_min_df["close"])
    return (m["hist"] > m["hist"].shift(5)).map({True: 1, False: -1}).rename("mkt_mom")


def turning_points(df: pd.DataFrame, p: SignalParams,
                   index_min_df: pd.DataFrame | None = None):
    """拐点信号（底部拐点买/高位拐点卖）：
    MACD柱峰谷翻转 + KDJ 低位金叉/高位死叉 + RSI 低位回升/高位回落，
    可选大盘同周期 MACD 动量同向确认。实证见 config 注释。"""
    m = macd(df["close"])
    k = kdj(df)
    r = rsi(df["close"], p.rsi_period)
    hist, h1, h2 = m["hist"], m["hist"].shift(1), m["hist"].shift(2)
    turn_up = ((h1 < h2) & (hist > h1)                      # MACD柱 谷底翻转
               & (k["k"] < p.kdj_turn_low) & (k["k"] > k["d"])   # KDJ 低位金叉
               & (r < p.rsi_low) & (r > r.shift(1)))              # RSI 弱势回升
    turn_dn = ((h1 > h2) & (hist < h1)                      # MACD柱 峰顶翻转
               & (k["k"] > p.kdj_turn_high) & (k["k"] < k["d"])   # KDJ 高位死叉
               & (r > p.rsi_high) & (r < r.shift(1)))             # RSI 强势回落
    if p.mkt_turn_filter and index_min_df is not None and len(index_min_df):
        mom = market_momentum(index_min_df)
        mapped = pd.Series(mom.values,
                           index=pd.to_datetime(index_min_df["datetime"]
                                                if "datetime" in index_min_df.columns
                                                else index_min_df["date"]).values)
        m1 = df["datetime"].map(mapped) if "datetime" in df.columns else df["date"].map(mapped)
        turn_up &= (m1 > 0).fillna(False)
        turn_dn &= (m1 < 0).fillna(False)
    return turn_up.rename("turn_up"), turn_dn.rename("turn_dn")


def bottom_reversal(df: pd.DataFrame, p: SignalParams) -> pd.Series:
    """下跌减速->加速：3周期动量从 更负 -> 负得少 -> 转正且继续走强。"""
    r3 = df["close"].pct_change(3)
    decel_accel = (r3.shift(4) < r3.shift(2)) & (r3.shift(2) < 0) & (r3 > 0) & (r3 > r3.shift(2))
    low30 = df["low"].rolling(30, min_periods=15).min()
    near_bottom = (df["close"] / low30 - 1 < p.near_bottom_pct).rolling(5, min_periods=1).max().astype(bool)
    return (decel_accel & near_bottom).rename("bottom")


def stagnation_divergence(df: pd.DataFrame, p: SignalParams):
    """价格横盘（窗口振幅小）但指标持续走向一方。

    滞跌（看多）：价格几乎不动/微跌，MACD 柱抬高 + KDJ 金叉状态 -> 向下衰竭，酝酿反弹
    滞涨（看空）：价格几乎不动/微涨，MACD 柱走低 + KDJ 死叉状态 -> 向上衰竭，用作退出预警
    """
    n = p.stag_window
    rng = (df["high"].rolling(n).max() - df["low"].rolling(n).min()) / df["close"]
    flat = rng < p.stag_range_pct
    m = macd(df["close"])
    k = kdj(df)
    hist_up = m["hist"] > m["hist"].shift(n)
    hist_dn = m["hist"] < m["hist"].shift(n)
    stag_bull = (flat & hist_up & (k["k"] > k["d"])).rename("stag_bull")
    stag_bear = (flat & hist_dn & (k["k"] < k["d"])).rename("stag_bear")
    return stag_bull, stag_bear


def breakout_volume(df: pd.DataFrame, p: SignalParams) -> pd.Series:
    prior_high = df["high"].rolling(p.breakout_window, min_periods=p.breakout_window).max().shift(1)
    avg_vol = df["volume"].rolling(p.breakout_window, min_periods=p.breakout_window).mean().shift(1)
    sig = (df["close"] > prior_high) & (df["volume"] > p.vol_mult * avg_vol)
    return sig.rename("breakout")


def trend_exit(df: pd.DataFrame, p: SignalParams) -> pd.Series:
    """跌破前 N 根最低点：上升趋势破坏。"""
    prior_low = df["low"].rolling(p.exit_low_window, min_periods=p.exit_low_window).min().shift(1)
    return (df["close"] < prior_low).rename("trend_break")


def build_signals(df: pd.DataFrame, p: SignalParams,
                  index_df: pd.DataFrame | None = None,
                  index2_df: pd.DataFrame | None = None,
                  market_mode: str = "any",
                  index_min_df: pd.DataFrame | None = None) -> pd.DataFrame:
    """market_mode: any=任一指数走好即可 / both=两个指数同时走好 / off=不过滤。
    index_min_df: 与 df 同周期的大盘指数分钟线（拐点信号的大盘动量过滤）。"""
    out = df.copy()
    out["bottom"] = bottom_reversal(df, p)
    out["stag_bull"], out["stag_bear"] = stagnation_divergence(df, p)
    out["breakout"] = breakout_volume(df, p)
    out["trend_break"] = trend_exit(df, p)
    out["turn_up"], out["turn_dn"] = turning_points(df, p, index_min_df)
    setup = out["bottom"] | out["stag_bull"]
    out["setup_recent"] = setup.rolling(p.setup_valid_bars, min_periods=1).max().astype(bool)
    # 入场 = 有筑底/滞跌铺垫 + 放量突破确认（+ 大盘过滤）
    out["entry"] = out["setup_recent"] & out["breakout"]
    if market_mode != "off" and index_df is not None:
        states = []
        for idx in (index_df, index2_df):
            if idx is None:
                continue
            mok = pd.Series(market_filter(idx).values, index=pd.to_datetime(idx["date"]).values)
            states.append(out["date"].map(mok).fillna(False).astype(bool))
        combined = states[0] if market_mode == "any" or len(states) == 1 else states[0]
        for s in states[1:]:
            combined = (combined | s) if market_mode == "any" else (combined & s)
        out["market_ok"] = combined
        out["entry"] = out["entry"] & out["market_ok"]
    else:
        out["market_ok"] = True
    return out
