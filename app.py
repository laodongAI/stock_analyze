"""可转债预警系统 Web 服务。启动：python app.py  ->  http://127.0.0.1:8000"""
import os
import re
import secrets as _secrets
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta

import pandas as pd
from flask import Flask, jsonify, request, send_from_directory

from stock_analysis.alerts import AlertEngine
from stock_analysis.backtest import run_backtest, run_daytrade_backtest
from stock_analysis import cache as _cache
from stock_analysis import (docstore, em_client, macro, opening, ops, selfopt,
                            singleton, store, strategy_lab, t0, terms)
from stock_analysis.log import get_logger, setup_logging
from stock_analysis.bonds import (bond_stock_mapping, fetch_bond_daily,
                                  fetch_bond_kline, fetch_bond_minute,
                                  fetch_bond_spot, fetch_comparison,
                                  fetch_index_daily, fetch_index_kline,
                                  fetch_index_minute, fetch_indices_spot,
                                  fetch_sector_daily, fetch_stock_industry,
                                  fetch_stock_spot, match_sector,
                                  velocity_pct)
from stock_analysis.config import (BOND_COST, BOND_DAILY_PARAMS,
                                   BOND_MINUTE_PARAMS)
from stock_analysis.data import fetch_stock_kline
from stock_analysis.store import is_trading_time
from stock_analysis.indicators import kdj, macd
from stock_analysis.portfolio import run_portfolio
from stock_analysis.signals import build_signals, market_filter
from stock_analysis.trading import manager as trade_manager
from stock_analysis.trading_api import bp as trade_bp
from stock_analysis.ops_api import bp as ops_bp
from stock_analysis.em_api import bp as em_bp
from stock_analysis.client_api import bp as client_bp

# 日志在 start_background_services() 里初始化（审计 C14：import 期不做任何初始化，
# 保证 `import app` 只创建 Flask 对象，不写文件、不起线程）
STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
app = Flask(__name__, static_folder=STATIC, static_url_path="/static")

# 共享图表抓取线程池（审计 B16）：每个请求新建线程池会新建线程 + 重建 SQLite 线程内
# 连接 + 重跑建表 DDL。池常驻、线程复用；daemon=True 随进程退出，不留悬挂线程
_chart_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="chart")
app.register_blueprint(trade_bp)
app.register_blueprint(ops_bp)
# 东方财富持仓同步（截图 + OCR，只读）
app.register_blueprint(em_bp)
# 全局客户端中心：交易下单与持仓同步共用的客户端状态/登录入口
app.register_blueprint(client_bp)
engine = AlertEngine()

# 启动日志器
log = get_logger("app")

BARS_PER_YEAR_MIN = {"1": 240 * 252, "5": 48 * 252, "15": 16 * 252,
                     "30": 8 * 252, "60": 4 * 252, "weekly": 52}
# 四图支持的K线周期
QUAD_PERIODS = {"1", "5", "15", "30", "60", "daily", "weekly"}
# 四图返回的K线上限（按周期）：指标在全量数据上算好后只裁剪展示，兼顾准确性与响应体积
# 1分钟=当天（A股240根/日，留20根余量；用户要求 1 分钟周期只看当日盘面）
QUAD_MAX_BARS = {"1": 260, "5": 900, "15": 800, "30": 800, "60": 800,
                 "daily": 900, "weekly": 800}

# ---------------- 本机鉴权 ----------------
# 交易/运维/持仓等敏感接口需携带入口页种下的随机cookie：
#   - 未经过页面的直接调用（同机脚本/进程裸 POST /api/em/login 等）一律 401；
#   - cookie 为 HttpOnly + SameSite=Lax，跨站页面无法携带（CSRF 防护）；
#   - token 每次启动随机轮换，重启后刷新页面即可重新获取。
_AUTH_COOKIE = "sa_auth"
_auth_token = _secrets.token_urlsafe(32)
_SENSITIVE_PREFIXES = ("/api/em/", "/api/trade/", "/api/ops/", "/api/client/")


@app.before_request
def _guard_sensitive():
    if request.path.startswith(_SENSITIVE_PREFIXES):
        if request.cookies.get(_AUTH_COOKIE) != _auth_token:
            log.warning("拒绝未授权访问 %s %s（无入口cookie）", request.method, request.path)
            return jsonify({"error": "未授权访问：请从系统页面操作，并刷新页面后重试"}), 401


def _sig_params(period: str):
    """信号参数按周期选择：日/周线用日线参数，分钟线用分钟参数。"""
    return BOND_DAILY_PARAMS if period in ("daily", "weekly") else BOND_MINUTE_PARAMS


# 证券代码白名单：6 位数字。代码会进入缓存文件名与 akshare 查询，必须先校验再使用
_CODE_RE = re.compile(r"^\d{6}$")


def _code_error(code: str) -> str | None:
    """校验证券代码，返回面向用户的错误文案；合法返回 None。"""
    if not code:
        return "缺少证券代码"
    if not _CODE_RE.match(code):
        return "证券代码必须是6位数字"
    return None


@app.route("/")
def home():
    resp = send_from_directory(STATIC, "index.html")
    resp.set_cookie(_AUTH_COOKIE, _auth_token, httponly=True, samesite="Lax",
                    max_age=7 * 86400)
    return resp


@app.route("/api/overview")
def overview():
    try:
        indices = fetch_indices_spot()
    except Exception:
        indices = []
    states = _index_states()
    for idx in indices:
        idx["macd_ok"] = states.get("sh_ok" if idx["code"] == "000001" else "cyb_ok")
    return jsonify({"trading": is_trading_time(), "indices": indices,
                    "alerts": engine.list_alerts(), "last_scan": engine.last_scan,
                    "scanning": engine.scanning, "error": engine.error,
                    "store": store.status()})


