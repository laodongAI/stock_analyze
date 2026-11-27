# -*- coding: utf-8 -*-
"""东财上市公司公告采集器。

公告原文先完整留存，标题规则只负责生成待复核候选，不直接写入生命周期事件，
也绝不把 HTTP 抓取成功等同于事件源完整。实盘买入门禁保持现有 fail-closed。
"""
from __future__ import annotations

import json
import re
import threading
import time
from datetime import datetime
from typing import Any

from . import store
from .http import http_get_json
from .log import get_logger

log = get_logger("bond_announcements")
ANN_URL = "https://np-anotice-stock.eastmoney.com/api/security/ann"
SOURCE = "eastmoney_security_ann"
PAGE_SIZE = 100
BATCH_SIZE = 20
CYCLE_SECONDS = 900
REQUEST_GAP_SECONDS = 0.25

# 标题匹配只产生人工复核候选。特意区分“不提前赎回”与“实施赎回”。
_RULES = (
    ("forced_redemption", ("实施赎回", "实施公司可转换债券赎回", "提前赎回", "强制赎回",
                           "赎回提示性公告", "赎回结果", "赎回暨摘牌")),
    ("resale", ("回售",)),
    ("suspension", ("停牌", "暂停转股", "暂停交易")),
    ("resumption", ("复牌", "恢复转股", "恢复交易")),
    ("maturity", ("到期兑付", "到期本息", "摘牌提示", "终止上市")),
    ("rating", ("信用评级", "跟踪评级", "评级报告")),
)


def classify_announcement(title: str) -> dict[str, Any] | None:
    """返回候选事件类型及待复核状态；不对状态/日期作无证据推断。"""
    text = str(title or "").strip()
    if not text:
        return None
    # 先处理否定/承诺语义。标题中“未来六个月不行使……提前赎回权”包含
    # “提前赎回”字样，但并非实际强赎，必须优先识别否定语境。
    compact = re.sub(r"[\s，。；：、（）()《》“”\"'\-]", "", text)
    no_redemption = re.search(
        r"(?:未来.{0,10}不行使|不行使.{0,16}|未来.{0,10}不提前|不提前).{0,18}提前赎回|"
        r"(?:未来.{0,10}不提前赎回|不提前赎回|不行使.{0,16}提前赎回权)",
        compact
    )
    if no_redemption:
        return {"event_type": "no_redemption_commitment", "review_status": "pending",
                "classification_method": "title_keyword_v1",
                "classification_confidence": "low"}
    for event_type, keywords in _RULES:
        if any(word in text for word in keywords):
            return {"event_type": event_type, "review_status": "pending",
                    "classification_method": "title_keyword_v1",
                    "classification_confidence": "low"}
    return None


