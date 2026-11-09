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
from .data import CACHE_DIR, _retry, _normalize, em_kline, resample_minute_from5, resample_weekly
from .store import is_trading_time, ttl as _ttl

_MAP_FILE = os.path.join(CACHE_DIR, "bond_stock_map.json")
_INDUSTRY_FILE = os.path.join(CACHE_DIR, "stock_industry.json")
_BOARD_FILE = os.path.join(CACHE_DIR, "board_names.json")
_spot_history = deque(maxlen=60)  # (timestamp, {code: price})，用于算涨速


def _bond_symbol(code: str) -> str:
    return ("sh" if code.startswith("11") else "sz") + code


def fetch_bond_spot() -> pd.DataFrame:
    """全市场转债实时快照（新浪），过滤交易所公募转债，按成交额降序。
    盘前/接口空数据时回退东财比价表（最近收盘价）。"""
    def _fetch():
        df = _retry(ak.bond_zh_hs_cov_spot)
        df = df[df["symbol"].str.match(r"^(sh11|sz12)")].copy()
        for c in ["trade", "changepercent", "open", "high", "low", "volume", "amount"]:
            df[c] = pd.to_numeric(df[c], errors="coerce")
        df = df[df["trade"] > 0]
        if len(df) < 50:
            comp = fetch_comparison()
            df = comp.rename(columns={"price": "trade", "chg_pct": "changepercent"})
            df = df[df["trade"] > 0][["code", "name", "trade", "changepercent",
                                     "open", "high", "low", "volume", "amount"]].copy()
        df = df.sort_values("amount", ascending=False).reset_index(drop=True)
        _spot_history.append((time.time(), dict(zip(df["code"], df["trade"]))))
        return df
    return _ttl("bond_spot", 10, _fetch)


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


def fetch_comparison() -> pd.DataFrame:
    """东财可转债比价表（全量分页）：溢价率/转股价值/正股行情，一次刷新全市场。"""
    def _fetch():
        hosts = ["80.push2.eastmoney.com", "push2.eastmoney.com", "16.push2.eastmoney.com"]
        rows = []
        for pn in range(1, 8):
            params = {"pn": str(pn), "pz": "100", "po": "1", "np": "1",
                      "ut": "bd1d9ddb04089700cf9c27f6f7426281", "fltt": "2", "invt": "2",
                      "fid": "f243", "fs": "b:MK0354",
                      "fields": "f2,f3,f5,f6,f12,f14,f15,f16,f17,f229,f230,f232,f234,f235,f236,f237"}

            def _get():
                last = None
                for host in hosts:
                    try:
                        return requests.get(f"https://{host}/api/qt/clist/get",
                                            params=params, timeout=15).json()
                    except Exception as e:
                        last = e
                raise last
            j = _retry(_get)
            diff = (j.get("data") or {}).get("diff") or []
            if not diff:
                break
            rows.extend(diff)
        df = pd.DataFrame(rows).rename(columns={
            "f12": "code", "f14": "name", "f2": "price", "f3": "chg_pct",
            "f5": "volume", "f6": "amount", "f15": "high", "f16": "low", "f17": "open",
            "f229": "stock_price", "f230": "stock_chg", "f232": "stock_code",
            "f234": "stock_name", "f235": "convert_price",
            "f236": "convert_value", "f237": "premium"})
        for c in ["price", "chg_pct", "volume", "amount", "high", "low", "open",
                  "stock_price", "stock_chg", "convert_price", "convert_value", "premium"]:
            df[c] = pd.to_numeric(df[c], errors="coerce")
        df = df.drop_duplicates("code").reset_index(drop=True)
        store.save_universe(df)
        return df
    return _ttl("bond_comparison", 15, _fetch)


