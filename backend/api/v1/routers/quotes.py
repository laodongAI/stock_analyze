# -*- coding: utf-8 -*-
"""行情/预警/条款/宏观路由（自 Flask app.py 平移，函数体忠实保移）。

涉及端点：
  GET  /api/overview /api/bonds /api/t0/status /api/terms
  GET  /api/quad /api/quad_tail /api/bond/{code} /api/opening
  POST /api/scan  GET/POST /api/scan/interval
  GET  /api/selfopt/report /api/macro/state
  POST /api/macro/select
"""
from datetime import datetime, timedelta
import math

import pandas as pd
from fastapi import APIRouter, Body, Query

from api.v1.helpers import (chart_pool, chart_payload, chart_tail, code_error,
                       index_states, sig_params, QUAD_MAX_BARS, QUAD_PERIODS)
from api.responses import err
from application.services.bond_detail_query import BondDetailNotFoundError
from app.worker_supervisor import engine
from app.dependencies import (
    get_alert_history_query_service, get_v1_bond_terms_repository,
    get_v1_bond_universe_query_service, get_quote_response_cache_service,
    get_bond_profile_query_service, get_backtest_universe_query_service,
    get_selection_snapshot_history_service, get_v1_store_status,
    get_quad_quote_service, get_quad_tail_query_service, get_sub_chart_query_service, get_bond_sr_query_service,
    get_bond_detail_query_service, get_intraday_query,
)
from stock_analysis import alerts as alerts_mod
from stock_analysis import behavior_research
from stock_analysis import macro, opening, selfopt, t0, terms
from stock_analysis.bond_risk import analyze_bond_risk
# 注：fetch_bond_kline/fetch_stock_spot 由使用它们的函数内部延迟导入
# （quad/quad_tail/bond_detail 三处），模块级不重复引入，避免 F401/F811
from stock_analysis.bonds import (diagnose_eastmoney_list_sources, diagnose_eastmoney_ulist_fields, fetch_bond_spot,
                                  fetch_comparison, fetch_indices_spot, velocity_pct)
from stock_analysis.log import get_logger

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
    return {"trading": get_quote_response_cache_service().is_trading_time(), "indices": indices,
            "alerts": engine.list_alerts(), "last_scan": engine.last_scan,
            "scanning": engine.scanning, "error": engine.error,
            "scan_interval": engine.scan_interval, "store": get_v1_store_status()}


@bp.get("/api/market/emotion")
def market_emotion():
    """全市场涨跌统计：基于完整 bond_spot 样本，不受前端分页影响。

    as_of 仅是按缓存年龄推算的时间估计，不冒充行情源逐条时间戳；
    同时返回样本覆盖率与缓存年龄，调用方必须据此判断数据质量。
    """
    try:
        df = fetch_bond_spot().copy()
        total = int(len(df))
        changes = pd.to_numeric(df.get("changepercent", pd.Series(dtype="float64")), errors="coerce")
        valid = changes.dropna()
        age = get_quote_response_cache_service().age("bond_spot")
        freshness = _freshness(age)
        valid_count = int(valid.size)
        coverage = (valid_count / total) if total else 0.0
        return {
            "source": "bond_spot_cache",
            "snapshot_as_of_estimate": freshness["as_of"],
            "cache_age_seconds": freshness["stale_seconds"],
            "sample_count": total,
            "valid_change_count": valid_count,
            "missing_change_count": max(0, total - valid_count),
            "coverage_ratio": round(coverage, 6),
            "up_count": int((valid > 0).sum()),
            "down_count": int((valid < 0).sum()),
            "flat_count": int((valid == 0).sum()),
            "mean_change_pct": round(float(valid.mean()), 4) if valid_count else None,
            "median_change_pct": round(float(valid.median()), 4) if valid_count else None,
            "quality_status": "unknown" if age is None or total == 0 else ("complete" if valid_count == total else "partial"),
            "quality_note": "统计覆盖完整 bond_spot 样本；时间为缓存年龄推算值，非逐标的原始行情时间。",
        }
    except Exception:
        log.exception("读取全市场情绪统计失败")
        return err("全市场统计暂不可用，详情见服务端日志", 502)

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
        uni = get_v1_bond_universe_query_service().load()
        hit = uni[uni["code"].str.contains(q, na=False) | uni["name"].str.contains(q, na=False)]
        comp = get_quote_response_cache_service().get("bond_comparison")
        if comp is not None:
            comp = comp.copy()
            comp["code"] = comp["code"].astype(str).str.zfill(6)
            comp = comp[~comp["code"].duplicated()].set_index("code")
        comp_fresh = _freshness(get_quote_response_cache_service().age("bond_comparison"))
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
    spot_fresh = _freshness(get_quote_response_cache_service().age("bond_spot"))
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
        ind_map = get_bond_profile_query_service().industry_map()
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
        return {"ok": True, **get_backtest_universe_query_service().search_profiles(q, status, page, page_size)}
    except ValueError as exc:
        return err(str(exc))
    except Exception:
        log.exception("回测标的档案检索失败")
        return err("回测标的档案检索失败，详情见服务端日志", 500)



