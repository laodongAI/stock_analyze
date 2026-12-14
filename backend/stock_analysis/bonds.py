"""可转债 + 正股 + 双指数数据层（akshare：新浪转债行情 / 东财指数与正股）。
历史数据经 store 本地沉淀：清单/映射/日线每日只抓一次，分钟线逐日累积。
"""
import json
import os
import time
from collections import deque
from datetime import datetime, timedelta

import akshare as ak
import pandas as pd
import requests

from . import store
from .data import (CACHE_DIR, EM_LIST_HOSTS, UT_LIST, UT_TRENDS, _EM_HEADERS,
                   accumulate_minute, em_get_json, em_kline, em_trends,
                   normalize_ohlc, resample_minute_from5, resample_weekly,
                   retry_call)
from .log import get_logger
from .performance import timed
from infrastructure.market_data.providers.registry import get_market_data_provider
from infrastructure.market_data.source_guard import CRITICAL, EASTMONEY, SourceUnavailableError
from .store import is_trading_time, ttl as _ttl

_sina = get_market_data_provider("sina")
_tencent = get_market_data_provider("tencent")

log = get_logger("bonds")

_MAP_FILE = os.path.join(CACHE_DIR, "bond_stock_map.json")
_INDUSTRY_FILE = os.path.join(CACHE_DIR, "stock_industry.json")
_BOARD_FILE = os.path.join(CACHE_DIR, "board_names.json")
_spot_history = deque(maxlen=60)  # (timestamp, {code: price})，用于算涨速

# 列表类 TTL（审计 B5）：比价表顺序抓 7 页，P99 可达 20~30s。TTL 必须大于抓取耗时，
# 否则缓存刚写入就过期，每个请求都在重新全价抓取（线上 /api/bonds 曾达 26.88s）。
SPOT_TTL = 15
COMPARISON_TTL = 60


def _bond_symbol(code: str) -> str:
    return ("sh" if code.startswith("11") else "sz") + code


def _local_comparison() -> pd.DataFrame:
    """本地比价表沉淀（盘外/失败时用，不走网络）。"""
    df, _ = store.load_snapshot("bond_comparison")
    # 旧快照可能是 int64 代码（修复 2026-11-19 前落盘的）：读出时统一归一
    if not df.empty and df["code"].dtype != object:
        df["code"] = df["code"].astype(str)
    return df


SNAPSHOT_STALE_SEC = 24 * 3600   # 快照超过 24h = 当日收盘没采到（如服务盘中没开机）


def _fetch_sina_spot_df() -> pd.DataFrame:
    """新浪转债全表现价（盘后可用；东财列表接口盘后常被拒，见 2026-11-19 实测）。"""
    df = retry_call(_ak_bond_api("bond_cb_realtime_sina", "bond_zh_hs_cov_spot"))
    df = df[df["symbol"].str.match(r"^(sh11|sz12)")].copy()
    out = pd.DataFrame({
        "code": df["symbol"].str[2:].astype(str),
        "name": df["name"].astype(str),
        "price": pd.to_numeric(df["trade"], errors="coerce"),
        "chg_pct": pd.to_numeric(df["changepercent"], errors="coerce"),
        "open": pd.to_numeric(df["open"], errors="coerce"),
        "high": pd.to_numeric(df["high"], errors="coerce"),
        "low": pd.to_numeric(df["low"], errors="coerce"),
        "volume": pd.to_numeric(df["volume"], errors="coerce"),
        "amount": pd.to_numeric(df["amount"], errors="coerce"),
    })
    return out[out["price"] > 0].reset_index(drop=True)


def _freshen_if_stale(local: pd.DataFrame) -> pd.DataFrame:
    """盘后兜底：比价快照过旧（当日收盘没采到）时用新浪收盘价刷新价格列。

    只刷 price/chg_pct——溢价率/转股价值/正股行情等字段盘后不变，沿用旧值；
    新浪也失败时原样返回旧快照（绝不抛错阻断调用方）。成功则回写快照，
    snapshot_age 归零，同批次后续读者直接走快照不再重复拉新浪。
    """
    global _last_good_comp, _last_good_comp_at
    try:
        age = store.snapshot_age("bond_comparison")
        if age is not None and age < SNAPSHOT_STALE_SEC:
            return local
        fresh = _fetch_sina_spot_df()
        if fresh.empty:
            return local
        merged = local.drop(columns=["price", "chg_pct"]).merge(
            fresh[["code", "price", "chg_pct"]], on="code", how="left")
        # 新浪漏掉的券（停牌等）保留旧价
        merged["price"] = merged["price"].fillna(local["price"])
        merged["chg_pct"] = merged["chg_pct"].fillna(local["chg_pct"])
        _last_good_comp, _last_good_comp_at = merged, time.monotonic()
        store.save_snapshot("bond_comparison", merged)
        log.info("盘后兜底：比价表已用新浪收盘价刷新（%d 行，价格覆盖 %d）",
                 len(merged), int(merged["price"].notna().sum()))
        return merged
    except Exception as exc:
        log.warning("新浪收盘价兜底失败，沿用本地快照：%s", exc)
        return local


def _spot_from_comparison(comp: pd.DataFrame) -> pd.DataFrame:
    """比价表 -> 实时快照同构表（盘前/盘外/新浪空数据时的统一回退口径）。"""
    df = comp.rename(columns={"price": "trade", "chg_pct": "changepercent"})
    df = df[df["trade"] > 0][["code", "name", "trade", "changepercent",
                             "open", "high", "low", "volume", "amount"]].copy()
    return df.sort_values("amount", ascending=False).reset_index(drop=True)


def _ak_bond_api(*names):
    """兼容AKShare 1.20.41+接口统一命名；优先使用当前名称，旧名称仅作兼容。"""
    for name in names:
        func = getattr(ak, name, None)
        if callable(func):
            return func
    raise AttributeError("AKShare缺少可转债接口：" + "/".join(names))


def fetch_bond_spot() -> pd.DataFrame:
    """全市场转债实时快照（新浪），过滤交易所公募转债，按成交额降序。

    非交易时段直读本地沉淀（审计 B5）：盘外行情不变，重复走网络只是白付延迟。
    盘前/接口空数据时回退东财比价表（最近收盘价）。
    """
    def _fetch():
        if not is_trading_time():
            local = _local_comparison()
            if not local.empty:
                return _spot_from_comparison(local)
        try:
            df = retry_call(_ak_bond_api("bond_cb_realtime_sina", "bond_zh_hs_cov_spot"))
            df = df[df["symbol"].str.match(r"^(sh11|sz12)")].copy()
            for c in ["trade", "changepercent", "open", "high", "low", "volume", "amount"]:
                df[c] = pd.to_numeric(df[c], errors="coerce")
            df = df[df["trade"] > 0]
        except Exception as exc:
            # 盘中接口瞬断/限流：回退比价表/本地沉淀，绝不因数据源 500 挂掉列表页
            log.warning("实时快照抓取失败，回退比价表口径：%s", exc)
            df = pd.DataFrame()
        if len(df) < 50:
            df = _spot_from_comparison(fetch_comparison())
        else:
            df = df.sort_values("amount", ascending=False).reset_index(drop=True)
        _spot_history.append((time.time(), dict(zip(df["code"], df["trade"], strict=False))))
        return df
    return _ttl("bond_spot", SPOT_TTL, _fetch)


def velocity_pct(code: str, minutes: int = 1):
    """涨速：相对 N 分钟前快照的涨幅%。快照不足返回 None。"""
    if len(_spot_history) < 2:
        return None
    now_ts, now_prices = _spot_history[-1]
    if code not in now_prices:
        return None
    target = now_ts - minutes * 60
    past = None
    for ts, prices in _spot_history:
        if ts <= target and code in prices:
            past = prices[code]
    if past is None or past <= 0:
        return None
    return round((now_prices[code] / past - 1) * 100, 3)


def record_spot_prices(prices: dict) -> None:
    """外部喂一份 {code: 现价} 快照进涨速历史（10 秒同步线程用，
    让 velocity_pct 的粒度从「新浪快照 15s」提到「同步线程 10s」）。"""
    if prices:
        _spot_history.append((time.time(), dict(prices)))


# 最近一次成功比价表（进程内）：网络失败时回退，避免每次 TTL 过期重付
# 整轮 7 页 × 多镜像重试风暴（实测 RemoteDisconnected 时 5s+/次，quad 延迟元凶）
_last_good_comp = None
_last_good_comp_at = 0.0
# 最近一次「真实网络成功」的单调时钟：10 秒同步线程据此判断本轮结果是否新鲜，
# 降级副本（陈旧几分钟）不追加进 market_tick，避免同一份旧数据反复落库
_comp_net_ok_at = 0.0
# 失败副本最大可服时限：超过后宁可抛错也不给太陈旧的数据
_STALE_COMP_MAX_SEC = 600.0
# 比价表重建结果少于此行数视为数据源异常，拒绝落库（全市场约 320 只）
MIN_COMPARISON_ROWS = 50


