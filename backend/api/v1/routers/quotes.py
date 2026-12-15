# -*- coding: utf-8 -*-
"""行情/预警/条款/宏观路由（自 Flask app.py 平移，函数体忠实保移）。

涉及端点：
  GET  /api/overview /api/bonds /api/t0/status /api/terms
  GET  /api/quad /api/quad_tail /api/bond/{code} /api/opening
  POST /api/scan  GET/POST /api/scan/interval
  GET  /api/selfopt/report /api/macro/state
  POST /api/macro/select
"""
import threading
from datetime import datetime, timedelta

import pandas as pd
from fastapi import APIRouter, Body, Query

from api.v1.helpers import (chart_pool, chart_payload, chart_tail, code_error,
                       index_states, sig_params, QUAD_MAX_BARS, QUAD_PERIODS)
from api.responses import err
from app.worker_supervisor import engine
from stock_analysis import alerts as alerts_mod
from stock_analysis import behavior_research
from stock_analysis import macro, opening, selfopt, store, t0, terms
from stock_analysis.bond_risk import analyze_bond_risk
# 注：fetch_bond_kline/fetch_stock_spot 由使用它们的函数内部延迟导入
# （quad/quad_tail/bond_detail 三处），模块级不重复引入，避免 F401/F811
from stock_analysis.bonds import (bond_stock_mapping, diagnose_eastmoney_list_sources, diagnose_eastmoney_ulist_fields, fetch_bond_spot,
                                  fetch_comparison, fetch_index_kline,
                                  fetch_indices_spot, fetch_sector_daily,
                                  fetch_stock_industry, match_sector,
                                  velocity_pct)
from stock_analysis.data import fetch_stock_kline
from stock_analysis.indicators import kdj, macd
from stock_analysis.log import get_logger
from stock_analysis.signals import build_signals

log = get_logger("api.quotes")

bp = APIRouter()


def _num(v):
    """数值清洗：NaN/None → None（Python json 会把 NaN 写成非法字面量，浏览器端
    response.json() 直接抛错、整页数据静默消失——2026-11-10 实测事故）。"""
    try:
        f = float(v)
        return None if f != f else f
    except (TypeError, ValueError):
        return None


def _freshness(age):
    """把缓存年龄换算成数据新鲜度字段（审计 B9）。"""
    if age is None:
        return {"as_of": None, "stale_seconds": None}
    as_of = (datetime.now() - timedelta(seconds=float(age))).isoformat(timespec="seconds")
    return {"as_of": as_of, "stale_seconds": age}


@bp.get("/api/market/data-source/diagnostics")
def market_data_source_diagnostics():
    """手动诊断东财列表节点可用性；不改变生产数据源配置。"""
    try:
        return {"ok": True, **diagnose_eastmoney_list_sources()}
    except Exception as exc:
        log.exception("东财行情数据源诊断失败")
        return err(f"行情源诊断失败：{type(exc).__name__}", 502)



@bp.get("/api/market/ulist/diagnostics")
def market_ulist_diagnostics(secids: list[str] | None = Query(default=None)):
    """手动诊断东财 ulist 字段与参数口径；只读，不改变生产行情链路。"""
    try:
        return {"ok": True, **diagnose_eastmoney_ulist_fields(secids=secids)}
    except ValueError as exc:
        return err(str(exc))
    except Exception as exc:
        log.exception("东财 ulist 字段诊断失败")
        return err(f"ulist 诊断失败：{type(exc).__name__}", 502)


@bp.get("/api/overview")
def overview():
    try:
        indices = fetch_indices_spot()
    except Exception:
        indices = []
    states = index_states()
    for idx in indices:
        idx["macd_ok"] = states.get("sh_ok" if idx["code"] == "000001" else "cyb_ok")
    return {"trading": store.is_trading_time(), "indices": indices,
            "alerts": engine.list_alerts(), "last_scan": engine.last_scan,
            "scanning": engine.scanning, "error": engine.error,
            "scan_interval": engine.scan_interval, "store": store.status()}


