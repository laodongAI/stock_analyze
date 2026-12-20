# -*- coding: utf-8 -*-
"""可转债事件证据采集：强赎/回售/退市公告 → bond_profile_event_history。

为什么需要（2026-12-14 数据审计结论）：bond_profile_event_history 实测 0 行——
强赎/停牌事件从未沉淀，V2 风险特征 is_redeem_risk 没有 point-in-time 证据来源，
回测无法还原「当时是否处于强赎期」。本模块用东财数据中心 RPT_BOND_CB_LIST
（免费 JSON 接口，2026-12-14 实测字段可用）每日拉取全市场转债的赎回/回售/退市
字段，按公告指纹幂等写入事件历史表。

设计约束：
  - 只记录「系统实际观测到的公告字段」，observed_at 为抓取时刻，不推断更早事实；
  - 幂等：同一 (code, event_type) 的实质字段（剔除时间戳类噪声）与最近一条相同时
    不重复写版本，避免每日全量拉取把历史表刷爆；
  - 低频：强赎公告盘后披露为主，默认每 6 小时一轮，交易日内最多 4 轮；
  - 东财数据中心与 push2/push2his 是不同服务，但共用 eastmoney 域名族——
    熔断计数归入 EAST_LIST 组（列表类），避免与 K 线限流互相牵连。
"""
import json
import sqlite3
import threading
import time
from datetime import datetime, timedelta

from domains.market.bond_event_dates import sellback_window
from . import store
from .log import get_logger

log = get_logger("cb_events")

# 东财数据中心报表接口（免费、无鉴权；实测字段清单见 tests/test_cb_events.py）
_DC_URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"
_REPORT = "RPT_BOND_CB_LIST"
_SOURCE_TAG = "eastmoney_cb_list_sync"   # 事件表 source 字段值
_PAGE_SIZE = 500                          # 全市场约 320 只，一页可覆盖，留分页兜底
_LOOP_INTERVAL = 6 * 3600.0               # 每 6 小时一轮
# 无执行截止日的老公告：超过该天数视为赎回流程已完结（保守上界，在市券一般有截止日）
REDEEM_ANNOUNCED_WINDOW_DAYS = 120
# 参与指纹对比的事件字段（公告日期/价格/状态；剔除翻页序号等噪声列）
_EVENT_FIELDS = (
    "REDEEM_TYPE", "IS_REDEEM", "IS_SELLBACK", "IS_CONVERT_STOCK",
    "NOTICE_DATE_HS", "NOTICE_DATE_SH", "EXECUTE_PRICE_HS", "EXECUTE_PRICE_SH",
    "RECORD_DATE_SH", "EXECUTE_START_DATESH", "EXECUTE_START_DATEHS",
    "EXECUTE_END_DATE", "REDEEM_TRIG_PRICE", "RESALE_TRIG_PRICE",
    "TRANSFER_PRICE", "DELIST_DATE", "CEASE_DATE",
)

_thread: threading.Thread | None = None
_stop = threading.Event()
_last_sync: dict = {}   # 最近一轮结果快照（供 API/运维读取）


def _fetch_page(page_number: int) -> dict | None:
    """拉取报表单页 JSON。返回 result 节点；服务端异常返回 None。

    复用 data.em_get_json 的超时/重试/熔断语义；数据中心响应结构为
    {success, result:{count,pages,data:[...]}}，无 rc/data 顶层字段，与其校验兼容。
    熔断源用独立的 EAST_DC：datacenter-web 与 push2 行情限流彼此独立，
    比价表被封不应阻塞事件采集，反之亦然（2026-12-14 端到端验证时确认）。
    """
    from . import data as _data
    from .source_guard import EAST_DC
    params = {
        "reportName": _REPORT, "columns": "ALL",
        "pageSize": str(_PAGE_SIZE), "pageNumber": str(page_number),
        "sortColumns": "SECURITY_CODE", "sortTypes": "1",
        "source": "WEB", "client": "WEB",
    }
    j = _data.em_get_json("/api/data/v1/get", params,
                          hosts=["datacenter-web.eastmoney.com"],
                          source=EAST_DC)
    return j.get("result") if isinstance(j, dict) else None


