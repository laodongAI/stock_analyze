"""akshare（东方财富接口）数据抓取 + 本地 CSV 缓存。"""
import math
import os
import threading
import time

import akshare as ak
import pandas as pd
import requests

from .log import get_logger
from .performance import timed
from infrastructure.market_data.source_guard import (EASTMONEY, EAST_HIS, EAST_LIST, SINA, NORMAL, CRITICAL,
                           SourceBusyError, SourceUnavailableError, after_request,
                           before_request, block_source, on_recover)
from infrastructure.market_data.providers import sina as _sina

log = get_logger("data")

CACHE_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "data_cache")

# 单次数据源调用的硬超时（秒）：akshare 内部 requests 多数不带 timeout，
# TCP 半死会长期挂住调用线程；超时后调用方立即失败，卡死的子线程为 daemon 随进程消亡
FETCH_TIMEOUT = 30.0


class _CodeIdMap(dict):
    """东财 clist 接口分页上限收紧后 akshare 拿不全代码表，按代码前缀推断市场。"""
    def __missing__(self, symbol):
        return 1 if symbol.startswith(("6", "9", "5")) else 0


def _patch_code_id_map():
    """给 akshare 的私有 code_id_map 打补丁（clist 分页上限收紧后的兜底）。

    akshare 版本升级可能改名/移位：失败只告警降级，不让服务起不来（审计 C4）。
    """
    try:
        import akshare.stock_feature.stock_hist_em as em
        em.code_id_map_em = lambda: _CodeIdMap()
        import akshare.stock.stock_ask_bid_em as ab
        ab.__dict__["__code_id_map_em"] = lambda: _CodeIdMap()
        import akshare.stock.stock_info_em as info
        info.code_id_map_em = lambda: _CodeIdMap()
        log.debug("akshare code_id_map 补丁已生效")
    except Exception as exc:
        log.warning("akshare code_id_map 补丁失败（版本不匹配时个股名称可能缺失，功能不受影响）：%s", exc)


# 补丁是否已应用（幂等标记）：审计 C14 要求 import 期不得有副作用，
# 因此改为在首次真正调用数据源前由 ensure_akshare_patch() 现场应用
_PATCH_APPLIED = False


def ensure_akshare_patch():
    """确保 akshare 的代码表补丁已生效（幂等，仅首次真正打补丁）。

    审计 C14：原先在模块导入时就调用，导致 import data 会去加载 akshare 子模块；
    改为在数据源调用前调用，既保留兜底能力，又让 import 保持纯粹。
    """
    global _PATCH_APPLIED
    if _PATCH_APPLIED:
        return
    _PATCH_APPLIED = True
    _patch_code_id_map()


_RENAME = {"日期": "date", "时间": "datetime", "开盘": "open", "收盘": "close",
           "最高": "high", "最低": "low", "成交量": "volume", "成交额": "amount"}


def normalize_ohlc(df: pd.DataFrame, time_col: str) -> pd.DataFrame:
    """把数据源返回的中文列名 DataFrame 规整为标准 OHLC 表。

    统一做四件事：中文列名映射为英文、只保留 OHLCV 列、数值类型转换、
    按时间升序去重空值。供本模块与 bonds.py 共用（审计 C12：原私有函数
    改为公开 API，避免跨模块访问下划线成员）。

    参数:
        df: 数据源原始 DataFrame（列名可能为中文）。
        time_col: 时间列名（date 或 datetime）。
    返回:
        规整后的 DataFrame，索引重置为 0..n-1。
    """
    df = df.rename(columns=_RENAME)
    if time_col not in df.columns:
        # 接口改版/返回空数据时给出可诊断的错误，而不是裸 KeyError
        raise ValueError(f"数据源返回异常：期望列 {time_col}，实际列 {list(df.columns)[:10]}")
    cols = [c for c in ["date", "datetime", "open", "close", "high", "low", "volume"] if c in df.columns]
    df = df[cols].copy()
    df[time_col] = pd.to_datetime(df[time_col])
    for c in ["open", "close", "high", "low", "volume"]:
        df[c] = pd.to_numeric(df[c], errors="coerce")
    df = df.dropna().sort_values(time_col).reset_index(drop=True)
    return df


# 东财行情接口的 ut token：来自东财网页版公开参数（非鉴权凭据，全部页面共用）。
# 按"实时列表 / 分时 / K线"三类收敛为常量，避免多处硬编码漂移（审计 C7）。
UT_LIST = "bd1d9ddb04089700cf9c27f6f7426281"      # clist/ulist 实时行情列表
UT_TRENDS = "fa5fd1943c7b386f172d6893dbfba10b"    # trends2 分时
UT_KLINE = "7eea3edcaed734bea9cbfc24409ed989"     # stock/kline 历史K线

# 主站会偶发直接重置连接（RemoteDisconnected），编号镜像与主站同源同数据。
# 逐镜像回退，而不是在同一台死主机上重试三次（审计 C8）。
EM_HIS_HOSTS = ("push2his.eastmoney.com", "1.push2his.eastmoney.com",
                "7.push2his.eastmoney.com", "61.push2his.eastmoney.com")