@bp.get("/api/bonds")
def bonds_list(q: str = "", page: int | None = Query(default=None),
               page_size: int = 50, sort: str = "", order: str = "desc",
               sector: str = "", stock_name: str = "",
               chg_min: float | None = Query(default=None),
               chg_max: float | None = Query(default=None),
               premium_min: float | None = Query(default=None),
               premium_max: float | None = Query(default=None),
               turnover_min: float | None = Query(default=None),
               turnover_max: float | None = Query(default=None),
               delist_warn: bool = False,
               codes: str = ""):
    """转债列表（审计 A1.2）：去掉硬截断，支持分页/排序。

    过滤参数（全市场表条件行，2026-11-17）：sector 板块（行业，模糊）、
    stock_name 正股名称（模糊）、chg_min/max 涨幅区间、premium_min/max 溢价率区间、
    turnover_min/max 换手率区间、delist_warn 只看退市警告（正股含 ST）、
    codes 逗号分隔代码清单（自选 tab 用，命中即过其余全部过滤）。"""
    order = (order or "desc").strip().lower()
    if page is not None and page < 1:
        return err("page 从 1 开始")

    def _apply_page(rows):
        allowed = {"price", "chg_pct", "amount", "premium", "convert_value",
                   "stock_chg", "double_low", "turnover_amt_pct"}
        key = sort if sort in allowed else ("amount" if sort else None)
        if key:
            rows.sort(key=lambda r: (r.get(key) is None, r.get(key) or 0),
                      reverse=(order != "asc"))
        total = len(rows)
        if page is None:
            return rows, total
        start = (page - 1) * page_size
        return rows[start:start + page_size], total

    def _row_filters(rows):
        """全市场表过滤条件（用户 2026-11-17）：板块/正股名称/涨幅/溢价率/
        换手率/退市警告。codes 参数（自选）优先——命中清单即返回，跳过其它条件。"""
        if codes:
            want = {c.strip().zfill(6) for c in codes.split(",") if c.strip()}
            return [r for r in rows if str(r["code"]) in want]
        out = rows
        if sector:
            out = [r for r in out
                   if r.get("industry") and sector in str(r["industry"])]
        if stock_name:
            out = [r for r in out
                   if r.get("stock_name") and stock_name in str(r["stock_name"])]
        if chg_min is not None:
            out = [r for r in out if r.get("chg_pct") is not None and r["chg_pct"] >= chg_min]
        if chg_max is not None:
            out = [r for r in out if r.get("chg_pct") is not None and r["chg_pct"] <= chg_max]
        if premium_min is not None:
            out = [r for r in out if r.get("premium") is not None and r["premium"] >= premium_min]
        if premium_max is not None:
            out = [r for r in out if r.get("premium") is not None and r["premium"] <= premium_max]
        if turnover_min is not None:
            out = [r for r in out
                   if r.get("turnover_amt_pct") is not None and r["turnover_amt_pct"] >= turnover_min]
        if turnover_max is not None:
            out = [r for r in out
                   if r.get("turnover_amt_pct") is not None and r["turnover_amt_pct"] <= turnover_max]
        if delist_warn:
            # 退市警告：正股简称带 ST（含 *ST）——可转债风险直接来自正股
            out = [r for r in out
                   if r.get("stock_name") and "ST" in str(r["stock_name"]).upper()]
        return out

    if q:
        uni = store.load_universe()
        hit = uni[uni["code"].str.contains(q, na=False) | uni["name"].str.contains(q, na=False)]
        comp = store.ttl_get("bond_comparison")
        if comp is not None:
            comp = comp.copy()
            comp["code"] = comp["code"].astype(str).str.zfill(6)
            comp = comp[~comp["code"].duplicated()].set_index("code")
        comp_fresh = _freshness(store.ttl_age("bond_comparison"))
        rows = []
        for _, r in hit.iterrows():
            row = {"code": str(r["code"]), "name": str(r["name"]), "price": None,
                   "chg_pct": None, "amount": None, "speed1": None, "speed5": None,
                   "premium": None, "convert_value": None, "stock_chg": None,
                   "stock_name": None}
            if comp is not None and r["code"] in comp.index:
                c = comp.loc[r["code"]]
                for k, col in [("price", "price"), ("chg_pct", "chg_pct"),
                               ("premium", "premium"), ("convert_value", "convert_value"),
                               ("stock_chg", "stock_chg")]:
                    v = c[col]
                    row[k] = None if pd.isna(v) else _num(v)
                row["stock_name"] = None if pd.isna(c["stock_name"]) else str(c["stock_name"])
            row.update(comp_fresh)
            rows.append(row)
        rows, total = _apply_page(_row_filters(rows))
        if page is None:
            return rows
        return {"rows": rows, "total": total, "page": page, "page_size": page_size,
                **comp_fresh}
    df = fetch_bond_spot().copy()
    df["code"] = df["code"].astype(str).str.zfill(6)
    spot_fresh = _freshness(store.ttl_age("bond_spot"))
    try:
        comp = fetch_comparison().copy()
        comp["code"] = comp["code"].astype(str).str.zfill(6)
        comp = comp[~comp["code"].duplicated()].set_index("code")
    except Exception:
        comp = None
    rows = []
    tmap = None
    try:
        tmap = terms.terms_map()
    except Exception:
        log.debug("条款表不可用（尚未同步完成），列表暂不带评级/债底")
    # 正股→行业映射（全市场表「板块」过滤/列显示）：优先 bond_profile 档案表
    # （sync_bond_profiles 全量 1067 只），stock_industry.json 兜底（重启首日未同步时）
    ind_map = {}
    try:
        ind_map = store.load_profile_industry_map()
    except Exception:
        pass
    if not ind_map:
        try:
            from stock_analysis.bonds import _INDUSTRY_FILE
            import json as _json2
            import os as _os2
            if _os2.path.exists(_INDUSTRY_FILE):
                with open(_INDUSTRY_FILE, encoding="utf-8") as _f:
                    ind_map = _json2.load(_f)
        except Exception:
            pass
    for _, r in df.iterrows():
        row = {"code": r["code"], "name": r["name"], "price": _num(r["trade"]),
               "chg_pct": _num(r["changepercent"]), "amount": _num(r["amount"]),
               "speed1": velocity_pct(r["code"], 1), "speed5": velocity_pct(r["code"], 5),
               "premium": None, "convert_value": None, "stock_chg": None, "stock_name": None,
               "industry": None}
        if comp is not None and r["code"] in comp.index:
            c = comp.loc[r["code"]]
            for k, col in [("premium", "premium"), ("convert_value", "convert_value"),
                           ("stock_chg", "stock_chg"), ("stock_name", "stock_name"),
                           ("stock_code", "stock_code")]:
                v = c[col]
                row[k] = (None if pd.isna(v) else (str(v) if k in ("stock_name", "stock_code")
                                                   else _num(v)))
        if row["price"] is not None and row["premium"] is not None:
            row["double_low"] = round(row["price"] + row["premium"], 2)
        else:
            row["double_low"] = None
        chg = row["chg_pct"]
        if chg is not None and abs(chg) >= 29.85:
            row["halted"] = 2
        elif chg is not None and abs(chg) >= 19.9:
            row["halted"] = 1
        else:
            row["halted"] = 0
        if row["stock_chg"] is not None and row.get("stock_code"):
            th = 20.0 if str(row.get("stock_code", "")).startswith(("30", "68")) else 10.0
            row["stock_limit_up"] = row["stock_chg"] >= th - 0.15
        else:
            row["stock_limit_up"] = False
        if row.get("stock_code") and str(row["stock_code"]).zfill(6) in ind_map:
            row["industry"] = ind_map[str(row["stock_code"]).zfill(6)]
        if tmap is not None and r["code"] in tmap:
            t = tmap[r["code"]]
            row["rating"] = t["rating"]
            row["issue_scale"] = t["issue_scale"]
            row["pure_bond_value"] = t["pure_bond_value"]
            row["redeem_notice_date"] = t.get("redeem_notice_date")
            row["redeem_trig_price"] = t.get("redeem_trig_price")
            if row["amount"] is not None and t["issue_scale"]:
                row["turnover_amt_pct"] = round(
                    row["amount"] / (t["issue_scale"] * 1e8) * 100, 3)
        row.update(spot_fresh)
        rows.append(row)
    rows, total = _apply_page(_row_filters(rows))
    if page is None:
        return rows
    return {"rows": rows, "total": total, "page": page, "page_size": page_size,
            **spot_fresh}




@bp.get("/api/backtest/universe")
def backtest_universe(
    q: str = Query(default="", max_length=80),
    status: str = Query(default="active"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=100),
):
    """回测标的档案检索：覆盖在市与历史退市转债，不依赖当前行情列表。"""
    try:
        return {"ok": True, **store.search_bond_profiles(q, status, page, page_size)}
    except ValueError as exc:
        return err(str(exc))
    except Exception:
        log.exception("回测标的档案检索失败")
        return err("回测标的档案检索失败，详情见服务端日志", 500)



@bp.get("/api/backtest/universe/codes")
def backtest_universe_codes(status: str = Query(default="active")):
    """返回完整档案代码列表，用于全选当前筛选池；不触发行情请求。"""
    try:
        return {"ok": True, **store.list_backtest_universe_codes(status)}
    except ValueError as exc:
        return err(str(exc))
    except Exception:
        log.exception("读取回测标的池代码失败")
        return err("读取回测标的池代码失败，详情见服务端日志", 500)




@bp.post("/api/backtest/universe/pools/dynamic")
def backtest_dynamic_universe_pool_save(body: dict = Body(default={})):
    try:
        pool = store.save_dynamic_backtest_universe_pool(
            str(body.get("name") or ""), body.get("filters") or {},
            str(body.get("pool_id") or "") or None,
        )
        return {"ok": True, "pool": pool}
    except ValueError as exc:
        return err(str(exc))
    except Exception:
        log.exception("保存动态回测标的池失败")
        return err("保存动态回测标的池失败", 500)