def _snapshot_is_current() -> bool:
    """本地比价快照是否已反映"此刻能拿到的最新行情"。

    判据：交易日 09:30 之后，快照不得早于当天 09:30（午休时即上午收盘价）；其余时段
    不得早于最近一个已收盘交易日的 15:00。不满足就真实抓取（东财不可用时由新浪重建）。
    2026-11-25 实测的两起后果：收盘后未补采，页面前一晚一直显示 13:54 的成交价；
    11-24 午休的手动扫描（不受"非交易时段不自动扫描"闸门限制）用的是前一天的收盘价，
    却以"实时"预警的名义发出。
    """
    _, updated_at = store.load_snapshot("bond_comparison")
    if not updated_at:
        return False
    now = datetime.now()
    if store.is_trading_day(now.date()) and (now.hour, now.minute) >= (9, 30):
        required = pd.Timestamp(now.date()) + pd.Timedelta(hours=9, minutes=30)
    else:
        required = pd.Timestamp(store.last_trading_day(now)) + pd.Timedelta(hours=15)
    return pd.Timestamp(updated_at) >= required


def comparison_last_ok_age() -> float | None:
    """比价表距上次真实网络成功的秒数；进程内从未成功过返回 None。"""
    import time as _time
    if _comp_net_ok_at <= 0:
        return None
    return _time.monotonic() - _comp_net_ok_at


@timed("market.fetch_comparison")
def fetch_comparison(force: bool = False) -> pd.DataFrame:
    """东财可转债比价表（全量分页）：溢价率/转股价值/正股行情，一次刷新全市场。

    失败降级链（性能优化 2026-11-16）：最近成功副本（≤10 分钟）→ 本地快照 → 抛错。
    force=True（10 秒同步线程）：跳过 TTL 直接真实抓取并写穿缓存，普通读者无感。
    """
    import time as _time

    def _fetch():
        global _last_good_comp, _last_good_comp_at, _comp_net_ok_at
        if not is_trading_time() and not force:
            local = _local_comparison()
            # 行数不足的残缺快照不算"最新"：它的时间戳再新也不能当现价用
            if (not local.empty and len(local) >= MIN_COMPARISON_ROWS
                    and _snapshot_is_current()):
                return local
            # 快照缺失，或早于此刻能拿到的最新行情（盘中停机、收盘后未补采、交易日午休
            # 而快照还是前一天的）：真实抓取。否则盘外会把某个旧时刻的价格当"现价"。
        # 7 页相互独立 → 并行抓取（性能优化 2026-11-16）：串行 7 页在劣化网络上
        # 实测 4s+/轮（60s TTL 每过期一次付一次），并行后墙钟 ≈ 最慢一页
        from concurrent.futures import ThreadPoolExecutor

        def _page(pn: int):
            params = {"pn": str(pn), "pz": "100", "po": "1", "np": "1",
                      "ut": UT_LIST, "fltt": "2", "invt": "2",
                      "fid": "f243", "fs": "b:MK0354",
                      "fields": "f2,f3,f5,f6,f12,f14,f15,f16,f17,f229,f230,f232,f234,f235,f236,f237"}
            # 比价表是实时行情总入口（tick/预警/止损都靠它）：数据源受限时最高优先
            j = em_get_json("/api/qt/clist/get", params, hosts=EM_LIST_HOSTS,
                            priority=CRITICAL)
            return (j.get("data") or {}).get("diff") or []

        with ThreadPoolExecutor(max_workers=2, thread_name_prefix="comp") as ex:
            pages = list(ex.map(_page, range(1, 8)))
        rows = []
        for diff in pages:            # 保持页序，遇到空页截断（与串行语义一致）
            if not diff:
                break
            rows.extend(diff)
        df = pd.DataFrame(rows).rename(columns={
            "f12": "code", "f14": "name", "f2": "price", "f3": "chg_pct",
            "f5": "volume", "f6": "amount", "f15": "high", "f16": "low", "f17": "open",
            "f229": "stock_price", "f230": "stock_chg", "f232": "stock_code",
            "f234": "stock_name", "f235": "convert_price",
            "f236": "convert_value", "f237": "premium"})
        # 代码统一字符串：纯数字代码会被 pandas 推成 int64，而所有查找方
        # （_bond_price/止损监控/velocity）都拿 SQLite/API 的字符串代码比对，
        # 类型失配会让 == 与 in 永远落空（2026-11-19 持仓现价全 "-" 根因）
        df["code"] = df["code"].astype(str)
        for c in ["price", "chg_pct", "volume", "amount", "high", "low", "open",
                  "stock_price", "stock_chg", "convert_price", "convert_value", "premium"]:
            df[c] = pd.to_numeric(df[c], errors="coerce")
        df = df.drop_duplicates("code").reset_index(drop=True)
        # 不完整分页不能覆盖全市场快照/标的池；宁可触发新浪或本地副本回退。
        if len(df) < MIN_COMPARISON_ROWS:
            raise ValueError(
                f"东财可转债比价表仅返回 {len(df)} 行（最低要求 {MIN_COMPARISON_ROWS}），拒绝落库")
        invalid_price = df["price"].isna() | (df["price"] <= 0)
        if invalid_price.mean() > 0.20:
            raise ValueError("东财可转债比价表价格字段异常比例超过20%，拒绝落库")
        if invalid_price.any():
            log.warning("东财可转债比价表过滤 %d 行无效价格数据", int(invalid_price.sum()))
            df = df.loc[~invalid_price].reset_index(drop=True)
        if len(df) < MIN_COMPARISON_ROWS:
            raise ValueError(
                f"过滤无效价格后仅剩 {len(df)} 行（最低要求 {MIN_COMPARISON_ROWS}），拒绝落库")
        store.save_universe(df)
        store.save_snapshot("bond_comparison", df)
        _last_good_comp, _last_good_comp_at = df, _time.monotonic()
        _comp_net_ok_at = _time.monotonic()
        return df

    def _fetch_with_fallback():
        try:
            return _fetch()
        except Exception as exc:
            # 数据源熔断/让位已由 source_guard 统一告警，这里降到 INFO（否则受限期间每轮刷屏）
            emit = log.info if isinstance(exc, SourceUnavailableError) else log.warning
            # 东财不可用：先用新浪重建比价表（另一家数据源，实时性不打折），
            # 新浪也不可用再试腾讯（第三家基础设施），全部失败才退到旧副本
            try:
                rebuilt = _fetch_sina_comparison()
            except Exception as sina_exc:
                emit("比价表抓取失败（%s），新浪重建也失败：%s", str(exc)[:120], sina_exc)
                try:
                    rebuilt = _fetch_tencent_comparison()
                except Exception as tx_exc:
                    emit("新浪、腾讯重建均失败（%s），回退本地副本", str(tx_exc)[:120])
                else:
                    log.info("东财与新浪比价表均不可用，已用腾讯重建 %d 行", len(rebuilt))
                    return rebuilt
            else:
                log.info("东财比价表不可用（%s），已用新浪重建 %d 行", str(exc)[:80], len(rebuilt))
                return rebuilt
            # 最近成功副本（≤10 分钟）优先：陈旧几分钟可接受，
            # 每次请求重付 5s 重试风暴不可接受
            if _last_good_comp is not None and _time.monotonic() - _last_good_comp_at < _STALE_COMP_MAX_SEC:
                emit("比价表抓取失败，回退 %.0f 分钟前的成功副本：%s",
                     (_time.monotonic() - _last_good_comp_at) / 60, exc)
                return _last_good_comp
            local = _freshen_if_stale(_local_comparison())
            if not local.empty:
                emit("比价表抓取失败且无进程内副本，回退本地快照：%s", exc)
                return local
            raise

    return _ttl("bond_comparison", COMPARISON_TTL, _fetch_with_fallback, force=force)


def _fetch_alt_comparison(alt) -> pd.DataFrame:
    """用备用行情源模块（新浪/腾讯同接口族）重建比价表（2026-12-14 泛化）。

    与东财比价表同口径：转债成交量「手」，涨跌幅、溢价率为百分数。转债与正股行情都取
    备用源批量报价，代码来自系统自己的转债清单；转股价同样取自清单（每日由比价表刷新，
    除权除息外基本不变），据此算转股价值与溢价率。

    参数:
        alt: 提供 bond_quotes()/stock_quotes() 的源模块（sina_source 或 tencent_source）。
    """
    global _last_good_comp, _last_good_comp_at, _comp_net_ok_at
    universe = store.load_universe()[["code", "stock_code", "stock_name", "convert_price"]]
    universe = universe.drop_duplicates("code").copy()
    universe["code"] = universe["code"].astype(str)
    universe["stock_code"] = universe["stock_code"].fillna("").astype(str)
    spot = alt.bond_quotes(universe["code"].tolist(), priority=CRITICAL)
    if spot.empty:
        raise ValueError(f"{alt.__name__} 转债行情为空")
    df = spot.merge(universe, on="code", how="left")
    stock_codes = sorted(c for c in universe["stock_code"] if c)
    quotes = alt.stock_quotes(stock_codes, priority=CRITICAL)
    df["stock_price"] = pd.to_numeric(
        df["stock_code"].map(lambda s: (quotes.get(s) or {}).get("price")), errors="coerce")
    df["stock_chg"] = pd.to_numeric(
        df["stock_code"].map(lambda s: (quotes.get(s) or {}).get("chg_pct")), errors="coerce")
    convert_price = pd.to_numeric(df["convert_price"], errors="coerce")
    df["convert_value"] = 100.0 / convert_price * df["stock_price"]
    df["premium"] = (df["price"] / df["convert_value"] - 1.0) * 100.0
    df = df.dropna(subset=["price"]).drop_duplicates("code").reset_index(drop=True)
    # 残缺结果不得落库：2026-11-25 一次只重建出 2 行的结果被存成快照，整张比价表随之变成 2 行
    if len(df) < MIN_COMPARISON_ROWS:
        raise ValueError(f"{alt.__name__} 重建比价表只有 {len(df)} 行（清单 {len(universe)} 只），"
                         f"疑似数据源异常，拒绝落库")
    store.save_snapshot("bond_comparison", df)
    _last_good_comp, _last_good_comp_at = df, time.monotonic()
    _comp_net_ok_at = time.monotonic()
    return df