def fetch_cb_list() -> list[dict]:
    """分页拉取全市场可转债清单（含赎回/回售/退市字段）。

    返回:
        行字典列表；任意一页失败即抛出，调用方整轮放弃（下轮重试）。
    """
    rows: list[dict] = []
    page = 1
    while True:
        result = _fetch_page(page)
        if not result:
            break
        data = result.get("data") or []
        rows.extend(data)
        pages = int(result.get("pages") or 1)
        if page >= pages or not data:
            break
        page += 1
    log.info("东财数据中心转债清单拉取完成：%d 行（%d 页）", len(rows), page)
    return rows


def _clean(value) -> str | None:
    """把东财返回的 None/'-'/'null' 统一成 None 字符串语义。"""
    if value is None:
        return None
    text = str(value).strip()
    if text in ("", "-", "null", "None"):
        return None
    return text[:32]   # 日期/枚举值长度上限，防脏值撑爆索引


# backend V1BondFeatureProvider 的 is_redeem_risk 别名集（保持同步，勿随意改名）：
#   风险态 _REDEEM_RISK_STATUS 含 "announced"/"已触发"/"in_progress" 等
#   安全态 _REDEEM_SAFE_STATUS 含 "未触发"/"已撤销" 等
# 东财 REDEEM_TYPE 是数字码（如 '2'），语义未经官方文档确认，不直接当状态写——
# 按字段组合映射成语义状态，数字码原样保留在 raw_json 里供追溯。
_STATUS_ANNOUNCED = "announced"      # 已有赎回公告日
_STATUS_TRIGGERED = "已触发"          # IS_REDEEM 为真但公告日缺失
_STATUS_IN_PROGRESS = "in_progress"  # 仅 REDEEM_TYPE 非空：保守视为流程中
_STATUS_RESALE = "sellback_active"
_STATUS_DELISTED = "delisted"


def extract_events(row: dict) -> list[dict]:
    """从一行转债清单提取事件记录（可能同时有赎回与回售条款事件）。

    返回项字段与 bond_profile_event_history 对齐：
        event_type / event_status / announced_date / effective_date /
        last_trade_date / redemption_date / raw（参与指纹的原始字段子集）
    """
    code = _clean(row.get("SECURITY_CODE"))
    if not code:
        return []
    events: list[dict] = []
    redeem_type = _clean(row.get("REDEEM_TYPE"))
    is_redeem = _clean(row.get("IS_REDEEM"))
    raw = {k: _clean(row.get(k)) for k in _EVENT_FIELDS}
    sellback = sellback_window(raw)
    notice = raw["NOTICE_DATE_SH"]
    # 赎回事件：有赎回类型、或已公告（公告日非空）即认为进入赎回流程
    if redeem_type or notice or is_redeem in ("1", "true", "True"):
        execute_start = raw["EXECUTE_START_DATESH"]
        # 状态语义优先级：公告 > 触发标志 > 类型非空
        if notice:
            status = _STATUS_ANNOUNCED
        elif is_redeem in ("1", "true", "True"):
            status = _STATUS_TRIGGERED
        else:
            status = _STATUS_IN_PROGRESS
        events.append({
            "event_type": "redeem",
            "event_status": "notice_unverified" if sellback and not redeem_type else status,
            "announced_date": (notice[:10] if notice else None),
            "effective_date": (execute_start[:10] if execute_start else None),
            "last_trade_date": raw["CEASE_DATE"][:10] if raw["CEASE_DATE"] and not sellback else None,
            "redemption_date": raw["EXECUTE_END_DATE"][:10] if raw["EXECUTE_END_DATE"] and not sellback else None,
            "raw": {k: _clean(row.get(k)) for k in _EVENT_FIELDS},
        })
    # 回售事件：回售条款触发价存在且 IS_SELLBACK 为真时记录状态行
    is_sellback = _clean(row.get("IS_SELLBACK"))
    if sellback or is_sellback in ("1", "true", "True"):
        events.append({
            "event_type": "resale",
            "event_status": "sellback_window" if sellback else "sellback_active",
            "announced_date": raw["NOTICE_DATE_HS"][:10] if sellback else None,
            "effective_date": raw["EXECUTE_START_DATEHS"][:10] if sellback else None,
            "last_trade_date": None,
            "redemption_date": None,
            "raw": {k: _clean(row.get(k)) for k in _EVENT_FIELDS},
        })
    # 退市事件：已出停止交易日即记录（delist_date 与 last_trade_date 同值便于查询）
    delist = _clean(row.get("DELIST_DATE"))
    if delist:
        events.append({
            "event_type": "delist",
            "event_status": "delisted",
            "announced_date": None,
            "effective_date": delist[:10],
            "last_trade_date": _clean(row.get("CEASE_DATE"))[:10] if _clean(row.get("CEASE_DATE")) else None,
            "redemption_date": None,
            "raw": {k: _clean(row.get(k)) for k in _EVENT_FIELDS},
        })
    return events