@bp.post("/api/backtest/universe/pools/{pool_id}/preview")
def backtest_dynamic_universe_pool_preview(pool_id: str, body: dict = Body(default={})):
    try:
        snapshot_date = str(body.get("snapshot_date") or "").strip()
        if not snapshot_date:
            from stock_analysis.store import last_trading_day
            snapshot_date = last_trading_day().isoformat()
        result = store.evaluate_dynamic_backtest_universe(pool_id, snapshot_date, persist=False)
        if result is None:
            return err("标的池不存在", 404)
        return {"ok": True, "preview": result}
    except ValueError as exc:
        return err(str(exc))
    except Exception:
        log.exception("预览动态回测标的池失败")
        return err("预览动态回测标的池失败", 500)


@bp.get("/api/backtest/universe/pools")
def backtest_universe_pools():
    try:
        return {"ok": True, "pools": store.list_backtest_universe_pools()}
    except Exception:
        log.exception("读取已保存回测标的池失败")
        return err("读取已保存回测标的池失败", 500)


@bp.post("/api/backtest/universe/pools")
def backtest_universe_pool_save(body: dict = Body(default={})):
    try:
        result = store.save_backtest_universe_pool(
            str(body.get("name") or ""), body.get("codes") or [],
            str(body.get("pool_id") or "") or None,
        )
        return {"ok": True, "pool": result}
    except ValueError as exc:
        return err(str(exc))
    except Exception:
        log.exception("保存回测标的池失败")
        return err("保存回测标的池失败", 500)


@bp.get("/api/backtest/universe/pools/{pool_id}")
def backtest_universe_pool_get(pool_id: str, as_of_date: str = Query(default="")):
    try:
        result = store.get_backtest_universe_pool(pool_id, as_of_date or None)
        if result is None:
            return err("标的池不存在", 404)
        return {"ok": True, "pool": result}
    except ValueError as exc:
        return err(str(exc))


@bp.post("/api/backtest/universe/pools/{pool_id}/delete")
def backtest_universe_pool_delete(pool_id: str):
    if not store.delete_backtest_universe_pool(pool_id):
        return err("标的池不存在", 404)
    return {"ok": True}


@bp.get("/api/bond_sectors")
def bond_sectors():
    """行业板块下拉（全市场表过滤）：从 stock_industry.json 聚合去重，
    毫秒级本地读。sync_stock_industries 维护该文件。"""
    try:
        from stock_analysis.bonds import _INDUSTRY_FILE
        import json as _json3
        import os as _os3
        if _os3.path.exists(_INDUSTRY_FILE):
            with open(_INDUSTRY_FILE, encoding="utf-8") as _f:
                m = _json3.load(_f)
            return {"ok": True, "sectors": sorted({v for v in m.values() if v})}
    except Exception:
        pass
    return {"ok": True, "sectors": []}


@bp.get("/api/favorites")
def favorites_get():
    """自选转债清单（服务端持久化，2026-11-17：换浏览器/设备不丢）。

    存 trade_config 键 fav_bonds（JSON 数组）；前端 localStorage 只作离线缓存。
    """
    from stock_analysis import trading  # 延迟导入：与 alerts 同策略，import 期不连库
    try:
        codes = trading.config_get("fav_bonds", [])
    except Exception:
        codes = []
    return {"ok": True, "codes": [str(c).strip().zfill(6) for c in (codes or []) if str(c).strip()]}


@bp.put("/api/favorites")
def favorites_set(body: dict = Body(default={})):
    """整表替换自选清单（前端增删后防抖推送全量；代码白名单 6 位数字去重）。"""
    codes = body.get("codes")
    if not isinstance(codes, list):
        return err("codes 必须是数组")
    clean, seen = [], set()
    for c in codes:
        c = str(c).strip().zfill(6)
        if code_error(c) or c in seen:
            continue
        seen.add(c)
        clean.append(c)
    if len(clean) > 1000:
        return err("自选超过 1000 只，疑似异常数据")
    from stock_analysis import trading
    trading.config_set("fav_bonds", clean)
    return {"ok": True, "codes": clean}


@bp.get("/api/t0/status")
def t0_status():
    """T+0 策略状态：最近一轮信号、量比排名、持仓集合（前端盯盘卡）。"""
    try:
        return {"ok": True, **t0.status()}
    except Exception:
        log.exception("读取 T+0 状态失败")
        return err("读取 T+0 状态失败", 500)


@bp.get("/api/terms")
def bond_terms_api():
    """全市场条款快照：评级/规模/到期/转股价/强赎与回售触发价及条款/债底。"""
    try:
        rows = terms.latest_terms()
        return {"ok": True, "total": len(rows), "rows": rows}
    except Exception:
        log.exception("读取条款快照失败")
        return err("读取条款快照失败，详情见服务端日志", 500)


@bp.get("/api/alerts/history")
def alerts_history(code: str = "", limit: int = Query(default=100, le=500)):
    """预警历史（SQLite recent_alert，毫秒级本地读，不依赖 Mongo）。

    供图表详情把预警标记叠加到 K 线（UX 清单：时间轴标记哪天发了什么预警）。
    code 为空返回全市场最近记录；表由预警引擎启动时创建，干净环境缺表时按空历史返回。
    """
    if code and not code.isdigit():
        return err("代码必须为 6 位数字")
    cols = ("pushed_at", "code", "name", "kind", "detail")
    sql = f"SELECT {', '.join(cols)} FROM recent_alert"
    args: list = []
    if code:
        sql += " WHERE code=?"
        args.append(code)
    sql += " ORDER BY id DESC LIMIT ?"
    args.append(max(min(limit, 500), 1))
    try:
        conn = store.connect()
        rows = [store.row_to_dict(cols, r) for r in conn.execute(sql, args).fetchall()]
        return {"ok": True, "items": rows}
    except Exception as exc:
        # 表不存在（预警引擎从未启动过）等场景：返回空历史而非 500，前端叠加自然为空
        log.debug("读取预警历史失败（可能表尚未创建）：%s", exc)
        return {"ok": True, "items": []}


# quad 响应缓存 SWR 软限（秒，2026-11-17 点击切换提速）：盘中缓存过期但低于软限
# 时先回旧数据 + 后台重建（下次点击即新），超过软限才同步重建。前端 10 秒增量
# （quad_tail）会在落地后立刻校新末根与现价，用户不会看到明显旧数据。
QUAD_SWR_STALE_SEC = 120.0
# SWR 后台重建的单飞集合（同 key 只允许一个重建线程，防连点堆积）
_bg_refreshing: set[str] = set()
_bg_refresh_lock = threading.Lock()