def _fetch_sina_comparison() -> pd.DataFrame:
    """新浪重建入口（保留原名：既有测试与降级链按此名引用）。"""
    return _fetch_alt_comparison(_sina)


def _fetch_tencent_comparison() -> pd.DataFrame:
    """腾讯重建入口：东财→新浪→腾讯三级降级的第三级（2026-12-14 上线）。"""
    return _fetch_alt_comparison(_tencent)


def _index_secid(code: str) -> str:
    # 显式 secid：akshare 代码表缺失时按 0.000001 兜底，会把上证指数错认成平安银行
    return ("1." if code == "000001" else "0.") + code


def fetch_index_minute(code: str, period: str = "15", page_limit: int | None = None) -> pd.DataFrame:
    """指数分钟线（东财），code: 000001 / 399006。按所选周期取数，本地沉淀 + 缺口精确回补。"""
    secid = _index_secid(code)

    def _window(beg: str, end: str) -> pd.DataFrame:
        try:
            if period == "1":
                df = em_trends(secid)
                return df if beg == "0" else df[df["datetime"] >= pd.to_datetime(beg)]
            return em_kline(secid, str(period), fq="1", beg=beg, end=end)
        except Exception as exc:
            # 东财不可用 → 新浪（另一家数据源；指数成交量在 sina_source 出口换算为手）
            log.info("index %s %s分钟 东财不可用，改用新浪：%s", code, period, exc)
            try:
                return _sina.minute_window("index", ("sh" if code == "000001" else "sz") + code,
                                           int(period), beg, end)
            except Exception as sina_exc:
                # 新浪也失败 → 腾讯指数分钟线（成交量已是手口径）
                log.info("index %s %s分钟 新浪失败（%s），改用腾讯", code, period, sina_exc)
                return _tencent.minute_window(
                    "index", ("sh" if code == "000001" else "sz") + code,
                    int(period), beg, end)

    return accumulate_minute("index", code, period, _window, page_limit=page_limit)


def fetch_sector_minute(industry: str, period: str = "1") -> pd.DataFrame:
    """行业板块分钟线（东财，secid=90.BKxxxx）：1分钟走分时接口，本地沉淀。

    与日线共用 match_sector 归一；板块 secid 的行情结构同个股。
    """
    sector = match_sector(industry)
    if not sector:
        return pd.DataFrame()
    secid = f"90.{_board_map()[sector]}"

    def _window(beg: str, end: str) -> pd.DataFrame:
        if period == "1":
            df = em_trends(secid)
            return df if beg == "0" else df[df["datetime"] >= pd.to_datetime(beg)]
        return em_kline(secid, str(period), fq="0", beg=beg, end=end)

    return accumulate_minute("sector", sector, period, _window)


def sync_bond_profiles() -> dict:
    """转债档案库批量同步（用户 2026-11-17）：静态层一次拉全+定期增量。

    东财 datacenter RPT_BOND_CB_LIST 全量历史（~1067 只，含已退市）：
    - status 由 DELIST_DATE 判定（非空=已退市）——退市转债保留档案不删除
      （历史回测/持仓溯源还要用）；
    - 正股代码/名称直接来自档案接口；行业由 sync_stock_industries 单独补全；
    - 动态数据（现价/涨幅/溢价率/双低/换手率）不落档案——走 spot/comparison
      TTL 实时机制（用户规则：静态档案不变，只定期刷动态）。
    返回统计 {total, delisted, upserted}。"""
    from . import store as _store
    from infrastructure.market_data.http_client import http_get_json
    total, upserted = 0, 0
    page = 1
    while page <= 5:   # 1067 只 / 每页 500 → 3 页，5 页保险
        try:
            r = http_get_json(
                "https://datacenter-web.eastmoney.com/api/data/v1/get",
                params={"reportName": "RPT_BOND_CB_LIST", "columns": "ALL",
                        # quoteColumns 拼接当期转股价（TRANSFER_PRICE）——ALL 列里为 None
                        "quoteColumns": "f235~10~SECURITY_CODE~TRANSFER_PRICE,"
                                        "f2~10~CONVERT_STOCK_CODE~CONVERT_STOCK_PRICE",
                        "pageSize": "500", "pageNumber": str(page),
                        "sortColumns": "SECURITY_CODE", "sortTypes": "1"},
                timeout=20)
        except Exception as exc:
            log.warning("转债档案第 %s 页拉取失败：%s", page, exc)
            break
        data = ((r.get("result") or {}).get("data")) or []
        if not data:
            break
        rows = []
        for it in data:
            code = str(it.get("SECURITY_CODE") or "").zfill(6)
            if not code:
                continue
            delist = (it.get("DELIST_DATE") or "").split(" ")[0] or None
            rows.append({
                "code": code,
                "name": str(it.get("SECURITY_NAME_ABBR") or ""),
                "status": "delisted" if delist else "active",
                "listing_date": (it.get("LISTING_DATE") or "").split(" ")[0] or None,
                "delist_date": delist,
                "expire_date": (it.get("EXPIRE_DATE") or "").split(" ")[0] or None,
                "rating": it.get("RATING") or None,
                "issue_scale": it.get("ACTUAL_ISSUE_SCALE"),
                "coupon_ir": it.get("COUPON_IR"),
                # 当期转股价（quote 列）优先，回退初始转股价
                "convert_price": it.get("TRANSFER_PRICE") or it.get("INITIAL_TRANSFER_PRICE"),
                "stock_code": str(it.get("CONVERT_STOCK_CODE") or "").zfill(6) or None,
                "stock_name": it.get("SECURITY_SHORT_NAME") or None,
            })
        if rows:
            _store.upsert_bond_profiles(rows)
            upserted += len(rows)
        total = int((r.get("result") or {}).get("count") or 0)
        page += 1
    stats = _store.profile_stats()
    sync_complete = bool(total > 0 and upserted >= total)
    log.info("转债档案同步完成：接口 total=%s upsert=%s complete=%s 库内=%s "
             "(active=%s delisted=%s industry=%s)",
             total, upserted, sync_complete, stats["total"], stats["active"],
             stats["delisted"], stats["with_industry"])
    return {**stats, "source_total": total, "upserted": upserted,
            "sync_complete": sync_complete}


def sync_stock_industries() -> int:
    """仅同步当前有效可转债关联正股的行业映射，不再遍历全市场板块成分股。

    范围由 bond_profile 的有效状态计算；退市/到期档案只用于历史回溯，
    不会扩张当前正股或板块采集范围。行业缺失时按目标正股逐只查询 F10。
    """
    from .data_scope import effective_bond_stock_scope
    from . import store as _store

    scope = effective_bond_stock_scope()
    stock_codes = set(scope["stock_codes"])
    if not stock_codes:
        log.warning("正股行业同步跳过：当前有效可转债档案没有可用的关联正股代码")
        return 0

    # 档案已知行业优先，减少对同一正股的重复 F10 请求。
    cache = {str(code).zfill(6): str(industry)
             for code, industry in scope.get("stock_industries", {}).items()
             if str(code).zfill(6) in stock_codes and industry and industry != "未知"}
    if os.path.exists(_INDUSTRY_FILE):
        try:
            with open(_INDUSTRY_FILE, encoding="utf-8") as f:
                old = json.load(f)
            if isinstance(old, dict):
                # 清理旧版本全市场扫描留下的非目标代码，避免其继续污染默认数据域。
                for code, industry in old.items():
                    normalized = str(code).zfill(6)
                    if normalized in stock_codes and industry:
                        cache.setdefault(normalized, str(industry))
        except Exception as exc:
            log.warning("正股行业缓存读取失败，将按当前有效正股范围重建：%s", exc)

    before = dict(cache)
    for stock_code in sorted(stock_codes):
        if cache.get(stock_code) and cache[stock_code] != "未知":
            continue
        try:
            industry = fetch_stock_industry(stock_code)
        except Exception as exc:
            log.warning("正股 %s 行业信息获取失败：%s", stock_code, exc)
            continue
        if industry and industry != "未知":
            cache[stock_code] = industry

    # 只持久化当前有效正股集合；不把全市场板块成分重新下载进来。
    cache = {code: value for code, value in cache.items()
             if code in stock_codes and value and value != "未知"}
    with open(_INDUSTRY_FILE, "w", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False, indent=1)

    try:
        _store.upsert_industry_bulk(cache)
    except Exception as exc:
        log.warning("正股行业映射写入转债档案失败：%s", exc)

    changed = sum(1 for code, value in cache.items() if before.get(code) != value)
    log.info("有效可转债关联正股行业同步完成：有效转债=%d，目标正股=%d，已映射=%d，新增/变更=%d",
             scope["bond_count"], len(stock_codes), len(cache), changed)
    return changed