@app.route("/api/bonds")
def bonds_list():
    """转债列表（审计 A1.2）：去掉硬截断，支持分页/排序。

    不带 page 参数时返回完整数组（向后兼容旧前端）；带 page 时返回
    {"rows", "total", "page", "page_size"} 对象。sort 可选
    price/chg_pct/amount/premium/convert_value，order 默认 desc。
    """
    def _num(v):
        """数值清洗：NaN/None → None（Python json 会把 NaN 写成非法字面量，浏览器端
        response.json() 直接抛错、整页数据静默消失——2026-11-10 实测事故）。"""
        try:
            f = float(v)
            return None if f != f else f
        except (TypeError, ValueError):
            return None

    q = request.args.get("q", "").strip()
    page = request.args.get("page", type=int)
    page_size = request.args.get("page_size", type=int) or 50
    sort_key = request.args.get("sort", "").strip()
    order = request.args.get("order", "desc").strip().lower()
    if page is not None and page < 1:
        return jsonify({"error": "page 从 1 开始"}), 400

    def _apply_page(rows):
        """排序 + 分页；返回 (切片, total)。排序键走白名单（防任意 key 注入）。"""
        allowed = {"price", "chg_pct", "amount", "premium", "convert_value",
                   "stock_chg", "double_low"}
        key = sort_key if sort_key in allowed else ("amount" if sort_key else None)
        if key:
            # 注意不能在闭包里给 sort_key 赋值（会变局部变量，B023 同类陷阱）
            rows.sort(key=lambda r: (r.get(key) is None, r.get(key) or 0),
                      reverse=(order != "asc"))
        total = len(rows)
        if page is None:
            return rows, total
        start = (page - 1) * page_size
        return rows[start:start + page_size], total

    def _freshness(age):
        """把缓存年龄换算成数据新鲜度字段（审计 B9）。

        参数:
            age: store.ttl_age 返回的秒数；None 表示本轮没有内存缓存记录。
        返回:
            {"as_of": ISO 时间或 None, "stale_seconds": 秒数或 None}。
        """
        if age is None:
            return {"as_of": None, "stale_seconds": None}
        as_of = (datetime.now() - timedelta(seconds=float(age))).isoformat(timespec="seconds")
        return {"as_of": as_of, "stale_seconds": age}

    if q:
        # 搜索路径：本地universe毫秒级返回（代码/名称包含匹配）；
        # 价格等字段仅当比价表TTL缓存已有值时附带，绝不触发网络抓取，保证选择器即时响应
        uni = store.load_universe()
        hit = uni[uni["code"].str.contains(q, na=False) | uni["name"].str.contains(q, na=False)]
        comp = store.ttl_get("bond_comparison")
        if comp is not None:
            # 比价表本地沉淀的 code 是 int64，而条款表/前端统一用 6 位字符串：
            # 不归一会导致价格合并、评级合并全部落空（线上表现为列表只有代码没有估值）
            comp = comp.copy()
            comp["code"] = comp["code"].astype(str).str.zfill(6)
            comp = comp[~comp["code"].duplicated()].set_index("code")
        # 搜索路径的价格来自比价表缓存，新鲜度按 bond_comparison 的缓存年龄标注
        comp_fresh = _freshness(store.ttl_age("bond_comparison"))
        rows = []
        # 搜索路径不再静默截断：无 page 参数时全量返回（本地 universe 毫秒级，无网络代价）
        for _, r in hit.iterrows():
            row = {"code": str(r["code"]), "name": str(r["name"]), "price": None,
                   "chg_pct": None, "amount": None, "speed1": None, "speed5": None,
                   "premium": None, "convert_value": None, "stock_chg": None, "stock_name": None}
            if comp is not None and r["code"] in comp.index:
                c = comp.loc[r["code"]]
                for k, col in [("price", "price"), ("chg_pct", "chg_pct"),
                               ("premium", "premium"), ("convert_value", "convert_value"),
                               ("stock_chg", "stock_chg")]:
                    v = c[col]
                    row[k] = None if pd.isna(v) else _num(v)
                row["stock_name"] = None if pd.isna(c["stock_name"]) else str(c["stock_name"])
            row.update(comp_fresh)      # A2.8/B9：每行带数据新鲜度，前端可据此置灰
            rows.append(row)
        rows, total = _apply_page(rows)
        if page is None:
            return jsonify(rows)
        return jsonify({"rows": rows, "total": total, "page": page, "page_size": page_size,
                        **comp_fresh})
    df = fetch_bond_spot().copy()
    # 代码统一为 6 位字符串（与条款表主键、前端、比价表索引口径一致）
    df["code"] = df["code"].astype(str).str.zfill(6)
    # 现货快照的新鲜度（TTL=15s；非交易时段可能来自本地快照，此时为 None 表示未知）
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
        tmap = terms.terms_map()   # 条款层（评级/规模/债底/强赎）合并展示，读库不走网络
    except Exception:
        log.debug("条款表不可用（尚未同步完成），列表暂不带评级/债底")
    for _, r in df.iterrows():
        row = {"code": r["code"], "name": r["name"], "price": _num(r["trade"]),
               "chg_pct": _num(r["changepercent"]), "amount": _num(r["amount"]),
               "speed1": velocity_pct(r["code"], 1), "speed5": velocity_pct(r["code"], 5),
               "premium": None, "convert_value": None, "stock_chg": None, "stock_name": None}
        if comp is not None and r["code"] in comp.index:
            c = comp.loc[r["code"]]
            for k, col in [("premium", "premium"), ("convert_value", "convert_value"),
                           ("stock_chg", "stock_chg"), ("stock_name", "stock_name"),
                           ("stock_code", "stock_code")]:
                v = c[col]
                row[k] = (None if pd.isna(v) else (str(v) if k in ("stock_name", "stock_code")
                                                   else _num(v)))
        # 双低（A1.11）：转债价格 + 转股溢价率，低双低是经典防御选券口径
        if row["price"] is not None and row["premium"] is not None:
            row["double_low"] = round(row["price"] + row["premium"], 2)
        else:
            row["double_low"] = None
        # 临停标记（A1.13）：转债 ±20% 停 30 分钟 / ±30% 停至 14:57（沪深现行规则）
        chg = row["chg_pct"]
        if chg is not None and abs(chg) >= 29.85:
            row["halted"] = 2          # 停至 14:57
        elif chg is not None and abs(chg) >= 19.9:
            row["halted"] = 1          # 临停 30 分钟
        else:
            row["halted"] = 0
        # 正股涨停标记（A1.14）：主板 10%、创业板/科创板 20%（近似口径，ST 未区分）
        if row["stock_chg"] is not None and row.get("stock_code"):
            th = 20.0 if str(row.get("stock_code", "")).startswith(("30", "68")) else 10.0
            row["stock_limit_up"] = row["stock_chg"] >= th - 0.15
        else:
            row["stock_limit_up"] = False
        if tmap is not None and r["code"] in tmap:
            t = tmap[r["code"]]
            row["rating"] = t["rating"]
            row["issue_scale"] = t["issue_scale"]
            row["pure_bond_value"] = t["pure_bond_value"]
            # 强赎风险字段（A1.4 多维筛选「排除强赎风险」用）：公告日 + 触发价
            row["redeem_notice_date"] = t.get("redeem_notice_date")
            row["redeem_trig_price"] = t.get("redeem_trig_price")
            # 换手代理（A1.12，jsl 被反爬不可用的替代口径）：
            # 成交额 / 剩余规模面值 × 100%，清晰命名避免与真换手率混淆
            if row["amount"] is not None and t["issue_scale"]:
                row["turnover_amt_pct"] = round(
                    row["amount"] / (t["issue_scale"] * 1e8) * 100, 3)
        row.update(spot_fresh)      # B9：每行带现货快照新鲜度（as_of/stale_seconds）
        rows.append(row)
    rows, total = _apply_page(rows)
    if page is None:
        return jsonify(rows)
    return jsonify({"rows": rows, "total": total, "page": page, "page_size": page_size,
                    **spot_fresh})


