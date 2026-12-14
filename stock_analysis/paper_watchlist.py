# -*- coding: utf-8 -*-
"""实盘模拟专用10只可转债监控池。"""
from __future__ import annotations

from datetime import datetime, timezone
import time

from . import store

_AUTO_SELECTION_LAST_ATTEMPT = 0.0
_AUTO_SELECTION_FAILURE_COOLDOWN_SECONDS = 300


def ensure_schema() -> None:
    conn = store.connect()
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS paper_monitor_watchlist (
            code TEXT PRIMARY KEY,
            sort_order INTEGER NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS paper_monitor_watchlist_run (
            run_id TEXT PRIMARY KEY, as_of TEXT NOT NULL, rule_version TEXT,
            selected_count INTEGER NOT NULL, created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS paper_monitor_watchlist_snapshot (
            run_id TEXT NOT NULL, code TEXT NOT NULL, sort_order INTEGER NOT NULL,
            score REAL, snapshot_json TEXT NOT NULL,
            PRIMARY KEY(run_id,code),
            FOREIGN KEY(run_id) REFERENCES paper_monitor_watchlist_run(run_id)
        );
        CREATE INDEX IF NOT EXISTS idx_paper_watchlist_snapshot_code
            ON paper_monitor_watchlist_snapshot(code,run_id)
        ;
        CREATE TABLE IF NOT EXISTS paper_monitor_watchlist_candidate (
            run_id TEXT NOT NULL, code TEXT NOT NULL, selected INTEGER NOT NULL DEFAULT 0,
            rank_order INTEGER, score REAL, reason TEXT NOT NULL DEFAULT '',
            snapshot_json TEXT NOT NULL,
            PRIMARY KEY(run_id,code),
            FOREIGN KEY(run_id) REFERENCES paper_monitor_watchlist_run(run_id)
        );
        CREATE INDEX IF NOT EXISTS idx_paper_watchlist_candidate_code
            ON paper_monitor_watchlist_candidate(code,run_id);
    """)
    conn.commit()


def list_watchlist() -> dict:
    ensure_schema()
    rows = store.connect().execute(
        "SELECT code,sort_order,updated_at FROM paper_monitor_watchlist ORDER BY sort_order,code"
    ).fetchall()
    latest = store.connect().execute(
        """SELECT run_id,as_of,rule_version,selected_count,created_at
           FROM paper_monitor_watchlist_run ORDER BY created_at DESC LIMIT 1"""
    ).fetchone()
    latest_snapshot = None
    if latest:
        import json
        snapshot_rows = store.connect().execute(
            """SELECT code,sort_order,score,snapshot_json
               FROM paper_monitor_watchlist_snapshot WHERE run_id=? ORDER BY sort_order""",
            (latest[0],),
        ).fetchall()
        snapshot_items = []
        for item in snapshot_rows:
            try:
                detail = json.loads(item[3] or "{}")
            except (TypeError, ValueError):
                detail = {"code": item[0]}
            snapshot_items.append({
                "code": str(item[0]), "sort_order": int(item[1]),
                "score": item[2], "detail": detail,
            })
        latest_snapshot = {
            "run_id": latest[0], "as_of": latest[1],
            "rule_version": latest[2], "selected_count": int(latest[3]),
            "created_at": latest[4], "items": snapshot_items,
        }
    return {
        "codes": [str(row[0]) for row in rows],
        "items": [{"code": str(row[0]), "sort_order": int(row[1]), "updated_at": row[2]}
                  for row in rows],
        "required_count": 10,
        "configured": len(rows) == 10,
        "latest_snapshot": latest_snapshot,
    }


def list_watchlist_history(limit: int = 30) -> dict:
    ensure_schema()
    conn = store.connect()
    runs = conn.execute(
        """SELECT run_id,as_of,rule_version,selected_count,created_at
           FROM paper_monitor_watchlist_run ORDER BY created_at DESC LIMIT ?""",
        (max(1, min(int(limit), 180)),),
    ).fetchall()
    return {"runs": [
        {"run_id": row[0], "as_of": row[1], "rule_version": row[2],
         "selected_count": int(row[3]), "created_at": row[4]}
        for row in runs
    ]}


def replace_watchlist(
    codes: list[str], items: list[dict] | None = None,
    rule_version: str | None = None, as_of: str | None = None,
) -> dict:
    import json
    import uuid

    normalized = [str(code).strip() for code in codes]
    if len(normalized) != 10:
        raise ValueError("模拟监控池必须恰好选择10只可转债")
    if any(not code.isdigit() or len(code) != 6 for code in normalized):
        raise ValueError("监控池包含无效可转债代码")
    if len(set(normalized)) != 10:
        raise ValueError("监控池不能包含重复代码")
    ensure_schema()
    now = datetime.now(timezone.utc).isoformat()
    conn = store.connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("DELETE FROM paper_monitor_watchlist")
        conn.executemany(
            "INSERT INTO paper_monitor_watchlist(code,sort_order,updated_at) VALUES(?,?,?)",
            [(code, index + 1, now) for index, code in enumerate(normalized)],
        )
        run_id = uuid.uuid4().hex
        by_code = {
            str(item.get("code") or "").strip(): item
            for item in (items or []) if isinstance(item, dict)
        }
        conn.execute(
            """INSERT INTO paper_monitor_watchlist_run
               (run_id,as_of,rule_version,selected_count,created_at)
               VALUES(?,?,?,?,?)""",
            (run_id, as_of or now, rule_version, len(normalized), now),
        )
        conn.executemany(
            """INSERT INTO paper_monitor_watchlist_snapshot
               (run_id,code,sort_order,score,snapshot_json) VALUES(?,?,?,?,?)""",
            [(run_id, code, index + 1,
              float(by_code[code]["score"]) if code in by_code and by_code[code].get("score") is not None else None,
              json.dumps(by_code.get(code, {"code": code}), ensure_ascii=False, default=str))
             for index, code in enumerate(normalized)],
        )
        candidate_rows = []
        for item in (items or []):
            if not isinstance(item, dict):
                continue
            candidate_code = str(item.get("code") or "").strip()
            if not candidate_code or len(candidate_code) != 6 or not candidate_code.isdigit():
                continue
            selected = int(candidate_code in set(normalized))
            reasons = item.get("reasons") or item.get("reason") or []
            if isinstance(reasons, str):
                reason_text = reasons
            else:
                reason_text = "；".join(str(reason) for reason in reasons)
            candidate_rows.append((
                run_id, candidate_code, selected,
                int(item.get("rank_order") or item.get("rank") or 0) or None,
                float(item["score"]) if item.get("score") is not None else None,
                reason_text,
                json.dumps(item, ensure_ascii=False, default=str),
            ))
        if candidate_rows:
            conn.executemany(
                """INSERT OR REPLACE INTO paper_monitor_watchlist_candidate
                   (run_id,code,selected,rank_order,score,reason,snapshot_json)
                   VALUES(?,?,?,?,?,?,?)""",
                candidate_rows,
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return list_watchlist()



def ensure_daily_auto_watchlist(spot=None, force: bool = False) -> dict:
    """每个交易日自动筛选并固化10只监控债；失败重试限流，避免扫描循环重复拉取全市场行情。"""
    global _AUTO_SELECTION_LAST_ATTEMPT
    from . import bonds
    today = store._exchange_local_datetime().date().isoformat()
    current = list_watchlist()
    latest = current.get("latest_snapshot") or {}
    if (not force and latest and str(latest.get("as_of") or "")[:10] == today
            and len(current.get("codes") or []) == 10):
        return {"updated": False, "automatic": True, "watchlist": current,
                "reason": "今日自动选债快照已存在"}
    if (not force and spot is None
            and time.monotonic() - _AUTO_SELECTION_LAST_ATTEMPT < _AUTO_SELECTION_FAILURE_COOLDOWN_SECONDS):
        return {"updated": False, "automatic": True, "watchlist": current,
                "reason": "上次自动选债未达到10只合格标的，5分钟后重试"}
    if spot is None:
        _AUTO_SELECTION_LAST_ATTEMPT = time.monotonic()
        spot = bonds.fetch_bond_spot()
    result = rank_watchlist_candidates(spot, limit=100)
    selected = [str(code) for code in (result.get("selected") or [])]
    if len(selected) != 10:
        return {"updated": False, "automatic": True, "watchlist": current,
                "selection": result, "reason": result.get("reason") or
                f"当日有效候选不足10只（实际{len(selected)}只），不启动自动开仓"}
    selected_set = set(selected)
    snapshot_items = [
        {**item, "rank_order": index + 1, "selected": str(item.get("code")) in selected_set}
        for index, item in enumerate(result.get("candidates") or [])
    ] + [
        {**item, "selected": False, "score": None}
        for item in (result.get("excluded") or [])
    ]
    saved = replace_watchlist(
        selected, snapshot_items,
        rule_version=str(result.get("rule_version") or "paper_watchlist_auto_v1"),
        as_of=store._exchange_local_datetime().isoformat(),
    )
    return {"updated": True, "automatic": True, "watchlist": saved,
            "selection": result, "reason": "已按当日行情自动更新10只监控标的"}


def rank_watchlist_candidates(spot, limit: int = 30) -> dict:
    """基于当前快照和本地已完成5分钟Bar筛选候选；不触发逐券网络请求。"""
    import math
    import pandas as pd
    from .indicators import kdj, macd

    if spot is None or spot.empty:
        return {"selected": [], "candidates": [], "excluded": [],
                "reason": "当前可转债行情快照为空", "as_of": None}
    required = {"code", "name", "price", "amount", "premium", "chg_pct",
                "stock_code", "stock_chg"}
    missing = sorted(required - set(spot.columns))
    if missing:
        return {"selected": [], "candidates": [], "excluded": [],
                "reason": "行情字段缺失：" + "、".join(missing), "as_of": None}

    frame = spot.copy()
    frame["code"] = frame["code"].astype(str).str.strip()
    for field in ("price", "amount", "premium", "chg_pct", "stock_chg"):
        frame[field] = pd.to_numeric(frame[field], errors="coerce")
    # The combination selection pipeline needs the complete active-bond candidate
    # universe (normally 300+ bonds), not a liquidity-ranked top-60 prefilter.
    # Keep a defensive ceiling for corrupt/oversized upstream snapshots.
    frame = frame.sort_values("amount", ascending=False).head(1000)
    codes = frame["code"].tolist()
    profiles = {}
    try:
        conn = store.connect()
        placeholders = ",".join("?" for _ in codes)
        if codes:
            rows = conn.execute(
                f"SELECT code,status,expire_date,rating FROM bond_profile WHERE code IN ({placeholders})",
                codes,
            ).fetchall()
            profiles = {str(row[0]): {"status": row[1], "expire_date": row[2], "rating": row[3]}
                        for row in rows}
    except Exception:
        profiles = {}

    excluded = []
    ranked = []
    today = store._exchange_local_datetime().date()
    for row in frame.to_dict("records"):
        code = str(row["code"])
        reasons = []
        price = row.get("price")
        amount = row.get("amount")
        premium = row.get("premium")
        change = row.get("chg_pct")
        stock_change = row.get("stock_chg")
        stock_code = str(row.get("stock_code") or "").strip()
        profile = profiles.get(code)
        if len(code) != 6 or not code.isdigit():
            reasons.append("债券代码无效")
        if pd.isna(price) or not 80 <= float(price) <= 180:
            reasons.append("价格不在80至180元筛选区间")
        if pd.isna(amount) or float(amount) < 20_000_000:
            reasons.append("成交额不足2000万元")
        if pd.isna(premium) or float(premium) > 40 or float(premium) < -10:
            reasons.append("转股溢价率缺失或超出-10%至40%")
        if pd.isna(change) or float(change) < -8 or float(change) > 8:
            reasons.append("当日涨跌幅异常或缺失")
        if pd.isna(stock_change) or not stock_code:
            reasons.append("正股代码/涨跌幅缺失，无法确认股债联动")
        if profile is None:
            reasons.append("缺少债券档案，无法确认在市状态")
        elif str(profile.get("status") or "") != "active":
            reasons.append("债券档案状态非在市")
        rating = str(profile.get("rating") or "").strip().upper() if profile else ""
        if rating not in {"AAA", "AA+", "AA", "AA-"}:
            reasons.append("债券评级缺失或低于AA-，需排除信用风险")
        expire = profile.get("expire_date") if profile else None
        if expire:
            try:
                days_left = (pd.Timestamp(expire).date() - today).days
                if days_left <= 90:
                    reasons.append("距离到期不足90天")
            except (TypeError, ValueError):
                pass
        if reasons:
            excluded.append({"code": code, "name": row.get("name"), "reasons": reasons})
            continue

        bars = store.load_minute_page("bond", code, "5", limit=180)
        if bars is None or len(bars) < 90:
            excluded.append({"code": code, "name": row.get("name"),
                             "reasons": ["本地5分钟历史不足90根，无法稳定计算15分钟KDJ"]})
            continue
        bars = bars.sort_values("datetime").copy()
        closes = pd.to_numeric(bars["close"], errors="coerce").dropna()
        volumes = pd.to_numeric(bars["volume"], errors="coerce").dropna()
        if len(closes) < 4 or len(volumes) < 10 or float(closes.iloc[-4]) <= 0:
            excluded.append({"code": code, "name": row.get("name"),
                             "reasons": ["5分钟价格/成交量数据无效"]})
            continue
        ret_5m = float(closes.iloc[-1] / closes.iloc[-4] - 1)
        base_volume = float(volumes.iloc[-10:-1].median())
        volume_ratio = float(volumes.iloc[-1] / base_volume) if base_volume > 0 else None
        bars["datetime"] = pd.to_datetime(bars["datetime"], errors="coerce")
        bars = bars.dropna(subset=["datetime"])
        bars["bucket"] = bars["datetime"].dt.floor("15min")
        grouped = bars.groupby("bucket", sort=True).agg(
            open=("open", "first"), high=("high", "max"), low=("low", "min"),
            close=("close", "last"), volume=("volume", "sum"), count=("close", "count"),
        )
        bars_15m = grouped[grouped["count"] == 3].drop(columns=["count"]).reset_index()
        if len(bars_15m) < 35:
            excluded.append({"code": code, "name": row.get("name"),
                             "reasons": ["完整15分钟Bar不足35根，无法可靠确认MACD红绿区"]})
            continue
        macd_frame = macd(pd.to_numeric(bars_15m["close"], errors="coerce").dropna())
        hist_15m = pd.to_numeric(macd_frame["hist"], errors="coerce").dropna()
        macd_hist_15m = float(hist_15m.iloc[-1])
        hist_delta_15m = (float(hist_15m.iloc[-1] - hist_15m.iloc[-2])
                          if len(hist_15m) >= 2 else 0.0)
        hist_acceleration_15m = (
            float(hist_15m.iloc[-1] - 2 * hist_15m.iloc[-2] + hist_15m.iloc[-3])
            if len(hist_15m) >= 3 else 0.0
        )
        macd_zone_15m = "red" if macd_hist_15m > 0 else "green" if macd_hist_15m < 0 else "zero"
        latest_day = pd.Timestamp(bars_15m["bucket"].iloc[-1]).date()
        today_15m = bars_15m[pd.to_datetime(bars_15m["bucket"]).dt.date == latest_day]
        opening_rows = today_15m[
            (pd.to_datetime(today_15m["bucket"]).dt.hour == 9)
            & (pd.to_datetime(today_15m["bucket"]).dt.minute == 30)
        ]
        opening_15m_return = None
        opening_15m_score = 0.0
        if not opening_rows.empty:
            opening_bar = opening_rows.iloc[0]
            opening_price = float(opening_bar["open"])
            if opening_price > 0:
                opening_15m_return = float(opening_bar["close"] / opening_price - 1)
                opening_15m_score = (
                    10.0 if opening_15m_return >= 0.015 else
                    8.0 if opening_15m_return >= 0.005 else
                    6.0 if opening_15m_return >= 0 else
                    3.0 if opening_15m_return >= -0.01 else 0.0
                )
        if macd_zone_15m != "red":
            zone_label = "绿区" if macd_zone_15m == "green" else "零轴附近"
            excluded.append({"code": code, "name": row.get("name"),
                             "reasons": [f"15分钟MACD处于{zone_label}，按弱势排除，不进入强势候选池"]})
            continue
        macd_5m_frame = macd(closes)
        hist_5m = pd.to_numeric(macd_5m_frame["hist"], errors="coerce").dropna()
        macd_hist_5m = float(hist_5m.iloc[-1]) if len(hist_5m) else 0.0
        macd_hist_5m_prev = float(hist_5m.iloc[-2]) if len(hist_5m) >= 2 else macd_hist_5m
        macd_zone_5m = "red" if macd_hist_5m > 0 else "green" if macd_hist_5m < 0 else "zero"

        kdj_frame = kdj(bars_15m)
        kdj_j = float(kdj_frame["j"].iloc[-1])
        kdj_j_prev = float(kdj_frame["j"].iloc[-2])
        kdj_rising = kdj_j > kdj_j_prev
        recent_bars = bars_15m.tail(4)
        higher_high_higher_low = bool(
            len(recent_bars) >= 2
            and float(recent_bars["high"].iloc[-1]) > float(recent_bars["high"].iloc[-2])
            and float(recent_bars["low"].iloc[-1]) > float(recent_bars["low"].iloc[-2])
        )
        j_values = pd.to_numeric(kdj_frame["j"], errors="coerce").dropna()
        second_bottom_confirmed = False
        if len(j_values) >= 10:
            previous_trough = float(j_values.iloc[-10:-5].min())
            recent_trough = float(j_values.iloc[-5:].min())
            second_bottom_confirmed = (
                recent_trough <= previous_trough + 5
                and kdj_j > recent_trough and kdj_rising and kdj_j < 55
            )
        stock_return_15m = None
        stock_linkage = "unknown"
        stock_linkage_score = 2.5
        try:
            stock_bars = store.load_minute_page("stock", stock_code, "5", limit=180)
            if stock_bars is not None and len(stock_bars) >= 4 and "close" in stock_bars:
                stock_closes = pd.to_numeric(stock_bars.sort_values("datetime")["close"], errors="coerce").dropna()
                if len(stock_closes) >= 4 and float(stock_closes.iloc[-4]) > 0:
                    stock_return_15m = float(stock_closes.iloc[-1] / stock_closes.iloc[-4] - 1)
                    if ret_5m > 0 and stock_return_15m > 0:
                        stock_linkage, stock_linkage_score = "bond_stock_both_up", 5.0
                    elif ret_5m < 0 and stock_return_15m < 0:
                        stock_linkage, stock_linkage_score = "bond_stock_both_down", 1.0
                    elif ret_5m > 0 and stock_return_15m <= 0:
                        stock_linkage, stock_linkage_score = "bond_up_stock_weak", 0.0
                    else:
                        stock_linkage, stock_linkage_score = "bond_stock_divergence", 2.0
        except Exception:
            # 正股分钟数据缺失不伪造联动结论；以中性分并在候选证据中明确标注。
            pass
        if ret_5m < -0.025:
            excluded.append({"code": code, "name": row.get("name"),
                             "reasons": ["最近15分钟跌幅超过2.5%，暂不纳入反弹候选"]})
            continue
        # 评分分解保留，便于解释排序；所有因子只用当时可见的快照和已完成Bar。
        liquidity_score = min(15.0, max(0.0, 15 * math.log10(max(float(amount), 1) / 20_000_000 + 1) / 2.0))
        stock_score = min(12.0, max(0.0, 12 * (float(stock_change) + 2.0) / 6.0))
        bond_score = min(8.0, max(0.0, 8 * (float(change) + 3.0) / 8.0))
        premium_score = min(12.0, max(0.0, 12 * (1 - (float(premium) + 10.0) / 50.0)))
        rebound_score = min(10.0, max(0.0, 10 * (ret_5m + 0.01) / 0.03))
        volume_score = min(10.0, max(0.0, 10 * (volume_ratio or 0.0) / 2.0))
        macd_acceleration_score = (
            10.0 if hist_delta_15m > 0 and hist_acceleration_15m >= 0
            else 7.0 if hist_delta_15m > 0
            else 3.0 if macd_hist_15m > 0 else 0.0
        )
        macd_5m_score = (
            6.0 if macd_hist_5m > 0 and macd_hist_5m >= macd_hist_5m_prev
            else 4.0 if macd_hist_5m > 0
            else 2.0 if macd_hist_5m > macd_hist_5m_prev
            else 0.0
        )
        if 20 <= kdj_j <= 45 and kdj_rising:
            kdj_score = 18.0
        elif kdj_j < 20 and kdj_rising:
            kdj_score = 15.0
        elif kdj_j < 20:
            kdj_score = 5.0
        elif kdj_j >= 80:
            kdj_score = 2.0
        else:
            kdj_score = 10.0 if kdj_rising else 7.0
        kdj_score = round(kdj_score * (12.0 / 18.0), 2)
        score_parts = {
            "liquidity": round(liquidity_score, 2),
            "opening_15m_strength": round(opening_15m_score, 2),
            "stock_strength": round(stock_score, 2),
            "bond_momentum": round(bond_score, 2),
            "premium": round(premium_score, 2),
            "rebound": round(rebound_score, 2),
            "volume": round(volume_score, 2),
            "kdj_15m": round(kdj_score, 2),
            "macd_acceleration_15m": round(macd_acceleration_score, 2),
            "macd_5m": round(macd_5m_score, 2),
            "stock_linkage_15m": round(stock_linkage_score, 2),
        }
        score = round(sum(score_parts.values()), 2)
        reasons = [
            f"成交额{float(amount)/1_000_000:.1f}百万元",
            f"正股涨幅{float(stock_change):.2f}%",
            f"溢价率{float(premium):.2f}%",
            f"债券评级{rating}",
            f"最近15分钟转债涨幅{ret_5m*100:.2f}%",
            f"5分钟量比{volume_ratio:.2f}" if volume_ratio is not None else "成交量基准不可用",
            f"15分钟MACD红区（柱体{macd_hist_15m:.4f}）",
            f"15分钟MACD柱体变化{hist_delta_15m:.4f}、加速度{hist_acceleration_15m:.4f}",
            f"5分钟MACD{macd_zone_5m}区（柱体{macd_hist_5m:.4f}）",
            (f"正股最近15分钟涨幅{stock_return_15m*100:.2f}%，股债联动{stock_linkage}"
             if stock_return_15m is not None else "正股分钟线缺失，股债联动未确认"),
            f"开盘首个15分钟涨幅{opening_15m_return*100:.2f}%" if opening_15m_return is not None else "开盘首个15分钟Bar缺失，开盘强弱未确认",
            f"15分钟KDJ J值{kdj_j:.1f}" + ("且向上拐头" if kdj_rising else "，尚未向上拐头"),
        ]
        if not profile:
            reasons.append("债券档案缺失，评级/赎回风险需人工复核")
        ranked.append({
            "code": code, "name": row.get("name"), "price": float(price),
            "score": score, "score_parts": score_parts, "reasons": reasons,
            "chg_pct": float(change), "amount": float(amount),
            "premium": float(premium), "rating": rating, "stock_code": stock_code,
            "stock_chg": float(stock_change), "return_15m": ret_5m,
            "volume_ratio_5m": volume_ratio,
            "kdj_j_15m": round(kdj_j, 2), "kdj_rising_15m": bool(kdj_rising),
            "macd_hist_15m": round(macd_hist_15m, 6), "macd_zone_15m": macd_zone_15m,
            "macd_hist_delta_15m": round(hist_delta_15m, 6),
            "macd_hist_acceleration_15m": round(hist_acceleration_15m, 6),
            "opening_15m_return": round(opening_15m_return, 6) if opening_15m_return is not None else None,
            "opening_15m_score": round(opening_15m_score, 2),
            "higher_high_higher_low_15m": higher_high_higher_low,
            "second_bottom_confirmed_15m": second_bottom_confirmed,
            "macd_zone_5m": macd_zone_5m, "macd_hist_5m": round(macd_hist_5m, 6),
            "stock_return_15m": round(stock_return_15m, 6) if stock_return_15m is not None else None,
            "stock_linkage": stock_linkage,
            "bar_at": str(bars.iloc[-1]["datetime"]),
            "profile_known": bool(profile),
        })
    ranked.sort(key=lambda item: item["score"], reverse=True)
    selected = ranked[:10]
    return {
        "selected": [item["code"] for item in selected],
        "candidates": ranked[:max(10, min(int(limit), 1000))],
        "excluded": excluded[:1000],
        "candidate_count": len(ranked),
        "excluded_count": len(excluded),
        "as_of": datetime.now(timezone.utc).isoformat(),
        "rule_version": "paper_watchlist_score_v3_macd_acceleration_multiframe_stock_link",
        "reason": "先硬性要求完整15分钟MACD红区，再按信用/流动性、正股强度、溢价率、短线反弹、量能、5/15分钟MACD加速度、正股分钟联动及15分钟KDJ评分排序；绿区和零轴附近均按弱势排除，建议结果需人工确认后保存",
    }


def review_watchlist_run(run_id: str, candidate_limit: int = 200) -> dict:
    """复盘一次选债快照：对入选与落选候选计算后续15/60/240分钟收益及区间高低点。"""
    import json
    import pandas as pd
    from zoneinfo import ZoneInfo

    ensure_schema()
    conn = store.connect()
    run = conn.execute(
        "SELECT run_id,as_of,rule_version,selected_count,created_at FROM paper_monitor_watchlist_run WHERE run_id=?",
        (str(run_id),),
    ).fetchone()
    if not run:
        raise ValueError("选债快照不存在")
    rows = conn.execute(
        """SELECT code,selected,rank_order,score,reason,snapshot_json
           FROM paper_monitor_watchlist_candidate WHERE run_id=?
           ORDER BY selected DESC,rank_order,score DESC,code""",
        (str(run_id),),
    ).fetchall()
    total_candidate_count = len(rows)
    candidate_limit = max(1, min(int(candidate_limit), 200))
    rows = rows[:candidate_limit]
    as_of = pd.Timestamp(run[1])
    if as_of.tzinfo is None:
        as_of = as_of.tz_localize("UTC")
    as_of_local = as_of.tz_convert(ZoneInfo("Asia/Shanghai")).tz_localize(None)
    reviewed = []
    for code, selected, rank_order, score, reason, snapshot_json in rows:
        try:
            snapshot = json.loads(snapshot_json or "{}")
        except (TypeError, ValueError):
            snapshot = {}
        baseline = snapshot.get("price")
        try:
            baseline = float(baseline)
            if not pd.notna(baseline) or baseline <= 0:
                baseline = None
        except (TypeError, ValueError):
            baseline = None
        result = {
            "code": str(code), "selected": bool(selected),
            "rank_order": rank_order, "score": score, "reason": reason,
            "baseline_price": baseline, "bars_after_selection": 0,
            "return_15m_pct": None, "return_60m_pct": None,
            "return_240m_pct": None, "max_favorable_240m_pct": None,
            "max_adverse_240m_pct": None, "review_state": "insufficient_data",
        }
        if baseline is not None:
            try:
                bars = store.load_minute_page("bond", str(code), "15", limit=500)
                if bars is not None and not bars.empty and {"datetime", "close"}.issubset(bars.columns):
                    data = bars.copy()
                    data["datetime"] = pd.to_datetime(data["datetime"], errors="coerce")
                    data = data.dropna(subset=["datetime"]).sort_values("datetime")
                    if data["datetime"].dt.tz is not None:
                        data["datetime"] = data["datetime"].dt.tz_convert(ZoneInfo("Asia/Shanghai")).dt.tz_localize(None)
                    future = data[data["datetime"] > as_of_local]
                    closes = pd.to_numeric(future["close"], errors="coerce").dropna()
                    result["bars_after_selection"] = int(len(closes))
                    for horizon, field in ((1, "return_15m_pct"), (4, "return_60m_pct"),
                                           (16, "return_240m_pct")):
                        if len(closes) >= horizon:
                            result[field] = round((float(closes.iloc[horizon-1]) / baseline - 1) * 100, 4)
                    window = closes.iloc[:16]
                    if len(window):
                        result["max_favorable_240m_pct"] = round((float(window.max()) / baseline - 1) * 100, 4)
                        result["max_adverse_240m_pct"] = round((float(window.min()) / baseline - 1) * 100, 4)
                        result["review_state"] = "partial" if len(window) < 16 else "complete"
            except Exception as exc:
                result["review_error"] = str(exc)[:200]
        reviewed.append(result)
    valid = [item for item in reviewed if item["return_240m_pct"] is not None]
    selected_valid = [item for item in valid if item["selected"]]
    rejected_valid = [item for item in valid if not item["selected"]]
    def average(items):
        return round(sum(float(item["return_240m_pct"]) for item in items) / len(items), 4) if items else None
    return {
        "run_id": run[0], "as_of": run[1], "rule_version": run[2],
        "selected_count": int(run[3]), "created_at": run[4],
        "candidate_count": total_candidate_count,
        "review_sample_count": len(reviewed), "reviewed_count": len(valid),
        "candidate_review_limit": candidate_limit,
        "selected_average_240m_pct": average(selected_valid),
        "rejected_average_240m_pct": average(rejected_valid),
        "selected_positive_ratio": round(sum(float(item["return_240m_pct"]) > 0 for item in selected_valid) / len(selected_valid), 4) if selected_valid else None,
        "rejected_positive_ratio": round(sum(float(item["return_240m_pct"]) > 0 for item in rejected_valid) / len(rejected_valid), 4) if rejected_valid else None,
        "candidates": reviewed,
        "note": "后续收益按选债快照价格与快照之后已落库15分钟Bar计算；缺少基准价格或后续Bar时不填充、不推测。",
    }


def review_watchlist_history(limit: int = 20, candidate_limit: int = 30) -> dict:
    """按规则版本汇总最近多次选债快照的后续表现；只作观察性验证，不冒充随机实验。"""
    import math

    ensure_schema()
    limit = max(1, min(int(limit), 60))
    candidate_limit = max(10, min(int(candidate_limit), 60))
    rows = store.connect().execute(
        """SELECT run_id,as_of,rule_version,selected_count,created_at
           FROM paper_monitor_watchlist_run ORDER BY created_at DESC LIMIT ?""",
        (limit,),
    ).fetchall()
    groups: dict[str, dict[str, Any]] = {}
    reviewed_runs = []
    for run_id, as_of, rule_version, selected_count, created_at in rows:
        try:
            review = review_watchlist_run(str(run_id), candidate_limit=candidate_limit)
        except Exception as exc:
            reviewed_runs.append({
                "run_id": run_id, "as_of": as_of, "rule_version": rule_version,
                "review_state": "error", "error": str(exc)[:180],
            })
            continue
        bucket = groups.setdefault(str(rule_version), {
            "rule_version": str(rule_version), "run_count": 0,
            "selected_returns": [], "rejected_returns": [],
        })
        bucket["run_count"] += 1
        for item in review.get("candidates", []):
            value = item.get("return_240m_pct")
            if value is None:
                continue
            (bucket["selected_returns"] if item.get("selected")
             else bucket["rejected_returns"]).append(float(value))
        reviewed_runs.append({
            "run_id": run_id, "as_of": as_of, "rule_version": rule_version,
            "selected_average_240m_pct": review.get("selected_average_240m_pct"),
            "rejected_average_240m_pct": review.get("rejected_average_240m_pct"),
            "reviewed_count": review.get("reviewed_count", 0),
            "candidate_count": review.get("candidate_count", 0),
        })

    summaries = []
    for bucket in groups.values():
        selected = bucket["selected_returns"]
        rejected = bucket["rejected_returns"]
        selected_mean = sum(selected)/len(selected) if selected else None
        rejected_mean = sum(rejected)/len(rejected) if rejected else None
        edge = selected_mean-rejected_mean if selected_mean is not None and rejected_mean is not None else None
        def sample_variance(values):
            if len(values) < 2:
                return 0.0
            mean = sum(values)/len(values)
            return sum((value-mean)**2 for value in values)/(len(values)-1)
        if len(selected) >= 2 and len(rejected) >= 2 and edge is not None:
            standard_error = math.sqrt(
                sample_variance(selected)/len(selected) +
                sample_variance(rejected)/len(rejected)
            )
            confidence_interval = [round(edge-1.96*standard_error, 4),
                                  round(edge+1.96*standard_error, 4)]
        else:
            confidence_interval = None
        minimum_met = len(selected) >= 30 and len(rejected) >= 30
        if not minimum_met or confidence_interval is None:
            interpretation = "样本不足，暂不判断"
        elif confidence_interval[0] > 0:
            interpretation = "观察样本中入选组优于落选组"
        elif confidence_interval[1] < 0:
            interpretation = "观察样本中入选组弱于落选组"
        else:
            interpretation = "区间跨零，暂不能确认入选组有优势"
        summaries.append({
            "rule_version": bucket["rule_version"],
            "run_count": bucket["run_count"],
            "selected_sample_count": len(selected),
            "rejected_sample_count": len(rejected),
            "selected_average_240m_pct": round(selected_mean, 4) if selected_mean is not None else None,
            "rejected_average_240m_pct": round(rejected_mean, 4) if rejected_mean is not None else None,
            "selection_edge_240m_pct": round(edge, 4) if edge is not None else None,
            "selection_edge_95ci": confidence_interval,
            "selected_positive_ratio": round(sum(value > 0 for value in selected)/len(selected), 4) if selected else None,
            "rejected_positive_ratio": round(sum(value > 0 for value in rejected)/len(rejected), 4) if rejected else None,
            "minimum_samples_met": minimum_met,
            "interpretation": interpretation,
        })
    return {
        "requested_run_limit": limit, "runs": reviewed_runs,
        "rule_versions": summaries,
        "note": "这是历史快照后的观察性收益比较，不是随机对照或可直接外推的未来收益承诺；同一债券跨日样本可能相关，需结合样本量、市场状态和真实成交成本判断。",
    }


def list_codes() -> list[str]:
    return list_watchlist()["codes"]