def fetch_stock_industry(stock_code: str) -> str:
    """东财 F10 行业（akshare 该接口当前有列数 bug，直接调 F10），磁盘缓存。"""
    cache = {}
    if os.path.exists(_INDUSTRY_FILE):
        with open(_INDUSTRY_FILE, encoding="utf-8") as f:
            cache = json.load(f)
    if stock_code in cache:
        return cache[stock_code]
    prefix = "SH" if stock_code.startswith("6") else ("BJ" if stock_code.startswith(("4", "8")) else "SZ")
    try:
        from infrastructure.market_data.http_client import http_get_json
        j = retry_call(lambda: http_get_json(
            "https://emweb.securities.eastmoney.com/PC_HSF10/CompanySurvey/PageAjax",
            params={"code": f"{prefix}{stock_code}"}, timeout=15))
        industry = (j.get("jbzl") or [{}])[0].get("INDUSTRYCSRC1", "") or "未知"
    except Exception:
        industry = "未知"
    cache[stock_code] = industry
    with open(_INDUSTRY_FILE, "w", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False, indent=1)
    store.set_industry(stock_code, industry)
    return industry


def _board_map() -> dict:
    """东财行业板块 名称->代码。分页直连（akshare接口受clist分页上限与镜像失效影响），每日缓存。

    失败降级（性能优化 2026-11-16）：刷新失败时回退陈旧磁盘缓存（板块映射
    日级几乎不变）。旧实现日期不匹配即重抓且失败不落盘——网络劣化期实测
    3 页 × 10.8s = 32s/请求，且每个 quad 请求重复付（cProfile 定位）。
    """
    stale = None
    if os.path.exists(_BOARD_FILE):
        try:
            with open(_BOARD_FILE, encoding="utf-8") as f:
                payload = json.load(f)
            if payload.get("date") == datetime.now().strftime("%Y-%m-%d") and "codes" in payload:
                return payload["codes"]
            stale = payload.get("codes")
        except Exception:
            pass
    # 进程内失败冷却：刷新失败后 5 分钟内直接用陈旧缓存，不再重试网络
    # （劣化网络下每次重试 3 页 × 多镜像 ≈ 8s+/请求）
    import time as _time
    global _board_fail_until
    now_mono = _time.monotonic()
    if stale and now_mono < _board_fail_until:
        return stale
    rows = []
    try:
        for pn in range(1, 8):
            params = {"pn": str(pn), "pz": "100", "po": "1", "np": "1",
                      "ut": UT_LIST, "fltt": "2", "invt": "2",
                      "fid": "f3", "fs": "m:90 t:2 f:!50", "fields": "f12,f14"}
            # 有陈旧兜底时用短超时（4s）：宁可快点回退也不拖住 quad 请求
            j = em_get_json("/api/qt/clist/get", params, hosts=EM_LIST_HOSTS,
                            timeout=4.0 if stale else 15.0)
            diff = (j.get("data") or {}).get("diff") or []
            if not diff:
                break
            rows.extend(diff)
    except Exception as exc:
        if stale:
            _board_fail_until = now_mono + 300.0
            log.warning("板块映射刷新失败，回退磁盘缓存（%d 个）并冷却 300s：%s",
                        len(stale), exc)
            return stale
        raise
    if not rows and stale:      # 接口返回空也回退，不写空表
        return stale
    codes = {r["f14"]: r["f12"] for r in rows}
    with open(_BOARD_FILE, "w", encoding="utf-8") as f:
        json.dump({"date": datetime.now().strftime("%Y-%m-%d"),
                   "names": list(codes), "codes": codes}, f, ensure_ascii=False)
    return codes


_board_fail_until = 0.0

_SECTOR_ALIAS = {"货币金融服务": "银行", "资本市场服务": "证券", "保险业": "保险",
                 "其他金融业": "多元金融", "软件和信息技术服务业": "软件开发"}


def match_sector(industry: str) -> str | None:
    """F10证监会行业（如 制造业-专用设备制造业）-> 东财行业板块名（专用设备）。"""
    if not industry or industry == "未知":
        return None
    part = industry.split("-")[-1]
    names = list(_board_map())
    if part in _SECTOR_ALIAS:
        return _SECTOR_ALIAS[part] if _SECTOR_ALIAS[part] in names else None
    cands = [n for n in names if n in industry or n in part]
    if cands:
        return max(cands, key=len)

    def lcs_len(a, b):
        return max((j - i for i in range(len(a)) for j in range(i + 2, len(a) + 1)
                    if a[i:j] in b), default=0)
    score, best = 0, None
    for n in names:
        s = lcs_len(n, part)
        if s > score:
            score, best = s, n
    return best if score >= 2 else None


def fetch_sector_daily(industry: str) -> pd.DataFrame:
    """东财行业板块历史日线（直连push2his），本地沉淀，每日最多抓一次、增量续抓。"""
    sector = match_sector(industry)
    if not sector:
        return pd.DataFrame()
    df = store.load_daily("sector", sector)
    if len(df) and df["date"].max().date() >= store.last_trading_day():
        return df
    if len(df) and store.fetched_today(f"sector_{sector}"):
        return df
    start = (df["date"].max() + timedelta(days=1)).strftime("%Y%m%d") if len(df) else "20240101"
    params = {"secid": f"90.{_board_map()[sector]}", "ut": UT_TRENDS,
              "fields1": "f1,f2,f3,f4,f5,f6", "fields2": "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61",
              "klt": "101", "fqt": "0", "beg": start, "end": datetime.now().strftime("%Y%m%d")}
    try:
        j = em_get_json("/api/qt/stock/kline/get", params)
        klines = (j.get("data") or {}).get("klines") or []
        new = pd.DataFrame([item.split(",")[:6] for item in klines],
                           columns=["日期", "开盘", "收盘", "最高", "最低", "成交量"])
        store.merge_daily("sector", sector, normalize_ohlc(new, "date"))
    except Exception as exc:
        log.warning("板块 %s 日线增量抓取失败（beg=%s）：%s", sector, start, exc)
        if df.empty:
            raise
    store.mark_fetched(f"sector_{sector}")
    return store.load_daily("sector", sector)


def _validate_minute_source_frame(raw, source: str, beg: str, end: str) -> pd.DataFrame:
    """在数据源切换前完成统一校验，防止HTTP成功/空DataFrame阻断备用源。"""
    if raw is None or not isinstance(raw, pd.DataFrame) or raw.empty:
        raise ValueError(f"{source} 返回空分钟线")
    df = normalize_ohlc(raw, "datetime")
    if df.empty:
        raise ValueError(f"{source} 标准化后无有效分钟线")
    required = ["datetime", "open", "high", "low", "close", "volume"]
    if any(name not in df.columns for name in required):
        raise ValueError(f"{source} 分钟线字段不完整")
    invalid = (
        (df["high"] < df["low"])
        | (df["open"] < df["low"]) | (df["open"] > df["high"])
        | (df["close"] < df["low"]) | (df["close"] > df["high"])
        | (df["volume"] < 0)
    )
    if invalid.any():
        raise ValueError(f"{source} 分钟线存在 {int(invalid.sum())} 根OHLC/成交量异常bar")
    if beg != "0":
        begin = pd.to_datetime(beg).normalize()
        finish = pd.to_datetime(end).normalize() + pd.Timedelta(days=1)
        df = df[(df["datetime"] >= begin) & (df["datetime"] < finish)]
    df = df.drop_duplicates("datetime").sort_values("datetime").reset_index(drop=True)
    if df.empty:
        raise ValueError(f"{source} 在请求日期窗口内无分钟线")
    return df