@app.route("/api/t0/status")
def t0_status():
    """T+0 策略状态：最近一轮信号、量比排名、持仓集合（前端盯盘卡）。"""
    try:
        return jsonify({"ok": True, **t0.status()})
    except Exception:
        log.exception("读取 T+0 状态失败")
        return jsonify({"error": "读取 T+0 状态失败"}), 500


@app.route("/api/terms")
def bond_terms_api():
    """全市场条款快照（审计 A1.5/A1.7~A1.10/A1.15）：评级/规模/到期/转股价/
    强赎与回售触发价及条款/债底。数据由后台线程每日同步，读库毫秒级返回。"""
    try:
        rows = terms.latest_terms()
        return jsonify({"ok": True, "total": len(rows), "rows": rows})
    except Exception:
        log.exception("读取条款快照失败")
        return jsonify({"error": "读取条款快照失败，详情见服务端日志"}), 500


def _chart_payload(df: pd.DataFrame, with_marks=False, period=None, max_bars=800,
                   sig_params=None, mkt_df: pd.DataFrame | None = None) -> dict:
    """K线图数据。指标/信号先在完整序列上计算（EMA/KDJ 预热正确），
    再裁剪尾部 max_bars 根返回：信号标记下标随裁剪同步偏移，前端按可见窗口渲染。"""
    from stock_analysis.indicators import rsi as rsi_fn
    m = macd(df["close"])
    k = kdj(df)
    r = rsi_fn(df["close"], (sig_params or BOND_MINUTE_PARAMS).rsi_period)
    sig = build_signals(df, sig_params or BOND_MINUTE_PARAMS, index_min_df=mkt_df) if with_marks else None
    if len(df) > max_bars:
        df = df.iloc[-max_bars:].reset_index(drop=True)
        m = m.iloc[-max_bars:].reset_index(drop=True)
        k = k.iloc[-max_bars:].reset_index(drop=True)
        r = r.iloc[-max_bars:].reset_index(drop=True)
        if sig is not None:
            sig = sig.iloc[-max_bars:].reset_index(drop=True)
    times = df["datetime"].dt.strftime("%m-%d %H:%M").tolist() if "datetime" in df.columns \
        else df["date"].dt.strftime("%Y-%m-%d").tolist()
    payload = {"times": times,
               "ohlc": df[["open", "close", "low", "high"]].values.tolist(),
               "volume": df["volume"].tolist(),
               "macd": {c: m[c].round(4).tolist() for c in ["dif", "dea", "hist"]},
               "rsi": [None if pd.isna(v) else round(float(v), 1) for v in r.tolist()],
               "kdj_last": [round(float(k[c].iloc[-1]), 2) for c in ["k", "d", "j"]]}
    if with_marks:
        marks = []
        for i, row in sig.iterrows():
            for cond, typ, text in [("turn_up", "turn_up", "底部拐点"), ("turn_dn", "turn_dn", "高位拐点"),
                                    ("entry", "entry", "买入信号"), ("bottom", "bottom", "筑底"),
                                    ("stag_bull", "stag_bull", "滞跌背离"), ("stag_bear", "stag_bear", "滞涨预警")]:
                if row[cond]:
                    marks.append({"i": int(i), "type": typ, "text": text})
                    break
        if period == "15" and "date" in df.columns:
            marked = {mk["i"] for mk in marks}
            for _, day in df.groupby("date"):
                oc = opening.opening_cross(day.reset_index(drop=True))
                if oc and int(day.index[oc[0]]) not in marked:
                    marks.append({"i": int(day.index[oc[0]]), "type": "open_cross", "text": "开盘上穿"})
        payload["marks"] = marks
    return payload


@app.route("/api/quad")
def quad():
    """四图联动：转债 + 正股 + 上证 + 创业板，同周期同指标。数据并行抓取。"""
    code = request.args.get("code", "").strip()
    period = request.args.get("period", "15")
    err = _code_error(code)
    if err:
        return jsonify({"error": err}), 400
    if period not in QUAD_PERIODS:
        return jsonify({"error": f"不支持的周期 {period}"}), 400
    try:
        comp = fetch_comparison().set_index("code")
        c = comp.loc[code] if code in comp.index else None
    except Exception:
        c = None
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
            spot = fetch_bond_spot()
            hit = spot[spot["code"] == code]
            if len(hit):
                info["bond_price"] = float(hit["trade"].iloc[0])
                info["bond_chg"] = float(hit["changepercent"].iloc[0])
        except Exception:
            pass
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
    # 四路数据并行抓取（首次无TTL缓存时网络为主要耗时）；周期统一走 *_kline 分发
    max_bars = QUAD_MAX_BARS.get(period, 800)
    jobs = {"bond": lambda: _chart_payload(fetch_bond_kline(code, period), with_marks=True,
                                           period=period, max_bars=max_bars,
                                           sig_params=_sig_params(period),
                                           mkt_df=fetch_index_kline("000001", period)),  # 拐点信号大盘过滤
            "sh": lambda: _chart_payload(fetch_index_kline("000001", period), max_bars=max_bars),
            "cyb": lambda: _chart_payload(fetch_index_kline("399006", period), max_bars=max_bars)}
    if info["stock_code"]:
        jobs["stock"] = lambda: _chart_payload(fetch_stock_kline(info["stock_code"], period),
                                               max_bars=max_bars)
    charts, errors = {}, {}
    futs = {key: _chart_pool.submit(fn) for key, fn in jobs.items()}
    for key, fut in futs.items():
        try:
            charts[key] = fut.result()
        except Exception as e:
            errors[key] = str(e)[:120]
    return jsonify({"info": info, "period": period, "charts": charts, "errors": errors,
                    "market": _index_states(period), "trading": is_trading_time()})


