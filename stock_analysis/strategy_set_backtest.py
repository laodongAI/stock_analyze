# -*- coding: utf-8 -*-
"""策略集回测任务：单飞后台线程，读本地沉淀回放全部（或指定）策略集，结果落 rs_backtest。

同时把每个策略集的摘要写入既有 backtest_run（kind=rule_set），
让"策略研究中心"的实验列表也能看到策略集的每次回测。
只读本地数据，不产生网络请求。
"""
from __future__ import annotations

import json
import threading
import uuid
from datetime import datetime
from typing import Any

import pandas as pd

from . import store, strategy_set_store as rs_store
from .log import get_logger
from .strategy_set_rules import BAR_MINUTES

log = get_logger("strategy_set_backtest")

_state: dict[str, Any] = {"running": False, "started_at": None, "finished_at": None, "phase": "",
                          "done": 0, "total": 0, "label": "", "run_id": None, "error": None,
                          "request": None, "latest_run_id": None}
_lock = threading.Lock()

_LEGACY_RUN_SCHEMA = """
CREATE TABLE IF NOT EXISTS backtest_run (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, kind TEXT NOT NULL,
  strategy TEXT, codes TEXT, period TEXT,
  total_ret REAL, max_dd REAL, win_rate REAL, trades INTEGER, sharpe REAL,
  detail_json TEXT
);
"""


def _closed_days(window_days: int) -> list[str]:
    """最近 N 个已收盘的交易日：盘中运行时剔除当天（未收盘的日内数据无法验证尾盘强平）。"""
    from .strategy_set_data import window_days as local_days
    days = local_days(int(window_days))
    now = store._exchange_local_datetime()
    today = now.strftime("%Y-%m-%d")
    closed = now.hour * 100 + now.minute >= 1505 and not store.is_trading_time(now)
    return [d for d in days if d < today or (d == today and closed)]


def run(strategy_ids: list[str] | None = None, versions: dict[str, int] | None = None,
        window_days: int = 30, max_codes: int = 60, trigger: str = "manual",
        codes: list[str] | None = None, days: list[str] | None = None,
        dataset: dict | None = None, dataset_info: dict | None = None, save: bool = True) -> dict:
    """启动一次回测（单飞）。dataset/dataset_info 可传入已构建好的数据集（迭代任务复用，避免重复读库）。"""
    with _lock:
        if _state["running"]:
            raise ValueError("已有策略集回测任务在运行")
        _state.update(running=True, started_at=datetime.now().isoformat(timespec="seconds"),
                      finished_at=None, phase="queued", done=0, total=0, label="", error=None,
                      run_id=uuid.uuid4().hex[:12], latest_run_id=_state.get("latest_run_id"))
        _state["request"] = {"strategy_ids": strategy_ids, "versions": versions,
                             "window_days": window_days, "max_codes": max_codes, "trigger": trigger,
                             "codes": codes, "days": days}
    thread = threading.Thread(target=_execute, name="rule-set-backtest", daemon=True,
                              kwargs=dict(strategy_ids=strategy_ids, versions=versions,
                                          window_days=window_days, max_codes=max_codes, trigger=trigger,
                                          codes=codes, days=days, dataset=dataset, dataset_info=dataset_info,
                                          save=save))
    thread.start()
    return status()


def _progress(done: int, total: int, label: str) -> None:
    _state["done"], _state["total"], _state["label"] = int(done), int(total), str(label)