def fetch_bond_minute(code: str, period: str = "15", page_limit: int | None = None) -> pd.DataFrame:
    """转债分钟线：东财主源→AKShare兼容端点→新浪异源兜底→本地累计。

    每个源必须先通过字段、OHLC、成交量和日期窗口校验，空响应/坏数据不能被当作成功。
    熔断/明确拒绝时不再尝试同源AKShare端点，避免绕过同一数据源的熔断保护。
    """
    if str(period) not in {"1", "5", "15", "30", "60"}:
        raise ValueError(f"不支持的转债分钟周期：{period}")
    secid = _bond_secid(code)
    source_used = {"source": "eastmoney_push2his", "unit": "手",
                   "mode": "per_bar", "period": str(period)}

    def _window(beg: str, end: str) -> pd.DataFrame:
        errors = []
        try:
            raw = em_kline(secid, str(period), fq="0", beg=beg, end=end)
            checked = _validate_minute_source_frame(raw, "东财push2his", beg, end)
            source_used["source"] = "eastmoney_push2his"
            return checked
        except Exception as exc:
            errors.append(exc)
            log.info("转债 %s %s分钟 东财主源失败/数据无效：%s", code, period, exc)

        # AKShare 端点仍属于东财体系，只在没有触发全局熔断/让位时做一次兼容尝试。
        if not any(isinstance(exc, SourceUnavailableError) for exc in errors):
            try:
                span = {} if beg == "0" else {
                    "start_date": pd.to_datetime(beg).strftime("%Y-%m-%d 09:30:00"),
                    "end_date": pd.to_datetime(end).strftime("%Y-%m-%d 15:00:00")}
                minute_api = _ak_bond_api("bond_cb_hist_min_em", "bond_zh_hs_cov_min")
                raw = retry_call(lambda: minute_api(
                    symbol=_bond_symbol(code), period=str(period), adjust="", **span),
                    tries=1, source=EASTMONEY)
                checked = _validate_minute_source_frame(raw, "AKShare东财分钟接口", beg, end)
                source_used["source"] = "akshare_eastmoney_cov_min"
                return checked
            except Exception as exc:
                errors.append(exc)
                log.info("转债 %s %s分钟 AKShare兼容端点失败/数据无效：%s", code, period, exc)

        # 新浪是异源回退；若东财熔断，不能再调用同源镜像，但可以调用新浪。
        try:
            raw = _sina.minute_window("bond", _bond_symbol(code), int(period), beg, end)
            checked = _validate_minute_source_frame(raw, "新浪分钟接口", beg, end)
            source_used["source"] = "sina_kline"
            return checked
        except Exception as exc:
            errors.append(exc)
            log.info("转债 %s %s分钟 新浪失败/数据无效：%s", code, period, exc)

        # 腾讯是第三路异源（成交量已是手口径，2026-12-14 实测校准）
        try:
            raw = _tencent.minute_window("bond", _tencent.bond_symbol(code),
                                         int(period), beg, end)
            checked = _validate_minute_source_frame(raw, "腾讯分钟接口", beg, end)
            source_used["source"] = "tencent_kline"
            return checked
        except Exception as exc:
            errors.append(exc)
            raise RuntimeError(
                f"转债 {code} {period}分钟所有数据源均失败："
                + "；".join(str(item)[:160] for item in errors)
            ) from exc

    if page_limit is None:
        return accumulate_minute("bond", code, period, _window,
                                 volume_metadata=source_used)
    return accumulate_minute("bond", code, period, _window,
                             volume_metadata=source_used, page_limit=page_limit)


def sync_bond_minute_periods(periods=("15", "30"), sleep_sec: float = 0.3) -> dict:
    """全市场转债 15/30 分钟线批量沉淀（2026-12-14 数据源整合，盘后调度）。

    背景：V2 节点声明 required_timeframes=['5m','15m','30m']，但 15m 实测仅 67 只、
    30m 仅 6 只有数据——分钟周期覆盖完全靠用户看图时按需触发。本函数遍历在市清单，
    逐只走 fetch_bond_minute 的「本地优先 + 缺口精确回补」通路，把 15/30m 补齐到
    与 5m 相同的标的覆盖面。

    在市过滤（2026-12-14 重试诊断补充）：universe 快照对已赎回摘牌的券有滞后，
    对退市券抓新分钟线必然三源全空（首轮 14 项失败中 6 只 delisted、1 只无档案、
    1 只停牌待摘）。按 bond_profile.status 与 delist_date 跳过，避免每日调度
    在死券上反复烧请求；档案缺失的新券保留尝试（可能当日入档）。

    限速：每只 sleep_sec + source_guard 令牌桶；单只失败记录不中断整轮。
    参数:
        periods: 需补齐的周期，默认 15/30 分钟。
        sleep_sec: 每只之间的固定间隔秒。
    返回:
        {"periods", "total", "synced", "fail", "skipped_delisted",
         "errors": [前5条错误摘要]}
    """
    universe = store.load_universe()
    codes = sorted(str(c) for c in universe["code"])
    # 档案状态索引：delisted 或已过摘牌日的代码剔除出本轮
    dead: set[str] = set()
    try:
        with store.connect() as conn:
            today = datetime.now().strftime("%Y-%m-%d")
            for (code, status, delist) in conn.execute(
                    "SELECT code, status, delist_date FROM bond_profile"):
                if status == "delisted" or (delist and str(delist)[:10] <= today):
                    dead.add(str(code))
    except Exception as exc:   # noqa: BLE001 - 档案不可用时不过滤，保守全量尝试
        log.warning("转债在市过滤读取档案失败（本轮不过滤）：%s", exc)
    skipped_delisted = len([c for c in codes if c in dead])
    codes = [c for c in codes if c not in dead]
    synced = fail = 0
    errors: list[str] = []
    for period in periods:
        for i, code in enumerate(codes):
            try:
                fetch_bond_minute(code, period)
                synced += 1
            except Exception as exc:   # noqa: BLE001 - 单只/单周期失败不中断整轮
                fail += 1
                if len(errors) < 5:
                    errors.append(f"{period}m {code}: {str(exc)[:80]}")
                log.warning("转债 %s %s分钟批量沉淀失败（%d/%d）：%s",
                            code, period, i + 1, len(codes), str(exc)[:120])
            if sleep_sec > 0:
                time.sleep(sleep_sec)
    log.info("转债多周期分钟线批量沉淀完成：周期=%s 在市=%d 跳过退市=%d 成功=%d 失败=%d",
             list(periods), len(codes), skipped_delisted, synced, fail)
    return {"periods": list(periods), "total": len(codes) * len(periods),
            "synced": synced, "fail": fail, "skipped_delisted": skipped_delisted,
            "errors": errors}


def _bond_secid(code: str) -> str:
    return ("1." if code.startswith("11") else "0.") + code


def fetch_bond_daily(code: str) -> pd.DataFrame:
    """转债日线：本地沉淀优先，每日最多抓一次。
    主源东财直连（新浪接口列名不稳会 KeyError），失败回退新浪；旧CSV缓存自动迁移入库。"""
    df = store.load_daily("bond", code)
    if df.empty:
        path = os.path.join(CACHE_DIR, f"bond_daily_{code}.csv")
        if os.path.exists(path):
            df = pd.read_csv(path, parse_dates=["date"])
            store.merge_daily("bond", code, df)
    if len(df) and df["date"].max().date() >= store.last_trading_day():
        return df
    if len(df) and store.fetched_today(f"bond_daily_{code}"):
        return df
    raw = None
    try:
        raw = em_kline(_bond_secid(code), "101", fq="0")  # 转债无除权，不复权
    except Exception:
        raw = None
    if raw is None or raw.empty:
        try:
            daily_api = _ak_bond_api("bond_cb_daily_sina", "bond_zh_hs_cov_daily")
            raw = retry_call(lambda: normalize_ohlc(daily_api(symbol=_bond_symbol(code)), "date"))
        except Exception as sina_exc:
            # 新浪也失败（2026-12-14 实测其无 UA/Referer 时直接超时）：腾讯第三源兜底。
            # 注意腾讯单次仅回溯约 800 根日线（≈3 年），全史建库仍应等东财/新浪恢复后重取。
            log.info("转债 %s 日线新浪失败（%s），改用腾讯（深度受限约3年）", code, sina_exc)
            raw = normalize_ohlc(_tencent.daily(_tencent.bond_symbol(code), "bond"), "date")
    store.merge_daily("bond", code, raw)
    store.mark_fetched(f"bond_daily_{code}")
    return store.load_daily("bond", code)


@timed("market.fetch_bond_daily_page")
def fetch_bond_daily_page(code: str, limit: int = 500) -> tuple[pd.DataFrame, bool]:
    """同步并返回最近一页日线；只读取最新游标窗口，不物化完整日线历史。"""
    limit = max(100, min(int(limit), 5000))
    latest = store.load_daily_page("bond", code, limit=1)
    last = latest["date"].iloc[-1] if not latest.empty else None
    today = datetime.now()
    if last is not None and pd.Timestamp(last).date() >= store.last_trading_day():
        page = store.load_daily_page("bond", code, limit=limit + 1)
    elif last is not None and store.fetched_today(f"bond_daily_{code}"):
        page = store.load_daily_page("bond", code, limit=limit + 1)
    else:
        # 首次建库按页大小推导有限回溯区间；已有数据只回看 10 天覆盖修订。
        days = max(800, limit * 3) if last is None else 10
        beg = ((pd.Timestamp(last) - pd.Timedelta(days=days)).strftime("%Y%m%d")
               if last is not None else
               (today - pd.Timedelta(days=days)).strftime("%Y%m%d"))
        end = today.strftime("%Y%m%d")
        try:
            raw = em_kline(_bond_secid(code), "101", fq="0", beg=beg, end=end)
        except Exception as exc:
            log.info("转债 %s 日线东财窗口同步失败，尝试新浪：%s", code, exc)
            try:
                daily_api = _ak_bond_api("bond_cb_daily_sina", "bond_zh_hs_cov_daily")
                raw = retry_call(lambda: normalize_ohlc(daily_api(symbol=_bond_symbol(code)), "date"))
                raw = raw[(raw["date"] >= pd.to_datetime(beg)) &
                          (raw["date"] <= pd.to_datetime(end))]
            except Exception as sina_exc:
                # 新浪也失败 → 腾讯窗口兜底（同样受约800根深度限制，缺口由下轮续补）
                log.info("转债 %s 日线新浪失败（%s），改用腾讯窗口", code, sina_exc)
                raw = _tencent.daily(_tencent.bond_symbol(code), "bond")
                raw = raw[(raw["date"] >= pd.to_datetime(beg)) &
                          (raw["date"] <= pd.to_datetime(end))]
        store.merge_daily("bond", code, raw)
        store.mark_fetched(f"bond_daily_{code}")
        page = store.load_daily_page("bond", code, limit=limit + 1)
    has_more = len(page) > limit
    return page.tail(limit).reset_index(drop=True), has_more