def _latest_state(code: str, event_type: str) -> tuple[str, str] | None:
    """该标的该事件类型最近一条记录的 (raw_json, event_status)；无记录返回 None。"""
    with store.connect() as conn:
        row = conn.execute(
            """SELECT raw_json, event_status FROM bond_profile_event_history
               WHERE code=? AND event_type=? AND source=?
               ORDER BY observed_at DESC, id DESC LIMIT 1""",
            (code, event_type, _SOURCE_TAG)).fetchone()
    return (str(row[0]), str(row[1] or "")) if row else None


def sync_events(rows: list[dict] | None = None) -> dict:
    """把转债清单事件幂等写入 bond_profile_event_history。

    参数:
        rows: 可选，直接传入 fetch_cb_list 结果（测试注入用）；缺省自行拉取。
    返回:
        {"fetched": 清单行数, "inserted": 新增事件数, "skipped": 指纹相同跳过数}
    """
    if rows is None:
        rows = fetch_cb_list()
    # 微秒精度：同一天内状态语义刷新若落在同一时刻，粗粒度时间戳会撞
    # UNIQUE(code,event_type,observed_at,source,raw_json)
    now = datetime.now().isoformat()
    inserted = skipped = 0
    for row in rows:
        code = str(row.get("SECURITY_CODE") or "")
        if not code:
            continue
        for ev in extract_events(row):
            encoded = json.dumps(ev["raw"], ensure_ascii=False, sort_keys=True,
                                 separators=(",", ":"))
            # 指纹与状态都相同 = 公告字段无变化：不写新版本。状态纳入对比是因为
            # 语义映射规则升级后（数字码→announced/已触发）旧行必须能被刷新。
            prev = _latest_state(code, ev["event_type"])
            if prev == (encoded, ev["event_status"]):
                skipped += 1
                continue
            with store.connect() as conn:
                insert_sql = """INSERT INTO bond_profile_event_history
                       (code, event_type, event_status, announced_date, effective_date,
                        last_trade_date, redemption_date, observed_at, source, raw_json)
                       VALUES(?,?,?,?,?,?,?,?,?,?)"""
                # 同一微秒内两轮同步（手动触发+后台线程，Windows 时钟粒度约 1ms）
                # 会撞 UNIQUE(observed_at 参与键)：微秒偏移有界重试，
                # 仍冲突视为并发重复写入、跳过。
                for attempt in range(5):
                    stamp = now if attempt == 0 else (
                        datetime.fromisoformat(now)
                        + timedelta(microseconds=attempt)).isoformat()
                    try:
                        conn.execute(insert_sql, (
                            code, ev["event_type"], ev["event_status"],
                            ev["announced_date"], ev["effective_date"],
                            ev["last_trade_date"], ev["redemption_date"],
                            stamp, _SOURCE_TAG, encoded))
                        break
                    except sqlite3.IntegrityError:
                        continue
                else:
                    skipped += 1
                    continue
            inserted += 1
    result = {"fetched": len(rows), "inserted": inserted, "skipped": skipped}
    global _last_sync
    _last_sync = {**result, "at": now}
    log.info("转债事件同步完成：清单 %d 行，新增事件 %d 条，指纹未变跳过 %d 条",
             len(rows), inserted, skipped)
    return result


