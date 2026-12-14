# -*- coding: utf-8 -*-
"""新浪财经行情源：东方财富的备用源（2026-11-25 上线）。

为什么需要：系统的行情原先只依赖东财 push2 / push2his 一家。2026-11-24 一次手动缺口
回补触发东财对本机 IP 限流，重试风暴止住后仍持续拒绝连接——静默 16 小时未解封，
换请求头、换镜像都无效，实时行情与 K 线同时失明。数据是系统的核心，不能只有一条腿。

提供（均走 source_guard 的 sina 熔断器，与东财两路互不影响）：
  kline()          分钟 / 日 K 线（单次最多 1970 根：5 分钟约 41 个交易日、1 分钟约 8 个）
  minute_window()  按东财 beg/end 日期窗口裁剪的分钟线，可直接当 accumulate_minute 的 fetch_window
  daily()          日线
  bond_quotes()    转债批量报价（由系统自己的转债清单驱动，成交量换算为手）
  stock_quotes()   正股批量报价
  index_quotes()   指数报价

单位对齐（2026-11-25 实测核对，见 volume_divisor 与 tests/test_sina_source.py）。
系统沉淀统一用东财口径「手」：
  东财（K 线与比价表）：转债恒为「手」，沪深皆然
  新浪 K 线接口        ：转债深市「张」、沪市「手」——按明确规则换算。注意沪市 K 线的
                        amount 字段同被缩小了 10 倍，不能用它反推单位
  新浪批量报价接口     ：转债沪深均为「张」——该接口的额为真实元，按交易所运行时自检
  正股/指数           ：东财「手」；新浪「股」
时间标签：新浪与东财同为 bar 结束时间（5 分钟 09:35…11:30 / 13:05…15:00，每天 48 根）。
"""
import json
import re

import pandas as pd

from infrastructure.observability.logging import get_logger
from infrastructure.market_data.source_guard import NORMAL, SINA, after_request, before_request

log = get_logger("sina")

PROVIDER_NAME = "sina"

_HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                          "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            "Referer": "https://finance.sina.com.cn"}   # 无 Referer 会被重定向到首页
_KLINE_URL = ("https://quotes.sina.cn/cn/api/jsonp_v2.php/var%20_x=/"
              "CN_MarketDataService.getKLineData")
_HQ_URL = "https://hq.sinajs.cn/list="

MAX_DATALEN = 1970        # 新浪单次返回根数上限（2000 起返回 null）
MAX_BARS = MAX_DATALEN
QUOTE_CHUNK = 100         # 批量报价每请求代码数
_HQ_LINE = re.compile(r'var hq_str_(?P<sym>[a-z]{2}\d{6})="(?P<body>[^"]*)"')
_IDX_LINE = re.compile(r'var hq_str_s_(?P<sym>[a-z]{2}\d{6})="(?P<body>[^"]*)"')


def bond_symbol(code: str) -> str:
    """转债的新浪/东财通用代码：沪市 11 开头为 sh，其余（12 开头）为 sz。"""
    return ("sh" if str(code).startswith("11") else "sz") + str(code)


def stock_symbol(code: str) -> str:
    """正股的新浪代码前缀：沪/科创/沪基金 sh，北交所 bj，其余 sz。"""
    code = str(code)
    if code.startswith(("6", "9", "5")):
        return "sh" + code
    return ("bj" if code.startswith(("4", "8")) else "sz") + code


def _get_text(url: str, params: dict | None = None, decode: str = "utf-8",
              priority: str = NORMAL, timeout: float = 12.0) -> str:
    from infrastructure.market_data.http_client import http_get
    before_request(SINA, priority)
    try:
        r = http_get(url, params=params, headers=_HEADERS, timeout=timeout)
        r.raise_for_status()
        text = r.content.decode(decode, errors="replace")
    except Exception as exc:
        after_request(SINA, exc)
        raise
    after_request(SINA)
    return text


# ---------------- 单位换算 ----------------

def volume_divisor(asset: str, symbol: str) -> float:
    """把新浪 K 线接口的原始成交量换算成系统口径「手」所需的除数。

    2026-11-25 实测核对（见 tests/test_sina_source.py 与当日的三方核对）：
      系统口径（东财 K 线、东财比价表）：转债恒为「手」，沪深皆然（= 10 张）
      新浪 K 线接口：转债深市「张」、沪市「手」
      正股与指数 ：「股」。
    """
    sym = str(symbol)
    if asset in ("stock", "index"):
        return 100.0
    if asset == "bond":
        return 10.0 if sym.startswith("sz") else 1.0     # 仅适用于 K 线接口；批量报价见 bond_quotes()
    return 1.0