def _index_minute_raw(code: str, period: str) -> pd.DataFrame:
    # 显式 secid：akshare 代码表缺失时按 0.000001 兜底，会把上证指数错认成平安银行
    secid = ("1." if code == "000001" else "0.") + code
    if period == "1":
        r = requests.get("https://push2his.eastmoney.com/api/qt/stock/trends2/get", params={
            "fields1": "f1,f2,f3,f4,f5,f6,f7,f8,f9,f10,f11,f12,f13",
            "fields2": "f51,f52,f53,f54,f55,f56,f57,f58",
            "ut": "fa5fd1943c7b386f172d6893dbfba10b", "iscr": "0", "ndays": "5",
            "secid": secid}, timeout=15)
        rows = [t.split(",")[:7] for t in r.json()["data"]["trends"]]
    else:
        r = requests.get("https://push2his.eastmoney.com/api/qt/stock/kline/get", params={
            "secid": secid, "ut": "7eea3edcaed734bea9cbfc24409ed989",
            "fields1": "f1,f2,f3,f4,f5,f6",
            "fields2": "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61",
            "klt": period, "fqt": "1", "beg": "0", "end": "20500000"}, timeout=15)
        rows = [k.split(",")[:7] for k in r.json()["data"]["klines"]]
    return pd.DataFrame(rows, columns=["datetime", "open", "close", "high", "low", "volume", "amount"])


def fetch_index_minute(code: str, period: str = "15") -> pd.DataFrame:
    """指数分钟线（东财），code: 000001 / 399006。实时抓取并沉淀，非交易时段读本地。"""
    def _fetch():
        local = store.load_minute("index", code, period)
        if not is_trading_time() and len(local) and local["datetime"].max().date() >= store.last_trading_day():
            return local
        try:
            raw = _retry(lambda: _index_minute_raw(code, period))
            df = _normalize(raw, "datetime")
            df["date"] = df["datetime"].dt.normalize()
            store.merge_minute("index", code, period, df)
            return store.load_minute("index", code, period)
        except Exception:
            if len(local):
                return local
            raise
    return _ttl(f"index_min_{code}_{period}", 10, _fetch)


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
        j = _retry(lambda: requests.get(
            "https://emweb.securities.eastmoney.com/PC_HSF10/CompanySurvey/PageAjax",
            params={"code": f"{prefix}{stock_code}"}, timeout=15).json())
        industry = (j.get("jbzl") or [{}])[0].get("INDUSTRYCSRC1", "") or "未知"
    except Exception:
        industry = "未知"
    cache[stock_code] = industry
    with open(_INDUSTRY_FILE, "w", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False, indent=1)
    store.set_industry(stock_code, industry)
    return industry


def _board_map() -> dict:
    """东财行业板块 名称->代码。分页直连（akshare接口受clist分页上限与镜像失效影响），每日缓存。"""
    if os.path.exists(_BOARD_FILE):
        with open(_BOARD_FILE, encoding="utf-8") as f:
            payload = json.load(f)
        if payload.get("date") == datetime.now().strftime("%Y-%m-%d") and "codes" in payload:
            return payload["codes"]
    rows = []
    for pn in range(1, 8):
        params = {"pn": str(pn), "pz": "100", "po": "1", "np": "1",
                  "ut": "bd1d9ddb04089700cf9c27f6f7426281", "fltt": "2", "invt": "2",
                  "fid": "f3", "fs": "m:90 t:2 f:!50", "fields": "f12,f14"}
        j = _retry(lambda: requests.get("https://80.push2.eastmoney.com/api/qt/clist/get",
                                        params=params, timeout=15).json())
        diff = (j.get("data") or {}).get("diff") or []
        if not diff:
            break
        rows.extend(diff)
    codes = {r["f14"]: r["f12"] for r in rows}
    with open(_BOARD_FILE, "w", encoding="utf-8") as f:
        json.dump({"date": datetime.now().strftime("%Y-%m-%d"),
                   "names": list(codes), "codes": codes}, f, ensure_ascii=False)
    return codes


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
    params = {"secid": f"90.{_board_map()[sector]}", "ut": "fa5fd1943c7b386f172d6893dbfba10b",
              "fields1": "f1,f2,f3,f4,f5,f6", "fields2": "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61",
              "klt": "101", "fqt": "0", "beg": start, "end": datetime.now().strftime("%Y%m%d"),
              "smplmt": "10000", "lmt": "1000000"}
    try:
        j = _retry(lambda: requests.get("https://push2his.eastmoney.com/api/qt/stock/kline/get",
                                        params=params, timeout=15).json())
        klines = (j.get("data") or {}).get("klines") or []
        new = pd.DataFrame([item.split(",")[:6] for item in klines],
                           columns=["日期", "开盘", "收盘", "最高", "最低", "成交量"])
        store.merge_daily("sector", sector, _normalize(new, "date"))
    except Exception:
        if df.empty:
            raise
    store.mark_fetched(f"sector_{sector}")
    return store.load_daily("sector", sector)


