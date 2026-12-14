# -*- coding: utf-8 -*-
"""可转债条款与静态数据层（审计 A1.5/A1.7/A1.8/A1.9/A1.10/A1.15）。

数据源（全部免费东财接口；集思录 jsl 接口实测被反爬拦截，2026-11-10 定论）：
  - akshare ``bond_cb_info_em``（原 bond_zh_cov_info，逐只 72 列）：信用评级 / 剩余规模 / 到期日 /
    赎回与回售条款及触发价 / 当前与初始转股价 / 是否已触发赎回或回售（A1.15 全列落 raw）
  - 东财 ``RPTA_WEB_KZZ_LS``（逐只历史价值分析）：最新一行的纯债价值（债底）与
    底价溢价率（akshare 封装因东财加列而崩，这里直连原始端点）

同步策略：后台线程每日一次，逐只限速拉取（全市场约 300+ 只 × ~1s ≈ 5 分钟）；
失败只记日志、当日不重试；表空时启动即拉。业务读取只查 SQLite，绝不被网络阻塞。
"""
import json
import threading
import time
from datetime import datetime

from . import store
from .log import get_logger

log = get_logger("terms")

# 每只之间的间隔（秒）：对 datacenter 接口保持礼貌，防止被限流
FETCH_INTERVAL = 0.25
# 单只拉取超时
FETCH_TIMEOUT = 20.0

_SCHEMA = """
CREATE TABLE IF NOT EXISTS bond_terms(
  code TEXT PRIMARY KEY,
  name TEXT,
  rating TEXT,               -- 信用评级（A1.8）
  issue_scale REAL,          -- 剩余规模（亿元，A1.9）
  expire_date TEXT,          -- 到期日
  coupon REAL,               -- 本期票面利率（%）
  transfer_price REAL,       -- 当前转股价（A1.6 当前值）
  transfer_price_init REAL,  -- 初始转股价
  redeem_trig_price REAL,      -- 赎回触发价（A1.5）
  redeem_execute_price REAL,   -- 强赎执行价
  redeem_notice_date TEXT,     -- 赎回相关公告日（含不强赎承诺公告，勿当已强赎）
  redeem_clause TEXT,          -- 赎回条款原文
  resale_trig_price REAL,      -- 回售触发价（A1.7）
  resale_clause TEXT,          -- 回售条款原文
  -- 历史遗留列（2026-11-10 前版本写入，全市场恒 1 无意义，已停用；保留避免迁移）
  is_redeem INTEGER,
  is_sellback INTEGER,
  pure_bond_value REAL,      -- 纯债价值（债底，A1.10）
  floor_premium REAL,        -- 底价溢价率（%）
  raw TEXT,                  -- cov_info 72 列原始 JSON（A1.15：已取到字段全部持久化）
  updated_at TEXT);
"""


def _db():
    conn = store.connect()
    conn.executescript(_SCHEMA)
    conn.commit()
    return conn


def _f(row, key):
    """安全取 cov_info 字段值（NaN/None 归一为 None）。"""
    v = row.get(key)
    if v is None:
        return None
    try:
        if v != v:            # NaN
            return None
    except Exception:
        pass
    s = str(v).strip()
    return s if s else None


def _num(row, key):
    v = _f(row, key)
    if v is None:
        return None
    try:
        return float(v)
    except ValueError:
        return None


def _yn(row, key):
    """'是'/'Y'/True → 1，其余 0。"""
    v = _f(row, key)
    return 1 if (v in ("是", "Y", "1", "True")) else 0