EM_LIST_HOSTS = ("80.push2.eastmoney.com", "push2.eastmoney.com", "16.push2.eastmoney.com")
_EM_HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                             "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
               "Referer": "https://quote.eastmoney.com/"}


def _eastmoney_source_for_hosts(hosts) -> str:
    """按接口镜像组区分列表与历史K线熔断器。"""
    return EAST_LIST if tuple(hosts) == tuple(EM_LIST_HOSTS) else EAST_HIS


class EastmoneyResponseError(RuntimeError):
    """东财HTTP/JSON业务响应异常；不等同于网络超时或IP封禁。"""

    def __init__(self, message: str, status_code: int | None = None):
        self.status_code = status_code
        super().__init__(message)


def _retry_after_seconds(response) -> float | None:
    """解析 Retry-After 秒数；不支持的日期格式返回 None。"""
    value = (getattr(response, "headers", {}) or {}).get("Retry-After")
    if not value:
        return None
    try:
        seconds = float(value)
        return max(0.0, seconds) if math.isfinite(seconds) else None
    except (TypeError, ValueError):
        try:
            from email.utils import parsedate_to_datetime
            from datetime import datetime, timezone
            target = parsedate_to_datetime(value)
            if target.tzinfo is None:
                target = target.replace(tzinfo=timezone.utc)
            return max(0.0, (target - datetime.now(timezone.utc)).total_seconds())
        except Exception:
            return None


def em_get_json(path: str, params: dict, hosts=EM_HIS_HOSTS, timeout: float = 15.0,
                priority: str = NORMAL, source: str | None = None) -> dict:
    """东财接口公共出口：统一调度、熔断、协议校验与镜像降级。

    403/418/429 是明确拒绝，立即暂停对应源，不再轮询同源镜像；普通网络错误
    可以尝试下一个镜像。JSON业务 rc 非0视为本次数据请求失败，但不武断认定为封禁。
    """
    from infrastructure.market_data.http_client import http_get
    from .eastmoney_scheduler import SCHEDULER

    source = source or _eastmoney_source_for_hosts(hosts)
    last = None
    for host in hosts:
        before_request(source, priority)
        try:
            with SCHEDULER.request(source, priority):
                r = http_get(f"https://{host}{path}", params=params,
                             headers=_EM_HEADERS, timeout=timeout)
            status = int(getattr(r, "status_code", 200))
            if status in (403, 418, 429):
                retry_after = _retry_after_seconds(r)
                error = EastmoneyResponseError(
                    f"东财返回HTTP {status}，停止同源镜像重试", status)
                after_request(source, error)
                block_source(source, retry_after or 90.0, str(error))
                raise error
            if 400 <= status < 500:
                error = EastmoneyResponseError(
                    f"东财返回HTTP {status}，检查接口路径/参数，不再尝试同源镜像", status)
                after_request(source, error)
                raise error
            r.raise_for_status()
            try:
                payload = r.json()
            except Exception as exc:
                error = EastmoneyResponseError(f"东财响应不是有效JSON：{exc}")
                after_request(source, error)
                raise error from exc
            if not isinstance(payload, dict):
                error = EastmoneyResponseError(
                    f"东财响应结构异常：期望JSON对象，实际 {type(payload).__name__}")
                after_request(source, error)
                raise error
            data_node = payload.get("data")
            if data_node is not None and not isinstance(data_node, dict):
                error = EastmoneyResponseError(
                    f"东财响应data字段结构异常：期望对象，实际 {type(data_node).__name__}")
                after_request(source, error)
                raise error
            rc = payload.get("rc")
            if rc not in (None, 0, "0"):
                error = EastmoneyResponseError(
                    f"东财业务响应失败 rc={rc}, rt={payload.get('rt')}, "
                    f"message={payload.get('message') or payload.get('msg') or payload.get('dsc')}")
                after_request(source, error)
                raise error
        except SourceUnavailableError:
            raise
        except EastmoneyResponseError:
            # 明确拒绝或业务协议错误不通过同源镜像重试，避免放大无效请求。
            raise
        except Exception as exc:
            after_request(source, exc)
            last = exc
            log.debug("东财 %s%s 网络请求失败，尝试下一个镜像：%s", host, path, exc)
            continue
        after_request(source)
        return payload
    if last is not None:
        raise last
    raise EastmoneyResponseError("东财没有可用镜像节点")


def em_kline(secid: str, klt: str, fq: str = "1", beg: str = "0", end: str = "20500000",
             priority: str = NORMAL) -> pd.DataFrame:
    """东财 push2his K线直连。klt: 1/5/15/30/60=分钟 101=日 102=周；fq: 1=前复权 0=不复权。

    beg/end 为 YYYYMMDD 日期窗口（默认 "0"/"20500000" 取数据源全部可得历史）。
    增量取数只用 beg/end：lmt 单独传会被忽略，smplmt 是"等距抽样"会把K线打散，两者都不可用。
    """
    j = em_get_json("/api/qt/stock/kline/get", priority=priority, params={
        "secid": secid, "ut": UT_KLINE,
        "fields1": "f1,f2,f3,f4,f5,f6",
        "fields2": "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61",
        "klt": klt, "fqt": fq, "beg": beg, "end": end})
    klines = (j.get("data") or {}).get("klines") or []
    if not klines:
        raise ValueError(f"东财K线无数据：secid={secid} klt={klt} beg={beg} end={end}")
    time_col = "date" if klt in ("101", "102", "103") else "datetime"
    df = pd.DataFrame([k.split(",")[:6] for k in klines],
                      columns=[time_col, "open", "close", "high", "low", "volume"])
    return normalize_ohlc(df, time_col)


