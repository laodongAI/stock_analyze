# -*- coding: utf-8 -*-
"""可转债开盘强势扫描：只使用本地已沉淀且时间已完成的 K 线。

该模块是研究候选池，不生成买入指令。默认在上海时间 09:45 后评估当日首根
15 分钟 Bar；开盘因子只使用首根 Bar，前两日因子只使用此前完整交易日。
所有读取均为有界 SQLite 查询，不触发逐券网络抓取。
"""
from __future__ import annotations

from datetime import date, datetime
import json
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from . import store
from .data import resample_minute_from5
from .indicators import macd

SHANGHAI = ZoneInfo("Asia/Shanghai")
WEIGHTS = {
    "opening": 0.25,
    "volume": 0.15,
    "prior_trend": 0.20,
    "macd": 0.15,
    "stock_link": 0.15,
    "market": 0.10,
}
SCORING_BOUNDS = {
    "opening_return_pct": [-1.5, 2.5],
    "opening_volume_ratio": [0.5, 2.5],
    "prior_two_day_return_pct": [-4.0, 4.0],
    "macd_hist_momentum": [-0.8, 0.8],
    "stock_link_composite": [-2.0, 3.0],
    "market_regime": [-2.0, 2.0],
}
MACD_CONFIG = {"fast": 12, "slow": 26, "signal": 9, "history_bars": 120, "momentum_lag_bars": 3}
SIGNAL_THRESHOLDS = {"opening_positive_pct": 0.3, "volume_ratio_strong": 1.3, "macd_score_strong": 60.0}


def _bounded_score(value: float, low: float, high: float) -> float:
    if not np.isfinite(value):
        return float("nan")
    return float(np.clip((value - low) / (high - low) * 100.0, 0.0, 100.0))


def _day_return(day: pd.DataFrame) -> float | None:
    if day.empty:
        return None
    first = float(day.iloc[0]["open"])
    last = float(day.iloc[-1]["close"])
    return (last / first - 1.0) * 100.0 if first > 0 else None


def _opening_bar(day: pd.DataFrame) -> pd.Series | None:
    """返回结束时间为 09:45 的首根 15 分钟 Bar；不使用后续盘中 Bar。"""
    if day.empty:
        return None
    stamps = pd.to_datetime(day["datetime"])
    mask = (stamps.dt.hour == 9) & (stamps.dt.minute == 45)
    rows = day.loc[mask]
    return None if rows.empty else rows.iloc[0]