def _execute(strategy_ids, versions, window_days, max_codes, trigger, codes, days, dataset,
             dataset_info, save) -> None:
    from . import strategy_set_data, strategy_set_engine, strategy_set_presets

    try:
        days = days or _closed_days(window_days)
        if not days:
            raise ValueError("本地没有已收盘的转债5分钟数据，请先在数据审查页回补")
        versions = versions or {}
        wanted = list(strategy_ids) if strategy_ids else [p.strategy_id for p in strategy_set_presets.PRESETS]
        sets = []
        resolved: dict[str, int] = {}
        active = rs_store.active_versions()
        for strategy_id in wanted:
            version = int(versions.get(strategy_id) or active.get(strategy_id) or 0) or None
            strategy_set = rs_store.load_strategy_set(strategy_id, version)
            if strategy_set is None:
                strategy_set = strategy_set_presets.preset(strategy_id)
            sets.append(strategy_set)
            resolved[strategy_id] = int(versions.get(strategy_id) or version or 1)
        _state["phase"] = "loading"
        if dataset is None:
            dataset, info = strategy_set_data.build_dataset(days=days, max_codes=max_codes, codes=codes,
                                                            progress=_progress)
        else:
            info = dataset_info or {
                "days": days, "start": days[0], "end": days[-1], "universe": len(dataset),
                "loaded": len(dataset), "with_stock": sum(
                    1 for d in dataset.values() if d.frame.attrs.get("stock_available", True)),
                "skipped": [], "untrusted_bars": 0, "bars": 0}
        if not dataset:
            raise ValueError("回放数据集为空：窗口内没有满足条件的转债")
        _state["phase"] = "replaying"
        results = strategy_set_engine.replay(
            dataset, sets, versions=resolved, progress=_progress)
        for item in results["sets"]:
            # 落库只留必要明细：分批记录去掉重复的原因长文本，权益曲线按日末取样
            for trade in item["trades"]:
                trade["stages"] = [{k: v for k, v in stage.items() if k != "reason"}
                                   for stage in trade.get("stages", [])]
            equity = item.get("equity") or []
            item["equity"] = _downsample(equity, 240)
        results["dataset"] = rs_store.clean_json(info)
        results["definitions"] = {
            s.strategy_id: {"name": s.name, "version": resolved[s.strategy_id],
                            "rules_digest": s.rules.digest(), "rules": s.rules.to_dict(),
                            "regularities": s.regularities}
            for s in sets}
        results["trigger"] = trigger
        results["run_id"] = _state["run_id"]
        results["created_at"] = datetime.now().isoformat(timespec="seconds")
        if save:
            _state["phase"] = "saving"
            rs_store.save_backtest(_state["run_id"], bar_minutes=BAR_MINUTES,
                                   window_start=results["window"]["start"], window_end=results["window"]["end"],
                                   days=int(results["window"]["days"]), universe=int(results["window"]["universe"]),
                                   results=results)
            _record_legacy_runs(results)
            _state["latest_run_id"] = _state["run_id"]
        _state["phase"] = "done"
    except Exception as exc:
        _state["phase"] = "failed"
        _state["error"] = str(exc)[:500]
        log.exception("策略集回测失败")
    finally:
        _state["running"] = False
        _state["finished_at"] = datetime.now().isoformat(timespec="seconds")


def _downsample(records: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    if len(records) <= limit:
        return records
    step = len(records) / float(limit)
    return [records[int(i * step)] for i in range(limit)] + [records[-1]]


def _record_legacy_runs(results: dict[str, Any]) -> None:
    """写入既有回测实验表（策略研究中心可见）；失败不影响策略集结果。"""
    try:
        conn = store.connect()
        conn.executescript(_LEGACY_RUN_SCHEMA)
        now = pd.Timestamp.now().strftime("%Y-%m-%d %H:%M:%S")
        for item in results["sets"]:
            metrics = item.get("metrics") or {}
            detail = {"strategy_set": True, "name": item.get("name"), "version": item.get("version"),
                      "run_id": results.get("run_id"), "window": results.get("window"),
                      "fills": item.get("fills"), "fees": item.get("fees"),
                      "events": item.get("events"), "rules_digest": item.get("rules_digest")}
            conn.execute(
                "INSERT INTO backtest_run(ts,kind,strategy,codes,period,total_ret,max_dd,win_rate,trades,"
                "sharpe,detail_json) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (now, "rule_set", f"{item['strategy_id']}@v{item['version']}", "", str(BAR_MINUTES) + "m",
                 float(metrics.get("total_return") or 0), float(metrics.get("max_drawdown") or 0),
                 float(metrics.get("win_rate") or 0), int(metrics.get("trades") or 0),
                 float(metrics.get("sharpe") or 0),
                 json.dumps(detail, ensure_ascii=False, default=str)[:4000]))
        conn.commit()
    except Exception:
        log.exception("策略集回测摘要写入 backtest_run 失败（不影响结果）")


def status() -> dict:
    with _lock:
        return dict(_state)


def result(run_id: str | None = None) -> dict | None:
    """读取回测结果；缺省读最近一次成功落库的任务。"""
    target = run_id or _state.get("latest_run_id")
    if not target:
        return None
    return rs_store.get_backtest(target)


def latest_run_id() -> str | None:
    return _state.get("latest_run_id")


def wait(timeout: float = 600.0) -> dict:
    """测试/脚本用：阻塞等待任务结束。"""
    import time
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not _state["running"]:
            break
        time.sleep(0.05)
    return status()