def _build_quad(code: str, period: str) -> dict:
    """组装四图联动响应：info 附加段（行业/板块/归因）与大盘状态、四张图全部并行。

    2026-11-17 提速：industry/sector/attribution 曾串行在四图之前——首点新券时
    归因要抓正股+指数日线（0.5~1.5s），四图干等。现在进同一个线程池并行。"""
    import time as _pt2
    _ti = _pt2.perf_counter()
    try:
        comp = fetch_comparison().set_index("code")
        c = comp.loc[code] if code in comp.index else None
    except Exception:
        c = None
    log.info("[quad计时] comparison %.0fms", (_pt2.perf_counter() - _ti) * 1000)
    info = {"code": code, "bond_name": None, "stock_code": None, "stock_name": None,
            "industry": None, "premium": None, "convert_value": None, "convert_price": None,
            "stock_chg": None, "stock_price": None, "bond_price": None, "bond_chg": None}
    if c is not None:
        info.update({"bond_name": str(c["name"]), "stock_code": str(c["stock_code"]),
                     "stock_name": str(c["stock_name"]),
                     "premium": None if pd.isna(c["premium"]) else float(c["premium"]),
                     "convert_value": None if pd.isna(c["convert_value"]) else float(c["convert_value"]),
                     "convert_price": None if pd.isna(c["convert_price"]) else float(c["convert_price"]),
                     "stock_chg": None if pd.isna(c["stock_chg"]) else float(c["stock_chg"]),
                     "stock_price": None if pd.isna(c["stock_price"]) else float(c["stock_price"]),
                     "bond_price": None if pd.isna(c["price"]) else float(c["price"]),
                     "bond_chg": None if pd.isna(c["chg_pct"]) else float(c["chg_pct"])})
    if info["bond_price"] is None:  # 比价表缺失时从实时快照兜底
        try:
            from stock_analysis.bonds import fetch_bond_spot
            spot = fetch_bond_spot()
            hit = spot[spot["code"] == code]
            if len(hit):
                info["bond_price"] = float(hit["trade"].iloc[0])
                info["bond_chg"] = float(hit["changepercent"].iloc[0])
        except Exception:
            pass
    # 正股代码兜底：比价表瞬断时从 universe 映射取（缺 stock 图是四图最痛的缺失）
    if not info["stock_code"]:
        try:
            from stock_analysis.bonds import bond_stock_mapping as _bsm
            info["stock_code"] = _bsm(code).get("stock_code")
            info["bond_name"] = info["bond_name"] or _bsm(code).get("bond_name")
        except Exception:
            pass

    max_bars = QUAD_MAX_BARS.get(period, 800)
    from stock_analysis.bonds import fetch_bond_kline_initial_page, fetch_index_kline_initial_page
    from stock_analysis.data import fetch_stock_kline_initial_page
    import time as _pt
    _t0 = _pt.perf_counter()

    def _timed(name, fn):
        def wrap():
            s0 = _pt.perf_counter()
            try:
                return fn()
            finally:
                log.info("[quad计时] %s %.0fms", name, (_pt.perf_counter() - s0) * 1000)
        return wrap

    def _info_extras():
        """行业/板块/归因（原串行段，2026-11-17 移入并行池）。
        归因日线 TTL 30 分钟；缺正股映射或样本不足时 attribution.ok=false，
        前端信息栏跳过归因标签渲染（不抛异常不影响 K 线图）。"""
        if info["stock_code"]:
            info["industry"] = fetch_stock_industry(info["stock_code"])
        info["sector"], info["sector_chg5"] = None, None
        if info["industry"]:
            try:
                sdf = fetch_sector_daily(info["industry"])
                if len(sdf) >= 6:
                    info["sector"] = match_sector(info["industry"])
                    info["sector_chg5"] = round(float(sdf["close"].iloc[-1] / sdf["close"].iloc[-6] - 1) * 100, 2)
            except Exception:
                pass
        try:
            from stock_analysis.attribution import compute_attribution_cached
            info["attribution"] = compute_attribution_cached(
                code, stock_code=info.get("stock_code"))
        except Exception as exc:
            log.warning("归因计算失败 code=%s: %s", code, exc)
            info["attribution"] = {"ok": False, "reason": str(exc)[:80]}

    jobs: dict = {"info_extras": _timed("info_extras", _info_extras),
                  "market": _timed("market", lambda: index_states(period)),
                  "bond": _timed("bond", lambda: chart_payload(
                      fetch_bond_kline_initial_page(code, period, max_bars)[0],
                      with_marks=True, period=period, max_bars=max_bars,
                      sig_params_=sig_params(period),
                      mkt_df=fetch_index_kline_initial_page("000001", period, 120)[0])),
                  "sh": _timed("sh", lambda: chart_payload(fetch_index_kline_initial_page("000001", period, max_bars)[0], max_bars=max_bars)),
                  "cyb": _timed("cyb", lambda: chart_payload(fetch_index_kline_initial_page("399006", period, max_bars)[0], max_bars=max_bars))}
    if info["stock_code"]:
        jobs["stock"] = _timed("stock", lambda: chart_payload(
            fetch_stock_kline_initial_page(info["stock_code"], period, max_bars)[0],
            max_bars=max_bars))
    charts, errors, market = {}, {}, None
    futs = {key: chart_pool.submit(fn) for key, fn in jobs.items()}
    for key, fut in futs.items():
        if key == "info_extras":
            try:
                fut.result()
            except Exception as e:
                log.warning("info 附加段失败 %s：%s", code, e)
            continue
        try:
            result = fut.result()
        except Exception as e:
            if key == "market":
                log.warning("大盘状态获取失败：%s", e)
                continue
            errors[key] = str(e)[:120]
            continue
        if key == "market":
            market = result
        else:
            charts[key] = result
    log.info("[quad计时] %s %s 并行构建总计 %.0fms", code, period, (_pt.perf_counter() - _t0) * 1000)
    return {"info": info, "period": period, "charts": charts, "errors": errors,
            "market": market if market is not None else {},
            "trading": store.is_trading_time()}


def _kick_quad_bg_refresh(code: str, period: str, cache_key: str):
    """SWR 后台重建（单飞）：完成后回写响应缓存，下次点击拿到的就是新数据。"""
    with _bg_refresh_lock:
        if cache_key in _bg_refreshing:
            return
        _bg_refreshing.add(cache_key)

    def _run():
        try:
            store.ttl_put(cache_key, _build_quad(code, period), 10)
            log.info("[quad计时] %s %s SWR 后台重建完成", code, period)
        except Exception as exc:
            log.debug("quad SWR 后台重建失败 %s %s：%s", code, period, exc)
        finally:
            with _bg_refresh_lock:
                _bg_refreshing.discard(cache_key)

    threading.Thread(target=_run, daemon=True, name="quad-swr").start()


@bp.get("/api/quad")
def quad(code: str = "", period: str = "15"):
    """四图联动：转债 + 正股 + 上证 + 创业板，同周期同指标。数据并行抓取。

    响应缓存 + SWR（2026-11-17 点击切换提速）：
    - 命中未过期 → 直接返回（跳过全部 info 段与四图抓取）；
    - 盘中过期但 < QUAD_SWR_STALE_SEC → 先回旧数据（点击秒开）+ 后台重建；
    - 盘中超过软限 / 无缓存 → 同步重建；非交易时段数据静止，缓存 600s 直接命中。"""
    ve = code_error(code)
    if ve:
        return err(ve)
    if period not in QUAD_PERIODS:
        return err(f"不支持的周期 {period}")
    trading = store.is_trading_time()
    cache_secs = 10 if trading else 600
    cache_key = f"quad_resp_{code}_{period}"
    cached = store.ttl_get(cache_key)
    if cached is not None:
        age = store.ttl_age(cache_key) or 0.0
        if not trading or age <= QUAD_SWR_STALE_SEC:
            if trading and age > cache_secs:
                _kick_quad_bg_refresh(code, period, cache_key)
            log.info("[quad计时] %s %s 命中响应缓存 age=%.0fs", code, period, age)
            return cached
    resp = _build_quad(code, period)
    store.ttl_put(cache_key, resp, cache_secs)
    return resp


