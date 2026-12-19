# -*- coding: utf-8 -*-
"""可转债驱动的数据采集范围。

默认数据域只包含当前有效可转债关联的正股及其行业板块。
历史档案仍保留在 bond_profile，但不得自动扩张当前行情采集范围。
"""
from __future__ import annotations

import os
import threading
import time
from datetime import date, datetime, timezone
from typing import Any

from . import store


def effective_bond_stock_scope(as_of: date | None = None, *, connection=None) -> dict[str, Any]:
    """返回当前有效可转债、去重正股及已知行业。

    有效口径：档案状态 active、未摘牌、尚未到期、已到上市日。
    stock_code 为空的转债保留在 bonds 中，但不会产生正股采集目标。
    不使用历史 delisted 档案扩张股票/板块同步范围。
    """
    as_of = as_of or date.today()
    day = as_of.isoformat()
    db = connection if connection is not None else store.connect()
    rows = db.execute(
        """
        SELECT code, stock_code, industry
          FROM bond_profile
         WHERE lower(coalesce(status, 'active')) = 'active'
           AND (delist_date IS NULL OR trim(delist_date) = '')
           AND (listing_date IS NULL OR trim(listing_date) = '' OR date(listing_date) <= date(?))
           AND (expire_date IS NULL OR trim(expire_date) = '' OR date(expire_date) >= date(?))
         ORDER BY code
        """,
        (day, day),
    ).fetchall()
    bonds: list[str] = []
    stocks: set[str] = set()
    industries: dict[str, str] = {}
    unmapped_bonds: list[str] = []
    for code, stock_code, industry in rows:
        bond = str(code or "").zfill(6)
        stock_raw = str(stock_code or "").strip()
        if not bond:
            continue
        bonds.append(bond)
        if not stock_raw or stock_raw == "000000":
            unmapped_bonds.append(bond)
            continue
        stock = stock_raw.zfill(6)
        stocks.add(stock)
        value = str(industry or "").strip()
        if value and value != "未知":
            industries[stock] = value
    return {
        "as_of": day,
        "source": "bond_profile",
        "bond_codes": sorted(set(bonds)),
        "unmapped_bond_codes": sorted(set(unmapped_bonds)),
        "unmapped_bond_count": len(set(unmapped_bonds)),
        "stock_codes": sorted(stocks),
        "stock_industries": industries,
        "bond_count": len(set(bonds)),
        "stock_count": len(stocks),
    }


def effective_sector_scope(as_of: date | None = None) -> dict[str, Any]:
    """从有效可转债关联正股推导行业板块集合，不扫描全市场板块成分股。"""
    scope = effective_bond_stock_scope(as_of)
    sectors = sorted(set(scope["stock_industries"].values()))
    unmapped = sorted(set(scope["stock_codes"]) - set(scope["stock_industries"]))
    return {
        "as_of": scope["as_of"],
        "source": scope["source"],
        "bond_count": scope["bond_count"],
        "unmapped_bond_codes": scope.get("unmapped_bond_codes", []),
        "unmapped_bond_count": scope.get("unmapped_bond_count", len(scope.get("unmapped_bond_codes", []))),
        "stock_count": scope["stock_count"],
        "mapped_stock_count": len(scope["stock_industries"]),
        "unmapped_stock_codes": unmapped,
        "unmapped_stock_count": len(unmapped),
        "sector_names": sectors,
        "sector_count": len(sectors),
    }


# 数据范围维护使用独立线程与独立停止事件，不占用行情同步线程的生命周期。

_SCOPE_LOCK = threading.RLock()
_SCOPE_STOP = threading.Event()
_SCOPE_WAKE = threading.Event()
_SCOPE_THREAD: threading.Thread | None = None
_SCOPE_STATE: dict[str, Any] = {
    "enabled": False, "running": False, "phase": "stopped",
    "started_at": None, "last_started_at": None, "last_success_at": None,
    "last_error": None, "last_result": None, "attempts": 0, "successes": 0,
    "failures": 0, "next_run_at": None, "retry_in_seconds": None,
}


def _scope_now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def data_scope_status() -> dict[str, Any]:
    """返回数据范围后台维护任务的可观测状态。"""
    with _SCOPE_LOCK:
        result = dict(_SCOPE_STATE)
        thread = _SCOPE_THREAD
        result["running"] = bool(thread and thread.is_alive())
        result["thread_name"] = thread.name if thread else None
        return result


