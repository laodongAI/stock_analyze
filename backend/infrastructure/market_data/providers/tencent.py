# -*- coding: utf-8 -*-
"""腾讯行情数据源：东财/新浪之外的第三路免费备用源（2026-12-14 上线）。

为什么需要：2026-11-24 东财对本机 IP 限流 16 小时、新浪偶发超时（无 UA/Referer 直接
拒绝），系统行情只剩两条腿且互相独立度不足。腾讯 qt.gtimg.cn（快照）与
ifzq/web.ifzq.gtimg.cn（K线）实测无鉴权、无 Referer 校验、批量能力强，与东财/新浪
分属不同基础设施，可作为行情降级链的第三级与分钟线深度补充源。

单位与字段（2026-12-14 本机实测校准，对照东财本地沉淀，见 tests/test_tencent_source.py）：
  快照字段（GBK、~ 分隔）：[1]名称 [3]现价 [4]昨收 [5]今开 [6]成交量(手)
                          [30]时间 [31]涨跌 [32]涨跌幅% [33]最高 [34]最低 [37]成交额(万元)
  K线字段序              ：[时间, 开, 收, 高, 低, 量]（注意是 o,c,h,l 不是 o,h,l,c！）
  成交量单位             ：转债与正股均已是「手」，与东财口径一致，无需换算
                          （转债 m5 对照东财本地沉淀比值=1.000）
  时间标签               ：与东财/新浪同为 bar 结束时间；分钟 YYYYMMDDHHMM，日线 YYYY-MM-DD

提供（均走 source_guard 的 tencent 熔断器，与东财/新浪三路互不影响）：
  kline()          分钟（1/5/15/30/60）或日线（240）K 线，单次最多 800 根
  minute_window()  按东财 beg/end 日期窗口裁剪的分钟线，可直接当 accumulate_minute 的 fetch_window
  daily()          日线（默认约 320 根，可加深）
  quotes()         批量实时快照（每请求 60 码，含 pre_open 标记）
  bond_quotes()    转债批量报价 DataFrame（与 sina_source.bond_quotes 同构）
  stock_quotes()   正股批量报价 dict（与 sina_source.stock_quotes 同构）
  index_quotes()   指数报价 dict
"""
import json
import re

import pandas as pd

from infrastructure.observability.logging import get_logger
from infrastructure.market_data.source_guard import NORMAL, TENCENT, after_request, before_request

log = get_logger("tencent")

PROVIDER_NAME = "tencent"

# 请求头：腾讯无强制校验，但统一带 UA 防止被 CDN 按空 UA 拒绝
_HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                          "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"}
_SNAP_URL = "http://qt.gtimg.cn/q="            # 实时快照（GBK）
_MKLINE_URL = "https://ifzq.gtimg.cn/appstock/app/kline/mkline"   # 分钟K线（JSON）
_DKLINE_URL = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"  # 日K线（JSON）

MAX_BARS = 800            # 腾讯单次 K 线返回根数上限（实测 m5 取 800 正常）
QUOTE_CHUNK = 60          # 批量快照每请求代码数（URL 长度安全边界）
_SNAP_LINE = re.compile(r'v_(?P<sym>[a-z]{2}\d{6})="(?P<body>[^"]*)"')
# scale(分钟数) → mkline 周期参数；240 走日线接口
_SCALE_TO_PARAM = {1: "m1", 5: "m5", 15: "m15", 30: "m30", 60: "m60"}


def bond_symbol(code: str) -> str:
    """转债的腾讯代码：沪市 11 开头为 sh，其余（12 开头）为 sz。与新浪规则一致（无下划线）。"""
    return ("sh" if str(code).startswith("11") else "sz") + str(code)


def stock_symbol(code: str) -> str:
    """正股的腾讯代码前缀：沪/科创/沪基金 sh，北交所 bj，其余 sz。与新浪规则一致。"""
    code = str(code)
    if code.startswith(("6", "9", "5")):
        return "sh" + code
    return ("bj" if code.startswith(("4", "8")) else "sz") + code


def _get(url: str, params: dict | None = None, decode: str = "utf-8",
         priority: str = NORMAL, timeout: float = 12.0) -> str:
    """统一的腾讯 HTTP 出口：先过熔断/限速闸门，失败回报 source_guard。

    参数:
        url: 请求地址。
        params: 查询参数（快照接口不用它，直接拼 URL）。
        decode: 响应解码，快照为 gbk、K线为 utf-8。
        priority: source_guard 优先级（critical/normal/bulk）。
        timeout: 单次请求超时秒数。
    返回:
        解码后的响应文本。
    异常:
        SourceUnavailableError 子类（闸门拒绝）或网络异常（已计入熔断失败计数）。
    """
    from infrastructure.market_data.http_client import http_get
    before_request(TENCENT, priority)
    try:
        r = http_get(url, params=params, headers=_HEADERS, timeout=timeout)
        r.raise_for_status()
        text = r.content.decode(decode, errors="replace")
    except Exception as exc:
        after_request(TENCENT, exc)
        raise
    after_request(TENCENT)
    return text


