"""可转债预警系统 Web 服务。启动：python app.py  ->  http://127.0.0.1:8000"""
import os
import secrets as _secrets
import threading
import traceback
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pandas as pd
from flask import Flask, jsonify, request, send_from_directory

from stock_analysis.alerts import AlertEngine
from stock_analysis.backtest import run_backtest
from stock_analysis import opening, ops, store
from stock_analysis.log import get_logger, setup_logging
from stock_analysis.bonds import (bond_stock_mapping, fetch_bond_daily,
                                  fetch_bond_kline, fetch_bond_minute,
                                  fetch_bond_spot, fetch_comparison,
                                  fetch_index_daily, fetch_index_kline,
                                  fetch_index_minute, fetch_indices_spot,
                                  fetch_sector_daily, fetch_stock_industry,
                                  fetch_stock_spot, is_trading_time, match_sector,
                                  velocity_pct)
from stock_analysis.config import (BOND_COST, BOND_DAILY_PARAMS,
                                   BOND_MINUTE_PARAMS)
from stock_analysis.data import fetch_minute, fetch_stock_kline
from stock_analysis.indicators import kdj, macd
from stock_analysis.portfolio import run_portfolio
from stock_analysis.signals import build_signals, market_filter
from stock_analysis.trading import manager as trade_manager
from stock_analysis.trading_api import bp as trade_bp
from stock_analysis.ops_api import bp as ops_bp
from stock_analysis.em_api import bp as em_bp
from stock_analysis.client_api import bp as client_bp

# 初始化日志（幂等）：控制台 INFO，文件 data_cache/logs/app.log 保留 7 天
setup_logging()

STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
app = Flask(__name__, static_folder=STATIC, static_url_path="/static")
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
                     "30": 8 * 252, "60": 4 * 252}