@bp.get("/api/sub_chart")
def sub_chart(kind: str = "stock", code: str = "", period: str = "15"):
    """小图独立周期数据（用户 2026-11-17）：正股/上证/创业板单独拉 K 线，
    默认与主图周期同步，用户可独立切换。"""
    if period not in QUAD_PERIODS:
        return err(f"不支持的周期 {period}")
    max_bars = QUAD_MAX_BARS.get(period, 800)
    if kind == "stock":
        if not code:
            return err("正股需要 code")
        from stock_analysis.data import fetch_stock_kline_initial_page
        df, has_more = fetch_stock_kline_initial_page(code, period, max_bars)
    elif kind == "sh":
        from stock_analysis.bonds import fetch_index_kline_initial_page
        df, has_more = fetch_index_kline_initial_page("000001", period, max_bars)
    elif kind == "cyb":
        from stock_analysis.bonds import fetch_index_kline_initial_page
        df, has_more = fetch_index_kline_initial_page("399006", period, max_bars)
    else:
        return err(f"不支持的 kind {kind}")
    chart = chart_payload(df, max_bars=max_bars)
    timestamps = chart.get("timestamps") or []
    return {**chart, "has_more": has_more,
            "next_before": timestamps[0] if timestamps else None}


@bp.get("/api/bond_sr")
def bond_sr(code: str = "", period: str = "15"):
    """支撑阻力专用轻量接口：只返回 OHLC，不计算信号/指标，也不获取正股信息。

    与完整 /api/bond 分离，避免前端 SR 计算为了峰谷检测付出无关的指标与序列化成本。
    盘中短缓存 10s，盘外 600s；底层 K 线仍由累计沉淀层负责新鲜度。
    """
    ve = code_error(code)
    if ve:
        return err(ve)
    if period not in QUAD_PERIODS:
        return err(f"不支持的周期 {period}")

    def _load():
        from stock_analysis.bonds import fetch_bond_kline_tail
        df = fetch_bond_kline_tail(code, period)
        if df is None or df.empty:
            return {"code": code, "period": period, "ohlc": []}
        return {"code": code, "period": period,
                "ohlc": df[["open", "close", "low", "high"]].values.tolist()}

    ttl_seconds = 10 if store.is_trading_time() else 600
    return store.ttl(f"bond_sr_ohlc_{code}_{period}", ttl_seconds, _load)


@bp.get("/api/quad_tail")
def quad_tail(code: str = "", period: str = "15"):
    """四图增量刷新：只返回每图最后一根K线 + 现价，替代全量拉取（10秒轮询用）。"""
    ve = code_error(code)
    if ve:
        return err(ve)
    if period not in QUAD_PERIODS:
        return err(f"不支持的周期 {period}")
    import time as _pt2
    _ti = _pt2.perf_counter()
    try:
        comp = fetch_comparison().set_index("code")
        c = comp.loc[code] if code in comp.index else None
    except Exception:
        c = None
    log.info("[quad计时] comparison %.0fms", (_pt2.perf_counter() - _ti) * 1000)
    info = {"bond_price": None, "bond_chg": None, "stock_price": None, "stock_chg": None}
    if c is not None:
        info.update({"bond_price": None if pd.isna(c["price"]) else float(c["price"]),
                     "bond_chg": None if pd.isna(c["chg_pct"]) else float(c["chg_pct"]),
                     "stock_price": None if pd.isna(c["stock_price"]) else float(c["stock_price"]),
                     "stock_chg": None if pd.isna(c["stock_chg"]) else float(c["stock_chg"])})
    stock_code = str(c["stock_code"]) if c is not None and pd.notna(c.get("stock_code")) else None
    from stock_analysis.bonds import fetch_bond_kline_tail, fetch_index_kline_tail
    from stock_analysis.data import fetch_stock_kline_tail
    jobs = {"bond": lambda: chart_tail(fetch_bond_kline_tail(code, period), f"bond:{code}:{period}"),
            "sh": lambda: chart_tail(fetch_index_kline_tail("000001", period), f"index:000001:{period}"),
            "cyb": lambda: chart_tail(fetch_index_kline_tail("399006", period), f"index:399006:{period}")}
    if stock_code:
        jobs["stock"] = lambda: chart_tail(fetch_stock_kline_tail(stock_code, period), f"stock:{stock_code}:{period}")
    tails = {}
    futs = {key: chart_pool.submit(fn) for key, fn in jobs.items()}
    for key, fut in futs.items():
        try:
            tails[key] = fut.result()
        except Exception:
            tails[key] = None
    return {"info": info, "charts": tails, "trading": store.is_trading_time()}


@bp.get("/api/chart/{kind}/{code}/kline/history")
def chart_kline_history(kind: str, code: str, period: str = "15",
                        before: int = Query(default=0, ge=0),
                        limit: int = Query(default=500, ge=100, le=1000)):
    """正股/指数K线数据库游标分页；历史翻页只读 SQLite，不触发数据源请求。"""
    if kind not in ("stock", "sh", "cyb"):
        return err(f"不支持的 kind {kind}")
    if period not in QUAD_PERIODS:
        return err(f"不支持的周期 {period}")
    if kind != "stock":
        code = "000001" if kind == "sh" else "399006"
    elif code_error(code):
        return err(code_error(code))
    try:
        boundary = (pd.to_datetime(before, unit="ms", utc=True)
                    .tz_convert("Asia/Shanghai").tz_localize(None)
                    if before else None)
        if kind == "stock":
            from stock_analysis.data import fetch_stock_kline_page
            page, has_more = fetch_stock_kline_page(code, period, boundary, limit)
            page_loader = fetch_stock_kline_page
        else:
            from stock_analysis.bonds import fetch_index_kline_page
            page, has_more = fetch_index_kline_page(code, period, boundary, limit)
            page_loader = fetch_index_kline_page
        if page is None or page.empty:
            return {"chart": None, "has_more": False, "next_before": None, "count": 0}
        time_col = "datetime" if "datetime" in page.columns else "date"
        warmup, _ = page_loader(code, period, pd.Timestamp(page[time_col].iloc[0]), 60)
        combined = (pd.concat([warmup, page], ignore_index=True)
                    if warmup is not None and not warmup.empty else page.copy())
        chart = chart_payload(combined, max_bars=len(combined))
        offset = len(combined) - len(page)
        for key in ("times", "timestamps", "ohlc", "volume", "rsi", "vwap"):
            if isinstance(chart.get(key), list):
                chart[key] = chart[key][offset:]
        for key in ("macd", "kdj", "ma"):
            if isinstance(chart.get(key), dict):
                chart[key] = {name: values[offset:] if isinstance(values, list) else values
                              for name, values in chart[key].items()}
        next_before = int(pd.Timestamp(page[time_col].iloc[0]).tz_localize("Asia/Shanghai").timestamp() * 1000) if pd.Timestamp(page[time_col].iloc[0]).tzinfo is None else int(pd.Timestamp(page[time_col].iloc[0]).timestamp() * 1000)
        return {"chart": chart, "has_more": has_more, "next_before": next_before,
                "count": len(page), "warmup_bars": offset}
    except Exception as exc:
        log.exception("读取%s %s K线历史分页失败", kind, code)
        return err(f"K线历史分页读取失败：{str(exc)[:160]}", 500)