def fetch_bond_minute(code: str, period: str = "15") -> pd.DataFrame:
    """转债分钟线：东财直连为主（beg=0 可拿**全量历史**，一次沉淀全部），
    新浪回退（只给最近数日）；交易时段实时抓取并逐日沉淀，非交易时段/失败读本地。"""
    def _merge_and_load(df):
        df = df.copy()
        df["date"] = df["datetime"].dt.normalize()
        store.merge_minute("bond", code, period, df)
        return store.load_minute("bond", code, period)

    def _fetch():
        local = store.load_minute("bond", code, period)
        if not is_trading_time() and len(local) and local["datetime"].max().date() >= store.last_trading_day():
            return local
        try:
            return _merge_and_load(em_kline(_bond_secid(code), str(period), fq="0"))
        except Exception:
            try:
                raw = _retry(lambda: ak.bond_zh_hs_cov_min(symbol=_bond_symbol(code), period=period, adjust=""))
                return _merge_and_load(_normalize(raw, "datetime"))
            except Exception:
                if len(local):
                    return local
                raise
    return _ttl(f"bond_min_{code}_{period}", 10, _fetch)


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
        raw = _retry(lambda: _normalize(ak.bond_zh_hs_cov_daily(symbol=_bond_symbol(code)), "date"))
    store.merge_daily("bond", code, raw)
    store.mark_fetched(f"bond_daily_{code}")
    return store.load_daily("bond", code)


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


def bond_stock_mapping(code: str) -> dict:
    """转债 -> 正股映射（东财基本信息），磁盘缓存。"""
    mapping = {}
    if os.path.exists(_MAP_FILE):
        with open(_MAP_FILE, encoding="utf-8") as f:
            mapping = json.load(f)
    if code in mapping:
        return mapping[code]
    info = _retry(lambda: ak.bond_zh_cov_info(symbol=code, indicator="基本信息"))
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
                  "ut": "bd1d9ddb04089700cf9c27f6f7426281", "fltt": "2", "invt": "2"}

        def _get():
            last = None
            for host in ["80.push2.eastmoney.com", "push2.eastmoney.com"]:
                try:
                    return requests.get(f"https://{host}/api/qt/ulist.np/get",
                                        params=params, timeout=10).json()
                except Exception as e:
                    last = e
            raise last
        j = _retry(_get)
        return [{"code": r["f12"], "name": r["f14"], "price": float(r["f2"]),
                 "chg_pct": float(r["f3"])} for r in (j.get("data") or {}).get("diff") or []]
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
    raw = _retry(lambda: ak.stock_zh_index_daily(symbol=f"{prefix}{code}"))
    store.merge_daily("index", code, _normalize(raw, "date"))
    store.mark_fetched(f"index_daily_{code}")
    return store.load_daily("index", code)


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
    def _fetch():
        df = _retry(lambda: ak.stock_bid_ask_em(symbol=code))
        kv = dict(zip(df["item"], df["value"]))
        return {"code": code, "price": float(kv.get("最新", 0) or 0),
                "chg_pct": float(kv.get("涨幅", 0) or 0)}
    return _ttl(f"stock_spot_{code}", 10, _fetch)