# 四图支持的K线周期
QUAD_PERIODS = {"1", "5", "15", "30", "60", "daily", "weekly"}
# 四图返回的K线上限（按周期）：指标在全量数据上算好后只裁剪展示，兼顾准确性与响应体积
QUAD_MAX_BARS = {"1": 1200, "5": 900, "15": 800, "30": 800, "60": 800,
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
    q = request.args.get("q", "").strip()
    if q:
        # 搜索路径：本地universe毫秒级返回（代码/名称包含匹配）；
        # 价格等字段仅当比价表TTL缓存已有值时附带，绝不触发网络抓取，保证选择器即时响应
        uni = store.load_universe()
        hit = uni[uni["code"].str.contains(q, na=False) | uni["name"].str.contains(q, na=False)]
        comp = store.ttl_get("bond_comparison")
        comp = comp.set_index("code") if comp is not None else None
        rows = []
        for _, r in hit.head(100).iterrows():
            row = {"code": str(r["code"]), "name": str(r["name"]), "price": None,
                   "chg_pct": None, "amount": None, "speed1": None, "speed5": None,
                   "premium": None, "convert_value": None, "stock_chg": None, "stock_name": None}
            if comp is not None and r["code"] in comp.index:
                c = comp.loc[r["code"]]
                for k, col in [("price", "price"), ("chg_pct", "chg_pct"),
                               ("premium", "premium"), ("convert_value", "convert_value"),
                               ("stock_chg", "stock_chg")]:
                    v = c[col]
                    row[k] = None if pd.isna(v) else float(v)
                row["stock_name"] = None if pd.isna(c["stock_name"]) else str(c["stock_name"])
            rows.append(row)
        return jsonify(rows)
    df = fetch_bond_spot()
    try:
        comp = fetch_comparison().set_index("code")
    except Exception:
        comp = None
    rows = []
    for _, r in df.head(150).iterrows():
        row = {"code": r["code"], "name": r["name"], "price": float(r["trade"]),
               "chg_pct": float(r["changepercent"]), "amount": float(r["amount"]),
               "speed1": velocity_pct(r["code"], 1), "speed5": velocity_pct(r["code"], 5),
               "premium": None, "convert_value": None, "stock_chg": None, "stock_name": None}
        if comp is not None and r["code"] in comp.index:
            c = comp.loc[r["code"]]
            for k, col in [("premium", "premium"), ("convert_value", "convert_value"),
                           ("stock_chg", "stock_chg"), ("stock_name", "stock_name")]:
                v = c[col]
                row[k] = (None if pd.isna(v) else (str(v) if k == "stock_name" else float(v)))
        rows.append(row)
    return jsonify(rows)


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
    if not code:
        return jsonify({"error": "缺少转债代码"}), 400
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
    with ThreadPoolExecutor(max_workers=4) as pool:
        futs = {key: pool.submit(fn) for key, fn in jobs.items()}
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
    if not code:
        return jsonify({"error": "缺少转债代码"}), 400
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
    with ThreadPoolExecutor(max_workers=4) as pool:
        futs = {key: pool.submit(fn) for key, fn in jobs.items()}
        for key, fut in futs.items():
            try:
                tails[key] = fut.result()
            except Exception:
                tails[key] = None
    return jsonify({"info": info, "charts": tails, "trading": is_trading_time()})


@app.route("/api/bond/<code>")
def bond_detail(code):
    period = request.args.get("period", "15")
    df = fetch_bond_minute(code, period)
    if df.empty:
        return jsonify({"error": "无分钟数据"}), 404
    sig = build_signals(df, BOND_MINUTE_PARAMS)
    m = macd(df["close"])
    k = kdj(df)
    marks = []
    for i, r in sig.iterrows():
        if r["entry"]:
            marks.append({"i": int(i), "type": "entry", "text": "买入信号"})
        elif r["bottom"]:
            marks.append({"i": int(i), "type": "bottom", "text": "筑底"})
        elif r["stag_bull"]:
            marks.append({"i": int(i), "type": "stag_bull", "text": "滞跌背离"})
        elif r["stag_bear"]:
            marks.append({"i": int(i), "type": "stag_bear", "text": "滞涨预警"})
    times = df["datetime"].dt.strftime("%m-%d %H:%M").tolist()
    info = {"code": code, "name": "", "stock_code": None, "stock": None}
    try:
        mapping = bond_stock_mapping(code)
        info["name"] = mapping["bond_name"]
        info["stock_code"] = mapping["stock_code"]
        info["stock"] = fetch_stock_spot(mapping["stock_code"])
    except Exception:
        pass
    stock_line = {}
    if info["stock_code"]:
        try:
            sdf = fetch_minute(info["stock_code"], period)
            base = sdf["close"].iloc[0]
            stock_line = dict(zip(sdf["datetime"].dt.strftime("%m-%d %H:%M"),
                                  ((sdf["close"] / base - 1) * 100).round(3)))
        except Exception:
            pass
    bond_base = df["close"].iloc[0]
    return jsonify({
        "info": info, "period": period, "times": times,
        "ohlc": df[["open", "close", "low", "high"]].values.tolist(),
        "volume": df["volume"].tolist(),
        "bond_pct": ((df["close"] / bond_base - 1) * 100).round(3).tolist(),
        "macd": {c: m[c].round(4).tolist() for c in ["dif", "dea", "hist"]},
        "kdj": {c: k[c].round(2).tolist() for c in ["k", "d", "j"]},
        "marks": marks, "stock_line": stock_line,
        "market": _index_states(),
        "data_range": [times[0], times[-1]], "bars": len(df),
    })


@app.route("/api/opening")
def opening_stats():
    """开盘规律：15分钟逐日复盘（本地沉淀历史 + 当日实时）。"""
    code = request.args.get("code", "").strip()
    if not code:
        return jsonify({"error": "缺少转债代码"}), 400
    try:
        df = fetch_bond_kline(code, "15")
    except Exception as e:
        return jsonify({"error": str(e)[:120]}), 500
    return jsonify(opening.analyze_history(df))


@app.route("/api/scan", methods=["POST"])
def scan():
    if engine.scanning:
        return jsonify({"started": False, "msg": "扫描进行中"})
    threading.Thread(target=engine.scan_once, daemon=True).start()
    return jsonify({"started": True})


@app.route("/api/backtest", methods=["POST"])
def backtest():
    try:
        req = request.get_json()
        code = req["code"].strip()
        period = req.get("period", "15")
        base = BOND_DAILY_PARAMS if period == "daily" else BOND_MINUTE_PARAMS
        p = replace(base,
                    stop_loss=float(req.get("stop_loss", base.stop_loss)),
                    take_profit=float(req.get("take_profit", 0)),
                    vol_mult=float(req.get("vol_mult", base.vol_mult)),
                    breakout_window=int(req.get("breakout_window", base.breakout_window)))
        market_mode = req.get("market_mode", "any")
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
    except Exception:
        return jsonify({"error": traceback.format_exc(limit=3)}), 500


@app.route("/api/backtest_portfolio", methods=["POST"])
def backtest_portfolio():
    try:
        req = request.get_json()
        codes = [c.strip() for c in req["codes"].replace("，", ",").split(",") if c.strip()]
        if not 2 <= len(codes) <= 20:
            return jsonify({"error": "请输入2~20个转债代码，逗号分隔"}), 400
        period = req.get("period", "daily")
        base = BOND_DAILY_PARAMS if period == "daily" else BOND_MINUTE_PARAMS
        p = replace(base,
                    stop_loss=float(req.get("stop_loss", base.stop_loss)),
                    take_profit=float(req.get("take_profit", 0)),
                    vol_mult=float(req.get("vol_mult", base.vol_mult)),
                    breakout_window=int(req.get("breakout_window", base.breakout_window)))
        market_mode = req.get("market_mode", "any")
        cash = float(req.get("cash", 100000))
        dfs, skipped = {}, []
        for code in codes:
            try:
                df = fetch_bond_daily(code) if period == "daily" else fetch_bond_kline(code, period)
                if len(df) < 60:
                    skipped.append(code)
                    continue
                dfs[code] = df
            except Exception:
                skipped.append(code)
        if len(dfs) < 2:
            return jsonify({"error": f"有效数据不足2只（跳过：{','.join(skipped)}）"}), 400
        sh = fetch_index_daily("000001")
        cyb = fetch_index_daily("399006")
        bpy = 252 if period == "daily" else BARS_PER_YEAR_MIN[period]
        out = run_portfolio(dfs, p, market_mode, cash, sh, cyb, bpy)
        for t in out["trades"]:
            for c in ["entry_time", "exit_time"]:
                t[c] = str(t[c])
        out["skipped"] = skipped
        return jsonify(out)
    except Exception:
        return jsonify({"error": traceback.format_exc(limit=3)}), 500


if __name__ == "__main__":
    # 启动巡检线程，并立即做一轮检查：Redis / MongoDB 未运行则后台自动拉起（不阻塞 Web 启动）
    ops.start_supervisor()
    ops.ensure_services()
    engine.start()
    trade_manager.start_monitor(engine._push)
    log.info("可转债预警系统启动: http://127.0.0.1:8000")
    app.run(host="127.0.0.1", port=8000, threaded=True)