# ---------------- K 线 ----------------

def kline(symbol: str, scale: int, count: int = MAX_BARS,
          priority: str = NORMAL) -> pd.DataFrame:
    """腾讯 K 线。scale：1/5/15/30/60=分钟，240=日。

    返回列 datetime/open/high/low/close/volume（成交量已是「手」，不做换算）。
    注意腾讯字段序是 [时间,开,收,高,低,量]，与常见 开高低收 不同，解析顺序不可调换。
    """
    scale = int(scale)
    count = max(1, min(int(count), MAX_BARS))
    if scale in _SCALE_TO_PARAM:
        # 分钟线：param=symbol,m5,,count（第2、3段 beg/end 留空=取最近 count 根）
        text = _get(_MKLINE_URL, params={"param": f"{symbol},{_SCALE_TO_PARAM[scale]},,{count}"},
                    priority=priority)
        fmt, time_col = "%Y%m%d%H%M", "datetime"
    elif scale == 240:
        text = _get(_DKLINE_URL, params={"param": f"{symbol},day,,,{count},"},
                    priority=priority)
        fmt, time_col = "%Y-%m-%d", "datetime"
    else:
        raise ValueError(f"腾讯K线不支持周期 scale={scale}")
    payload = json.loads(text)
    if payload.get("code") != 0:
        raise ValueError(f"腾讯K线返回错误：symbol={symbol} scale={scale} msg={payload.get('msg')}")
    node = (payload.get("data") or {}).get(symbol) or {}
    # 分钟线键为 m1/m5/...；日线键可能是 day 或 qfqday（带复权参数时）
    bars = node.get(_SCALE_TO_PARAM.get(scale, "day")) or node.get("day") or node.get("qfqday")
    if not bars:
        raise ValueError(f"腾讯K线无数据：symbol={symbol} scale={scale}")
    rows = []
    for bar in bars:
        try:
            # [时间, 开, 收, 高, 低, 量]：按实测顺序解包，多余字段（额/速率）忽略
            rows.append({"datetime": pd.to_datetime(str(bar[0]), format=fmt),
                         "open": float(bar[1]), "close": float(bar[2]),
                         "high": float(bar[3]), "low": float(bar[4]),
                         "volume": float(bar[5])})
        except (ValueError, TypeError, IndexError):
            continue   # 单根畸形 bar 直接丢弃，不拖垮整段
    if not rows:
        raise ValueError(f"腾讯K线解析后为空：symbol={symbol} scale={scale}")
    df = pd.DataFrame(rows)
    return (df.dropna(subset=["datetime", "close"]).sort_values("datetime")
            .drop_duplicates("datetime", keep="last").reset_index(drop=True))


def bars_needed(period_min: int, beg: str) -> int:
    """覆盖 [beg, 今天] 需要的 bar 根数（按有数据的交易日 × 每日根数，留少量余量）。"""
    from stock_analysis import store
    from stock_analysis.data import bars_per_day
    day = pd.Timestamp(beg) - pd.Timedelta(days=3)
    today = pd.Timestamp.now().normalize()
    days = 0
    while day <= today:
        if store.is_trading_day(day.date()):
            days += 1
        day += pd.Timedelta(days=1)
    return min(MAX_BARS, days * bars_per_day(period_min) + 5)


def minute_window(asset: str, symbol: str, period_min: int, beg: str,
                  end: str = "20500000", priority: str = NORMAL) -> pd.DataFrame:
    """按东财 beg/end（YYYYMMDD）窗口裁剪的分钟线，可直接当 accumulate_minute 的 fetch_window。

    腾讯只支持「最近 N 根」：先按窗口起点估算根数再本地裁剪；窗口早于数据源深度时
    返回能给的最早部分（调用方按缺口逻辑处理）。asset 参数仅为与 sina_source 同构，
    腾讯各资产成交量已统一为「手」，无需换算。
    """
    scale = int(period_min)
    count = MAX_BARS if beg in ("0", "") else bars_needed(scale, beg)
    df = kline(symbol, scale, count, priority)
    if beg not in ("0", ""):
        df = df[df["datetime"] >= pd.Timestamp(beg)]
    if end and end != "20500000":
        df = df[df["datetime"] <= pd.Timestamp(end) + pd.Timedelta(days=1)]
    return df.reset_index(drop=True)