@bp.get("/api/bond/{code}/kline/history")
def bond_kline_history(code: str, period: str = "15",
                       before: int = Query(default=0, ge=0),
                       limit: int = Query(default=500, ge=100, le=1000)):
    """数据库级K线历史分页：复合主键时间游标查询，不调用全量 fetch_bond_kline。"""
    ve = code_error(code)
    if ve:
        return err(ve)
    if period not in QUAD_PERIODS:
        return err(f"不支持的周期 {period}")
    try:
        from stock_analysis.bonds import fetch_bond_kline_page
        boundary = (pd.to_datetime(before, unit="ms", utc=True)
                    .tz_convert("Asia/Shanghai").tz_localize(None)
                    if before else None)
        page, has_more = fetch_bond_kline_page(code, period, boundary, limit)
        if page is None or page.empty:
            return {"bars": [], "chart": None, "has_more": False,
                    "next_before": None, "count": 0}

        # 为 EMA/RSI/KDJ 等指标补充页前预热数据，预热数据不返回前端。
        first_time_col = "datetime" if "datetime" in page.columns else "date"
        warmup, _ = fetch_bond_kline_page(
            code, period, pd.Timestamp(page[first_time_col].iloc[0]), 60)
        combined = (pd.concat([warmup, page], ignore_index=True)
                    if warmup is not None and not warmup.empty else page.copy())
        chart = chart_payload(combined, with_marks=True, period=period,
                              max_bars=len(combined), sig_params_=sig_params(period))
        offset = len(combined) - len(page)
        for key in ("times", "timestamps", "ohlc", "volume", "rsi", "vwap"):
            if isinstance(chart.get(key), list):
                chart[key] = chart[key][offset:]
        for key in ("macd", "kdj", "ma"):
            if isinstance(chart.get(key), dict):
                chart[key] = {name: values[offset:] if isinstance(values, list) else values
                              for name, values in chart[key].items()}
        chart["marks"] = [
            {**mark, "i": int(mark["i"]) - offset}
            for mark in chart.get("marks", [])
            if isinstance(mark, dict) and isinstance(mark.get("i"), int)
            and int(mark["i"]) >= offset
        ]

        bars = []
        for _, row in page.iterrows():
            ts = pd.Timestamp(row[first_time_col])
            ts = ts.tz_localize("Asia/Shanghai") if ts.tzinfo is None else ts.tz_convert("Asia/Shanghai")
            bars.append({
                "timestamp": int(ts.timestamp() * 1000),
                "open": float(row["open"]), "high": float(row["high"]),
                "low": float(row["low"]), "close": float(row["close"]),
                "volume": float(row["volume"]) if pd.notna(row["volume"]) else 0.0,
            })
        return {"bars": bars, "chart": chart, "has_more": has_more,
                "next_before": bars[0]["timestamp"] if bars else None,
                "count": len(bars), "warmup_bars": offset}
    except Exception as exc:
        log.exception("读取转债 %s %s K线数据库分页失败", code, period)
        return err(f"K线历史分页读取失败：{str(exc)[:160]}", 500)


@bp.get("/api/bond/{code}/profile-history")
def bond_profile_history(code: str, as_of_date: str = Query(default="")):
    """档案实际观测版本与历史时点查询；无证据时不回退当前值。"""
    try:
        if as_of_date:
            return {"ok": True, "profile": store.get_bond_profile_as_of(code, as_of_date)}
        return {"ok": True, "history": store.get_bond_profile_history(code)}
    except ValueError as exc:
        return err(str(exc))


@bp.get("/api/bond/{code}/events")
def bond_profile_events(code: str, as_of_date: str = Query(default="")):
    """强赎/赎回公告历史；只返回指定日期前已观测到的版本。"""
    try:
        if not as_of_date:
            return err("请提供 as_of_date（YYYY-MM-DD）")
        return {"ok": True, "events": store.get_bond_profile_events_as_of(code, as_of_date)}
    except ValueError as exc:
        return err(str(exc))


@bp.get("/api/bond/{code}")
def bond_detail(code: str, period: str = "15"):
    """单债详情：与四图同口径（按所选周期走累计架构），支持分钟/日/周。"""
    ve = code_error(code)
    if ve:
        return err(ve)
    if period not in QUAD_PERIODS:
        return err(f"不支持的周期 {period}")
    from stock_analysis.bonds import fetch_bond_kline, fetch_stock_spot
    from stock_analysis.config import BOND_DAILY_PARAMS, BOND_MINUTE_PARAMS
    df = fetch_bond_kline(code, period)
    if df.empty:
        return err("无K线数据", 404)
    is_daily = period in ("daily", "weekly")
    tcol = "date" if is_daily else "datetime"
    tfmt = "%Y-%m-%d" if is_daily else "%m-%d %H:%M"
    params = BOND_DAILY_PARAMS if is_daily else BOND_MINUTE_PARAMS
    sig = build_signals(df, params)
    m = macd(df["close"])
    k = kdj(df)
    marks = []
    for i, r in sig.iterrows():
        for cond, typ, text in [("turn_up", "turn_up", "底部拐点"), ("turn_dn", "turn_dn", "高位拐点"),
                                ("entry", "entry", "买入信号"), ("bottom", "bottom", "筑底"),
                                ("stag_bull", "stag_bull", "滞跌背离"), ("stag_bear", "stag_bear", "滞涨预警")]:
            if r[cond]:
                marks.append({"i": int(i), "type": typ, "text": text})
                break
    times = df[tcol].dt.strftime(tfmt).tolist()
    info = {"code": code, "name": "", "stock_code": None, "stock": None}
    try:
        mapping = bond_stock_mapping(code)
        info["name"] = mapping["bond_name"]
        info["stock_code"] = mapping["stock_code"]
        info["stock"] = fetch_stock_spot(mapping["stock_code"])
    except Exception as exc:
        log.warning("转债 %s 正股映射/现价获取失败：%s", code, exc)
    stock_line = {}
    if info["stock_code"]:
        try:
            sdf = fetch_stock_kline(info["stock_code"], period)
            if not sdf.empty:
                base = sdf["close"].iloc[0]
                stock_line = dict(zip(sdf[tcol].dt.strftime(tfmt),
                                      ((sdf["close"] / base - 1) * 100).round(3), strict=True))
        except Exception as exc:
            log.warning("转债 %s 正股 %s 同周期曲线获取失败：%s", code, info["stock_code"], exc)
    bond_base = df["close"].iloc[0]
    ttl_key = (f"bond_rs_{code}_{period}" if period in ("15", "30", "60") else
               f"bond_kl_{code}_weekly" if period == "weekly" else f"bond_min_{code}_{period}")
    return {"info": info, "period": period, "times": times,
            "ohlc": df[["open", "close", "low", "high"]].values.tolist(),
            "volume": df["volume"].tolist(),
            "bond_pct": ((df["close"] / bond_base - 1) * 100).round(3).tolist(),
            "macd": {c: m[c].round(4).tolist() for c in ["dif", "dea", "hist"]},
            "kdj": {c: k[c].round(2).tolist() for c in ["k", "d", "j"]},
            "marks": marks, "stock_line": stock_line,
            "market": index_states(period),
            "data_range": [times[0], times[-1]], "bars": len(df),
            "stale_seconds": store.ttl_age(ttl_key)}