def em_trends(secid: str, ndays: int = 5, priority: str = NORMAL) -> pd.DataFrame:
    """东财 1 分钟分时（trends2 只支持 ndays，不支持日期窗口，调用方自行裁剪）。"""
    j = em_get_json("/api/qt/stock/trends2/get", priority=priority, params={
        "fields1": "f1,f2,f3,f4,f5,f6,f7,f8,f9,f10,f11,f12,f13",
        "fields2": "f51,f52,f53,f54,f55,f56,f57,f58",
        "ut": UT_TRENDS, "iscr": "0", "ndays": str(ndays), "secid": secid})
    trends = (j.get("data") or {}).get("trends") or []
    if not trends:
        raise ValueError(f"东财分时无数据：secid={secid}")
    df = pd.DataFrame([t.split(",")[:6] for t in trends],
                      columns=["datetime", "open", "close", "high", "low", "volume"])
    return normalize_ohlc(df, "datetime")


def stock_secid(symbol: str) -> str:
    """正股 secid：沪/科创/沪市ETF 为 1.，深/创业板/北交所为 0.（不依赖 akshare 私有代码表）。"""
    return ("1." if symbol.startswith(("6", "9", "5")) else "0.") + symbol


def _call_bounded(fn, timeout: float = FETCH_TIMEOUT):
    """带硬超时的同步调用：超时后调用方立刻拿到 TimeoutError。

    实现：子线程执行 + join(timeout)。超时后子线程成为遗留 daemon 线程
    （无法强杀），随进程退出回收——宁可泄漏一个卡死的读线程，也不挂死业务线程。
    """
    outcome = {}

    def _run():
        try:
            outcome["value"] = fn()
        except BaseException as exc:   # noqa: BLE001 - 原样转交调用方
            outcome["error"] = exc

    worker = threading.Thread(target=_run, daemon=True, name="fetch-bounded")
    worker.start()
    worker.join(timeout)
    if worker.is_alive():
        raise TimeoutError(f"数据源调用超过 {timeout:.0f}s 未返回，已放弃本次尝试")
    if "error" in outcome:
        raise outcome["error"]
    return outcome["value"]


def retry_call(fn, tries=3, wait=2, source: str | None = None,
               priority: str = NORMAL):
    """带重试的数据源调用包装（所有外部抓取的唯一出口）。

    审计 C14：在这里统一确保 akshare 补丁已生效——凡是走数据源的调用
    都经过本函数，因此无需各业务函数逐个补调用。
    审计 C12：原私有函数 _retry 改为公开 API，bonds.py 不再引用下划线成员。

    参数:
        fn: 无参可调用对象（通常是 lambda，内部完成一次数据源请求）。
        tries: 最多尝试次数（含首次）。
        wait: 线性退避基数（秒），第 i 次失败后等待 wait*i。
        source: 数据源名（见 source_guard）。传入后本次调用纳入该数据源的熔断：
            冷却中不发起请求直接上抛，结果计入全局连续失败计数。东财 push2/push2his
            系的 akshare 接口必须传（它们与本模块直连打的是同一批服务器）；
            新浪等其它数据源不传。
        priority: 数据源受限时让位的优先级（见 source_guard），批量同步传 BULK。
    返回:
        fn 的返回值。
    """
    ensure_akshare_patch()
    for i in range(tries):
        try:
            if source is not None:
                before_request(source, priority)
            if source in (EAST_HIS, EAST_LIST):
                # 调度槽在工作线程内获取：_call_bounded超时后若底层请求仍未结束，
                # 槽位继续被占用，避免遗留daemon线程与新请求叠加突破并发上限。
                from .eastmoney_scheduler import SCHEDULER

                def _scheduled_call():
                    with SCHEDULER.request(source, priority):
                        return fn()

                value = _call_bounded(_scheduled_call)
            else:
                value = _call_bounded(fn)
        except SourceUnavailableError:
            raise           # 熔断/让位：重试只会延长限流或挤占实时行情额度，立即上抛由调用方回退
        except Exception as exc:
            if source is not None:
                after_request(source, exc)
            if i == tries - 1:
                log.warning("数据源调用连续 %d 次失败，放弃：%s", tries, exc)
                raise
            log.debug("数据源调用第 %d 次失败，%.0fs 后重试：%s", i + 1, wait * (i + 1), exc)
            time.sleep(wait * (i + 1))
        else:
            if source is not None:
                after_request(source)
            return value