def daily(symbol: str, asset: str = "stock", bars: int = MAX_BARS,
          priority: str = NORMAL) -> pd.DataFrame:
    """腾讯日线（约 3 年/请求），返回 date/open/high/low/close/volume（量已为手）。"""
    df = kline(symbol, 240, bars, priority)
    df = df.rename(columns={"datetime": "date"})
    df["date"] = df["date"].dt.normalize()
    return df


# ---------------- 实时快照 ----------------

_EMPTY_QUOTE_COLS = ["code", "name", "price", "chg_pct", "open", "high", "low", "volume", "amount"]


def quotes(symbols, priority: str = NORMAL) -> dict:
    """腾讯批量实时快照（qt.gtimg.cn）。symbols 为带交易所前缀代码，每批 QUOTE_CHUNK 个。

    返回 {带前缀代码: {"name","price","prev_close","chg_pct","open","high","low",
                      "volume","amount","pre_open"}}——与 sina_source.quotes 同构，
    便于降级链复用同一套下游逻辑。
    开盘前现价为 0 时以昨收充当现价并标记 pre_open=True（与新浪处理一致）。
    成交量单位「手」、成交额单位「元」（腾讯原始为万元，出口已换算）。
    某一批失败时记告警并跳过该批；第一批就失败则上抛，交给调用方的降级链。
    """
    symbols = [str(s) for s in dict.fromkeys(symbols) if s]
    out: dict = {}
    for i in range(0, len(symbols), QUOTE_CHUNK):
        chunk = symbols[i:i + QUOTE_CHUNK]
        try:
            text = _get(_SNAP_URL + ",".join(chunk), decode="gbk", priority=priority)
        except Exception:
            if not out:
                raise
            log.warning("腾讯批量快照第 %d 批失败，该批行情缺失", i // QUOTE_CHUNK + 1)
            continue
        for m in _SNAP_LINE.finditer(text):
            f = m.group("body").split("~")
            if len(f) < 38 or not m.group("body"):
                continue
            try:
                prev, price = float(f[4]), float(f[3])
                open_, high, low = float(f[5]), float(f[33]), float(f[34])
                volume, amount = float(f[6]), float(f[37]) * 10000.0
                pct = float(f[32])
            except ValueError:
                continue
            pre_open = price <= 0
            if pre_open:
                price = prev
            if price <= 0:
                continue
            out[m.group("sym")] = {
                "name": f[1], "price": price, "prev_close": prev,
                "chg_pct": 0.0 if pre_open else pct,
                "open": open_, "high": high, "low": low, "volume": volume, "amount": amount,
                "pre_open": pre_open}
    return out


def stock_quotes(codes, priority: str = NORMAL) -> dict:
    """正股批量报价：{6位代码: {"name","price","prev_close","chg_pct"}}。无报价的代码不出现。"""
    raw = quotes([stock_symbol(c) for c in codes], priority)
    keep = ("name", "price", "prev_close", "chg_pct")
    return {sym[2:]: {k: q[k] for k in keep} for sym, q in raw.items()}


def bond_quotes(codes, priority: str = NORMAL) -> pd.DataFrame:
    """按给定转债代码批量报价，返回列与 sina_source.bond_quotes 完全同构。

    腾讯转债成交量已是「手」（2026-12-14 实测 amount/(price*vol)≈10 即 手 口径），
    无需像新浪那样做交易所运行时自检。
    """
    codes = [str(c) for c in dict.fromkeys(codes) if c]
    if not codes:
        return pd.DataFrame(columns=_EMPTY_QUOTE_COLS)
    raw = quotes([bond_symbol(c) for c in codes], priority)
    if not raw:
        return pd.DataFrame(columns=_EMPTY_QUOTE_COLS)
    rows = [{"symbol": sym, **q} for sym, q in raw.items()]
    df = pd.DataFrame(rows)
    return pd.DataFrame({
        "code": df["symbol"].str[2:].astype(str), "name": df["name"].astype(str),
        "price": df["price"], "chg_pct": df["chg_pct"], "open": df["open"], "high": df["high"],
        "low": df["low"], "volume": df["volume"], "amount": df["amount"],
    }).reset_index(drop=True)


def index_quotes(symbols, priority: str = NORMAL) -> dict:
    """指数报价：symbols 为带前缀代码（如 sh000001），返回 {代码: {"name","price","chg_pct"}}。

    腾讯快照接口对指数的字段布局与个股一致（现价[3]、涨跌幅[32]），直接复用 quotes。
    """
    raw = quotes(symbols, priority)
    return {sym: {"name": q["name"], "price": q["price"], "chg_pct": q["chg_pct"]}
            for sym, q in raw.items()}