def to_em_volume(df: pd.DataFrame, asset: str, symbol: str = "") -> pd.DataFrame:
    """新浪 K 线接口的成交量 → 系统口径（手）。原地修改并返回同一对象。"""
    if df.empty or "volume" not in df.columns:
        return df
    df["volume"] = pd.to_numeric(df["volume"], errors="coerce") / volume_divisor(asset, symbol)
    return df


# ---------------- K 线 ----------------

def kline(symbol: str, scale: int, datalen: int = MAX_DATALEN,
          priority: str = NORMAL) -> pd.DataFrame:
    """新浪 K 线。scale：1/5/15/30/60=分钟，240=日。返回 datetime/open/high/low/close/volume/amount。

    成交量保持新浪原始单位；需要与本地沉淀合并时用 minute_window()/daily()，
    或自行调用 to_em_volume()。
    """
    datalen = max(1, min(int(datalen), MAX_DATALEN))
    text = _get_text(_KLINE_URL, params={"symbol": symbol, "scale": str(int(scale)),
                                         "ma": "no", "datalen": str(datalen)}, priority=priority)
    i, j = text.find("("), text.rfind(")")
    body = text[i + 1:j].strip() if 0 <= i < j else ""
    if body in ("", "null"):
        raise ValueError(f"新浪K线无数据：symbol={symbol} scale={scale}")
    bars = json.loads(body)
    if not isinstance(bars, list) or not bars:
        raise ValueError(f"新浪K线无数据：symbol={symbol} scale={scale}")
    df = pd.DataFrame(bars)
    for c in ("open", "high", "low", "close", "volume", "amount"):
        if c in df.columns:
            df[c] = pd.to_numeric(df[c], errors="coerce")
    df = df.rename(columns={"day": "datetime"})
    df["datetime"] = pd.to_datetime(df["datetime"])
    return (df.dropna(subset=["datetime", "close"]).sort_values("datetime")
            .drop_duplicates("datetime", keep="last").reset_index(drop=True))


def bars_needed(period_min: int, beg: str) -> int:
    """覆盖 [beg, 今天] 需要的 bar 根数（按交易日 × 每日根数估算，留少量余量）。"""
    from stock_analysis import store
    from stock_analysis.data import bars_per_day
    day = pd.Timestamp(beg) - pd.Timedelta(days=3)
    today = pd.Timestamp.now().normalize()
    days = 0
    while day <= today:
        if store.is_trading_day(day.date()):
            days += 1
        day += pd.Timedelta(days=1)
    return min(MAX_DATALEN, days * bars_per_day(period_min) + 5)


def minute_window(asset: str, symbol: str, period_min: int, beg: str,
                  end: str = "20500000", priority: str = NORMAL) -> pd.DataFrame:
    """按东财 beg/end（YYYYMMDD）窗口裁剪的分钟线，成交量已换算为手。

    新浪只支持「最近 N 根」：先按窗口起点估算根数再裁剪。窗口早于数据源深度时，
    返回数据源能给的最早部分（调用方按缺口逻辑处理）。
    """
    scale = int(period_min)
    datalen = MAX_DATALEN if beg == "0" else bars_needed(scale, beg)
    df = kline(symbol, scale, datalen, priority)
    if beg != "0":
        df = df[df["datetime"] >= pd.Timestamp(beg)]
    if end and end != "20500000":
        df = df[df["datetime"] <= pd.Timestamp(end) + pd.Timedelta(days=1)]
    return to_em_volume(df.reset_index(drop=True), asset, symbol)


def daily(symbol: str, asset: str = "stock", bars: int = MAX_DATALEN,
          priority: str = NORMAL) -> pd.DataFrame:
    """新浪日线（最多约 8 年），成交量已换算为手。返回 date/open/high/low/close/volume。"""
    df = kline(symbol, 240, bars, priority)
    df = df.rename(columns={"datetime": "date"})
    df["date"] = df["date"].dt.normalize()
    return to_em_volume(df, asset, symbol)


# ---------------- 实时报价 ----------------

_EMPTY_QUOTE_COLS = ["code", "name", "price", "chg_pct", "open", "high", "low", "volume", "amount"]