@bp.get("/api/backtest/universe/codes")
def backtest_universe_codes(status: str = Query(default="active")):
    """返回完整档案代码列表，用于全选当前筛选池；不触发行情请求。"""
    try:
        return {"ok": True, **get_backtest_universe_query_service().list_codes(status)}
    except ValueError as exc:
        return err(str(exc))
    except Exception:
        log.exception("读取回测标的池代码失败")
        return err("读取回测标的池代码失败，详情见服务端日志", 500)




@bp.post("/api/backtest/universe/pools/dynamic")
def backtest_dynamic_universe_pool_save(body: dict = Body(default={})):
    try:
        pool = get_backtest_universe_query_service().save_dynamic_pool(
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
            snapshot_date = get_backtest_universe_query_service().last_trading_day().isoformat()
        result = get_backtest_universe_query_service().evaluate_dynamic_pool(pool_id, snapshot_date, persist=False)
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
        return {"ok": True, "pools": get_backtest_universe_query_service().list_pools()}
    except Exception:
        log.exception("读取已保存回测标的池失败")
        return err("读取已保存回测标的池失败", 500)


@bp.post("/api/backtest/universe/pools")
def backtest_universe_pool_save(body: dict = Body(default={})):
    try:
        result = get_backtest_universe_query_service().save_pool(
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
        result = get_backtest_universe_query_service().get_pool(pool_id, as_of_date or None)
        if result is None:
            return err("标的池不存在", 404)
        return {"ok": True, "pool": result}
    except ValueError as exc:
        return err(str(exc))


@bp.post("/api/backtest/universe/pools/{pool_id}/delete")
def backtest_universe_pool_delete(pool_id: str):
    if not get_backtest_universe_query_service().delete_pool(pool_id):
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
    # 移除自选时同步清理分组成员，避免日后重新加回时意外恢复旧分组。
    raw_groups = trading.config_get("fav_bond_groups", {})
    if isinstance(raw_groups, dict):
        allowed = set(clean)
        clean_groups = {
            str(name).strip()[:24]: [
                str(code).strip().zfill(6) for code in codes
                if str(code).strip() and str(code).strip().zfill(6) in allowed
            ]
            for name, codes in raw_groups.items()
            if str(name).strip() and isinstance(codes, list)
        }
        trading.config_set("fav_bond_groups", clean_groups)
    return {"ok": True, "codes": clean}



@bp.get("/api/favorites/groups")
def favorites_groups_get():
    """读取自选分组（服务端持久化）；返回 group_name -> bond_codes。"""
    from stock_analysis import trading
    try:
        raw_groups = trading.config_get("fav_bond_groups", {})
        favorites = trading.config_get("fav_bonds", [])
    except Exception:
        raw_groups, favorites = {}, []
    allowed = {str(code).strip().zfill(6) for code in (favorites or []) if str(code).strip()}
    groups = {}
    if isinstance(raw_groups, dict):
        for raw_name, raw_codes in raw_groups.items():
            name = str(raw_name).strip()[:24]
            if not name or not isinstance(raw_codes, list):
                continue
            codes = list(dict.fromkeys(
                str(code).strip().zfill(6) for code in raw_codes
                if str(code).strip() and str(code).strip().zfill(6) in allowed
            ))
            groups[name] = codes
    return {"ok": True, "groups": groups}


@bp.put("/api/favorites/groups")
def favorites_groups_set(body: dict = Body(default={})):
    """整表保存自选分组；分组成员必须仍在自选清单中。"""
    raw_groups = body.get("groups")
    if not isinstance(raw_groups, dict):
        return err("groups 必须是对象")
    if len(raw_groups) > 20:
        return err("自选分组最多 20 个")
    from stock_analysis import trading
    favorites = trading.config_get("fav_bonds", [])
    allowed = {str(code).strip().zfill(6) for code in (favorites or []) if str(code).strip()}
    groups = {}
    assigned_codes = set()
    for raw_name, raw_codes in raw_groups.items():
        name = str(raw_name).strip()[:24]
        if not name:
            return err("分组名称不能为空")
        if not isinstance(raw_codes, list):
            return err(f"分组 {name} 的 codes 必须是数组")
        clean = []
        for raw_code in raw_codes:
            code = str(raw_code).strip().zfill(6)
            if code_error(code):
                return err(f"分组 {name} 包含无效代码")
            if code in allowed and code not in clean and code not in assigned_codes:
                clean.append(code)
                assigned_codes.add(code)
        groups[name] = clean
    trading.config_set("fav_bond_groups", groups)
    return {"ok": True, "groups": groups}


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
    """预警历史查询；SQL 与 recent_alert 表结构由 Application/Repository 管理。"""
    if code and not code.isdigit():
        return err("代码必须为 6 位数字")
    try:
        return get_alert_history_query_service().execute(code=code, limit=limit)
    except Exception as exc:
        # 保留历史契约：预警历史读取失败时返回空列表，不影响图表主体。
        log.debug("读取预警历史失败（可能表尚未创建）：%s", exc)
        return {"ok": True, "items": []}


# quad 响应缓存 SWR 软限（秒，2026-11-17 点击切换提速）：盘中缓存过期但低于软限
# 时先回旧数据 + 后台重建（下次点击即新），超过软限才同步重建。前端 10 秒增量
# （quad_tail）会在落地后立刻校新末根与现价，用户不会看到明显旧数据。
QUAD_SWR_STALE_SEC = 120.0
# SWR 后台重建的单飞集合（同 key 只允许一个重建线程，防连点堆积）


@bp.get("/api/quad")
def quad(code: str = "", period: str = "15"):
    """四图联动：使用 Application 缓存策略执行 fresh/SWR/cold 三态查询。"""
    ve = code_error(code)
    if ve:
        return err(ve)
    if period not in QUAD_PERIODS:
        return err(f"不支持的周期 {period}")
    cache_key = f"quad_resp_{code}_{period}"
    return get_quote_response_cache_service().get_or_build_stale_while_revalidate(
        cache_key, lambda: get_quad_quote_service().build(code, period),
        fresh_ttl_seconds=10, stale_limit_seconds=QUAD_SWR_STALE_SEC,
    )


@bp.get("/api/quad_tail")
def quad_tail(code: str = "", period: str = "15"):
    """四图增量刷新：只返回每图最后一根K线与现价，不回传全量历史。"""
    ve = code_error(code)
    if ve:
        return err(ve)
    if period not in QUAD_PERIODS:
        return err(f"不支持的周期 {period}")
    try:
        return get_quad_tail_query_service().query(code, period)
    except Exception:
        log.exception("四图增量行情查询失败 code=%s period=%s", code, period)
        return err("四图增量行情查询失败，详情见服务端日志", 500)


@bp.get("/api/sub_chart")
def sub_chart(kind: str = "stock", code: str = "", period: str = "15"):
    """小图独立周期数据（正股/上证/创业板）。"""
    try:
        return get_sub_chart_query_service().query(kind, code, period)
    except ValueError as exc:
        return err(str(exc))


@bp.get("/api/bond_sr")
def bond_sr(code: str = "", period: str = "15"):
    """支撑阻力专用轻量接口：只返回 OHLC。"""
    ve = code_error(code)
    if ve:
        return err(ve)
    try:
        return get_bond_sr_query_service().query(code, period)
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
    try:
        return get_bond_detail_query_service().query(code, period)
    except BondDetailNotFoundError as exc:
        return err(str(exc), 404)
    except Exception:
        log.exception("转债详情K线查询失败 code=%s period=%s", code, period)
        return err("转债详情K线查询失败，详情见服务端日志", 500)

@bp.get("/api/bond/{code}/profile-history")
def bond_profile_history(code: str, as_of_date: str = Query(default="")):
    """档案实际观测版本与历史时点查询；无证据时不回退当前值。"""
    ve = code_error(code)
    if ve:
        return err(ve)
    try:
        if as_of_date:
            return {"ok": True, "profile": get_bond_profile_query_service().as_of(code, as_of_date)}
        return {"ok": True, "history": get_bond_profile_query_service().history(code)}
    except ValueError as exc:
        return err(str(exc))


@bp.get("/api/bond/{code}/events")
def bond_profile_events(code: str, as_of_date: str = Query(default="")):
    """强赎/赎回公告历史；只返回指定日期前已观测到的版本。"""
    ve = code_error(code)
    if ve:
        return err(ve)
    try:
        if not as_of_date:
            return err("请提供 as_of_date（YYYY-MM-DD）")
        return {"ok": True, "events": get_bond_profile_query_service().events_as_of(code, as_of_date)}
    except ValueError as exc:
        return err(str(exc))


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
            source_age = get_quote_response_cache_service().snapshot_age("bond_comparison")
            if source_age is None or source_age > 36 * 3600:
                out["history_snapshot"] = {
                    "persisted": False,
                    "note": "比价表历史沉淀不存在或超过36小时，本次结果不写入历史，避免陈旧行情污染回放",
                }
            else:
                saved = get_selection_snapshot_history_service().save(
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


@bp.post("/api/macro/select/macd")
def macro_select_macd(body: dict = Body(default={})):
    """在当前研究候选池内查询指定分钟周期的 DIF > DEA > 0；只用已完成 Bar。"""
    period = str(body.get("period", "15")).strip()
    codes = body.get("codes")
    if period not in {"5", "15", "30", "60"}:
        return err("MACD 查询周期仅支持 5/15/30/60 分钟")
    if not isinstance(codes, list) or not codes or len(codes) > 50:
        return err("codes 必须是 1 至 50 个候选转债代码")
    normalized = []
    seen = set()
    for raw in codes:
        code = str(raw or "").strip()
        if code_error(code):
            return err(f"无效转债代码：{code or '空'}")
        if code not in seen:
            normalized.append(code)
            seen.add(code)

    query = get_intraday_query()
    items = []
    for code in normalized:
        try:
            # 与风控师分钟图使用同一 Intraday Reader；forming bar 不进入 bars。
            snapshot = query("bond", code, period)
            bars = snapshot.get("bars") or []
            bar = bars[-1] if bars else None
            dif = bar.get("dif") if bar else None
            dea = bar.get("dea") if bar else None
            valid = (
                isinstance(dif, (int, float)) and math.isfinite(float(dif))
                and isinstance(dea, (int, float)) and math.isfinite(float(dea))
            )
            gap = snapshot.get("gap")
            eligible = bool(valid and not gap and float(dif) > float(dea) > 0)
            if not valid:
                reason = "完整 Bar 或 MACD 预热数据不足"
                status = "unavailable"
            elif gap:
                reason = "历史分钟线存在缺口，暂不纳入符合条件名单"
                status = "degraded"
            elif eligible:
                reason = "已完成 Bar 满足 DIF > DEA > 0"
                status = "ready"
            else:
                reason = "最新已完成 Bar 不满足 DIF > DEA > 0"
                status = "ready"
            items.append({
                "code": code, "period": period, "status": status,
                "eligible": eligible, "dif": float(dif) if valid else None,
                "dea": float(dea) if valid else None,
                "bar_time": bar.get("time") if bar else None,
                "as_of": snapshot.get("as_of"),
                "pending": snapshot.get("pending"),
                "gap": gap, "basis": "closed_bar", "reason": reason,
            })
        except (ValueError, TypeError):
            items.append({
                "code": code, "period": period, "status": "unavailable",
                "eligible": False, "dif": None, "dea": None,
                "bar_time": None, "as_of": None, "pending": None,
                "gap": None, "basis": "closed_bar",
                "reason": "无可用完整分钟线或指标计算失败",
            })
        except Exception:
            log.exception("候选转债 MACD 查询失败：%s %sm", code, period)
            items.append({
                "code": code, "period": period, "status": "unavailable",
                "eligible": False, "dif": None, "dea": None,
                "bar_time": None, "as_of": None, "pending": None,
                "gap": None, "basis": "closed_bar",
                "reason": "行情查询失败，请查看服务端日志",
            })
    return {
        "ok": True, "period": period, "basis": "closed_bar",
        "matched_count": sum(1 for item in items if item["eligible"]),
        "items": items,
    }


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
        rows = get_selection_snapshot_history_service().list(
            start_date=start_date, end_date=end_date, profile=profile, limit=limit)
        return {"count": len(rows), "items": rows,
                "note": "历史快照只代表当时实际保存的观测结果；缺少快照的日期不会用当前行情补造。"}
    except Exception:
        log.exception("读取历史选券快照失败")
        return err("读取历史选券快照失败，详情见服务端日志", 500)



@bp.get("/api/alerts/history/{alert_id}/snapshot")
def alert_history_snapshot(alert_id: int):
    """读取预警推送时保存的行情上下文；旧记录无快照时明确返回 404。"""
    try:
        result = get_alert_history_query_service().get_snapshot(alert_id=alert_id)
        return {"ok": True, **result} if result else err("该历史预警没有可用的点时快照", 404)
    except Exception:
        log.exception("读取预警点时快照失败 alert_id=%s", alert_id)
        return err("读取预警点时快照失败，详情见服务端日志", 500)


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
            term.update(get_v1_bond_terms_repository().get_risk_fields(code))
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