def score_bond_features(
    bond_bars: pd.DataFrame,
    stock_bars: pd.DataFrame | None = None,
    index_daily: pd.DataFrame | None = None,
    as_of: str | date | None = None,
) -> dict:
    """纯函数：为单只转债计算可解释分数，便于单元测试与历史回放。"""
    if bond_bars is None or bond_bars.empty:
        return {"eligible": False, "reason": "缺少转债15分钟K线", "score": None}
    bars = bond_bars.copy()
    bars["datetime"] = pd.to_datetime(bars["datetime"])
    bars["date"] = bars["datetime"].dt.date
    target = date.fromisoformat(as_of) if isinstance(as_of, str) else as_of
    target = target or max(bars["date"])
    bars = bars[bars["date"] <= target].sort_values("datetime").reset_index(drop=True)
    # 纯评分入口自身也实施时点截断，防止调用方误传目标日后续Bar造成未来函数。
    cutoff = pd.Timestamp(datetime.combine(target, datetime.strptime("09:45", "%H:%M").time()))
    bars = bars[bars["datetime"] <= cutoff].reset_index(drop=True)
    today = bars[bars["date"] == target].reset_index(drop=True)
    opening = _opening_bar(today)
    if opening is None:
        return {"eligible": False, "reason": "尚无当日09:45完成的首根15分钟Bar", "score": None}
    if float(opening["open"]) <= 0:
        return {"eligible": False, "reason": "开盘价无效", "score": None}

    previous_days = sorted(d for d in bars["date"].unique() if d < target)[-2:]
    prior = bars[bars["date"].isin(previous_days)].copy()
    daily_returns = []
    for _, day in prior.groupby("date", sort=True):
        ret = _day_return(day)
        if ret is not None:
            daily_returns.append(ret)
    prior_trend = float(np.mean(daily_returns)) if daily_returns else None

    # MACD 必须基于截至目标日已完成的 15m Bar 计算，包含当日首根 09:45 Bar。
    # 不得只看前一交易日 MACD 动能，也不得读取 09:45 之后的未来 Bar。
    macd_input = bars.tail(MACD_CONFIG["history_bars"])
    macd_score = None
    macd_hist = None
    macd_zone = "unknown"
    if len(macd_input) >= MACD_CONFIG["slow"] + MACD_CONFIG["signal"]:
        hist = macd(macd_input["close"].astype(float), fast=MACD_CONFIG["fast"],
                    slow=MACD_CONFIG["slow"], signal=MACD_CONFIG["signal"])["hist"]
        macd_hist = float(hist.iloc[-1])
        macd_zone = "red" if macd_hist > 0 else "green" if macd_hist < 0 else "zero"
        lag = MACD_CONFIG["momentum_lag_bars"]
        prev_hist = float(hist.iloc[-1 - lag]) if len(hist) > lag else macd_hist
        macd_score = _bounded_score((macd_hist - prev_hist) / max(abs(float(macd_input["close"].iloc[-1])), 1e-9) * 1000,
                                    *SCORING_BOUNDS["macd_hist_momentum"])
    if macd_zone != "red":
        zone_text = {"green": "绿区", "zero": "零轴附近", "unknown": "数据不足/无法确认"}.get(macd_zone, "未知")
        return {
            "eligible": False, "score": None, "macd_zone": macd_zone,
            "macd_hist": round(macd_hist, 6) if macd_hist is not None else None,
            "reason": f"15分钟MACD未进入红区（当前：{zone_text}），按弱势或未确认处理",
            "as_of": target.isoformat(),
            "signal_time": pd.Timestamp(opening["datetime"]).strftime("%Y-%m-%d %H:%M:%S"),
        }

    prior_first_volumes = []
    for _, day in bars[bars["date"].isin(previous_days)].groupby("date", sort=True):
        first = _opening_bar(day)
        if first is not None and float(first["volume"]) > 0:
            prior_first_volumes.append(float(first["volume"]))
    volume_ratio = None
    if prior_first_volumes:
        baseline = float(np.median(prior_first_volumes))
        if baseline > 0:
            volume_ratio = float(opening["volume"]) / baseline

    opening_ret = (float(opening["close"]) / float(opening["open"]) - 1) * 100
    opening_score = _bounded_score(opening_ret, *SCORING_BOUNDS["opening_return_pct"])
    volume_score = _bounded_score(volume_ratio, *SCORING_BOUNDS["opening_volume_ratio"]) if volume_ratio is not None else None
    trend_score = _bounded_score(prior_trend, *SCORING_BOUNDS["prior_two_day_return_pct"]) if prior_trend is not None else None

    stock_ret = None
    stock_link_score = None
    if stock_bars is not None and not stock_bars.empty:
        sb = stock_bars.copy()
        sb["datetime"] = pd.to_datetime(sb["datetime"])
        sb = sb[(sb["datetime"].dt.date == target)]
        stock_open = _opening_bar(sb)
        if stock_open is not None and float(stock_open["open"]) > 0:
            stock_ret = (float(stock_open["close"]) / float(stock_open["open"]) - 1) * 100
            # 正股涨幅越强越好；转债明显落后时不给满分。
            relative = stock_ret - opening_ret
            stock_link_score = _bounded_score(stock_ret * 0.6 + relative * 0.4, *SCORING_BOUNDS["stock_link_composite"])

    market_score = None
    market_label = "未知"
    if index_daily is not None and not index_daily.empty:
        ix = index_daily.copy()
        ix["date"] = pd.to_datetime(ix["date"]).dt.date
        ix = ix[ix["date"] < target].sort_values("date")
        if len(ix) >= 20:
            close = ix["close"].astype(float)
            ma20 = float(close.tail(20).mean())
            ret5 = float(close.iloc[-1] / close.iloc[-6] - 1) * 100 if len(close) >= 6 else 0
            market_score = _bounded_score((float(close.iloc[-1]) / ma20 - 1) * 100 + ret5 * 0.3,
                                          *SCORING_BOUNDS["market_regime"])
            market_label = "偏强" if market_score >= 60 else "偏弱" if market_score <= 40 else "震荡"

    factor_values = {
        "opening": opening_score, "volume": volume_score,
        "prior_trend": trend_score, "macd": macd_score,
        "stock_link": stock_link_score, "market": market_score,
    }
    available_weight = sum(WEIGHTS[k] for k, v in factor_values.items() if v is not None and np.isfinite(v))
    coverage = available_weight
    if available_weight <= 0:
        return {"eligible": False, "reason": "有效因子不足", "score": None}
    weighted = sum(WEIGHTS[k] * float(v) for k, v in factor_values.items()
                   if v is not None and np.isfinite(v))
    raw_score = weighted / available_weight
    # 数据缺失显式折扣，避免缺少正股或历史数据的标的靠中性填充值上榜。
    final_score = raw_score * coverage
    reasons = []
    if opening_ret > SIGNAL_THRESHOLDS["opening_positive_pct"]:
        reasons.append("开盘首根15分钟收阳")
    if volume_ratio is not None and volume_ratio >= SIGNAL_THRESHOLDS["volume_ratio_strong"]:
        reasons.append("开盘成交量高于前两日首根均量")
    if prior_trend is not None and prior_trend > 0:
        reasons.append("前两日走势偏强")
    if macd_score is not None and macd_score >= SIGNAL_THRESHOLDS["macd_score_strong"]:
        reasons.append("MACD柱体动能改善")
    if stock_ret is not None and stock_ret > 0:
        reasons.append("正股开盘同步走强")
    if market_label == "偏弱":
        reasons.append("市场环境偏弱，注意降低仓位")
    return {
        "eligible": True, "score": round(final_score, 2),
        "raw_score": round(raw_score, 2), "data_coverage": round(coverage, 3),
        "factors": {k: (round(float(v), 2) if v is not None and np.isfinite(v) else None)
                    for k, v in factor_values.items()},
        "opening_return_pct": round(opening_ret, 3),
        "opening_volume_ratio": round(volume_ratio, 3) if volume_ratio is not None else None,
        "prior_two_day_returns_pct": [round(v, 3) for v in daily_returns],
        "macd_hist": round(macd_hist, 6) if macd_hist is not None else None,
        "macd_zone": macd_zone,
        "stock_opening_return_pct": round(stock_ret, 3) if stock_ret is not None else None,
        "market": market_label, "reasons": reasons,
        "as_of": target.isoformat(),
        "signal_time": pd.Timestamp(opening["datetime"]).strftime("%Y-%m-%d %H:%M:%S"),
        "signal_rule": "只在当日09:45首根15分钟Bar完成后确认；不使用09:45之后的当日Bar",
    }