def _index_states(period: str = "daily"):
    """大盘状态：日线 MACD 金叉（原有）+ 请求周期级别 MACD 动量（拐点过滤参考）。"""
    out = {}
    for code, key in [("000001", "sh_ok"), ("399006", "cyb_ok")]:
        try:
            df = fetch_index_daily(code)
            out[key] = bool(market_filter(df).iloc[-1])
        except Exception:
            out[key] = None
    try:
        from stock_analysis.signals import market_momentum as _mm
        sh15 = fetch_index_kline("000001", period if period in QUAD_PERIODS else "15")
        out["sh_mom"] = 1 if _mm(sh15).iloc[-1] > 0 else -1
    except Exception:
        out["sh_mom"] = None
    return out


def _chart_tail(df: pd.DataFrame) -> dict | None:
    """最后一根K线的增量数据（time 格式与 _chart_payload 完全一致，前端按字符串比对）。"""
    if df is None or df.empty:
        return None
    from stock_analysis.indicators import rsi as rsi_fn
    m = macd(df["close"])
    k = kdj(df)
    r = rsi_fn(df["close"])
    has_time = "datetime" in df.columns
    tcol = "datetime" if has_time else "date"
    fmt = "%m-%d %H:%M" if has_time else "%Y-%m-%d"
    return {"time": df[tcol].iloc[-1].strftime(fmt),
            "ohlc": [float(df["open"].iloc[-1]), float(df["close"].iloc[-1]),
                     float(df["low"].iloc[-1]), float(df["high"].iloc[-1])],
            "volume": float(df["volume"].iloc[-1]),
            "macd": {c: round(float(m[c].iloc[-1]), 4) for c in ["dif", "dea", "hist"]},
            "rsi": None if pd.isna(r.iloc[-1]) else round(float(r.iloc[-1]), 1),
            "kdj_last": [round(float(k[c].iloc[-1]), 2) for c in ["k", "d", "j"]]}


@app.route("/api/quad_tail")
def quad_tail():
    """四图增量刷新：只返回每图最后一根K线 + 现价，替代全量拉取（10秒轮询用）。"""
    code = request.args.get("code", "").strip()
    period = request.args.get("period", "15")
    err = _code_error(code)
    if err:
        return jsonify({"error": err}), 400
    if period not in QUAD_PERIODS:
        return jsonify({"error": f"不支持的周期 {period}"}), 400
    try:
        comp = fetch_comparison().set_index("code")
        c = comp.loc[code] if code in comp.index else None
    except Exception:
        c = None
    info = {"bond_price": None, "bond_chg": None, "stock_price": None, "stock_chg": None}
    if c is not None:
        info.update({"bond_price": None if pd.isna(c["price"]) else float(c["price"]),
                     "bond_chg": None if pd.isna(c["chg_pct"]) else float(c["chg_pct"]),
                     "stock_price": None if pd.isna(c["stock_price"]) else float(c["stock_price"]),
                     "stock_chg": None if pd.isna(c["stock_chg"]) else float(c["stock_chg"])})
    stock_code = str(c["stock_code"]) if c is not None and pd.notna(c.get("stock_code")) else None
    jobs = {"bond": lambda: _chart_tail(fetch_bond_kline(code, period)),
            "sh": lambda: _chart_tail(fetch_index_kline("000001", period)),
            "cyb": lambda: _chart_tail(fetch_index_kline("399006", period))}
    if stock_code:
        jobs["stock"] = lambda: _chart_tail(fetch_stock_kline(stock_code, period))
    tails = {}
    futs = {key: _chart_pool.submit(fn) for key, fn in jobs.items()}
    for key, fut in futs.items():
        try:
            tails[key] = fut.result()
        except Exception:
            tails[key] = None
    return jsonify({"info": info, "charts": tails, "trading": is_trading_time()})


@app.route("/api/bond/<code>")
def bond_detail(code):
    """单债详情：与四图同口径（按所选周期走累计架构），支持分钟/日/周。"""
    period = request.args.get("period", "15")
    err = _code_error(code)
    if err:
        return jsonify({"error": err}), 400
    if period not in QUAD_PERIODS:
        return jsonify({"error": f"不支持的周期 {period}"}), 400
    df = fetch_bond_kline(code, period)
    if df.empty:
        return jsonify({"error": "无K线数据"}), 404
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
    return jsonify({
        "info": info, "period": period, "times": times,
        "ohlc": df[["open", "close", "low", "high"]].values.tolist(),
        "volume": df["volume"].tolist(),
        "bond_pct": ((df["close"] / bond_base - 1) * 100).round(3).tolist(),
        "macd": {c: m[c].round(4).tolist() for c in ["dif", "dea", "hist"]},
        "kdj": {c: k[c].round(2).tolist() for c in ["k", "d", "j"]},
        "marks": marks, "stock_line": stock_line,
        "market": _index_states(period),
        "data_range": [times[0], times[-1]], "bars": len(df),
        "stale_seconds": store.ttl_age(ttl_key),
    })


@app.route("/api/opening")
def opening_stats():
    """开盘规律：15分钟逐日复盘（本地沉淀历史 + 当日实时）。"""
    code = request.args.get("code", "").strip()
    err = _code_error(code)
    if err:
        return jsonify({"error": err}), 400
    try:
        df = fetch_bond_kline(code, "15")
    except Exception as e:
        return jsonify({"error": str(e)[:120]}), 500
    return jsonify(opening.analyze_history(df))


@app.route("/api/scan", methods=["POST"])
def scan():
    if not engine.start_scan_async():
        return jsonify({"started": False, "msg": "扫描进行中"})
    return jsonify({"started": True})