@timed("market.fetch_bond_kline_initial_page")
def fetch_bond_kline_initial_page(code: str, period: str, limit: int = 500) -> tuple[pd.DataFrame, bool]:
    """首屏 K 线入口：有限同步 + SQLite 最近页，不返回全历史 DataFrame。"""
    limit = max(100, min(int(limit), 1000))
    if period in ("1", "5"):
        rows = fetch_bond_minute(code, period, page_limit=limit + 1)
    elif period in ("15", "30", "60"):
        factor = int(period) // 5
        base = fetch_bond_minute(code, "5", page_limit=min(5000, (limit + 2) * factor + factor))
        derived = resample_minute_from5(base, int(period)) if not base.empty else base
        legacy = store.load_minute_page("bond", code, period, limit=limit + 1)
        if legacy.empty:
            rows = derived
        elif derived.empty:
            rows = legacy
        else:
            rows = pd.concat(
                [legacy[~legacy["datetime"].isin(derived["datetime"])], derived],
                ignore_index=True,
            ).sort_values("datetime").drop_duplicates("datetime", keep="last")
        rows = rows.tail(limit + 1).reset_index(drop=True)
    elif period == "daily":
        rows, has_more = fetch_bond_daily_page(code, limit)
        return rows, has_more
    elif period == "weekly":
        daily, _ = fetch_bond_daily_page(code, min(1000, limit * 6 + 30))
        rows = resample_weekly(daily) if not daily.empty else daily
        rows = rows.tail(limit + 1).reset_index(drop=True)
    else:
        raise ValueError(f"不支持的转债K线周期：{period}")
    has_more = len(rows) > limit
    return rows.tail(limit).reset_index(drop=True), has_more


def fetch_bond_kline_tail(code: str, period: str, warmup_bars: int = 80) -> pd.DataFrame:
    """最新行情增量计算专用：只同步并读取有限预热窗口。"""
    rows, _ = fetch_bond_kline_initial_page(code, period, max(100, warmup_bars))
    return rows



@timed("market.fetch_bond_kline")
def fetch_bond_kline(code: str, period: str) -> pd.DataFrame:
    """转债K线统一入口（累计架构）：
    1/5分钟直抓沉淀（东财分钟仅给近几日，靠逐日累积变厚）；
    15/30/60 由累计5分钟重采样，并与旧版直抓的原生沉淀取并集
    （东财转债分钟历史浅，早期历史只能靠原生15/30/60沉淀补足）；
    daily 沉淀日线；weekly 由沉淀日线聚合。"""
    if period in ("15", "30", "60"):
        def _rs():
            rs = resample_minute_from5(fetch_bond_minute(code, "5"), int(period))
            legacy = store.load_minute("bond", code, period)
            if legacy.empty:
                return rs
            merged = pd.concat([legacy[~legacy["datetime"].isin(rs["datetime"])], rs],
                               ignore_index=True)
            return merged.sort_values("datetime").reset_index(drop=True)
        return _ttl(f"bond_rs_{code}_{period}", 10, _rs)
    if period == "daily":
        return fetch_bond_daily(code)
    if period == "weekly":
        daily = fetch_bond_daily(code)
        return _ttl(f"bond_kl_{code}_weekly", 60, lambda: resample_weekly(daily))
    return fetch_bond_minute(code, period)



@timed("market.fetch_bond_kline_page")
def fetch_bond_kline_page(code: str, period: str, before: pd.Timestamp | None = None,
                          limit: int = 500) -> tuple[pd.DataFrame, bool]:
    """只从 SQLite 读取指定游标之前的一页历史K线，不触发网络采集或全量 DataFrame。

    15/30/60分钟页将本地5分钟基础Bar按交易时段边界重采样，并与旧版原生周期沉淀合并；
    周线从有界日线窗口聚合。复合主键索引负责定位，返回正序数据和 has_more。
    """
    limit = max(1, min(int(limit), 1000))
    before_text = None
    if before is not None:
        stamp = pd.Timestamp(before)
        if period in ("daily", "weekly"):
            before_text = stamp.strftime("%Y-%m-%d")
        else:
            before_text = stamp.strftime("%Y-%m-%d %H:%M:%S")

    if period == "daily":
        rows = store.load_daily_page("bond", code, before_text, limit + 1)
    elif period == "weekly":
        # 多取若干周，避免窗口左边界切在一周中间；最终只返回 limit+1 根完整周线。
        daily_limit = min(5000, (limit + 3) * 7 + 10)
        daily = store.load_daily_page("bond", code, before_text, daily_limit)
        rows = resample_weekly(daily) if not daily.empty else daily
        if before_text and not rows.empty:
            rows = rows[rows["date"] < pd.Timestamp(before_text)]
        rows = rows.tail(limit + 1).reset_index(drop=True)
    elif period in ("1", "5"):
        rows = store.load_minute_page("bond", code, period, before_text, limit + 1)
    elif period in ("15", "30", "60"):
        factor = int(period) // 5
        legacy = store.load_minute_page("bond", code, period, before_text, limit + 1)
        # 聚合Bar的标签时间是目标周期结束时刻，基础周期中恰好等于游标的
        # 最后一根5分钟Bar也属于该组，所以基础序列游标采用 inclusive。
        base = store.load_minute_page(
            "bond", code, "5", before_text, min(5000, (limit + 3) * factor),
            inclusive=bool(before_text))
        derived = resample_minute_from5(base, int(period)) if not base.empty else base
        if before_text and not derived.empty:
            derived = derived[derived["datetime"] < pd.Timestamp(before_text)]
        if legacy.empty:
            rows = derived
        elif derived.empty:
            rows = legacy
        else:
            rows = pd.concat(
                [legacy[~legacy["datetime"].isin(derived["datetime"])], derived],
                ignore_index=True
            ).sort_values("datetime").drop_duplicates("datetime", keep="last")
        rows = rows.tail(limit + 1).reset_index(drop=True)
    else:
        raise ValueError(f"不支持的转债K线周期：{period}")

    has_more = len(rows) > limit
    return rows.tail(limit).reset_index(drop=True), has_more


def bond_stock_mapping(code: str) -> dict:
    """转债 -> 正股映射（东财基本信息），磁盘缓存。"""
    mapping = {}
    if os.path.exists(_MAP_FILE):
        with open(_MAP_FILE, encoding="utf-8") as f:
            mapping = json.load(f)
    if code in mapping:
        return mapping[code]
    info = retry_call(lambda: ak.bond_zh_cov_info(symbol=code, indicator="基本信息"))
    row = info.iloc[0]
    entry = {"stock_code": str(row["CONVERT_STOCK_CODE"]),
             "bond_name": str(row["SECURITY_NAME_ABBR"])}
    mapping[code] = entry
    with open(_MAP_FILE, "w", encoding="utf-8") as f:
        json.dump(mapping, f, ensure_ascii=False, indent=1)
    return entry


def fetch_indices_spot() -> list[dict]:
    """双指数实时报价（东财ulist直连，akshare内置镜像48.push2已失效）。"""
    def _fetch():
        params = {"secids": "1.000001,0.399006", "fields": "f2,f3,f12,f14",
                  "ut": UT_LIST, "fltt": "2", "invt": "2"}
        try:
            j = em_get_json("/api/qt/ulist.np/get", params, hosts=EM_LIST_HOSTS, timeout=10)
            return [{"code": r["f12"], "name": r["f14"], "price": float(r["f2"]),
                     "chg_pct": float(r["f3"])} for r in (j.get("data") or {}).get("diff") or []]
        except Exception as exc:
            # 东财不可用 → 新浪（指数代码即带前缀的 sh000001 / sz399006）
            log.info("指数实时报价 东财不可用，改用新浪：%s", exc)
            quotes = _sina.index_quotes(["sh000001", "sz399006"])
            return [{"code": sym[2:], "name": q["name"], "price": q["price"], "chg_pct": q["chg_pct"]}
                    for sym, q in quotes.items()]
    return _ttl("indices_spot", 10, _fetch)


def fetch_index_daily(code: str) -> pd.DataFrame:
    """code: 000001(上证) / 399006(创业板指)，本地沉淀，每日最多抓一次。"""
    prefix = "sh" if code == "000001" else "sz"
    df = store.load_daily("index", code)
    if df.empty:
        path = os.path.join(CACHE_DIR, f"index_{prefix}{code}.csv")
        if os.path.exists(path):
            df = pd.read_csv(path, parse_dates=["date"])
            store.merge_daily("index", code, df)
    if len(df) and df["date"].max().date() >= store.last_trading_day():
        return df
    if len(df) and store.fetched_today(f"index_daily_{code}"):
        return df
    # akshare 1.20.44 起 stock_zh_index_daily 更名为 index_zh_daily_sina（环境钉 1.20.65）
    index_daily = getattr(ak, "index_zh_daily_sina", None) or getattr(ak, "stock_zh_index_daily")
    raw = retry_call(lambda: index_daily(symbol=f"{prefix}{code}"))
    store.merge_daily("index", code, normalize_ohlc(raw, "date"))
    store.mark_fetched(f"index_daily_{code}")
    return store.load_daily("index", code)