def _load_bars(asset: str, code: str, limit: int = 240) -> pd.DataFrame:
    rows = store.load_minute_page(asset, code, "15", limit=limit)
    source_period = "15m"
    if rows.empty:
        base = store.load_minute_page(asset, code, "5", limit=min(5000, limit * 3 + 30))
        if not base.empty:
            rows = resample_minute_from5(base, 15)
            source_period = "5m_resampled_to_15m"
    if rows is None:
        return pd.DataFrame()
    rows = rows.tail(limit).reset_index(drop=True)
    rows.attrs["source_period"] = source_period
    return rows


def data_readiness() -> dict:
    """读取本地覆盖率；不抓取网络、不装载全历史。"""
    conn = store.connect()
    universe = conn.execute(
        "SELECT COUNT(*), SUM(CASE WHEN stock_code IS NOT NULL AND stock_code!='' THEN 1 ELSE 0 END) FROM universe"
    ).fetchone()
    active_profiles = conn.execute(
        "SELECT COUNT(*), SUM(CASE WHEN stock_code IS NOT NULL AND stock_code!='' THEN 1 ELSE 0 END) "
        "FROM bond_profile WHERE status='active'"
    ).fetchone()
    def coverage(asset: str, period: str) -> dict:
        row = conn.execute(
            "SELECT COUNT(DISTINCT code), COUNT(*), MIN(dt), MAX(dt) FROM minute_bar WHERE asset=? AND period=?",
            (asset, period),
        ).fetchone()
        return {"codes": int(row[0] or 0), "bars": int(row[1] or 0),
                "first": row[2], "last": row[3]}
    daily = conn.execute(
        "SELECT COUNT(DISTINCT code), COUNT(*), MIN(date), MAX(date) FROM daily_bar WHERE asset='index'"
    ).fetchone()
    return {
        "universe": {"bonds": int(universe[0] or 0), "mapped": int(universe[1] or 0)},
        "active_profiles": {"bonds": int(active_profiles[0] or 0), "mapped": int(active_profiles[1] or 0)},
        "minute_15m": {"bond": coverage("bond", "15"), "stock": coverage("stock", "15")},
        "minute_5m": {"bond": coverage("bond", "5"), "stock": coverage("stock", "5")},
        "index_daily": {"codes": int(daily[0] or 0), "bars": int(daily[1] or 0),
                        "first": daily[2], "last": daily[3]},
        "note": "覆盖率仅统计本地已沉淀数据；扫描接口不会为每只转债触发网络抓取。",
    }


# 扫描算法版本：修改因子、权重、数据窗口或时间规则时必须升级。
ALGORITHM_VERSION = "opening-strength-v1.2-15m-macd-red-gate"
SOURCE_WINDOW_15M = 240