def quotes(symbols, priority: str = NORMAL) -> dict:
    """新浪批量报价（hq 接口）。symbols 为带交易所前缀的代码，每批 QUOTE_CHUNK 个。

    返回 {带前缀代码: {"name","price","prev_close","chg_pct","open","high","low",
                      "volume","amount","pre_open"}}。
    开盘前当日尚无成交，新浪把现价置 0、昨收照常给：此时以昨收作为现价、涨跌幅记 0，并
    标记 pre_open=True（否则开盘前整张比价表的正股行情会全部为空）。
    chg_pct 为百分比数字；成交量为新浪原始单位（转债张、正股股），换算见 bond_quotes()。
    某一批失败时记告警并跳过该批；第一批就失败则上抛，交给调用方的降级链。
    """
    symbols = [str(s) for s in dict.fromkeys(symbols) if s]
    out: dict = {}
    for i in range(0, len(symbols), QUOTE_CHUNK):
        chunk = symbols[i:i + QUOTE_CHUNK]
        try:
            text = _get_text(_HQ_URL + ",".join(chunk), decode="gbk", priority=priority)
        except Exception:
            if not out:
                raise
            log.warning("新浪批量报价第 %d 批失败，该批行情缺失", i // QUOTE_CHUNK + 1)
            continue
        for m in _HQ_LINE.finditer(text):
            f = m.group("body").split(",")
            if not m.group("body") or len(f) < 32:
                continue
            try:
                prev, price = float(f[2]), float(f[3])
                open_, high, low = float(f[1]), float(f[4]), float(f[5])
                volume, amount = float(f[8]), float(f[9])
            except ValueError:
                continue
            pre_open = price <= 0
            if pre_open:
                price = prev
            if price <= 0:
                continue
            out[m.group("sym")] = {
                "name": f[0], "price": price, "prev_close": prev,
                "chg_pct": 0.0 if pre_open or prev <= 0 else round((price / prev - 1) * 100, 3),
                "open": open_, "high": high, "low": low, "volume": volume, "amount": amount,
                "pre_open": pre_open}
    return out


def stock_quotes(codes, priority: str = NORMAL) -> dict:
    """正股批量报价：{代码: {"name","price","prev_close","chg_pct"}}。无报价的代码不出现。"""
    raw = quotes([stock_symbol(c) for c in codes], priority)
    keep = ("name", "price", "prev_close", "chg_pct")
    return {sym[2:]: {k: q[k] for k in keep} for sym, q in raw.items()}


def bond_quotes(codes, priority: str = NORMAL) -> pd.DataFrame:
    """按给定转债代码批量报价，成交量已换算为手。

    由系统自己的转债清单驱动，不依赖新浪的转债列表接口——那个接口 9 点后会把大量
    非转债品种排到前面，按页取不全（2026-11-25 实测只筛出 2 只，残缺结果还被存成了快照）。
    返回列：code,name,price,chg_pct,open,high,low,volume,amount
    """
    codes = [str(c) for c in dict.fromkeys(codes) if c]
    if not codes:
        return pd.DataFrame(columns=_EMPTY_QUOTE_COLS)
    rows = [{"symbol": sym, **q} for sym, q in quotes([bond_symbol(c) for c in codes], priority).items()]
    if not rows:
        return pd.DataFrame(columns=_EMPTY_QUOTE_COLS)
    df = pd.DataFrame(rows)
    df["volume"] = pd.to_numeric(df["volume"], errors="coerce").astype(float)
    # 新浪 hq 的转债成交量按交易所运行时自检：额/(量×价) ≈1 为张、≈10 为手（该接口的额为
    # 真实元）。样本不足时（如开盘前成交量全为 0）按默认的「张」处理——此时量为 0，无差别。
    for prefix in ("sh", "sz"):
        mask = df["symbol"].str.startswith(prefix)
        usable = mask & (df["volume"] > 0) & (df["amount"] > 0) & (df["price"] > 0)
        divisor = 10.0
        if int(usable.sum()) >= 5:
            ratio = float(df.loc[usable, "amount"].sum()
                          / (df.loc[usable, "price"] * df.loc[usable, "volume"]).sum())
            if 5.0 <= ratio <= 20.0:
                divisor = 1.0
        df.loc[mask, "volume"] = df.loc[mask, "volume"] / divisor
    return pd.DataFrame({
        "code": df["symbol"].str[2:].astype(str), "name": df["name"].astype(str),
        "price": df["price"], "chg_pct": df["chg_pct"], "open": df["open"], "high": df["high"],
        "low": df["low"], "volume": df["volume"], "amount": df["amount"],
    }).reset_index(drop=True)


def index_quotes(symbols, priority: str = NORMAL) -> dict:
    """指数报价（新浪 s_ 简版：名称,现价,涨跌额,涨跌幅%,…）。

    参数:
        symbols: 带交易所前缀的代码，如 ["sh000001", "sz399006"]。
    返回:
        {代码: {"name","price","chg_pct"}}，chg_pct 为百分比数字。
    """
    symbols = [str(s) for s in dict.fromkeys(symbols) if s]
    if not symbols:
        return {}
    text = _get_text(_HQ_URL + ",".join("s_" + s for s in symbols), decode="gbk", priority=priority)
    out: dict = {}
    for m in _IDX_LINE.finditer(text):
        f = m.group("body").split(",")
        if len(f) < 4 or not m.group("body"):
            continue
        try:
            price, pct = float(f[1]), float(f[3])
        except ValueError:
            continue
        if price > 0:
            out[m.group("sym")] = {"name": f[0], "price": price, "chg_pct": pct}
    return out