@timed("market.fetch_index_kline")
def fetch_index_kline_page(code: str, period: str, before: pd.Timestamp | None = None,
                           limit: int = 500) -> tuple[pd.DataFrame, bool]:
    """从 SQLite 按时间游标读取指数历史页，不触发网络采集。"""
    limit = max(1, min(int(limit), 1000))
    before_text = None
    if before is not None:
        stamp = pd.Timestamp(before)
        before_text = stamp.strftime("%Y-%m-%d") if period in ("daily", "weekly") else stamp.strftime("%Y-%m-%d %H:%M:%S")
    if period == "daily":
        rows = store.load_daily_page("index", code, before_text, limit + 1)
    elif period == "weekly":
        daily = store.load_daily_page("index", code, before_text, min(5000, (limit + 3) * 7 + 10))
        rows = resample_weekly(daily) if not daily.empty else daily
        if before_text and not rows.empty:
            rows = rows[rows["date"] < pd.Timestamp(before_text)]
        rows = rows.tail(limit + 1).reset_index(drop=True)
    elif period in ("1", "5"):
        rows = store.load_minute_page("index", code, period, before_text, limit + 1)
    elif period in ("15", "30", "60"):
        factor = int(period) // 5
        base = store.load_minute_page("index", code, "5", before_text,
                                      min(5000, (limit + 3) * factor),
                                      inclusive=bool(before_text))
        rows = resample_minute_from5(base, int(period)) if not base.empty else base
        if before_text and not rows.empty:
            rows = rows[rows["datetime"] < pd.Timestamp(before_text)]
        rows = rows.tail(limit + 1).reset_index(drop=True)
    else:
        raise ValueError(f"不支持的指数K线周期：{period}")
    has_more = len(rows) > limit
    return rows.tail(limit).reset_index(drop=True), has_more


def _index_daily_page(code: str, limit: int, before: pd.Timestamp | None = None):
    """有限同步指数日线，并从 SQLite 读取最近页。"""
    latest = store.load_daily_page("index", code, limit=1)
    last_date = latest["date"].max() if not latest.empty else None
    target = pd.Timestamp(store.last_trading_day())
    if last_date is None or last_date.date() < target.date():
        beg = (last_date - pd.Timedelta(days=10)).strftime("%Y%m%d") if last_date is not None else (pd.Timestamp.now() - pd.Timedelta(days=5 * 365)).strftime("%Y%m%d")
        try:
            raw = em_kline(_index_secid(code), "101", fq="1", beg=beg, end=pd.Timestamp.now().strftime("%Y%m%d"))
            daily = normalize_ohlc(raw, "date")
            if not daily.empty:
                store.merge_daily("index", code, daily)
        except Exception as exc:
            log.info("指数%s日线有限同步失败，使用本地数据：%s", code, exc)
    before_text = pd.Timestamp(before).strftime("%Y-%m-%d") if before is not None else None
    return store.load_daily_page("index", code, before_text, limit + 1)


def fetch_index_kline_initial_page(code: str, period: str, limit: int = 500) -> tuple[pd.DataFrame, bool]:
    """指数K线首屏：有限分钟/日线窗口，不返回全历史 DataFrame。"""
    limit = max(100, min(int(limit), 1000))
    if period in ("1", "5"):
        rows = fetch_index_minute(code, period, page_limit=limit + 1)
    elif period in ("15", "30", "60"):
        factor = int(period) // 5
        base = fetch_index_minute(code, "5", page_limit=min(5000, (limit + 2) * factor + factor))
        rows = resample_minute_from5(base, int(period)) if not base.empty else base
        rows = rows.tail(limit + 1).reset_index(drop=True)
    elif period in ("daily", "weekly"):
        daily_limit = limit + 1 if period == "daily" else min(5000, (limit + 3) * 7 + 10)
        daily = _index_daily_page(code, daily_limit)
        rows = daily if period == "daily" else (resample_weekly(daily) if not daily.empty else daily)
        rows = rows.tail(limit + 1).reset_index(drop=True)
    else:
        raise ValueError(f"不支持的指数K线周期：{period}")
    has_more = len(rows) > limit
    return rows.tail(limit).reset_index(drop=True), has_more


def fetch_index_kline_tail(code: str, period: str, warmup_bars: int = 120) -> pd.DataFrame:
    """指数最新行情增量入口，只同步和读取有限预热窗口。"""
    return fetch_index_kline_initial_page(code, period, max(100, warmup_bars))[0]


def fetch_index_kline(code: str, period: str) -> pd.DataFrame:
    """指数K线统一入口（累计架构）：分钟由5分钟重采样；daily 走沉淀；weekly 由沉淀日线聚合。"""
    if period in ("15", "30", "60"):
        return resample_minute_from5(fetch_index_minute(code, "5"), int(period))
    if period == "daily":
        return fetch_index_daily(code)
    if period == "weekly":
        daily = fetch_index_daily(code)
        return _ttl(f"index_kl_{code}_weekly", 60, lambda: resample_weekly(daily))
    return fetch_index_minute(code, period)


def fetch_stock_spot(code: str) -> dict:
    """正股现价快照。成功 TTL 10s；失败负缓存独立键 60s——数据源瞬断时
    每次 quad 都重试 3 次 ~7s，负缓存让后续请求秒回（price=None 按缺失渲染），
    60s 后自动重试。两键分离：ttl() 的过期判定用调用参数，同键无法双 TTL。"""
    ok_key = f"stock_spot_{code}"
    fail_key = f"stock_spot_fail_{code}"
    fail = store.ttl_get(fail_key)
    if fail is not None:
        return fail
    def _fetch():
        df = retry_call(lambda: ak.stock_bid_ask_em(symbol=code), source=EASTMONEY)
        kv = dict(zip(df["item"], df["value"], strict=False))
        return {"code": code, "price": float(kv.get("最新", 0) or 0),
                "chg_pct": float(kv.get("涨幅", 0) or 0)}
    try:
        r = _ttl(ok_key, 10, _fetch)
        return r
    except Exception as exc:
        fail_r = {"code": code, "price": None, "chg_pct": None, "failed": True}
        log.warning("正股现价抓取失败 %s（负缓存60s）：%s", code, exc)
        store.ttl(fail_key, 60, lambda: fail_r)
        return fail_r


def diagnose_eastmoney_list_sources(timeout: float = 4.0) -> dict:
    """按用户提供的两组 clist 参数，对比东财列表节点；仅诊断，不参与生产行情切换。

    去掉 JSONP callback、浏览器 wbp2u 与动态时间戳；请求第一页验证节点与字段结构。
    使用有限并发，避免单个节点故障导致诊断接口串行等待过久。
    """
    from concurrent.futures import ThreadPoolExecutor
    from infrastructure.market_data.http_client import http_get

    hosts = ("pushlogin.eastmoney.com", "push2.eastmoney.com",
             "80.push2.eastmoney.com", "16.push2.eastmoney.com")
    cases = (
        {
            "key": "basic_quote",
            "label": "基础行情字段",
            "params": {
                "np": "1", "fltt": "1", "invt": "2",
                "fs": "m:1+b:MK0354",
                "fields": "f12,f13,f14,f1,f2,f4,f3,f152,f17,f18,f15,f16,f5,f6",
                "fid": "f3", "pn": "1", "pz": "20", "po": "1",
                "dect": "1", "ut": UT_TRENDS,
            },
            "required": ("f12", "f14", "f2", "f3", "f5", "f6"),
        },
        {
            "key": "convertible_detail",
            "label": "转股与正股关联字段",
            "params": {
                "np": "1", "fltt": "1", "invt": "2",
                "fs": "b:MK0354",
                "fields": "f12,f13,f14,f1,f2,f4,f3,f152,f232,f233,f234,f229,f230,f231,f235,f236,f237,f238,f239,f240,f241,f227,f242,f26,f243",
                "fid": "f243", "pn": "1", "pz": "50", "po": "1",
                "dect": "1", "ut": UT_TRENDS,
            },
            "required": ("f12", "f14", "f232", "f234", "f229", "f235", "f236", "f237"),
        },
    )

    def probe(args):
        host, case = args
        started = time.monotonic()
        item = {"host": host, "case": case["key"], "label": case["label"]}
        try:
            response = http_get(
                f"https://{host}/api/qt/clist/get",
                params=case["params"], headers=dict(_EM_HEADERS), timeout=timeout,
            )
            item["http_status"] = response.status_code
            response.raise_for_status()
            payload = response.json()
            data = payload.get("data") if isinstance(payload, dict) else None
            diff = (data or {}).get("diff") if isinstance(data, dict) else None
            if isinstance(diff, dict):
                rows = list(diff.values())
            elif isinstance(diff, list):
                rows = diff
            else:
                rows = []
            first = rows[0] if rows and isinstance(rows[0], dict) else {}
            item.update({
                "ok": bool(rows),
                "records": len(rows),
                "total": (data or {}).get("total") if isinstance(data, dict) else None,
                "missing_required_fields": [field for field in case["required"] if field not in first],
                "sample_code": first.get("f12"),
                "sample_name": first.get("f14"),
            })
            if not rows:
                item["error"] = "响应成功但 data.diff 为空或结构不匹配"
        except Exception as exc:
            item["ok"] = False
            item["error"] = f"{type(exc).__name__}: {str(exc)[:240]}"
        item["latency_ms"] = round((time.monotonic() - started) * 1000, 1)
        return item

    tasks = [(host, case) for host in hosts for case in cases]
    with ThreadPoolExecutor(max_workers=8, thread_name_prefix="em-source-check") as pool:
        results = list(pool.map(probe, tasks))
    summary = {}
    for host in hosts:
        rows = [item for item in results if item["host"] == host]
        summary[host] = {
            "available_cases": sum(1 for item in rows if item.get("ok")),
            "total_cases": len(rows),
            "avg_latency_ms": round(sum(item["latency_ms"] for item in rows) / len(rows), 1),
        }
    return {
        "tested_at": datetime.now().isoformat(timespec="seconds"),
        "note": "仅为手动诊断结果；pushlogin 未经持续性验证前不加入生产自动切换链路",
        "summary": summary,
        "results": results,
    }