def ensure_schema() -> None:
    """独立公告表与采集覆盖表；不改变既有生命周期事件语义。"""
    with store.connect() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS bond_announcements (
          source TEXT NOT NULL,
          announcement_id TEXT NOT NULL,
          bond_code TEXT NOT NULL,
          issuer_stock_code TEXT NOT NULL,
          notice_date TEXT,
          title TEXT NOT NULL,
          article_url TEXT,
          event_type TEXT,
          review_status TEXT NOT NULL DEFAULT 'unclassified',
          classification_method TEXT,
          classification_confidence TEXT,
          raw_json TEXT NOT NULL,
          first_seen_at TEXT NOT NULL,
          last_seen_at TEXT NOT NULL,
          PRIMARY KEY(source, announcement_id, bond_code)
        );
        CREATE INDEX IF NOT EXISTS idx_bond_announcements_review
          ON bond_announcements(review_status, notice_date DESC);
        CREATE INDEX IF NOT EXISTS idx_bond_announcements_bond_date
          ON bond_announcements(bond_code, notice_date DESC);
        CREATE TABLE IF NOT EXISTS bond_announcement_sync_state (
          bond_code TEXT NOT NULL,
          issuer_stock_code TEXT NOT NULL,
          source TEXT NOT NULL,
          last_attempt_at TEXT,
          last_success_at TEXT,
          total_count INTEGER,
          fetched_count INTEGER NOT NULL DEFAULT 0,
          pages_fetched INTEGER NOT NULL DEFAULT 0,
          coverage_from TEXT,
          coverage_to TEXT,
          transport_complete INTEGER NOT NULL DEFAULT 0,
          semantic_complete INTEGER NOT NULL DEFAULT 0,
          last_error TEXT,
          PRIMARY KEY(bond_code, source)
        );
        """)


def _extract_page(payload: dict) -> tuple[list[dict], int | None]:
    data = payload.get("data") or {}
    rows = data.get("list") or []
    total = data.get("total_hits")
    if total is None:
        total = data.get("total")
    try:
        total = int(total) if total is not None else None
    except (TypeError, ValueError):
        total = None
    return [r for r in rows if isinstance(r, dict)], total


def _article_id(item: dict) -> str:
    return str(item.get("art_code") or item.get("id") or item.get("announcement_id") or "").strip()


def _notice_date(item: dict) -> str | None:
    value = item.get("notice_date") or item.get("display_time") or item.get("noticeDate")
    if not value:
        return None
    return str(value).replace("/", "-")[:10]


def _article_url(item: dict, article_id: str) -> str | None:
    direct = item.get("url") or item.get("article_url")
    if direct:
        return str(direct)
    columns = item.get("columns") or []
    if columns and isinstance(columns[0], dict):
        code = columns[0].get("column_code") or columns[0].get("columnCode")
        if code and article_id:
            return f"https://data.eastmoney.com/notices/detail/{code}/{article_id}.html"
    return None


def _save_page(bond_code: str, issuer_code: str, rows: list[dict]) -> int:
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    inserted = 0
    with store.connect() as conn:
        for item in rows:
            aid = _article_id(item)
            title = str(item.get("title") or item.get("notice_title") or "").strip()
            if not aid or not title:
                continue
            candidate = classify_announcement(title)
            raw = json.dumps(item, ensure_ascii=False, sort_keys=True, default=str)
            values = candidate or {}
            conn.execute("""
              INSERT INTO bond_announcements
                (source,announcement_id,bond_code,issuer_stock_code,notice_date,title,
                 article_url,event_type,review_status,classification_method,
                 classification_confidence,raw_json,first_seen_at,last_seen_at)
              VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)
              ON CONFLICT(source,announcement_id,bond_code) DO UPDATE SET
                last_seen_at=excluded.last_seen_at,
                raw_json=excluded.raw_json,
                article_url=COALESCE(excluded.article_url,bond_announcements.article_url),
                notice_date=COALESCE(excluded.notice_date,bond_announcements.notice_date),
                title=excluded.title
            """, (SOURCE, aid, bond_code, issuer_code, _notice_date(item), title,
                  _article_url(item, aid), values.get("event_type"),
                  values.get("review_status", "unclassified"),
                  values.get("classification_method"),
                  values.get("classification_confidence"), raw, now, now))
            inserted += conn.execute("SELECT changes()").fetchone()[0]
    return inserted


def sync_bond_announcements(bond_code: str, issuer_stock_code: str,
                            max_pages: int = 100) -> dict:
    """同步一只转债对应正股发行人的公告；只有分页总数可核实时标记传输完整。"""
    ensure_schema()
    bond_code, issuer_stock_code = str(bond_code).zfill(6), str(issuer_stock_code).zfill(6)
    if not bond_code.isdigit() or not issuer_stock_code.isdigit():
        raise ValueError("转债代码和正股代码必须为6位数字")
    attempted = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with store.connect() as conn:
        conn.execute("""
          INSERT INTO bond_announcement_sync_state
            (bond_code,issuer_stock_code,source,last_attempt_at,last_error,
             transport_complete,semantic_complete)
          VALUES(?,?,?,?,NULL,0,0)
          ON CONFLICT(bond_code,source) DO UPDATE SET
            issuer_stock_code=excluded.issuer_stock_code,
            last_attempt_at=excluded.last_attempt_at,last_error=NULL,
            transport_complete=0,semantic_complete=0
        """, (bond_code, issuer_stock_code, SOURCE, attempted))

    fetched, pages, total = 0, 0, None
    fetched_ids: set[str] = set()
    notice_dates: list[str] = []
    try:
        while pages < max(1, min(int(max_pages), 500)):
            page_no = pages + 1
            payload = http_get_json(
                ANN_URL,
                params={"sr": "-1", "page_size": str(PAGE_SIZE),
                        "page_index": str(page_no), "ann_type": "A",
                        "client_source": "web", "stock_list": issuer_stock_code},
                headers={"Referer": "https://data.eastmoney.com/"},
                timeout=15,
            )
            rows, page_total = _extract_page(payload)
            if total is None:
                total = page_total
            elif page_total is not None and total != page_total:
                raise ValueError("公告分页期间 total_hits 发生变化，覆盖结果不可信")
            _save_page(bond_code, issuer_stock_code, rows)
            page_ids = {_article_id(item) for item in rows if _article_id(item)}
            new_ids = page_ids - fetched_ids
            fetched_ids.update(page_ids)
            fetched = len(fetched_ids)
            notice_dates.extend(d for d in (_notice_date(item) for item in rows) if d)
            pages += 1
            if not rows or not new_ids or (total is not None and fetched >= total):
                break
            if len(rows) < PAGE_SIZE and total is None:
                # 无总数且页长不足，不能证明后续没有遗漏。
                break
            time.sleep(REQUEST_GAP_SECONDS)

        transport_complete = total is not None and fetched >= total
        if total == 0:
            transport_complete = True
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with store.connect() as conn:
            conn.execute("""
              UPDATE bond_announcement_sync_state SET
                last_success_at=?,total_count=?,fetched_count=?,pages_fetched=?,
                coverage_from=?,coverage_to=?,transport_complete=?,
                semantic_complete=0,last_error=NULL
              WHERE bond_code=? AND source=?
            """, (now, total, fetched, pages,
                  min(notice_dates) if notice_dates else None,
                  max(notice_dates) if notice_dates else None,
                  int(transport_complete), bond_code, SOURCE))
        return {"bond_code": bond_code, "issuer_stock_code": issuer_stock_code,
                "fetched": fetched, "pages": pages, "total": total,
                "transport_complete": transport_complete,
                "semantic_complete": False}
    except Exception as exc:
        with store.connect() as conn:
            conn.execute("""
              UPDATE bond_announcement_sync_state SET last_error=?,
                fetched_count=?,pages_fetched=?,transport_complete=0,
                semantic_complete=0 WHERE bond_code=? AND source=?
            """, (str(exc)[:1000], fetched, pages, bond_code, SOURCE))
        raise


def sync_announcement_batch(limit: int = BATCH_SIZE) -> dict:
    """按档案库轮询采集，避免启动时对全市场发行人瞬时并发请求。"""
    ensure_schema()
    profiles = store.connect().execute("""
      SELECT code,stock_code FROM bond_profile
      WHERE status='active' AND stock_code IS NOT NULL AND TRIM(stock_code)!=''
      ORDER BY code
    """).fetchall()
    if not profiles:
        return {"processed": 0, "succeeded": 0, "failed": 0, "reason": "bond_profile_empty"}
    with store.connect() as conn:
        cursor = conn.execute("""
          SELECT bond_code FROM bond_announcement_sync_state
          WHERE source=? AND last_success_at IS NOT NULL
          ORDER BY last_success_at ASC LIMIT 1
        """, (SOURCE,)).fetchone()
    start_after = cursor[0] if cursor else ""
    ordered = [p for p in profiles if p[0] > start_after] + [p for p in profiles if p[0] <= start_after]
    succeeded = failed = 0
    for bond_code, stock_code in ordered[:max(1, min(int(limit), 100))]:
        try:
            sync_bond_announcements(bond_code, stock_code)
            succeeded += 1
        except Exception as exc:
            failed += 1
            log.warning("转债公告采集失败 %s/%s：%s", bond_code, stock_code, exc)
    return {"processed": min(len(ordered), max(1, min(int(limit), 100))),
            "succeeded": succeeded, "failed": failed}


def announcement_sync_status() -> dict:
    """公告采集覆盖与复核队列状态；不输出“完整”布尔值的误导性结论。"""
    ensure_schema()
    conn = store.connect()
    state = conn.execute("""
      SELECT COUNT(*),SUM(CASE WHEN transport_complete=1 THEN 1 ELSE 0 END),
             SUM(CASE WHEN semantic_complete=1 THEN 1 ELSE 0 END),
             SUM(CASE WHEN last_error IS NOT NULL THEN 1 ELSE 0 END),
             MAX(last_success_at)
      FROM bond_announcement_sync_state WHERE source=?
    """, (SOURCE,)).fetchone()
    review = conn.execute("""
      SELECT review_status,COUNT(*) FROM bond_announcements GROUP BY review_status
    """).fetchall()
    return {"source": SOURCE, "bonds_tracked": state[0] or 0,
            "transport_complete_bonds": state[1] or 0,
            "semantic_complete_bonds": state[2] or 0,
            "bonds_with_errors": state[3] or 0,
            "last_success_at": state[4],
            "review_queue": {row[0]: row[1] for row in review},
            "live_buy_gate": "仍保持fail-closed；公告语义完整性尚未验证"}


_stop = threading.Event()
_thread: threading.Thread | None = None


def _run_loop() -> None:
    while not _stop.is_set():
        try:
            stats = sync_announcement_batch()
            log.info("公告采集批次完成：%s", stats)
        except Exception:
            log.exception("公告采集批次异常")
        _stop.wait(CYCLE_SECONDS)


def start_sync_thread() -> bool:
    global _thread
    if _thread and _thread.is_alive():
        return True
    ensure_schema()
    _stop.clear()
    _thread = threading.Thread(target=_run_loop, name="bond-announcements", daemon=True)
    _thread.start()
    return True


def stop_sync_thread(timeout: float = 10.0) -> bool:
    global _thread
    _stop.set()
    if _thread and _thread.is_alive():
        _thread.join(max(0.0, float(timeout)))
    stopped = not (_thread and _thread.is_alive())
    if stopped:
        _thread = None
    return stopped

 
def list_review_queue(limit: int = 100) -> list[dict]:
    """返回低置信度待复核公告，保留原始链接供人工打开核验。"""
    ensure_schema()
    limit = max(1, min(int(limit), 500))
    rows = store.connect().execute("""
      SELECT bond_code,issuer_stock_code,announcement_id,notice_date,title,
             article_url,event_type,classification_confidence
      FROM bond_announcements WHERE review_status='pending'
      ORDER BY notice_date DESC,first_seen_at DESC LIMIT ?
    """, (limit,)).fetchall()
    return [{"bond_code": r[0], "issuer_stock_code": r[1], "announcement_id": r[2],
             "notice_date": r[3], "title": r[4], "article_url": r[5],
             "event_type": r[6], "confidence": r[7]} for r in rows]