# ---------------- 分钟线增量补缺（交易时段bar网格） ----------------
_AM_OPEN = 9 * 60 + 30     # 09:30
_PM_OPEN = 13 * 60         # 13:00
_SESSION_MINUTES = 120     # 上午/下午各 120 分钟


def _now() -> pd.Timestamp:
    """当前时刻（集中一处，便于测试注入固定时间）。"""
    return pd.Timestamp.now()


def bar_grid(day, period_min: int) -> list[pd.Timestamp]:
    """某交易日某周期的bar结束时间序列（东财口径，与本地沉淀逐根对齐）。

    5/15/30/60 分钟：上午 09:30+kP、下午 13:00+kP（k=1..120/P），即 09:35..11:30 / 13:05..15:00；
    1 分钟分时额外含 09:30 集合竞价根，下午从 13:01 起。
    """
    day = pd.Timestamp(day).normalize()
    p = int(period_min)
    n = _SESSION_MINUTES // p
    out = []
    for base, k0 in ((_AM_OPEN, 0 if p == 1 else 1), (_PM_OPEN, 1)):
        out.extend(day + pd.Timedelta(minutes=base + k * p) for k in range(k0, n + 1))
    return out


def bars_per_day(period_min: int) -> int:
    """每交易日bar根数：1分钟241、5分钟48、15分钟16、30分钟8、60分钟4。"""
    n = _SESSION_MINUTES // int(period_min)
    return (n + 1 if int(period_min) == 1 else n) + n


def expected_last_bar(period_min: int, now=None) -> pd.Timestamp:
    """本地沉淀"已完整"的判据：最近一个已收盘交易日的 15:00。

    只比日期会把"当天只沉淀到 09:40"误判为完整，从而永久丢掉 09:45~15:00 的bar。
    """
    from . import store
    now = pd.Timestamp(now) if now is not None else _now()
    return pd.Timestamp(store.last_trading_day(now.to_pydatetime())) + pd.Timedelta(hours=15)


def count_missing_bars(last_dt, period_min: int, now=None, cap: int | None = None) -> int:
    """本地最后一根之后、到当前时刻为止应存在的bar根数（跨午休/跨日/节假日精确计数）。

    含"进行中"的那一根（开始时间已到、结束时间未到），否则盘中永远刷不到最新bar。
    cap：超过该根数立即返回，避免长时间停机后逐日空转。
    """
    from . import store
    now = pd.Timestamp(now) if now is not None else _now()
    last = pd.Timestamp(last_dt)
    if now <= last:
        return 0
    delta = pd.Timedelta(minutes=int(period_min))
    count = 0
    day = last.normalize()
    while day <= now.normalize():
        if store.is_trading_day(day.date()):
            for end in bar_grid(day, period_min):
                if end > last and end - delta <= now:
                    count += 1
                    if cap is not None and count > cap:
                        return count
        day += pd.Timedelta(days=1)
    return count


