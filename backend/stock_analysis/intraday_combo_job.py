# -*- coding: utf-8 -*-
"""日内组合一键回测 job（用户 2026-11-20：前端一键跑合成组合出报告）。

架构：前端按钮 → subprocess 并行跑两个已验证的研究脚本
（research_intraday_combo.py = 严选股 macd_only 基线；
 research_intraday_dual.py = 12条经验双引擎，取其 strong_only 引擎），
各自落 result JSON；完成后 report() 读两份 JSON 合成账本
（macd_only 50% + strong 50% 等权，2026-11-20 回测定论：分散互补回撤减半）。

单飞（同时只允许一轮）；进度 = 进程存活 + 两个结果文件的新鲜度。
回测耗时约 5~15 分钟（全市场 39 个有效交易日的 5 分钟重放）。
"""
import json
import os
import subprocess
import sys
import threading
import time
from datetime import datetime

from .log import get_logger

log = get_logger("intraday_combo")

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SCRIPTS = [
    ("combo", os.path.join(_ROOT, "data_cache", "research_intraday_combo.py")),
    ("dual", os.path.join(_ROOT, "data_cache", "research_intraday_dual.py")),
]
RESULTS = {
    "combo": os.path.join(_ROOT, "data_cache", "research_intraday_combo_result.json"),
    "dual": os.path.join(_ROOT, "data_cache", "research_intraday_dual_result.json"),
}

_state_lock = threading.Lock()
_state = {"running": False, "started_at": None, "finished_at": None,
          "phase": "", "error": None, "procs": []}


def _result_mtime() -> dict:
    out = {}
    for k, p in RESULTS.items():
        out[k] = os.path.getmtime(p) if os.path.exists(p) else None
    return out


def run() -> dict:
    """启动一轮全市场日内组合回测（单飞）。"""
    with _state_lock:
        if _state["running"]:
            raise ValueError("已有回测在运行，请等待完成")
        _state.update({"running": True, "started_at": datetime.now().isoformat(
            timespec="seconds"), "finished_at": None, "phase": "启动研究脚本",
            "error": None})
    procs = []
    try:
        for name, script in SCRIPTS:
            logf = open(os.path.join(_ROOT, "data_cache",
                                     f"research_{name}_job.log"), "w",
                        encoding="utf-8")
            p = subprocess.Popen(
                [sys.executable, "-I", "-u", script],
                cwd=_ROOT, stdout=logf, stderr=subprocess.STDOUT)
            procs.append((name, p, logf))
        with _state_lock:
            _state["procs"] = [(n, p.pid) for n, p, _ in procs]
            _state["phase"] = "全市场回放中（约 5~15 分钟）"
        threading.Thread(target=_wait_done, args=(procs,), daemon=True,
                         name="intraday-combo-job").start()
        return {"ok": True, "msg": "回测已启动（后台约 5~15 分钟）",
                "pids": [p.pid for _, p, _ in procs]}
    except Exception as exc:
        with _state_lock:
            _state["running"] = False
            _state["phase"] = "启动失败"
            _state["error"] = str(exc)[:200]
        raise


def _wait_done(procs) -> None:
    """等待两个研究进程退出（daemon 线程）。"""
    for name, p, logf in procs:
        p.wait()
        logf.close()
    with _state_lock:
        ok = all(p.returncode == 0 for _, p, _ in procs)
        _state["running"] = False
        _state["finished_at"] = datetime.now().isoformat(timespec="seconds")
        _state["phase"] = "完成" if ok else "完成（部分脚本报错，看日志）"
        _state["error"] = None if ok else "存在非零退出脚本，详见 data_cache/research_*_job.log"


def status() -> dict:
    with _state_lock:
        running = _state["running"]
        st = {k: _state[k] for k in ("running", "started_at", "finished_at",
                                     "phase", "error")}
        st["pids"] = list(_state.get("procs") or [])
    st["results"] = _result_mtime()
    # 结果文件新鲜度：晚于本次启动时间 = 本轮产物
    if st["started_at"]:
        started = datetime.fromisoformat(st["started_at"]).timestamp()
        st["fresh"] = {k: bool(v and v >= started) for k, v in st["results"].items()}
    else:
        st["fresh"] = {k: False for k in st["results"]}
    return st


def _load(key: str) -> dict | None:
    p = RESULTS[key]
    if not os.path.exists(p):
        return None
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def report() -> dict:
    """读取两份结果 JSON 并合成账本（macd_only 50% + strong_only 50%）。"""
    combo = _load("combo")
    dual = _load("dual")
    if not combo or not dual:
        raise ValueError("尚无完整回测结果：请先执行一键回测")
    d1 = {d["date"]: d.get("macd_only", 0) for d in combo.get("daily", [])}
    d2 = {d["date"]: d.get("strong_only", 0) for d in dual.get("daily", [])}
    dates = sorted(set(d1) | set(d2))
    rets = [(d1.get(d, 0.0) + d2.get(d, 0.0)) / 2 for d in dates]
    eq, peak, mdd = 1.0, 1.0, 0.0
    for r in rets:
        eq *= (1 + r)
        peak = max(peak, eq)
        mdd = min(mdd, eq / peak - 1)
    total = eq - 1
    n = max(len(rets), 1)
    ann = (1 + total) ** (244 / n) - 1
    nz = [r for r in rets if abs(r) > 1e-12]
    win = (sum(1 for r in nz if r > 0) / len(nz)) if nz else 0.0
    combined = {"dates": dates, "rets": [round(r, 6) for r in rets],
                "equity": [round(eq2, 4) for eq2 in _cumprod(rets)],
                "metrics": {"total_ret": round(total, 4), "ann_ret": round(ann, 4),
                            "max_dd": round(mdd, 4), "day_win": round(win, 4),
                            "active_days": len(nz)}}
    return {"combined": combined,
            "variants": {k: v.get("variants") for k, v in
                         (("combo", combo), ("dual", dual))},
            "trades": dual.get("trade_detail", [])[:100],
            "generated_at": datetime.now().isoformat(timespec="seconds")}


def _cumprod(rets):
    out, cur = [], 1.0
    for r in rets:
        cur *= (1 + r)
        out.append(cur)
    return out