def fetch_terms_one(code: str) -> dict | None:
    """拉取单只转债的条款数据（cov_info + 债底），失败抛异常。

    返回:
        {字段: 值} 字典（已对齐 bond_terms 表列，不含 code）；无数据返回 None。
    """
    import akshare as ak

    # akshare 1.20.44 起 bond_zh_cov_info 更名 bond_cb_info_em（参数与72列结构不变，实测兼容）
    # hasattr 写法替代 getattr(常量名)（ruff B009）
    bond_info = ak.bond_cb_info_em if hasattr(ak, "bond_cb_info_em") else ak.bond_zh_cov_info
    info = bond_info(symbol=code, indicator="基本信息")
    if info is None or info.empty:
        return None
    row = info.iloc[0]
    out = {
        "name": _f(row, "SECURITY_NAME_ABBR"),
        "rating": _f(row, "RATING"),
        "issue_scale": _num(row, "ACTUAL_ISSUE_SCALE"),
        "expire_date": (_f(row, "EXPIRE_DATE") or "")[:10] or None,
        "coupon": _num(row, "COUPON_IR"),
        "transfer_price": _num(row, "TRANSFER_PRICE"),
        "transfer_price_init": _num(row, "INITIAL_TRANSFER_PRICE"),
        "redeem_trig_price": _num(row, "REDEEM_TRIG_PRICE"),
        "redeem_execute_price": _num(row, "EXECUTE_PRICE_HS") or _num(row, "EXECUTE_PRICE_SH"),
        # 实测定论（2026-11-10，全市场 316 只）：IS_REDEEM/IS_SELLBACK 恒为"是"
        # （只表示「有该条款」，无状态价值），二者不再作为状态暴露。
        # NOTICE_DATE_SH/HS 是赎回相关公告日（含「不强赎承诺」公告，天准转债
        # 2026-07 公告后仍存续交易即为证），据此只暴露公告日本身，不猜状态。
        "redeem_notice_date": ((_f(row, "NOTICE_DATE_SH") or _f(row, "NOTICE_DATE_HS")
                                or "")[:10]) or None,
        "redeem_clause": _f(row, "REDEEM_CLAUSE"),
        "resale_trig_price": _num(row, "RESALE_TRIG_PRICE"),
        "resale_clause": _f(row, "RESALE_CLAUSE"),
        "is_redeem": None,          # 停用列（历史遗留，见 schema 注释）
        "is_sellback": None,        # 停用列
        "pure_bond_value": None,
        "floor_premium": None,
        "raw": json.dumps({str(k): (None if _f(row, k) in (None,) else _f(row, k))
                           for k in info.columns}, ensure_ascii=False),
    }
    # 债底：东财历史价值分析最新一行（akshare 列映射已过时，直连原始端点）
    # 走共享 http_get：连接池复用 + 请求/响应完整日志（2026-11-27）
    try:
        from .http import http_get
        r = http_get("https://datacenter-web.eastmoney.com/api/data/get", params={
            "sty": "ALL", "token": "894050c76af8597a853f5b408b759f5d", "st": "date",
            "sr": "-1", "source": "WEB", "type": "RPTA_WEB_KZZ_LS",
            "filter": f'(zcode="{code}")', "p": "1", "ps": "1"}, timeout=FETCH_TIMEOUT)
        rows = (r.json().get("result") or {}).get("data") or []
        if rows:
            out["pure_bond_value"] = round(float(rows[0]["PUREBONDVALUE"]), 3)
            fp = rows[0].get("FLOORPRICE_PREMIUM_RATIO_CB")
            out["floor_premium"] = round(float(fp) * 100, 2) if fp is not None else None
    except Exception as exc:
        log.debug("%s 债底获取失败（不影响其余条款）：%s", code, exc)
    return out


_COLS = ("name,rating,issue_scale,expire_date,coupon,transfer_price,transfer_price_init,"
         "redeem_trig_price,redeem_execute_price,is_redeem,redeem_clause,"
         "resale_trig_price,is_sellback,resale_clause,pure_bond_value,floor_premium,raw")


def save_terms_one(code: str, data: dict):
    """写入/更新单只条款。"""
    now = datetime.now().isoformat(timespec="seconds")
    fields = ["name", "rating", "issue_scale", "expire_date", "coupon",
              "transfer_price", "transfer_price_init", "redeem_trig_price",
              "redeem_execute_price", "redeem_notice_date", "redeem_clause",
              "resale_trig_price", "resale_clause",
              "pure_bond_value", "floor_premium", "raw",
              "is_redeem", "is_sellback"]
    values = [data.get(f) for f in fields]
    with _db() as c:
        c.execute(
            f"""INSERT INTO bond_terms(code,updated_at,{",".join(fields)})
                VALUES (?,?,{",".join("?" * len(fields))})
                ON CONFLICT(code) DO UPDATE SET
                  name=excluded.name, rating=excluded.rating,
                  issue_scale=excluded.issue_scale, expire_date=excluded.expire_date,
                  coupon=excluded.coupon, transfer_price=excluded.transfer_price,
                  transfer_price_init=excluded.transfer_price_init,
                  redeem_trig_price=excluded.redeem_trig_price,
                  redeem_execute_price=excluded.redeem_execute_price,
                  redeem_notice_date=excluded.redeem_notice_date,
                  redeem_clause=excluded.redeem_clause,
                  resale_trig_price=excluded.resale_trig_price,
                  resale_clause=excluded.resale_clause,
                  pure_bond_value=excluded.pure_bond_value,
                  floor_premium=excluded.floor_premium, raw=excluded.raw,
                  updated_at=excluded.updated_at""",
            (code, now, *values))