@app.route("/api/backtest", methods=["POST"])
def backtest():
    try:
        req = request.get_json()
        code = str(req.get("code", "")).strip()
        err = _code_error(code)
        if err:
            return jsonify({"error": err}), 400
        period = req.get("period", "15")
        if period not in QUAD_PERIODS:
            return jsonify({"error": f"不支持的周期 {period}"}), 400
        base = BOND_DAILY_PARAMS if period in ("daily", "weekly") else BOND_MINUTE_PARAMS
        p = replace(base,
                    stop_loss=float(req.get("stop_loss", base.stop_loss)),
                    take_profit=float(req.get("take_profit", 0)),
                    vol_mult=float(req.get("vol_mult", base.vol_mult)),
                    breakout_window=int(req.get("breakout_window", base.breakout_window)))
        market_mode = req.get("market_mode", "any")
        entry_mode = req.get("entry_mode", "breakout")   # breakout=放量突破 / turn=拐点入场
        cash = float(req.get("cash", 100000))
        entry_mode = req.get("entry_mode", "breakout")   # breakout=放量突破入场 / turn=拐点入场
        if period == "daily":
            df = fetch_bond_daily(code)
            bpy = 252
            sh15 = None
        else:
            df = fetch_bond_kline(code, period)   # 与图表同口径：5分钟沉淀重采样
            bpy = BARS_PER_YEAR_MIN[period]
            sh15 = fetch_index_kline("000001", period)   # 拐点信号的大盘分钟过滤
        if len(df) < 60:
            return jsonify({"error": f"数据不足（{len(df)}根），该接口分钟历史较浅，建议用日线回测"}), 400
        sh = fetch_index_daily("000001")
        cyb = fetch_index_daily("399006")
        sig = build_signals(df, p, sh, cyb, market_mode, index_min_df=sh15)
        if entry_mode == "turn":
            sig["entry"] = sig["turn_up"].fillna(False)   # 底部拐点买入；退出沿用止损/趋势破坏/滞涨
        res = run_backtest(sig, code, p, cost=BOND_COST, initial_cash=cash, bars_per_year=bpy)
        step = max(1, len(res.equity) // 500)
        eq = res.equity.iloc[::step]
        tcol = "datetime" if "datetime" in df.columns else "date"
        tdf = res.trades.copy()
        for c in ["entry_time", "exit_time"]:
            if c in tdf.columns:
                tdf[c] = tdf[c].astype(str)
        return jsonify({"metrics": res.metrics,
                        "equity": {"times": eq.index.astype(str).tolist(),
                                   "values": eq.round(2).tolist()},
                        "trades": tdf.round(4).to_dict("records"),
                        "data_range": [str(df[tcol].iloc[0]), str(df[tcol].iloc[-1])],
                        "bars": len(df)})
    except ValueError as exc:
        return jsonify({"error": f"回测参数不合法：{exc}"}), 400
    except Exception:
        log.exception("单标的回测失败 code=%s", request.get_json(silent=True).get("code"))
        return jsonify({"error": "回测执行失败，请检查代码与周期后重试；详情见服务端日志"}), 500


@app.route("/api/backtest_daytrade", methods=["POST"])
def backtest_daytrade():
    """T+0 日内回放（用户需求）：单日分钟数据，MACD拐点+KDJ状态+放量+关联指数
    MACD 变化频繁买卖，尾盘强制平仓不隔夜，输出收益率/胜率/交易明细。"""
    try:
        req = request.get_json(silent=True) or {}
        code = str(req.get("code", "")).strip()
        err = _code_error(code)
        if err:
            return jsonify({"error": err}), 400
        period = str(req.get("period", "5"))
        if period not in ("1", "5"):
            return jsonify({"error": "日内回放仅支持 1 或 5 分钟周期"}), 400
        # 自我优化（用户需求：固定策略、不用用户选参数）：系统按近窗口各内置
        # 变体的回放账本自动选用最优变体；force_variant 仅供内部调试不暴露前端
        force_variant = str(req.get("force_variant", "")).strip()
        chosen = selfopt.best_variant()
        variant_id = force_variant or chosen["variant"]
        var_kwargs = selfopt.variant_kwargs(variant_id)
        cash = float(req.get("cash", 100000))
        if cash < 1000:
            return jsonify({"error": "资金需 >= 1000"}), 400

        df = fetch_bond_minute(code, period)
        if df.empty:
            return jsonify({"error": "无分钟数据，请先在图表页加载该转债"}), 404
        # 回放日：默认数据里最后一个交易日
        day = str(req.get("date", "")).strip() or str(df["date"].max().date())
        day_ts = pd.Timestamp(day)
        df_day = df[df["date"] == day_ts].reset_index(drop=True)
        if len(df_day) < 20:
            return jsonify({"error": f"{day} 当日 bar 不足（{len(df_day)} 根），换一天或先沉淀数据"}), 400

        def same_day(g):
            g = g[g["date"] == day_ts].reset_index(drop=True)
            return g if len(g) >= 20 else None

        idx_df = same_day(fetch_index_minute("000001", period))
        try:
            sc = bond_stock_mapping(code).get("stock_code")
            stk_df = same_day(fetch_stock_kline(sc, period)) if sc else None
        except Exception:
            stk_df = None

        r = run_daytrade_backtest(df_day, code, idx_df, stk_df, BOND_COST,
                                  initial_cash=cash, **var_kwargs)
        trades = r.trades.copy()
        for c in ["entry_time", "exit_time"]:
            if c in trades:
                trades[c] = trades[c].astype(str)
        step = max(1, len(r.equity) // 400)

        # ---- K 线 + 全指标数据（前端多面板展示，买卖点按时间对齐标记）----
        from stock_analysis.indicators import kdj as _kdj, rsi as _rsi, macd as _macd
        _m = _macd(df_day["close"])
        _k = _kdj(df_day)
        _r = _rsi(df_day["close"], 14)
        _ma = {n: df_day["close"].rolling(n, min_periods=1).mean().round(4)
               for n in (5, 10, 20)}
        kline = [[str(t), round(float(o), 4), round(float(c), 4), round(float(h), 4),
                  round(float(lo), 4), float(v)]
                 for t, o, c, h, lo, v in zip(df_day["datetime"], df_day["open"],
                                              df_day["close"], df_day["high"],
                                              df_day["low"], df_day["volume"], strict=True)]
        indicators = {
            "ma5": [None if pd.isna(v) else round(float(v), 4) for v in _ma[5]],
            "ma10": [None if pd.isna(v) else round(float(v), 4) for v in _ma[10]],
            "ma20": [None if pd.isna(v) else round(float(v), 4) for v in _ma[20]],
            "dif": [round(float(v), 4) for v in _m["dif"]],
            "dea": [round(float(v), 4) for v in _m["dea"]],
            "hist": [round(float(v), 4) for v in _m["hist"]],
            "kdj_k": [round(float(v), 2) for v in _k["k"]],
            "kdj_d": [round(float(v), 2) for v in _k["d"]],
            "kdj_j": [round(float(v), 2) for v in _k["j"]],
            "rsi": [round(float(v), 2) for v in _r],
        }
        return jsonify({
            "ok": True,
            "day": day,
            "period": period,
            "bars": int(len(df_day)),
            "metrics": r.metrics,
            "equity": [[str(t), round(float(v), 2)] for t, v in r.equity.iloc[::step].items()],
            "trades": trades.round(4).to_dict("records"),
            "kline": kline,
            "indicators": indicators,
            "auto_strategy": {"variant": variant_id, "days": chosen["days"],
                              "avg_ret": chosen["avg_ret"], "win_rate": chosen["win_rate"],
                              "note": "系统按近窗口各内置变体的回放账本自动选用；"
                                      "每日收盘后自动复盘评估池并重评分（自我完善闭环）"},
        })
    except ValueError as exc:
        return jsonify({"error": f"回放参数不合法：{exc}"}), 400
    except Exception:
        log.exception("T+0 日内回放失败 code=%s", code)
        return jsonify({"error": "日内回放执行失败，详情见服务端日志"}), 500


@app.route("/api/selfopt/report")
def selfopt_report():
    """T+0 日内策略自我优化报告：变体排名（近窗口均值收益）、当前自选变体。"""
    try:
        return jsonify(selfopt.status())
    except Exception:
        log.exception("读取自我优化报告失败")
        return jsonify({"error": "读取自我优化报告失败"}), 500


@app.route("/api/backtest_portfolio", methods=["POST"])
def backtest_portfolio():
    try:
        req = request.get_json()
        codes = [c.strip() for c in str(req.get("codes", "")).replace("，", ",").split(",") if c.strip()]
        if not 2 <= len(codes) <= 20:
            return jsonify({"error": "请输入2~20个转债代码，逗号分隔"}), 400
        bad = [c for c in codes if not _CODE_RE.match(c)]
        if bad:
            return jsonify({"error": f"代码必须是6位数字：{'、'.join(bad)}"}), 400
        period = req.get("period", "daily")
        if period not in QUAD_PERIODS:
            return jsonify({"error": f"不支持的周期 {period}"}), 400
        base = BOND_DAILY_PARAMS if period in ("daily", "weekly") else BOND_MINUTE_PARAMS
        p = replace(base,
                    stop_loss=float(req.get("stop_loss", base.stop_loss)),
                    take_profit=float(req.get("take_profit", 0)),
                    vol_mult=float(req.get("vol_mult", base.vol_mult)),
                    breakout_window=int(req.get("breakout_window", base.breakout_window)))
        market_mode = req.get("market_mode", "any")
        entry_mode = req.get("entry_mode", "breakout")   # breakout=放量突破 / turn=拐点入场
        cash = float(req.get("cash", 100000))
        dfs, skipped = {}, []
        for code in codes:
            try:
                df = fetch_bond_kline(code, period)
                if len(df) < 60:
                    skipped.append(code)
                    continue
                dfs[code] = df
            except Exception as exc:
                log.warning("组合回测：%s %s 数据获取失败，已跳过：%s", code, period, exc)
                skipped.append(code)
        if len(dfs) < 2:
            return jsonify({"error": f"有效数据不足2只（跳过：{','.join(skipped)}）"}), 400
        sh = fetch_index_daily("000001")
        cyb = fetch_index_daily("399006")
        bpy = 252 if period == "daily" else BARS_PER_YEAR_MIN[period]
        # 非日线组合回测必须带同周期大盘线，否则 mkt_turn_filter 失效（审计 A4.2）；
        # 走 fetch_index_kline 与单标的回测/四图同口径（5分钟沉淀重采样），不直抓原生分钟
        idx_min = None
        if period != "daily":
            try:
                idx_min = fetch_index_kline("000001", period)
            except Exception as exc:
                log.warning("组合回测：大盘 %s 线获取失败，拐点过滤将降级：%s", period, exc)
        out = run_portfolio(dfs, p, market_mode, cash, sh, cyb, bpy,
                            index_min_df=idx_min, entry_mode=entry_mode)
        for t in out["trades"]:
            for c in ["entry_time", "exit_time"]:
                t[c] = str(t[c])
        out["skipped"] = skipped
        return jsonify(out)
    except ValueError as exc:
        return jsonify({"error": f"回测参数不合法：{exc}"}), 400
    except Exception:
        log.exception("组合回测失败")
        return jsonify({"error": "组合回测执行失败，请检查代码与周期后重试；详情见服务端日志"}), 500


# ---------------- 策略库：验证 + 自动调参 ----------------

def _parse_codes(req: dict, max_n: int = 10) -> tuple[list[str], str | None]:
    """从请求体解析转债代码列表（支持数组或逗号串，中英文逗号均可）。

    参数:
        req: 请求 JSON（含 codes 字段）。
        max_n: 允许的最大标的数（控制网络抓取与回测耗时）。
    返回:
        (代码列表, 错误文案)；合法时错误为 None。
    """
    raw = req.get("codes", "")
    if isinstance(raw, (list, tuple)):
        codes = [str(c).strip() for c in raw if str(c).strip()]
    else:
        codes = [c.strip() for c in str(raw).replace("，", ",").split(",") if c.strip()]
    if not codes:
        return [], "请至少提供 1 个转债代码"
    if len(codes) > max_n:
        return [], f"一次最多 {max_n} 只转债（当前 {len(codes)} 只）"
    bad = [c for c in codes if not _CODE_RE.match(c)]
    if bad:
        return [], f"代码必须是6位数字：{'、'.join(bad)}"
    return codes, None


def _load_strategy_dfs(spec, codes: list[str]) -> tuple[dict, list]:
    """按策略周期加载回测数据，返回 ({代码: K线}, 跳过列表)。

    参数:
        spec: 策略定义（决定日线还是分钟K线）。
        codes: 转债代码列表。
    返回:
        (数据字典, 因无数据或样本不足被跳过的代码列表)。
    """
    dfs, skipped = {}, []
    for code in codes:
        try:
            if spec.timeframe == "daily":
                df = fetch_bond_daily(code)
            else:
                df = fetch_bond_kline(code, spec.timeframe)
        except Exception as exc:
            log.warning("策略 %s：%s 数据获取失败，已跳过：%s", spec.key, code, exc)
            skipped.append(code)
            continue
        if df is None or len(df) < 40:
            log.info("策略 %s：%s 数据仅 %s 根，样本不足已跳过", spec.key, code,
                     0 if df is None else len(df))
            skipped.append(code)
            continue
        dfs[code] = df
    return dfs, skipped


def _strategy_ctx_map(spec, codes: list[str], need_stock: bool) -> dict:
    """构建策略所需的关联行情（T+0 确认用：同周期大盘 + 每只转债的正股 + 宏观状态）。

    参数:
        spec: 策略定义（needs_macro=True 时注入宏观逐日状态）。
        codes: 转债代码列表。
        need_stock: 是否需要正股分钟线（仅 T+0 拐点策略需要）。
    返回:
        {代码: {"index_min": DataFrame|None, "stock_min": DataFrame|None,
                "macro": DataFrame|None}}。
    """
    index_min = None
    if spec.timeframe != "daily":
        try:
            index_min = fetch_index_kline("000001", spec.timeframe)
        except Exception as exc:
            log.warning("策略 %s：大盘 %s 线获取失败，关联确认降级：%s",
                        spec.key, spec.timeframe, exc)
    # 宏观状态序列：整个请求只算一次（指数日线本地沉淀，计算仅毫秒级），
    # 失败则降级为 None（策略按「不做宏观过滤」执行，不会因宏观缺数据而不可用）
    macro_df = None
    if getattr(spec, "needs_macro", False):
        try:
            macro_df = macro.macro_history()
            if macro_df is None or macro_df.empty:
                log.warning("策略 %s：宏观状态序列为空，本次不做宏观过滤", spec.key)
                macro_df = None
        except Exception as exc:
            log.warning("策略 %s：宏观状态计算失败，降级为不过滤：%s", spec.key, exc)
    ctx = {}
    for code in codes:
        stock_min = None
        if need_stock:
            try:
                sc = bond_stock_mapping(code).get("stock_code")
                stock_min = fetch_stock_kline(sc, spec.timeframe) if sc else None
            except Exception as exc:
                log.debug("策略 %s：%s 正股分钟线获取失败：%s", spec.key, code, exc)
        ctx[code] = {"index_min": index_min, "stock_min": stock_min, "macro": macro_df}
    return ctx


@app.route("/api/strategies")
def strategies():
    """策略库注册表：名称/证据/规则/参数候选值（前端策略库页面渲染用）。"""
    return jsonify({"strategies": strategy_lab.registry_payload()})


@app.route("/api/strategy/run", methods=["POST"])
def strategy_run():
    """用当前参数验证某条策略（多标的，输出逐标的与组合绩效）。"""
    try:
        req = request.get_json(silent=True) or {}
        key = str(req.get("strategy", "")).strip()
        if key not in strategy_lab.STRATEGIES:
            return jsonify({"error": f"未知策略：{key or '（空）'}"}), 400
        spec = strategy_lab.STRATEGIES[key]
        codes, err = _parse_codes(req)
        if err:
            return jsonify({"error": err}), 400
        cash = float(req.get("cash", 100000))
        if cash < 1000:
            return jsonify({"error": "资金需 >= 1000"}), 400
        dfs, skipped = _load_strategy_dfs(spec, codes)
        if not dfs:
            return jsonify({"error": f"有效数据不足（跳过：{','.join(skipped) or '全部'}）"}), 400
        ctx_map = _strategy_ctx_map(spec, list(dfs), need_stock=(key == "t0_turn"))
        out = strategy_lab.run_spec_multi(key, dfs, params=req.get("params") or {},
                                          ctx_map=ctx_map, cash=cash)
        out["skipped"] = skipped
        return jsonify(out)
    except ValueError as exc:
        return jsonify({"error": f"参数不合法：{exc}"}), 400
    except Exception:
        log.exception("策略验证失败 strategy=%s", request.get_json(silent=True, force=True))
        return jsonify({"error": "策略验证失败，详情见服务端日志"}), 500


@app.route("/api/strategy/optimize", methods=["POST"])
def strategy_optimize():
    """自动优化：网格/随机搜索 + 样本外验证 + 过拟合护栏（结果落库，仅建议不启用）。"""
    try:
        req = request.get_json(silent=True) or {}
        key = str(req.get("strategy", "")).strip()
        if key not in strategy_lab.STRATEGIES:
            return jsonify({"error": f"未知策略：{key or '（空）'}"}), 400
        spec = strategy_lab.STRATEGIES[key]
        if not spec.optimizable:
            return jsonify({"error": f"{spec.name} 只做统计验证，不支持自动优化"}), 400
        codes, err = _parse_codes(req, max_n=6)
        if err:
            return jsonify({"error": err}), 400
        cash = float(req.get("cash", 100000))
        split = float(req.get("split", 0.7))
        if not 0.5 <= split <= 0.9:
            return jsonify({"error": "训练占比 split 需在 0.5~0.9 之间"}), 400
        max_evals = int(req.get("max_evals", 60))
        max_evals = max(10, min(max_evals, 120))
        dfs, skipped = _load_strategy_dfs(spec, codes)
        if not dfs:
            return jsonify({"error": f"有效数据不足（跳过：{','.join(skipped) or '全部'}）"}), 400
        ctx_map = _strategy_ctx_map(spec, list(dfs), need_stock=(key == "t0_turn"))
        out = strategy_lab.optimize_spec(key, dfs, cash=cash, split=split,
                                         ctx_map=ctx_map, max_evals=max_evals)
        out["skipped"] = skipped
        if not out.get("error"):
            try:
                out["run_id"] = strategy_lab.save_opt_run(out, list(dfs))
            except Exception as exc:      # 落库失败不影响本次结果返回
                log.warning("优化结果落库失败：%s", exc)
        return jsonify(out)
    except ValueError as exc:
        return jsonify({"error": f"参数不合法：{exc}"}), 400
    except Exception:
        log.exception("策略优化失败 strategy=%s", request.get_json(silent=True, force=True))
        return jsonify({"error": "策略优化失败，详情见服务端日志"}), 500


@app.route("/api/strategy/history")
def strategy_history():
    """最近的自动优化记录（推荐参数 vs 当前参数 + 护栏结论）。"""
    try:
        limit = int(request.args.get("limit", 20))
    except ValueError:
        limit = 20
    return jsonify({"runs": strategy_lab.list_opt_runs(limit)})


# ---------------- 宏观模型：状态 + 选券（宏观定方向，微观定买点） ----------------

@app.route("/api/macro/state")
def macro_state():
    """当前宏观状态：趋势分/波动分位与高低位/上证 20 日高低点/建议仓位/微观约束。

    返回:
        {macro: 宏观快照, advice: 微观约束, error?: 错误说明}。
        宏观数据不足时 macro 里带 error 字段，前端展示降级提示而不是崩溃。
    """
    try:
        snap = macro.macro_snapshot()
        if snap.get("error"):
            log.warning("宏观状态不可用：%s", snap.get("error"))
            return jsonify({"macro": snap, "advice": None})
        return jsonify({"macro": snap, "advice": macro.micro_advice(snap)})
    except Exception:
        log.exception("宏观状态接口失败")
        return jsonify({"error": "宏观状态计算失败，详情见服务端日志"}), 500


@app.route("/api/macro/select", methods=["POST"])
def macro_select():
    """宏观加权多因子选券：宏观定权重，横截面因子选券（只选券，不给买点）。

    请求体:
        {"top_n": 10}   # 返回前 N 只（1~50）
    返回:
        {as_of, macro, weights, rows:[...]}，供前端「宏观选券」卡片展示。
    """
    try:
        req = request.get_json(silent=True) or {}
        top_n = int(req.get("top_n", 10))
        top_n = max(1, min(top_n, 50))
        out = macro.select_bonds(top_n=top_n)
        if out.get("error"):
            return jsonify(out), 400
        return jsonify(out)
    except ValueError as exc:
        return jsonify({"error": f"参数不合法：{exc}"}), 400
    except Exception:
        log.exception("宏观选券失败")
        return jsonify({"error": "宏观选券失败，详情见服务端日志"}), 500


# ---------------- 健康检查（审计 B14） ----------------
_STARTED_AT = time.time()


@app.route("/health")
def health():
    """存活与依赖健康（鉴权豁免：探活必须无凭证可调）。

    返回 {ok, uptime_seconds, db, redis, mongo, calendar, singleton}；
    ok 的判据是 SQLite 可读写（核心存储），Redis/Mongo 不可用只降级不致命。
    """
    started = time.time()
    db_ok = False
    try:
        with store.connect() as c:
            c.execute("SELECT 1")
        db_ok = True
    except Exception:
        pass
    redis_ok = _cache.redis_ping()
    mongo_ok = docstore.ping()
    inst = singleton.instance_info()
    return jsonify({
        "ok": db_ok,
        "uptime_seconds": round(time.time() - _STARTED_AT, 1),
        "db": db_ok,
        "redis": redis_ok,
        "mongo": mongo_ok,
        "calendar_loaded": store.is_calendar_loaded(),
        "singleton_owner": inst["owner"],
        "check_ms": round((time.time() - started) * 1000, 1),
    })


# ---------------- 启动 ----------------
HOST = "127.0.0.1"
PORT = int(os.environ.get("SA_PORT", "8000"))
LOCK_PATH = os.path.join(store.CACHE_DIR, "app.pid")
_services_lock = threading.Lock()
_services_started = False


def _checkpoint_loop():
    """定期把 SQLite WAL 合并回主库（审计 B14：store.db-wal 长期不合并会涨到数 MB）。"""
    while True:
        time.sleep(300)
        store.checkpoint()


def start_background_services() -> None:
    """启动全部后台线程（幂等）。

    必须由入口显式调用：此前初始化全写在 ``__main__`` 里，用
    ``from app import app`` 起服务会静默丢掉预警扫描与止损监控线程。
    """
    global _services_started
    with _services_lock:
        if _services_started:
            return
        _services_started = True
    # 日志最先初始化（幂等）：后台线程的日志要落到同一份文件
    setup_logging()
    # GUI 层显式初始化（审计 C14）：设置 DPI 感知，保证后续截图/点击坐标不偏移
    em_client.init()
    # Redis / MongoDB 未运行则后台自动拉起（不阻塞 Web 启动）
    ops.start_supervisor()
    ops.ensure_services()
    # 交易日历后台加载（审计 B7）：失败不影响启动，闸门退化按周末判断
    threading.Thread(target=store.refresh_trading_calendar, daemon=True,
                     name="calendar").start()
    threading.Thread(target=_checkpoint_loop, daemon=True, name="wal-checkpoint").start()
    terms.start_sync_thread()      # 条款层数据每日同步（A1.5/A1.7~A1.10/A1.15）
    selfopt.start_review_thread()  # T+0 变体自我优化：每日收盘复盘+滚动评分
    t0.start_monitor(engine.push)  # T+0 拐点监控（底拐+放量买 / 大盘正股拐点卖 / 诱多排除）
    engine.start()
    trade_manager.start_monitor(engine.push)
    log.info("后台服务已启动：服务巡检 / 预警扫描 / 持仓止损监控 / 条款同步")


def create_app() -> Flask:
    """WSGI 工厂：供 waitress 等生产服务器使用，返回已启动后台服务的应用。"""
    start_background_services()
    return app


def main() -> None:
    """命令行入口：先抢单实例锁，抢不到直接退出，避免两个进程互抢交易面板。"""
    try:
        singleton.acquire(LOCK_PATH)
    except singleton.AlreadyRunningError as exc:
        log.error("启动失败：%s", exc)
        raise SystemExit(1) from exc
    try:
        start_background_services()
        log.info("可转债预警系统启动: http://%s:%s", HOST, PORT)
        try:
            # 生产 WSGI（审计 B10）：waitress 8 线程；未安装时才回退开发服务器
            from waitress import serve
            serve(app, host=HOST, port=PORT, threads=8)
        except ImportError:
            log.warning("未安装 waitress，回退 Werkzeug 开发服务器（不建议实盘使用）")
            app.run(host=HOST, port=PORT, threaded=True)
    finally:
        singleton.release()


if __name__ == "__main__":
    main()