@bp.get("/api/opening")
def opening_stats(code: str = ""):
    """开盘规律：15分钟逐日复盘（本地沉淀历史 + 当日实时）。"""
    ve = code_error(code)
    if ve:
        return err(ve)
    try:
        from stock_analysis.bonds import fetch_bond_kline
        df = fetch_bond_kline(code, "15")
    except Exception as e:
        return err(str(e)[:120], 500)
    return opening.analyze_history(df)


@bp.post("/api/scan")
def scan():
    if not engine.start_scan_async():
        return {"started": False, "msg": "扫描进行中"}
    return {"started": True}


@bp.get("/api/scan/interval")
def scan_interval_get():
    """当前自动扫描周期与可选白名单（前端下拉的唯一数据源）。"""
    return {"ok": True, "interval": engine.scan_interval,
            "choices": list(alerts_mod.SCAN_INTERVAL_CHOICES)}


@bp.post("/api/scan/interval")
def scan_interval_set(body: dict = Body(default={})):
    """切换自动扫描周期（5/10/20/30/60 秒，落库持久化，重启后保持）。"""
    try:
        seconds = engine.set_scan_interval(int(body.get("interval", 0)))
        return {"ok": True, "interval": seconds, "msg": f"扫描周期已设为 {seconds} 秒"}
    except (ValueError, TypeError) as exc:
        return err(f"扫描周期设置失败：{exc}")


@bp.get("/api/alerts/retention")
def alerts_retention_get():
    """需求2可配置化：预警保留时长（小时）与可选档位。"""
    return {"ok": True, "hours": alerts_mod.get_alert_retention_hours(),
            "choices": list(alerts_mod.ALERT_RETENTION_CHOICES)}


@bp.post("/api/alerts/retention")
def alerts_retention_set(body: dict = Body(default={})):
    """设置预警保留时长并立即清理（传入进程内唯一引擎实例）。"""
    try:
        return alerts_mod.set_alert_retention_hours(int(body.get("hours", 0)),
                                                    engine=engine)
    except (ValueError, TypeError) as exc:
        return err(f"预警保留时长设置失败：{exc}")


@bp.get("/api/selfopt/report")
def selfopt_report():
    """T+0 日内策略自我优化报告：变体排名、当前自选变体。"""
    try:
        return selfopt.status()
    except Exception:
        log.exception("读取自我优化报告失败")
        return err("读取自我优化报告失败", 500)


@bp.get("/api/macro/state")
def macro_state():
    """当前宏观状态：趋势分/波动分位与建议仓位/微观约束。"""
    try:
        snap = macro.macro_snapshot()
        if snap.get("error"):
            log.warning("宏观状态不可用：%s", snap.get("error"))
            return {"macro": snap, "advice": None}
        return {"macro": snap, "advice": macro.micro_advice(snap)}
    except Exception:
        log.exception("宏观状态接口失败")
        return err("宏观状态计算失败，详情见服务端日志", 500)


@bp.post("/api/macro/select")
def macro_select(body: dict = Body(default={})):
    top_n = int(body.get("top_n", 10))
    profile = str(body.get("profile", "adaptive")).strip().lower()
    """多模式选券：只生成研究候选池，不代表买入信号或自动下单。"""
    try:
        top_n = max(1, min(top_n, 50))
        out = macro.select_bonds(top_n=top_n, profile=profile)
        if out.get("error"):
            return err(out.get("error"))
        # 记录点时选券快照；盘中与收盘后分别留档，首次观测不被后续刷新覆盖。
        now = datetime.now()
        phase = "post_close" if now.hour * 100 + now.minute >= 1500 else "intraday"
        try:
            source_age = store.snapshot_age("bond_comparison")
            if source_age is None or source_age > 36 * 3600:
                out["history_snapshot"] = {
                    "persisted": False,
                    "note": "比价表历史沉淀不存在或超过36小时，本次结果不写入历史，避免陈旧行情污染回放",
                }
            else:
                saved = store.save_selection_snapshot(
                    snapshot_date=now.strftime("%Y-%m-%d"), profile=profile,
                    capture_phase=phase, captured_at=now.isoformat(timespec="seconds"),
                    source_as_of=out.get("as_of"), macro=out.get("macro") or {},
                    weights=out.get("weights") or {}, rows=out.get("rows") or [],
                )
                out["history_snapshot"] = {
                    "persisted": True, "new": saved, "date": now.strftime("%Y-%m-%d"),
                    "phase": phase,
                    "note": (("收盘后首次观测快照" if phase == "post_close"
                              else "盘中首次观测快照；不等同于收盘选券结果")
                             if saved else "该日期与模式的首次快照已存在，本次刷新不会覆盖历史记录"),
                }
        except Exception:
            log.exception("选券结果已生成，但历史快照保存失败")
            out["history_snapshot"] = {"persisted": False, "note": "历史快照保存失败"}
        return out
    except ValueError as exc:
        return err(f"参数不合法：{exc}")
    except Exception:
        log.exception("宏观选券失败")
        return err("宏观选券失败，详情见服务端日志", 500)


@bp.get("/api/macro/select/history")
def macro_select_history(
    start_date: str | None = Query(default=None),
    end_date: str | None = Query(default=None),
    profile: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
):
    """读取历史选券快照；仅返回已持久化记录，不回算或伪造历史行情。"""
    try:
        if start_date and end_date and start_date > end_date:
            return err("开始日期不能晚于结束日期")
        if profile:
            profile = profile.strip().lower()
            if profile not in ("adaptive", "value", "defensive", "momentum"):
                return err("选券模式仅支持 adaptive/value/defensive/momentum")
        rows = store.list_selection_snapshots(
            start_date=start_date, end_date=end_date, profile=profile, limit=limit)
        return {"count": len(rows), "items": rows,
                "note": "历史快照只代表当时实际保存的观测结果；缺少快照的日期不会用当前行情补造。"}
    except Exception:
        log.exception("读取历史选券快照失败")
        return err("读取历史选券快照失败，详情见服务端日志", 500)