def sync_all(max_count: int | None = None, stop_event=None) -> dict:
    """全市场条款同步（逐只限速）。幂等：当天已同步直接跳过（除非 force）。

    参数:
        max_count: 只同步前 N 只（测试用）；None 表示全量。
    返回:
        {ok, total, done, failed}。
    """
    codes = store.load_universe()["code"].tolist()
    if max_count:
        codes = codes[:max_count]
    total, done, failed = len(codes), 0, 0
    for i, code in enumerate(codes):
        if stop_event is not None and stop_event.is_set():
            break
        try:
            data = fetch_terms_one(str(code))
            if data:
                save_terms_one(str(code), data)
                done += 1
            else:
                failed += 1
        except Exception as exc:
            failed += 1
            log.warning("条款同步失败 %s（%d/%d）：%s", code, i + 1, total, exc)
        if (i + 1) % 50 == 0:
            log.info("条款同步进度：%d/%d（失败 %d）", i + 1, total, failed)
        if stop_event is not None:
            if stop_event.wait(FETCH_INTERVAL):
                break
        else:
            time.sleep(FETCH_INTERVAL)
    if total and failed < total and not (stop_event and stop_event.is_set()):
        store.mark_fetched("bond_terms")
    cancelled = bool(stop_event is not None and stop_event.is_set())
    log.info("条款同步%s：%d 成功 / %d 失败 / 共 %d",
             "已取消" if cancelled else "完成", done, failed, total)
    return {"ok": failed < total and not cancelled, "cancelled": cancelled,
            "total": total, "done": done, "failed": failed}


_thread = None
_stop_event = threading.Event()
_thread_lock = threading.Lock()


def start_sync_thread():
    """启动条款每日同步线程（幂等；表空时启动即拉，此后每日一次）。"""
    global _thread
    def _loop():
        while not _stop_event.is_set():
            try:
                with _db() as c:
                    n = c.execute("SELECT COUNT(*) FROM bond_terms").fetchone()[0]
                if n == 0 or not store.fetched_today("bond_terms"):
                    sync_all(stop_event=_stop_event)
            except Exception:
                log.exception("条款同步线程异常（次日重试）")
            if _stop_event.is_set():
                break
            # 转债档案库每日同步（用户 2026-11-17：静态层批量+增量，先于行业同步——
            # 行业要写档案表）：全市场历史 ~1067 只含退市，DELIST_DATE 判定状态
            try:
                from .bonds import sync_bond_profiles
                if not store.fetched_today("bond_profile"):
                    sync_bond_profiles()
                    store.mark_fetched("bond_profile")
            except Exception:
                log.debug("转债档案同步失败（下小时重试）")
            if _stop_event.is_set():
                break
            # 行业映射每日同步（顺带线程，延迟导入防循环依赖）：
            # 全市场表「板块」过滤/列显示的数据源（东财行业板块成分 ~86 请求）
            try:
                from .bonds import sync_stock_industries
                if not store.fetched_today("stock_industry"):
                    n2 = sync_stock_industries()
                    store.mark_fetched("stock_industry")
                    log.info("行业映射同步完成，新增 %s 条", n2)
            except Exception:
                log.debug("行业映射同步失败（下小时重试）")
            if _stop_event.wait(3600):
                break

    with _thread_lock:
        if _thread is not None and _thread.is_alive():
            return False
        _stop_event.clear()
        _thread = threading.Thread(target=_loop, daemon=True, name="terms-sync")
        _thread.start()
    log.info("条款同步线程已启动")
    return True


def stop_sync_thread(timeout: float = 10.0) -> bool:
    global _thread
    with _thread_lock:
        _stop_event.set()
        thread = _thread
    if thread is None:
        return True
    thread.join(max(0.0, float(timeout)))
    stopped = not thread.is_alive()
    if stopped:
        _thread = None
    return stopped


def latest_terms() -> list:
    """全量条款快照（按代码排序，含落库时间）。"""
    with _db() as c:
        rows = c.execute(
            "SELECT code,name,rating,issue_scale,expire_date,coupon,transfer_price,"
            "transfer_price_init,redeem_trig_price,redeem_execute_price,"
            "redeem_notice_date,redeem_clause,resale_trig_price,resale_clause,"
            "pure_bond_value,floor_premium,updated_at "
            "FROM bond_terms ORDER BY code").fetchall()
    keys = ["code", "name", "rating", "issue_scale", "expire_date", "coupon",
            "transfer_price", "transfer_price_init", "redeem_trig_price",
            "redeem_execute_price", "redeem_notice_date", "redeem_clause",
            "resale_trig_price", "resale_clause",
            "pure_bond_value", "floor_premium", "updated_at"]
    return [store.row_to_dict(keys, r) for r in rows]


def terms_map() -> dict:
    """{code: 条件精简版}（供 /api/bonds 合并展示与宏观选券因子计算用，不含 raw 大字段）。"""
    with _db() as c:
        rows = c.execute("SELECT code,rating,issue_scale,pure_bond_value,"
                         "redeem_trig_price,redeem_notice_date,floor_premium "
                         "FROM bond_terms").fetchall()
    # floor_premium（底价溢价率）是宏观选券「安全因子」的输入，必须一并返回
    return {r[0]: {"rating": r[1], "issue_scale": r[2], "pure_bond_value": r[3],
                   "redeem_trig_price": r[4], "redeem_notice_date": r[5],
                   "floor_premium": r[6]} for r in rows}