def redeem_risk_map() -> dict[str, dict]:
    """当前处于强赎流程的转债映射（is_redeem_risk 特征的 point-in-time 证据源）。

    返回:
        {6位转债代码: {"announced_date","effective_date","last_trade_date",
                       "redemption_date","status"}}。
    过滤规则（报表含全部历史债券，直接回放会把 2009 年已摘牌的券算成风险）：
      1) 仅保留在市清单（universe）中的代码；
      2) 赎回执行截止日已过 → 剔除；
      3) 无截止日的老记录：公告日超过 REDEEM_ANNOUNCED_WINDOW_DAYS 天视为流程已完结。
    """
    out: dict[str, dict] = {}
    today = datetime.now()
    today_text = today.strftime("%Y-%m-%d")
    # 在市代码集合：universe 由比价表每日刷新，退市券会被标记 status='delisted' 或移除
    try:
        active = {str(c) for c in store.load_universe()["code"]}
    except Exception as exc:   # noqa: BLE001 - 清单不可用时保守返回空（fail-closed）
        log.warning("强赎风险映射读取在市清单失败，返回空：%s", exc)
        return out
    with store.connect() as conn:
        rows = conn.execute(
            """SELECT code, event_status, announced_date, effective_date,
                      last_trade_date, redemption_date, raw_json, observed_at
               FROM bond_profile_event_history WHERE event_type='redeem'""").fetchall()
    # 按 observed_at 递增回放：同一 code 后写覆盖先写，得到每债最新状态
    latest: dict[str, tuple] = {}
    for r in rows:
        key = str(r[0])
        prev = latest.get(key)
        latest[key] = r if prev is None else max(
            (r, prev), key=lambda x: str(x[7] or ""))
    for code, r in latest.items():
        if code not in active:
            continue
        try:
            raw = json.loads(r[6] or "{}")
        except (TypeError, ValueError):
            raw = {}
        if not isinstance(raw, dict):
            raw = {}
        if sellback_window(raw):
            # A sellback expiry must never clear a redemption risk indicator.
            out[code] = {"announced_date": (raw.get("NOTICE_DATE_SH") or "")[:10] or None,
                         "effective_date": None, "last_trade_date": None,
                         "redemption_date": None, "status": "notice_unverified"}
            continue
        end = _clean(raw.get("EXECUTE_END_DATE")) or r[5]
        # 赎回执行截止日已过 → 不再视为强赎风险（已摘牌或停止交易）
        if end and str(end)[:10] < today_text:
            continue
        announced = str(r[2] or "")[:10]
        if not end and announced:
            try:
                age_days = (today - datetime.strptime(announced, "%Y-%m-%d")).days
            except ValueError:
                age_days = 0
            if age_days > REDEEM_ANNOUNCED_WINDOW_DAYS:
                continue   # 无截止日且公告久远：流程早已完结
        out[code] = {"announced_date": r[2], "effective_date": r[3],
                     "last_trade_date": r[4], "redemption_date": r[5],
                     "status": r[1]}
    return out


def status() -> dict:
    """最近一轮同步结果（供运维/数据质量页展示）。"""
    return {"source": _SOURCE_TAG, "thread_alive": bool(_thread and _thread.is_alive()),
            **_last_sync}


def _loop() -> None:
    """后台循环：每 6 小时同步一轮；单轮失败只告警，下轮自然重试。"""
    while not _stop.is_set():
        try:
            if store.is_trading_day(datetime.now().date()):
                sync_events()
        except Exception as exc:   # noqa: BLE001 - 后台线程兜底，异常不能杀死循环
            log.error("转债事件同步失败（下轮重试）：%s", exc)
        _stop.wait(_LOOP_INTERVAL)


def start_sync_thread() -> bool:
    """启动事件同步后台线程（幂等）。返回是否新建了线程。"""
    global _thread
    if _thread is not None and _thread.is_alive():
        return False
    _stop.clear()
    _thread = threading.Thread(target=_loop, name="cb-events", daemon=True)
    _thread.start()
    log.info("转债事件同步线程已启动：交易日内每 %.1f 小时一轮（东财数据中心 RPT_BOND_CB_LIST）",
             _LOOP_INTERVAL / 3600)
    return True


def stop_sync_thread(timeout: float = 5.0) -> bool:
    """停止后台线程（幂等）。返回线程是否在超时前退出。"""
    _stop.set()
    if _thread is not None:
        _thread.join(timeout)
        return not _thread.is_alive()
    return True