@bp.get("/api/bond_risk")
def bond_risk(code: str = Query(...)):
    """单只转债风险画像：使用行情快照与每日条款档案，输出透明因子及数据缺口。"""
    code = str(code).strip()
    e = code_error(code)
    if e:
        return err(e)
    try:
        comp = fetch_comparison()
        comp = comp[comp["code"].astype(str).str.zfill(6) == code]
        if comp.empty:
            return err("未找到该转债的行情数据", 404)
        row = comp.iloc[0]
        snapshot = {
            "price": _num(row.get("price")),
            "premium": _num(row.get("premium")),
            "stock_price": _num(row.get("stock_price")),
            "amount": _num(row.get("amount")),
        }
        try:
            term = terms.terms_map().get(code, {})
            # 到期日、回售条款等扩展字段从静态档案快照补齐。
            if not term:
                term = {}
            with store.connect() as conn:
                cols = {r[1] for r in conn.execute("PRAGMA table_info(bond_terms)").fetchall()}
                wanted = ["expire_date", "redeem_trig_price", "updated_at", "rating",
                          "pure_bond_value", "floor_premium"]
                if cols and all(k in cols for k in wanted):
                    record = conn.execute(
                        "SELECT expire_date,redeem_trig_price,updated_at,rating,pure_bond_value,floor_premium "
                        "FROM bond_terms WHERE code=?", (code,)).fetchone()
                    if record:
                        term.update(dict(zip(wanted, record)))
        except Exception:
            term = {}
        result = analyze_bond_risk(snapshot, term)
        from stock_analysis.bond_lifecycle import load_bond_lifecycle
        lifecycle = load_bond_lifecycle(code)
        return {"ok": True, "code": code, "snapshot": snapshot,
                "risk": result, "lifecycle": lifecycle}
    except Exception:
        log.exception("可转债风险分析失败 code=%s", code)
        return err("风险分析暂不可用，请检查行情与条款数据；详情见服务端日志", 503)



@bp.get("/api/behavior/research/status")
def behavior_research_status():
    """个券波动画像与自主规律发现覆盖状态；只统计本地已有数据。"""
    try:
        return behavior_research.research_status()
    except Exception:
        log.exception("读取波动规律研究状态失败")
        return err("读取波动规律研究状态失败，详情见服务端日志", 500)


@bp.get("/api/behavior/intraday-patterns")
def behavior_intraday_patterns(days: int = Query(default=5, ge=1, le=10),
                               gap_pct: float | None = Query(default=None, ge=0, le=10),
                               move_pct: float | None = Query(default=None, ge=0, le=20),
                               refresh: int = Query(default=0, ge=0, le=1)):
    """需求1+2：全市场盘中形态统计（高开低走/低开高走/早盘尾盘拉升跳水，近N日次数）。

    参数: days 统计交易日数；gap_pct/move_pct 百分比门槛（可选覆盖默认 0.3%/1.5%）；
          refresh=1 跳过 60 秒缓存强制重算。
    """
    try:
        from stock_analysis import intraday_pattern
        gap = gap_pct / 100.0 if gap_pct is not None else None
        move = move_pct / 100.0 if move_pct is not None else None
        return intraday_pattern.scan(days=days, gap_th=gap, move_th=move,
                                     use_cache=not refresh)
    except Exception:
        log.exception("盘中形态统计失败")
        return err("盘中形态统计失败，详情见服务端日志", 500)


@bp.get("/api/behavior/intraday-patterns/{code}")
def behavior_intraday_pattern_detail(code: str, days: int = Query(default=5, ge=1, le=10)):
    """单券盘中形态逐日明细（下钻用）。"""
    try:
        ve = code_error(code)
        if ve:
            return err(ve)
        from stock_analysis import intraday_pattern
        return intraday_pattern.bond_detail(code, days=days)
    except Exception:
        log.exception("读取单券盘中形态明细失败")
        return err("读取单券盘中形态明细失败，详情见服务端日志", 500)


@bp.post("/api/behavior/research/start")
def behavior_research_start(body: dict = Body(default={})):
    """启动后台全市场个券画像和候选规律扫描。"""
    try:
        batch_size = int(body.get("batch_size", 100))
        if not 10 <= batch_size <= 200:
            return err("batch_size需在10~200之间")
        return behavior_research.start_universe_scan(batch_size=batch_size)
    except ValueError as exc:
        return err(f"扫描参数不合法：{exc}")
    except Exception:
        log.exception("启动全市场波动规律扫描失败")
        return err("启动全市场扫描失败，详情见服务端日志", 500)


@bp.post("/api/behavior/research/validate")
def behavior_research_validate(body: dict = Body(default={})):
    """对单券候选规律执行带成本假设的时间外验证；通过后仍需跨券复现。"""
    try:
        code = str(body.get("code", "")).strip()
        e = code_error(code)
        if e:
            return err(e)
        pattern_key = str(body.get("pattern_key", "")).strip()
        cost_bps = float(body.get("round_trip_cost_bps", 30))
        if not 0 <= cost_bps <= 500:
            return err("往返成本假设需在0~500 bps之间")
        return behavior_research.validate_bond_candidate(code, pattern_key, cost_bps)
    except ValueError as exc:
        return err(f"规律验证参数不合法：{exc}")
    except Exception:
        log.exception("候选规律样本外验证失败")
        return err("候选规律验证失败，详情见服务端日志", 500)


@bp.get("/api/behavior/research/candidates")
def behavior_research_candidates(limit: int = Query(default=100, ge=1, le=500)):
    """最近发现的个券候选规律列表。"""
    try:
        return {"items": behavior_research.list_research_candidates(limit=limit)}
    except Exception:
        log.exception("读取候选规律列表失败")
        return err("读取候选规律列表失败，详情见服务端日志", 500)


@bp.post("/api/behavior/research/scan")
def behavior_research_scan(body: dict = Body(default={})):
    """按分页扫描本地已沉淀的全市场转债5分钟数据，不触发外部行情抓取。"""
    try:
        limit = int(body.get("limit", 100))
        offset = int(body.get("offset", 0))
        if not 1 <= limit <= 300 or offset < 0:
            return err("limit需在1~300之间，offset不能为负数")
        return behavior_research.scan_bond_universe(limit=limit, offset=offset)
    except ValueError as exc:
        return err(f"扫描参数不合法：{exc}")
    except Exception:
        log.exception("扫描可转债波动规律失败")
        return err("扫描可转债波动规律失败，详情见服务端日志", 500)


@bp.get("/api/behavior/research/bond/{code}")
def behavior_research_bond(code: str):
    """读取单只转债最近画像和自动发现的候选规律。"""
    code = str(code).strip()
    e = code_error(code)
    if e:
        return err(e)
    try:
        return behavior_research.get_bond_behavior(code)
    except Exception:
        log.exception("读取单券波动画像失败：%s", code)
        return err("读取单券波动画像失败，详情见服务端日志", 500)