def diagnose_eastmoney_ulist_fields(secids: list[str] | None = None,
                                    timeout: float = 4.0) -> dict:
    """验证东财 ulist 批量行情字段；只诊断，不写入生产行情和策略数据。

    对 invt=2/3、fltt=1/2、UT_LIST/UT_TRENDS 做小规模参数矩阵对照。
    默认选取档案库前 8 只在市转债；调用方最多可传入 30 个 secid。
    """
    import math
    import re
    from concurrent.futures import ThreadPoolExecutor
    from infrastructure.market_data.http_client import http_get

    if secids is None:
        profiles = store.search_bond_profiles(status="active", page=1, page_size=8)["rows"]
        secids = [("1." if str(row["code"]).startswith("11") else "0.") + str(row["code"])
                  for row in profiles]
    clean = []
    for value in secids:
        secid = str(value).strip()
        if not re.fullmatch(r"[01]\.\d{6}", secid):
            raise ValueError(f"非法 secid：{secid}，格式应为 0.123456 或 1.123456")
        if secid not in clean:
            clean.append(secid)
    if not clean:
        raise ValueError("没有可诊断的证券，请传入 secids 或先同步可转债档案")
    if len(clean) > 30:
        raise ValueError("单次最多诊断 30 个证券，避免请求规模过大")

    fields = (
        "f1,f2,f3,f4,f5,f6,f8,f9,f12,f13,f14,f18,f19,"
        "f30,f31,f32,f33,f125,f139,f142,f143,f148,f152,"
        "f229,f230,f232,f234,f235,f236,f237,f238,f239,f243,f124,f297"
    )
    variants = [
        {"invt": invt, "fltt": fltt, "ut_name": ut_name, "ut": ut}
        for invt in ("2", "3")
        for fltt in ("1", "2")
        for ut_name, ut in (("UT_LIST", UT_LIST), ("UT_TRENDS", UT_TRENDS))
    ]

    def probe(variant):
        params = {
            "secids": ",".join(clean), "fields": fields, "invt": variant["invt"],
            "fltt": variant["fltt"], "ut": variant["ut"], "po": "1", "pi": "0",
            "pz": str(len(clean)), "dect": "1",
        }
        started = time.monotonic()
        item = {k: variant[k] for k in ("invt", "fltt", "ut_name")}
        try:
            response = http_get(
                "https://41.push2.eastmoney.com/api/qt/ulist/get",
                params=params, headers=dict(_EM_HEADERS), timeout=timeout,
            )
            item["http_status"] = response.status_code
            response.raise_for_status()
            payload = response.json()
            data = payload.get("data") if isinstance(payload, dict) else None
            diff = (data or {}).get("diff") if isinstance(data, dict) else None
            rows = list(diff.values()) if isinstance(diff, dict) else (diff if isinstance(diff, list) else [])
            rows = [row for row in rows if isinstance(row, dict)]
            item.update({
                "ok": bool(rows), "records": len(rows),
                "total": (data or {}).get("total") if isinstance(data, dict) else None,
                "raw_samples": rows[:30],
            })
            stats = {}
            for field in fields.split(","):
                values = [row.get(field) for row in rows if row.get(field) not in (None, "")]
                numeric = []
                for value in values:
                    try:
                        number = float(value)
                        if math.isfinite(number):
                            numeric.append(number)
                    except (TypeError, ValueError):
                        pass
                stats[field] = {
                    "non_null": len(values),
                    "distinct_count": len({str(value) for value in values}),
                    "value_type": sorted({type(value).__name__ for value in values}),
                    "samples": list(dict.fromkeys(str(value) for value in values))[:5],
                    "numeric_min": min(numeric) if numeric else None,
                    "numeric_max": max(numeric) if numeric else None,
                }
            item["field_stats"] = stats
            if not rows:
                item["error"] = "响应成功但 data.diff 为空或结构不匹配"
        except Exception as exc:
            item["ok"] = False
            item["error"] = f"{type(exc).__name__}: {str(exc)[:240]}"
        item["latency_ms"] = round((time.monotonic() - started) * 1000, 1)
        return item

    with ThreadPoolExecutor(max_workers=4, thread_name_prefix="em-ulist-check") as pool:
        results = list(pool.map(probe, variants))
    # 与 clist 全市场列表同一时点交叉核对；仅对原始字段值做差异记录，不推断单位。
    comparison = {"ok": False, "matched": 0, "items": [], "error": None}
    try:
        clist_params = {
            "np": "1", "fltt": "2", "invt": "2", "fs": "b:MK0354",
            "fields": fields, "fid": "f3", "pn": "1", "pz": "1000",
            "po": "1", "dect": "1", "ut": UT_LIST,
        }
        clist_response = http_get(
            "https://push2.eastmoney.com/api/qt/clist/get",
            params=clist_params, headers=dict(_EM_HEADERS), timeout=timeout,
        )
        clist_response.raise_for_status()
        clist_payload = clist_response.json()
        clist_data = clist_payload.get("data") if isinstance(clist_payload, dict) else None
        clist_diff = (clist_data or {}).get("diff") if isinstance(clist_data, dict) else None
        clist_rows = list(clist_diff.values()) if isinstance(clist_diff, dict) else (
            clist_diff if isinstance(clist_diff, list) else [])
        clist_map = {str(row.get("f12", "")).zfill(6): row
                     for row in clist_rows if isinstance(row, dict) and row.get("f12")}
        canonical = next((item for item in results
                          if item.get("invt") == "2" and item.get("fltt") == "2"
                          and item.get("ut_name") == "UT_LIST" and item.get("ok")), None)
        ulist_rows = (canonical or {}).get("raw_samples", [])
        compare_fields = ("f2", "f3", "f4", "f5", "f6", "f8", "f18")
        compare_items = []
        for urow in ulist_rows:
            code = str(urow.get("f12", "")).zfill(6)
            crow = clist_map.get(code)
            if not crow:
                continue
            deltas = {}
            for field in compare_fields:
                try:
                    left, right = float(urow[field]), float(crow[field])
                    deltas[field] = round(left - right, 8)
                except (KeyError, TypeError, ValueError):
                    deltas[field] = None
            compare_items.append({
                "code": code, "name": urow.get("f14"),
                "ulist_timestamp": urow.get("f124"),
                "clist_timestamp": crow.get("f124"),
                "ulist_date": urow.get("f297"),
                "clist_date": crow.get("f297"),
                "ulist_values": {field: urow.get(field) for field in compare_fields},
                "clist_values": {field: crow.get(field) for field in compare_fields},
                "ulist_minus_clist": deltas,
            })
        comparison = {
            "ok": bool(compare_items), "matched": len(compare_items),
            "clist_total": (clist_data or {}).get("total") if isinstance(clist_data, dict) else None,
            "clist_returned": len(clist_rows),
            "clist_timestamp_sample": clist_rows[0].get("f124") if clist_rows and isinstance(clist_rows[0], dict) else None,
            "items": compare_items,
            "note": "仅记录同代码原始值差异；时间戳不一致时不得将数值差异解释为字段定义或单位错误",
        }
        if not compare_items:
            comparison["error"] = "clist 当前页未匹配到 ulist 样本证券"
    except Exception as exc:
        comparison["error"] = f"{type(exc).__name__}: {str(exc)[:240]}"

    return {
        "tested_at": datetime.now().isoformat(timespec="seconds"),
        "endpoint": "41.push2.eastmoney.com/api/qt/ulist/get",
        "secids": clean, "requested_fields": fields.split(","), "clist_cross_check": comparison,
        "note": "诊断数据为原始接口值；invt/fltt/ut 参数差异需结合网页行情和同一时点其他接口复核，未知字段不得直接用于策略",
        "results": results,
    }