def _json_default(value):
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if hasattr(value, "item"):
        return value.item()
    return str(value)


def _frame_records(frame: pd.DataFrame | None) -> list[dict]:
    if frame is None or frame.empty:
        return []
    return json.loads(frame.to_json(orient="records", date_format="iso"))


def _pack_json(value) -> tuple[bytes, str]:
    import hashlib
    import json
    import zlib
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True,
                     separators=(",", ":"), default=_json_default,
                     allow_nan=False).encode("utf-8")
    return zlib.compress(raw, level=6), hashlib.sha256(raw).hexdigest()


def _unpack_json(blob: bytes | None):
    import json
    import zlib
    if not blob:
        return None
    return json.loads(zlib.decompress(blob).decode("utf-8"))


def _ensure_audit_tables(conn):
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS strength_scan_run(
      run_id TEXT PRIMARY KEY, as_of TEXT NOT NULL,
      started_at TEXT NOT NULL, finished_at TEXT NOT NULL,
      status TEXT NOT NULL, algorithm_version TEXT NOT NULL,
      code_revision TEXT, top_n INTEGER NOT NULL,
      universe_count INTEGER NOT NULL DEFAULT 0,
      scanned_count INTEGER NOT NULL DEFAULT 0,
      eligible_count INTEGER NOT NULL DEFAULT 0,
      selected_count INTEGER NOT NULL DEFAULT 0,
      readiness_json TEXT NOT NULL DEFAULT '{}',
      config_json TEXT NOT NULL DEFAULT '{}',
      summary_json TEXT NOT NULL DEFAULT '{}',
      shared_source_z BLOB, shared_source_sha256 TEXT,
      error TEXT
    );
    CREATE INDEX IF NOT EXISTS idx_strength_scan_run_date
      ON strength_scan_run(as_of, started_at DESC);
    CREATE TABLE IF NOT EXISTS strength_scan_item(
      run_id TEXT NOT NULL, code TEXT NOT NULL, name TEXT,
      stock_code TEXT, rank_no INTEGER, eligible INTEGER NOT NULL,
      score REAL, data_coverage REAL, skip_reason TEXT,
      result_json TEXT NOT NULL DEFAULT '{}',
      source_z BLOB, source_sha256 TEXT,
      outcome_json TEXT NOT NULL DEFAULT '{}',
      outcome_source_z BLOB, outcome_sha256 TEXT,
      outcome_updated_at TEXT,
      PRIMARY KEY(run_id, code),
      FOREIGN KEY(run_id) REFERENCES strength_scan_run(run_id)
    );
    CREATE INDEX IF NOT EXISTS idx_strength_scan_item_rank
      ON strength_scan_item(run_id, rank_no);
    CREATE TABLE IF NOT EXISTS strength_scan_feedback(
      id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL,
      code TEXT NOT NULL, feedback_type TEXT NOT NULL,
      notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL,
      FOREIGN KEY(run_id,code) REFERENCES strength_scan_item(run_id,code)
    );
    CREATE INDEX IF NOT EXISTS idx_strength_scan_feedback_run
      ON strength_scan_feedback(run_id,code,created_at);
    """)


def _store_scan_run(run: dict, records: list[dict], shared_source: dict):
    conn = store.connect()
    _ensure_audit_tables(conn)
    shared_blob, shared_hash = _pack_json(shared_source)
    with conn:
        conn.execute("""
          INSERT INTO strength_scan_run(
            run_id,as_of,started_at,finished_at,status,algorithm_version,
            code_revision,top_n,universe_count,scanned_count,eligible_count,
            selected_count,readiness_json,config_json,summary_json,
            shared_source_z,shared_source_sha256,error
          ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """, (
            run["run_id"], run["as_of"], run["started_at"], run["finished_at"],
            run["status"], run["algorithm_version"], run.get("code_revision"),
            run["top_n"], run["universe_count"], run["scanned_count"],
            run["eligible_count"], run["selected_count"],
            json.dumps(run["readiness"], ensure_ascii=False, default=_json_default),
            json.dumps(run["config"], ensure_ascii=False, default=_json_default),
            json.dumps(run["summary"], ensure_ascii=False, default=_json_default),
            shared_blob, shared_hash, run.get("error"),
        ))
        for item in records:
            source_blob, source_hash = _pack_json(item.get("source_data", {}))
            conn.execute("""
              INSERT INTO strength_scan_item(
                run_id,code,name,stock_code,rank_no,eligible,score,data_coverage,
                skip_reason,result_json,source_z,source_sha256
              ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
            """, (
                run["run_id"], item["code"], item.get("name"), item.get("stock_code"),
                item.get("rank_no"), int(bool(item.get("eligible"))),
                item.get("score"), item.get("data_coverage"), item.get("skip_reason"),
                json.dumps(item.get("result", {}), ensure_ascii=False, default=_json_default),
                source_blob, source_hash,
            ))


def _code_revision() -> str | None:
    import os
    import subprocess
    from pathlib import Path
    configured = os.getenv("GIT_COMMIT_SHA") or os.getenv("SOURCE_VERSION") or os.getenv("APP_COMMIT")
    if configured:
        return configured
    try:
        root = Path(__file__).resolve().parents[2]
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=root, capture_output=True,
            text=True, timeout=1, check=True,
        )
        return result.stdout.strip() or None
    except Exception:
        return None


def record_scan_failure(top_n: int, as_of: str | None, error: str) -> str:
    """记录扫描失败的时间、版本和错误摘要，避免失败过程无迹可查。"""
    import uuid
    now = datetime.now(SHANGHAI)
    target = date.fromisoformat(as_of) if as_of else now.date()
    run_id = uuid.uuid4().hex
    run = {
        "run_id": run_id, "as_of": target.isoformat(),
        "started_at": now.isoformat(), "finished_at": now.isoformat(),
        "status": "failed", "algorithm_version": ALGORITHM_VERSION,
        "code_revision": _code_revision(), "top_n": max(1, min(int(top_n), 30)),
        "universe_count": 0, "scanned_count": 0, "eligible_count": 0,
        "selected_count": 0, "readiness": {},
        "config": {"weights": WEIGHTS, "scoring_bounds": SCORING_BOUNDS,
                   "macd": MACD_CONFIG, "signal_thresholds": SIGNAL_THRESHOLDS,
                   "source_window_15m": SOURCE_WINDOW_15M,
                    "strength_gate": {"period": "15m", "macd_zone_required": "red", "zero_or_green": "reject"}},
        "summary": {"stage": "scan_execution"},
        "error": str(error)[:2000],
    }
    _store_scan_run(run, [], {})
    return run_id


def scan_local_strength(top_n: int = 10, as_of: str | None = None) -> dict:
    """运行一次扫描并把完整输入、过程、结果不可变地写入审计表。"""
    import uuid
    started = datetime.now(SHANGHAI)
    run_id = uuid.uuid4().hex
    top_n = max(1, min(int(top_n), 30))
    target = date.fromisoformat(as_of) if as_of else started.date()
    conn = store.connect()
    rows = conn.execute(
        "SELECT code,name,stock_code FROM universe ORDER BY code"
    ).fetchall()
    if not rows:
        rows = conn.execute(
            "SELECT code,name,stock_code FROM bond_profile WHERE status='active' ORDER BY code"
        ).fetchall()
    index_daily = store.load_daily_page("index", "000001", limit=260)
    if index_daily is not None and not index_daily.empty:
        index_daily = index_daily.copy()
        index_daily["date"] = pd.to_datetime(index_daily["date"]).dt.date
        index_daily = index_daily[index_daily["date"] < target].tail(260)
    scored, skipped, audit_records = [], {}, []
    scanned = 0
    for code, name, stock_code in rows:
        code = str(code).zfill(6)
        stock_code = str(stock_code).zfill(6) if stock_code else None
        bars = _load_bars("bond", code, SOURCE_WINDOW_15M)
        if bars is None:
            bars = pd.DataFrame()
        bond_source_period = bars.attrs.get("source_period", "unknown")
        bars = bars.copy()
        if not bars.empty:
            bars["datetime"] = pd.to_datetime(bars["datetime"])
            bars = bars[bars["datetime"].dt.date <= target].reset_index(drop=True)
            # 审计快照严格截断在信号确认时刻，后续Bar只允许进入结果评价数据集。
            cutoff = pd.Timestamp(datetime.combine(target, datetime.strptime("09:45", "%H:%M").time()))
            bars = bars[bars["datetime"] <= cutoff].reset_index(drop=True)
        stock_bars = _load_bars("stock", stock_code, SOURCE_WINDOW_15M) if stock_code else pd.DataFrame()
        if stock_bars is None:
            stock_bars = pd.DataFrame()
        stock_source_period = stock_bars.attrs.get("source_period", "unknown")
        stock_bars = stock_bars.copy()
        if not stock_bars.empty:
            stock_bars["datetime"] = pd.to_datetime(stock_bars["datetime"])
            stock_bars = stock_bars[stock_bars["datetime"].dt.date <= target].reset_index(drop=True)
            cutoff = pd.Timestamp(datetime.combine(target, datetime.strptime("09:45", "%H:%M").time()))
            stock_bars = stock_bars[stock_bars["datetime"] <= cutoff].reset_index(drop=True)
        source_data = {
            "bond_15m": _frame_records(bars),
            "stock_15m": _frame_records(stock_bars),
            "target_date": target.isoformat(),
            "window_limit": SOURCE_WINDOW_15M,
            "source_tables": ["minute_bar"],
            "source_period": {"bond": bond_source_period, "stock": stock_source_period},
            "source_asset": {"bond": code, "stock": stock_code},
        }
        if bars.empty:
            reason = "缺少转债15分钟数据"
            skipped[reason] = skipped.get(reason, 0) + 1
            audit_records.append({"code": code, "name": name, "stock_code": stock_code,
                                  "eligible": False, "skip_reason": reason,
                                  "result": {"eligible": False, "reason": reason},
                                  "source_data": source_data})
            continue
        if target not in set(pd.to_datetime(bars["datetime"]).dt.date):
            reason = "缺少目标日期行情"
            skipped[reason] = skipped.get(reason, 0) + 1
            audit_records.append({"code": code, "name": name, "stock_code": stock_code,
                                  "eligible": False, "skip_reason": reason,
                                  "result": {"eligible": False, "reason": reason},
                                  "source_data": source_data})
            continue
        result = score_bond_features(bars, stock_bars, index_daily, target)
        scanned += 1
        if not result.get("eligible"):
            reason = result.get("reason") or "未满足扫描条件"
            skipped[reason] = skipped.get(reason, 0) + 1
            audit_records.append({"code": code, "name": name, "stock_code": stock_code,
                                  "eligible": False, "skip_reason": reason,
                                  "result": result, "source_data": source_data})
            continue
        candidate = {"code": code, "name": name, "stock_code": stock_code, **result}
        scored.append(candidate)
        audit_records.append({"code": code, "name": name, "stock_code": stock_code,
                              "eligible": True, "score": result["score"],
                              "data_coverage": result["data_coverage"],
                              "result": result, "source_data": source_data})
    scored.sort(key=lambda item: (item["score"], item["data_coverage"]), reverse=True)
    ranks = {item["code"]: index + 1 for index, item in enumerate(scored)}
    for record in audit_records:
        record["rank_no"] = ranks.get(record["code"])
    selected = scored[:top_n]
    readiness = data_readiness()
    shared_source = {
        "index_daily_before_target": _frame_records(index_daily),
        "index_code": "000001", "index_asset": "index",
        "target_date": target.isoformat(),
        "time_zone": "Asia/Shanghai",
    }
    finished = datetime.now(SHANGHAI)
    summary = {
        "universe_count": len(rows), "scanned_count": scanned,
        "eligible_count": len(scored), "selected_count": len(selected),
        "skipped": skipped,
        "score_distribution": {
            "min": round(min((x["score"] for x in scored), default=0), 2),
            "max": round(max((x["score"] for x in scored), default=0), 2),
            "mean": round(float(np.mean([x["score"] for x in scored])), 2) if scored else None,
        },
    }
    run = {
        "run_id": run_id, "as_of": target.isoformat(),
        "started_at": started.isoformat(), "finished_at": finished.isoformat(),
        "status": "completed", "algorithm_version": ALGORITHM_VERSION,
        "code_revision": _code_revision(), "top_n": top_n,
        "universe_count": len(rows), "scanned_count": scanned,
        "eligible_count": len(scored), "selected_count": len(selected),
        "readiness": readiness, "config": {"weights": WEIGHTS, "scoring_bounds": SCORING_BOUNDS,
          "macd": MACD_CONFIG, "signal_thresholds": SIGNAL_THRESHOLDS,
          "source_window_15m": SOURCE_WINDOW_15M,
          "strength_gate": {"period": "15m", "macd_zone_required": "red", "zero_or_green": "reject"},
          "signal_bar_end": "09:45", "score_uses_future_bars": False},
        "summary": summary,
    }
    _store_scan_run(run, audit_records, shared_source)
    return {
        **run, "items": selected, "candidate_count": len(scored),
        "skipped": skipped,
        "note": "研究观察池，不是买入信号。完整扫描过程、所有标的输入和因子结果已保存，可按run_id导出复盘。",
    }


def list_scan_runs(limit: int = 30) -> list[dict]:
    conn = store.connect()
    _ensure_audit_tables(conn)
    rows = conn.execute("""
      SELECT run_id,as_of,started_at,finished_at,status,algorithm_version,
             top_n,universe_count,scanned_count,eligible_count,selected_count,
             summary_json,error
      FROM strength_scan_run ORDER BY started_at DESC LIMIT ?
    """, (max(1, min(int(limit), 100)),)).fetchall()
    result = []
    for row in rows:
        result.append({
            "run_id": row[0], "as_of": row[1], "started_at": row[2],
            "finished_at": row[3], "status": row[4], "algorithm_version": row[5],
            "top_n": row[6], "universe_count": row[7], "scanned_count": row[8],
            "eligible_count": row[9], "selected_count": row[10],
            "summary": json.loads(row[11] or "{}"), "error": row[12],
        })
    return result


def get_scan_run(run_id: str, include_source: bool = False) -> dict | None:
    conn = store.connect()
    _ensure_audit_tables(conn)
    row = conn.execute("""
      SELECT run_id,as_of,started_at,finished_at,status,algorithm_version,
             code_revision,top_n,universe_count,scanned_count,eligible_count,
             selected_count,readiness_json,config_json,summary_json,
             shared_source_z,shared_source_sha256,error
      FROM strength_scan_run WHERE run_id=?
    """, (run_id,)).fetchone()
    if row is None:
        return None
    result = {
        "run_id": row[0], "as_of": row[1], "started_at": row[2],
        "finished_at": row[3], "status": row[4], "algorithm_version": row[5],
        "code_revision": row[6], "top_n": row[7], "universe_count": row[8],
        "scanned_count": row[9], "eligible_count": row[10], "selected_count": row[11],
        "readiness": json.loads(row[12] or "{}"), "config": json.loads(row[13] or "{}"),
        "summary": json.loads(row[14] or "{}"), "shared_source_sha256": row[16],
        "error": row[17],
    }
    if include_source:
        result["shared_source"] = _unpack_json(row[15])
        _, shared_hash_check = _pack_json(result["shared_source"] or {})
        result["shared_source_integrity_ok"] = shared_hash_check == row[16]
    item_rows = conn.execute("""
      SELECT code,name,stock_code,rank_no,eligible,score,data_coverage,skip_reason,
             result_json,source_z,source_sha256,outcome_json,outcome_source_z,
             outcome_sha256,outcome_updated_at
      FROM strength_scan_item WHERE run_id=?
      ORDER BY CASE WHEN rank_no IS NULL THEN 1 ELSE 0 END, rank_no, code
    """, (run_id,)).fetchall()
    items = []
    for item in item_rows:
        value = {
            "code": item[0], "name": item[1], "stock_code": item[2],
            "rank": item[3], "eligible": bool(item[4]), "score": item[5],
            "data_coverage": item[6], "skip_reason": item[7],
            "result": json.loads(item[8] or "{}"),
            "source_sha256": item[10],
            "outcome": json.loads(item[11] or "{}"),
            "outcome_sha256": item[13], "outcome_updated_at": item[14],
        }
        if include_source:
            value["source_data"] = _unpack_json(item[9])
            value["outcome_source_data"] = _unpack_json(item[12])
            _, source_hash_check = _pack_json(value["source_data"] or {})
            value["source_integrity_ok"] = source_hash_check == item[10]
            if item[12]:
                _, outcome_hash_check = _pack_json(value["outcome_source_data"] or {})
                value["outcome_integrity_ok"] = outcome_hash_check == item[13]
            else:
                value["outcome_integrity_ok"] = None
        items.append(value)
    result["items"] = items
    feedback_rows = conn.execute("""
      SELECT code,feedback_type,notes,created_at
      FROM strength_scan_feedback WHERE run_id=? ORDER BY created_at,id
    """, (run_id,)).fetchall()
    result["feedback"] = [
        {"code": row[0], "feedback_type": row[1], "notes": row[2], "created_at": row[3]}
        for row in feedback_rows
    ]
    return result


def save_scan_feedback(run_id: str, code: str, feedback_type: str, notes: str = "") -> dict:
    allowed = {"good_pick", "false_positive", "missed_candidate", "data_issue", "other"}
    if feedback_type not in allowed:
        raise ValueError("反馈类型无效")
    conn = store.connect()
    _ensure_audit_tables(conn)
    exists = conn.execute(
        "SELECT 1 FROM strength_scan_item WHERE run_id=? AND code=?",
        (run_id, str(code).zfill(6)),
    ).fetchone()
    if not exists:
        raise ValueError("该扫描记录中不存在此转债")
    created_at = datetime.now(SHANGHAI).isoformat()
    with conn:
        cursor = conn.execute("""
          INSERT INTO strength_scan_feedback(run_id,code,feedback_type,notes,created_at)
          VALUES(?,?,?,?,?)
        """, (run_id, str(code).zfill(6), feedback_type, str(notes or "")[:2000], created_at))
    return {"id": cursor.lastrowid, "run_id": run_id, "code": str(code).zfill(6),
            "feedback_type": feedback_type, "notes": str(notes or "")[:2000],
            "created_at": created_at}


def evaluate_scan_run(run_id: str) -> dict:
    """用信号产生后的本地15m Bar更新结果标签；未来数据只进入outcome，不回写评分。"""
    import hashlib
    conn = store.connect()
    _ensure_audit_tables(conn)
    run = get_scan_run(run_id, include_source=True)
    if run is None:
        raise ValueError("扫描记录不存在")
    signal_date = date.fromisoformat(run["as_of"])
    evaluated, pending = 0, 0
    for item in run["items"]:
        if not item["eligible"] or not item["rank"]:
            continue
        source = item.get("source_data") or {}
        source_bars = pd.DataFrame(source.get("bond_15m") or [])
        if source_bars.empty:
            continue
        source_bars["datetime"] = pd.to_datetime(source_bars["datetime"])
        opening = _opening_bar(source_bars[source_bars["datetime"].dt.date == signal_date])
        if opening is None or float(opening["close"]) <= 0:
            continue
        signal_price = float(opening["close"])
        future = _load_bars("bond", item["code"], 500)
        if future is None or future.empty:
            pending += 1
            continue
        future = future.copy()
        future["datetime"] = pd.to_datetime(future["datetime"])
        future = future[future["datetime"] > pd.Timestamp(opening["datetime"])].sort_values("datetime")
        if future.empty:
            pending += 1
            continue
        same_day = future[future["datetime"].dt.date == signal_date]
        future_days = sorted(d for d in future["datetime"].dt.date.unique() if d > signal_date)
        milestones = {}
        for label, clock in [("10:00", "10:00"), ("10:30", "10:30"), ("11:30", "11:30"),
                             ("14:00", "14:00"), ("15:00", "15:00")]:
            if not same_day.empty:
                match = same_day[same_day["datetime"].dt.strftime("%H:%M") >= clock]
                if not match.empty:
                    close = float(match.iloc[0]["close"])
                    milestones[label] = {"close": close,
                        "return_pct": round((close / signal_price - 1) * 100, 4),
                        "bar_time": pd.Timestamp(match.iloc[0]["datetime"]).isoformat()}
        day_complete = not same_day.empty and same_day["datetime"].dt.strftime("%H:%M").max() >= "15:00"
        outcome = {
            "signal_price": signal_price,
            "same_day_bar_count": len(same_day),
            "milestones": milestones,
            "same_day_complete": bool(day_complete),
            "same_day_max_favorable_pct": round((float(same_day["high"].max()) / signal_price - 1) * 100, 4) if not same_day.empty else None,
            "same_day_max_adverse_pct": round((float(same_day["low"].min()) / signal_price - 1) * 100, 4) if not same_day.empty else None,
            "next_session": None,
            "status": "complete" if day_complete else "partial",
            "evaluation_rule": "以09:45信号Bar收盘价为基准；后续Bar只用于结果评价，不参与信号评分",
        }
        if future_days:
            next_day = future[future["datetime"].dt.date == future_days[0]]
            if not next_day.empty:
                close = float(next_day.iloc[-1]["close"])
                outcome["next_session"] = {
                    "date": future_days[0].isoformat(), "close": close,
                    "return_pct": round((close / signal_price - 1) * 100, 4),
                }
        future_source = _frame_records(future)
        outcome_blob, outcome_hash = _pack_json(future_source)
        conn.execute("""
          UPDATE strength_scan_item
          SET outcome_json=?,outcome_source_z=?,outcome_sha256=?,outcome_updated_at=?
          WHERE run_id=? AND code=?
        """, (
            json.dumps(outcome, ensure_ascii=False, default=_json_default),
            outcome_blob, outcome_hash, datetime.now(SHANGHAI).isoformat(),
            run_id, item["code"],
        ))
        evaluated += 1
        if not day_complete:
            pending += 1
    conn.commit()
    refreshed = get_scan_run(run_id, include_source=False)
    return {
        "run_id": run_id, "evaluated_count": evaluated,
        "pending_count": pending, "items": refreshed["items"],
        "note": "评价行情与信号输入分开保存；补充评价不会修改历史评分或原始信号。",
    }


def export_scan_run(run_id: str) -> dict | None:
    """返回包含全部标的、原始输入、评分过程、评价行情的完整可移交实验包。"""
    result = get_scan_run(run_id, include_source=True)
    if result is None:
        return None
    result["export_schema"] = "stock-analyze-strength-scan-audit-v1"
    return result