def initial_beg_date(period_min: int, initial_bars: int, now=None) -> str:
    """首拉窗口起点：回溯足够覆盖 initial_bars 根的交易日（东财只支持整日窗口，向上取整）。"""
    from . import store
    now = pd.Timestamp(now) if now is not None else _now()
    need = max(1, -(-int(initial_bars) // bars_per_day(period_min)))
    day = now.normalize()
    found = 0
    while True:
        if store.is_trading_day(day.date()):
            found += 1
            if found >= need:
                return day.strftime("%Y%m%d")
        day -= pd.Timedelta(days=1)


# 沉淀缺口冷却表（性能优化 2026-11-16）：源历史深度不足导致缺口无法回补时，
# 记录时间戳，冷却期内直接读本地——否则每次 TTL 过期都重付 2s+ 网络费
# （实测 399006 15min 缺口使 /api/quad 热路径恒定 3.1s）。
_gap_cooldown: dict[tuple[str, str, str], float] = {}
GAP_COOLDOWN_SEC = 300.0
BUSY_RETRY_SEC = 5.0        # 数据源恢复限速中被让位后的重试间隔
# 数据源熔断恢复后清空各 key 的失败冷却：否则长冷却结束后，已进入 300s 冷却的券
# 还要再等最多 5 分钟才续上实时数据
on_recover(lambda: _gap_cooldown.clear())


def accumulate_minute(asset: str, code: str, period: str, fetch_window,
                      ttl_seconds: float | None = None,
                      volume_metadata: dict | None = None,
                      page_limit: int | None = None):
    """分钟线累计取数统一入口（正股/转债/指数共用，替代三份重复逻辑）。

    参数:
        fetch_window(beg, end): 取数函数，beg/end 为 YYYYMMDD（beg="0" 表示全量可得历史）。
    行为:
        1) 盘外且已完整沉淀到最近收盘 15:00 -> 直接读本地，不走网络；
        2) 本地无数据 -> 按 FETCH_PARAMS.initial_bars 首拉；
        3) 本地有数据 -> 对照"最后一根bar时间 vs 当前时间"算出缺口，只拉缺口所在日期窗口
           （回看 overlap_bars 根，覆盖进行中的最后一根）；盘中即使无缺口也刷新最新bar；
        4) 缺口超过 max_gap_bars -> 全量回补；
        5) 抓取失败 -> 退回本地沉淀，无沉淀才抛错；
        6) 缺口确认无法回补（源深度不足）-> 冷却 300s 内不再重试网络。
    """
    import time as _time

    from . import store
    from .config import FETCH_PARAMS

    p = int(period)
    seconds = FETCH_PARAMS.minute_ttl if ttl_seconds is None else ttl_seconds
    gap_key = (asset, str(code), period)

    def _run():
        def _load_local():
            if page_limit is None:
                return store.load_minute(asset, code, period)
            return store.load_minute_page(asset, code, period, limit=max(1, int(page_limit)))

        local = _load_local()
        now = _now()
        last = None if local.empty else local["datetime"].max()
        trading = store.is_trading_time(now.to_pydatetime())
        if last is not None and not trading and last >= expected_last_bar(p, now):
            return local
        # 冷却期内且本地有数据：缺口已确认补不上，直接读本地（省 2s+ 网络）
        if (last is not None and gap_key in _gap_cooldown
                and _time.monotonic() - _gap_cooldown[gap_key] < GAP_COOLDOWN_SEC):
            return local
        if last is None:
            beg = initial_beg_date(p, FETCH_PARAMS.initial_bars, now)
        else:
            missing = count_missing_bars(last, p, now, cap=FETCH_PARAMS.max_gap_bars)
            if missing <= 0 and not trading:
                return local
            if missing > FETCH_PARAMS.max_gap_bars:
                # 首屏分页模式只需要最近窗口，绝不因历史缺口退化为 beg=0 全量拉取。
                # 完整历史补洞由独立后台维护任务负责，避免首屏请求物化/下载全历史。
                beg = (initial_beg_date(
                    p, max(FETCH_PARAMS.initial_bars, int(page_limit or 0) * 2), now)
                    if page_limit is not None else "0")
            else:
                beg = (last - pd.Timedelta(minutes=p * FETCH_PARAMS.overlap_bars)).strftime("%Y%m%d")
        end = now.strftime("%Y%m%d")
        try:
            df = normalize_ohlc(fetch_window(beg, end), "datetime")
        except Exception as exc:
            if not local.empty:
                if isinstance(exc, SourceUnavailableError):
                    # 数据源熔断/让位不是单个券的问题，已由 source_guard 统一告警；
                    # 按券刷 WARNING 会淹没日志（实测 18 分钟 1177 条）
                    log.info("%s %s %s分钟 数据源暂不可用，读本地沉淀 %d 根：%s",
                             asset, code, period, len(local), exc)
                else:
                    log.warning("%s %s %s分钟 增量抓取失败（beg=%s），退回本地沉淀 %d 根，"
                                "冷却 %.0fs 内不再重试：%s",
                                asset, code, period, beg, len(local), GAP_COOLDOWN_SEC, exc)
                # 异常回退同样进入冷却：否则每次 TTL 过期都重付整轮
                # retry+多镜像的失败耗时（实测 2~4s/次，quad 热路径的元凶）
                if isinstance(exc, SourceBusyError):
                    # 让位不是失败：额度几秒后就会有，只做短退避，不能用 300s 把数据拖旧
                    _gap_cooldown[gap_key] = _time.monotonic() - (GAP_COOLDOWN_SEC - BUSY_RETRY_SEC)
                else:
                    _gap_cooldown[gap_key] = _time.monotonic()
                return local
            raise
        if df.empty:
            return local
        if last is not None and df["datetime"].min() > last + pd.Timedelta(minutes=p):
            log.warning("%s %s %s分钟 缺口无法回补：本地最后 %s，数据源最早 %s（源历史深度不足），"
                        "冷却 %.0fs 内读本地",
                        asset, code, period, last, df["datetime"].min(), GAP_COOLDOWN_SEC)
            _gap_cooldown[gap_key] = _time.monotonic()
        else:
            _gap_cooldown.pop(gap_key, None)   # 正常推进则清掉冷却
        df = df.copy()
        df["date"] = df["datetime"].dt.normalize()
        store.merge_minute(asset, code, period, df, volume_metadata=volume_metadata)
        return _load_local()

    cache_key = f"{asset}_min_{code}_{period}" + (f"_page_{int(page_limit)}" if page_limit is not None else "")
    return store.ttl(cache_key, seconds, _run)


def fetch_daily(symbol: str, start: str, end: str, use_cache=True) -> pd.DataFrame:
    path = os.path.join(CACHE_DIR, f"daily_{symbol}_{start}_{end}.csv")
    if use_cache and os.path.exists(path):
        df = pd.read_csv(path, parse_dates=["date"])
        return df
    # akshare 1.20.46 把 stock_zh_a_hist 更名为 stock_zh_a_hist_em（列名未变）：
    # 兼容新旧命名，避免钉版升级后正股日线静默失败
    fn = getattr(ak, "stock_zh_a_hist_em", None) or getattr(ak, "stock_zh_a_hist")
    try:
        raw = retry_call(lambda: fn(symbol=symbol, period="daily",
                                    start_date=start, end_date=end, adjust="qfq"),
                         source=EASTMONEY)   # 东财熔断中直接上抛 → 立刻走下面的新浪源
    except Exception:
        # 东财 push2 限流回退新浪源（全量返回，本地切窗口）——批量场景必需；
        # akshare 1.20.46 已把 stock_zh_a_daily 更名为 stock_zh_a_hist_sina
        sina = getattr(ak, "stock_zh_a_hist_sina", None) or getattr(ak, "stock_zh_a_daily")
        prefix = "sh" if symbol.startswith(("6", "9", "5")) else \
                 ("bj" if symbol.startswith(("4", "8")) else "sz")
        raw = retry_call(lambda: sina(symbol=f"{prefix}{symbol}", adjust="qfq"))
        raw = raw[(pd.to_datetime(raw["date"]) >= pd.Timestamp(start))
                  & (pd.to_datetime(raw["date"]) <= pd.Timestamp(end))]
    df = normalize_ohlc(raw, "date")
    df.to_csv(path, index=False)
    return df


def fetch_minute(symbol: str, period: str = "15", page_limit: int | None = None) -> pd.DataFrame:
    """正股分钟线：按所选周期取数，本地沉淀 + 缺口精确回补（见 accumulate_minute）。

    不再走 akshare 分钟接口——它固定 beg=0 拉全量再本地切片，既无法增量也依赖私有代码表补丁。
    主源东财；东财不可用（熔断/限流/接口失败）时回退新浪，成交量在 sina_source 出口已换算为手。
    """
    secid = stock_secid(symbol)

    def _window(beg: str, end: str) -> pd.DataFrame:
        try:
            if period == "1":
                df = em_trends(secid)
                return df if beg == "0" else df[df["datetime"] >= pd.to_datetime(beg)]
            return em_kline(secid, str(period), fq="1", beg=beg, end=end)
        except Exception as exc:
            log.info("stock %s %s分钟 东财不可用，改用新浪：%s", symbol, period, exc)
            try:
                return _sina.minute_window("stock", _sina.stock_symbol(symbol), int(period), beg, end)
            except Exception as sina_exc:
                # 新浪也失败 → 腾讯分钟线（成交量已是手口径，2026-12-14 实测校准）
                log.info("stock %s %s分钟 新浪失败（%s），改用腾讯", symbol, period, sina_exc)
                from infrastructure.market_data.providers import tencent as _tencent
                return _tencent.minute_window("stock", _tencent.stock_symbol(symbol),
                                              int(period), beg, end)

    return accumulate_minute("stock", symbol, period, _window, page_limit=page_limit)


def _stock_daily_sina(symbol: str) -> pd.DataFrame:
    """正股全量日线的新浪兜底：前复权（与东财 fq=1 同口径），成交量换算为手。"""
    sina = getattr(ak, "stock_zh_a_hist_sina", None) or getattr(ak, "stock_zh_a_daily")
    raw = retry_call(lambda: sina(symbol=_sina.stock_symbol(symbol), adjust="qfq"), source=SINA)
    df = normalize_ohlc(raw, "date")
    df["volume"] = df["volume"] / 100.0      # 新浪日线成交量为股，东财为手
    return df


def _stock_daily(symbol: str) -> pd.DataFrame:
    """正股全量日线（前复权）：主源东财，不可用时回退新浪，再失败用腾讯（约3年深度）。"""
    try:
        return em_kline(stock_secid(symbol), "101")
    except Exception as exc:
        log.info("stock %s 日线 东财不可用，改用新浪：%s", symbol, exc)
        try:
            return _stock_daily_sina(symbol)
        except Exception as sina_exc:
            # 腾讯第三源：kline(240) 返回的成交量已是手口径（2026-12-14 实测校准）
            log.info("stock %s 日线 新浪失败（%s），改用腾讯", symbol, sina_exc)
            from infrastructure.market_data.providers import tencent as _tencent
            df = _tencent.kline(_tencent.stock_symbol(symbol), 240, _tencent.MAX_BARS)
            df = df.rename(columns={"datetime": "date"})
            df["date"] = df["date"].dt.normalize()
            return df[["date", "open", "high", "low", "close", "volume"]]


def fetch_index_daily(start: str, end: str, use_cache=True) -> pd.DataFrame:
    path = os.path.join(CACHE_DIR, f"index_sh000001_{start}_{end}.csv")
    if use_cache and os.path.exists(path):
        return pd.read_csv(path, parse_dates=["date"])
    raw = retry_call(lambda: ak.stock_zh_index_daily(symbol="sh000001"))
    df = normalize_ohlc(raw, "date")
    df = df[(df["date"] >= pd.to_datetime(start)) & (df["date"] <= pd.to_datetime(end))]
    df = df.reset_index(drop=True)
    df.to_csv(path, index=False)
    return df


@timed("market.fetch_stock_kline")
def fetch_stock_kline_page(symbol: str, period: str, before: pd.Timestamp | None = None,
                            limit: int = 500) -> tuple[pd.DataFrame, bool]:
    """从本地沉淀按时间游标读取正股K线历史页；不在历史翻页请求中触发网络抓取。"""
    from . import store

    limit = max(1, min(int(limit), 1000))
    before_text = None
    if before is not None:
        stamp = pd.Timestamp(before)
        before_text = stamp.strftime("%Y-%m-%d") if period in ("daily", "weekly") else stamp.strftime("%Y-%m-%d %H:%M:%S")
    if period == "daily":
        rows = store.load_daily_page("stock", symbol, before_text, limit + 1)
    elif period == "weekly":
        daily = store.load_daily_page("stock", symbol, before_text, min(5000, (limit + 3) * 7 + 10))
        rows = resample_weekly(daily) if not daily.empty else daily
        if before_text and not rows.empty:
            rows = rows[rows["date"] < pd.Timestamp(before_text)]
        rows = rows.tail(limit + 1).reset_index(drop=True)
    elif period in ("1", "5"):
        rows = store.load_minute_page("stock", symbol, period, before_text, limit + 1)
    elif period in ("15", "30", "60"):
        factor = int(period) // 5
        base = store.load_minute_page("stock", symbol, "5", before_text,
                                      min(5000, (limit + 3) * factor),
                                      inclusive=bool(before_text))
        rows = resample_minute_from5(base, int(period)) if not base.empty else base
        if before_text and not rows.empty:
            rows = rows[rows["datetime"] < pd.Timestamp(before_text)]
        rows = rows.tail(limit + 1).reset_index(drop=True)
    else:
        raise ValueError(f"不支持的正股K线周期：{period}")
    has_more = len(rows) > limit
    return rows.tail(limit).reset_index(drop=True), has_more


def _stock_daily_page(symbol: str, limit: int, before: pd.Timestamp | None = None):
    """有限同步正股日线，并从 SQLite 读取最近页。"""
    from . import store
    now = pd.Timestamp.now()
    latest = store.load_daily_page("stock", symbol, limit=1)
    last_date = latest["date"].max() if not latest.empty else None
    target = pd.Timestamp(store.last_trading_day())
    if last_date is None or last_date.date() < target.date():
        beg = (last_date - pd.Timedelta(days=10)).strftime("%Y%m%d") if last_date is not None else (now - pd.Timedelta(days=5 * 365)).strftime("%Y%m%d")
        try:
            raw = em_kline(stock_secid(symbol), "101", fq="1", beg=beg, end=now.strftime("%Y%m%d"))
            daily = normalize_ohlc(raw, "date")
            if not daily.empty:
                store.merge_daily("stock", symbol, daily)
        except Exception as exc:
            # 东财窗口失败（熔断/限流）→ 走 _stock_daily 的东财→新浪→腾讯三级
            # 备用链（2026-12-14 修复：此前只记日志不落库，全市场回填 315 只仅 82 只成功）。
            # 首次建库用全量（新浪/腾讯给不了 beg 之前的部分，后续增量自然补齐）。
            try:
                full = _stock_daily(symbol)
                full = normalize_ohlc(full, "date") if "date" in full.columns else full
                full = full[(full["date"] >= pd.Timestamp(beg))
                            & (full["date"] <= now)] if last_date is not None else full
                if not full.empty:
                    store.merge_daily("stock", symbol, full)
                    log.info("正股%s日线经备用源同步成功 %d 行（东财失败：%s）",
                             symbol, len(full), str(exc)[:80])
            except Exception as alt_exc:
                if last_date is None:
                    log.warning("正股%s日线有限初始化失败（三源均不可用）：%s | %s",
                                symbol, exc, str(alt_exc)[:80])
                else:
                    log.info("正股%s日线增量同步失败，使用本地数据：%s", symbol, exc)
    before_text = pd.Timestamp(before).strftime("%Y-%m-%d") if before is not None else None
    return store.load_daily_page("stock", symbol, before_text, limit + 1)


def sync_stock_dailies(limit: int | None = None, sleep_sec: float = 0.2) -> dict:
    """全市场正股日线批量同步落库（2026-12-14 数据审计缺口修复）。

    背景：正股日线此前只在用户打开某只正股 K 线时才经 _stock_daily_page 沉淀，
    实测 daily_bar(asset='stock') 仅覆盖 1 只——相对强度/前两日量价类策略在
    回测与复盘时无本地历史可用。本函数遍历转债清单的全部正股，逐只走
    「本地优先、增量抓取、merge_daily 落库」的既有通路。

    限速：每只之间 sleep_sec 秒 + source_guard 令牌桶双重保护；bulk 优先级
    保证行情实时链路（critical）优先。单只失败只记错误不中断整轮。

    参数:
        limit: 仅同步前 N 只（测试/分批用）；None 为全量。
        sleep_sec: 每只之间的固定间隔秒。
    返回:
        {"total", "synced", "fail", "errors": [前5条错误摘要]}
    """
    from . import store
    universe = store.load_universe()
    if universe is None or "stock_code" not in getattr(universe, "columns", []):
        log.warning("正股日线批量同步跳过：转债清单缺少 stock_code 列")
        return {"total": 0, "synced": 0, "fail": 0, "errors": []}
    codes = sorted({str(c).strip() for c in universe["stock_code"].dropna().astype(str)
                    if str(c).strip().isdigit()})
    if limit:
        codes = codes[:int(limit)]
    synced = fail = 0
    errors: list[str] = []
    for i, code in enumerate(codes):
        try:
            # limit=1 只为触发同步落库，不关心返回页内容
            _stock_daily_page(code, limit=1)
            synced += 1
        except Exception as exc:   # noqa: BLE001 - 单只失败不中断整轮
            fail += 1
            if len(errors) < 5:
                errors.append(f"{code}: {str(exc)[:80]}")
            log.warning("正股 %s 日线批量同步失败（%d/%d）：%s", code, i + 1, len(codes), exc)
        if sleep_sec > 0:
            time.sleep(sleep_sec)
    log.info("全市场正股日线同步完成：总数 %d，成功 %d，失败 %d", len(codes), synced, fail)
    return {"total": len(codes), "synced": synced, "fail": fail, "errors": errors}


def fetch_stock_kline_initial_page(symbol: str, period: str, limit: int = 500) -> tuple[pd.DataFrame, bool]:
    """正股K线首屏：有限分钟窗口或有限日线窗口，不返回全历史 DataFrame。"""
    limit = max(100, min(int(limit), 1000))
    if period in ("1", "5"):
        rows = fetch_minute(symbol, period, page_limit=limit + 1)
    elif period in ("15", "30", "60"):
        factor = int(period) // 5
        base = fetch_minute(symbol, "5", page_limit=min(5000, (limit + 2) * factor + factor))
        rows = resample_minute_from5(base, int(period)) if not base.empty else base
        rows = rows.tail(limit + 1).reset_index(drop=True)
    elif period in ("daily", "weekly"):
        daily_limit = limit + 1 if period == "daily" else min(5000, (limit + 3) * 7 + 10)
        daily = _stock_daily_page(symbol, daily_limit)
        rows = daily if period == "daily" else (resample_weekly(daily) if not daily.empty else daily)
        rows = rows.tail(limit + 1).reset_index(drop=True)
    else:
        raise ValueError(f"不支持的正股K线周期：{period}")
    has_more = len(rows) > limit
    return rows.tail(limit).reset_index(drop=True), has_more


def fetch_stock_kline_tail(symbol: str, period: str, warmup_bars: int = 120) -> pd.DataFrame:
    """正股最新行情增量入口，只同步和读取有限预热窗口。"""
    return fetch_stock_kline_initial_page(symbol, period, max(100, warmup_bars))[0]


def fetch_stock_kline(symbol: str, period: str) -> pd.DataFrame:
    """正股K线统一入口（累计架构）：
    1/5分钟直抓沉淀；15/30/60 由累计5分钟重采样；daily 东财全量日线；
    weekly 由日线聚合（口径与本地沉淀一致）。"""
    if period in ("15", "30", "60"):
        return resample_minute_from5(fetch_minute(symbol, "5"), int(period))
    if period in ("daily", "weekly"):
        from .store import ttl as _ttl
        daily = _ttl(f"stock_kl_{symbol}_daily", 60, lambda: _stock_daily(symbol))
        if period == "daily":
            return daily
        return _ttl(f"stock_kl_{symbol}_weekly", 60, lambda: resample_weekly(daily))
    return fetch_minute(symbol, period)


def resample_minute_from5(df: pd.DataFrame, to_min: int) -> pd.DataFrame:
    """累计的5分钟K线 -> 15/30/60分钟（由基础周期推导，保证各周期同源同口径）。

    归属规则：按bar结束时间向上取整到目标周期边界分组（9:45/10:00/.../11:30、
    13:15/.../15:00），天然避开午休边界；个别缺根只影响该组聚合值，不错位。
    盘中最后一组不完整时仍输出（与实时行情"进行中的bar"语义一致）。
    """
    if df is None or df.empty:
        return df
    tmp = df[["open", "high", "low", "close", "volume"]].copy()
    tmp["datetime"] = ((df["datetime"] - pd.Timedelta(seconds=1)).dt.floor(f"{to_min}min")
                       + pd.Timedelta(minutes=to_min))
    out = (tmp.groupby("datetime", as_index=False)
              .agg(open=("open", "first"), high=("high", "max"),
                   low=("low", "min"), close=("close", "last"),
                   volume=("volume", "sum"))
              .sort_values("datetime").reset_index(drop=True))
    out["date"] = out["datetime"].dt.normalize()
    return out


def resample_weekly(df: pd.DataFrame) -> pd.DataFrame:
    """累计的日线 -> 周线（自然周聚合，标签取周内最后交易日）。"""
    if df is None or df.empty:
        return df
    tmp = df[["date", "open", "high", "low", "close", "volume"]].copy()
    tmp["_wk"] = df["date"] - pd.to_timedelta(df["date"].dt.dayofweek, unit="D")
    out = (tmp.groupby("_wk", as_index=False)
              .agg(date=("date", "max"), open=("open", "first"), high=("high", "max"),
                   low=("low", "min"), close=("close", "last"), volume=("volume", "sum"))
              .drop(columns="_wk")
              .sort_values("date").reset_index(drop=True))
    return out[["date", "open", "close", "high", "low", "volume"]]