def _scope_sync_once() -> dict[str, Any]:
    """完整刷新有效转债档案和关联正股行业；档案不完整时禁止推进行业池。"""
    from .bonds import sync_bond_profiles, sync_stock_industries

    profile = sync_bond_profiles()
    if not profile.get("sync_complete"):
        raise RuntimeError(
            f"可转债档案同步不完整：total={profile.get('source_total')}, "
            f"upserted={profile.get('upserted')}"
        )
    changed = sync_stock_industries()
    scope = effective_sector_scope()
    return {
        "profile": profile, "industry_changed": changed,
        "scope": {
            "bond_count": scope["bond_count"], "unmapped_bond_count": scope["unmapped_bond_count"],
            "stock_count": scope["stock_count"], "mapped_stock_count": scope["mapped_stock_count"],
            "unmapped_stock_count": scope["unmapped_stock_count"],
            "sector_count": scope["sector_count"],
        },
    }


def _scope_loop():
    interval = max(3600, int(os.environ.get("SA_DATA_SCOPE_INTERVAL_SECONDS", "86400")))
    retry_base = max(60, int(os.environ.get("SA_DATA_SCOPE_RETRY_SECONDS", "300")))
    retry_max = max(retry_base, int(os.environ.get("SA_DATA_SCOPE_RETRY_MAX_SECONDS", "3600")))
    failures = 0
    with _SCOPE_LOCK:
        _SCOPE_STATE.update({"enabled": True, "phase": "running", "started_at": _scope_now()})
    while not _SCOPE_STOP.is_set():
        started = _scope_now()
        with _SCOPE_LOCK:
            _SCOPE_STATE.update({"phase": "syncing", "last_started_at": started,
                                 "attempts": _SCOPE_STATE["attempts"] + 1})
        try:
            result = _scope_sync_once()
            failures = 0
            next_run = time.time() + interval
            with _SCOPE_LOCK:
                _SCOPE_STATE.update({
                    "phase": "waiting", "last_success_at": _scope_now(),
                    "last_error": None, "last_result": result,
                    "successes": _SCOPE_STATE["successes"] + 1,
                    "next_run_at": datetime.fromtimestamp(next_run).astimezone().isoformat(timespec="seconds"),
                    "retry_in_seconds": interval,
                })
            wait_seconds = interval
        except Exception as exc:
            failures += 1
            wait_seconds = min(retry_max, retry_base * (2 ** min(failures - 1, 10)))
            with _SCOPE_LOCK:
                _SCOPE_STATE.update({
                    "phase": "retry_wait", "last_error": str(exc)[:500],
                    "failures": _SCOPE_STATE["failures"] + 1,
                    "next_run_at": datetime.fromtimestamp(
                        time.time() + wait_seconds).astimezone().isoformat(timespec="seconds"),
                    "retry_in_seconds": wait_seconds,
                })
        if _SCOPE_WAKE.wait(wait_seconds):
            _SCOPE_WAKE.clear()
            if _SCOPE_STOP.is_set():
                break
            # 手动重试只唤醒当前工作线程，不创建第二个同步线程。
            continue
        if _SCOPE_STOP.is_set():
            break
    with _SCOPE_LOCK:
        _SCOPE_STATE.update({"enabled": False, "phase": "stopped", "next_run_at": None,
                             "retry_in_seconds": None})


def start_data_scope_sync() -> dict[str, Any]:
    """启动独立的数据范围维护线程；重复调用幂等。"""
    global _SCOPE_THREAD
    with _SCOPE_LOCK:
        if _SCOPE_THREAD and _SCOPE_THREAD.is_alive():
            _SCOPE_STATE["enabled"] = True
            return data_scope_status()
        _SCOPE_STOP.clear()
        _SCOPE_WAKE.clear()
        _SCOPE_STATE.update({"enabled": True, "running": True, "phase": "running"})
        _SCOPE_THREAD = threading.Thread(
            target=_scope_loop, name="data-scope-sync", daemon=True
        )
        _SCOPE_THREAD.start()
    return data_scope_status()


def stop_data_scope_sync(timeout: float = 10.0) -> dict[str, Any]:
    """请求停止并等待独立线程退出；返回值明确表达是否真正停止。"""
    global _SCOPE_THREAD
    _SCOPE_STOP.set()
    _SCOPE_WAKE.set()
    with _SCOPE_LOCK:
        thread = _SCOPE_THREAD
    if thread and thread.is_alive():
        thread.join(max(0.0, float(timeout)))
    stopped = not bool(thread and thread.is_alive())
    with _SCOPE_LOCK:
        if stopped:
            _SCOPE_THREAD = None
            _SCOPE_STATE.update({"enabled": False, "running": False, "phase": "stopped"})
        else:
            _SCOPE_STATE.update({"enabled": True, "running": True, "phase": "stopping"})
        result = dict(_SCOPE_STATE)
        result["stopped"] = stopped
        return result


def retry_data_scope_sync() -> dict[str, Any]:
    """立即重试：唤醒当前等待中的线程；若已停止则重新启动。"""
    with _SCOPE_LOCK:
        thread = _SCOPE_THREAD
        alive = bool(thread and thread.is_alive())
    if not alive:
        return start_data_scope_sync()
    _SCOPE_WAKE.set()
    return data_scope_status()
