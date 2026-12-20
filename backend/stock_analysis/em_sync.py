# -*- coding: utf-8 -*-
"""东方财富交易面板数据同步。

数据链路：
    交易面板截图（:mod:`em_client`） → OCR 与表格解析（:mod:`em_ocr`）
    → 写入 SQLite（em_position / em_order / em_deal / em_account）
    → Web 前端展示。

盈亏口径：
    客户端“持仓盈亏比例”的负号在 OCR 中可能丢失，因此本模块统一用
    :func:`stock_analysis.bonds.fetch_comparison` 的现价重算盈亏，
    OCR 结果只作为现价缺失时的兜底。

安全边界：
    只读取、只截图、只切换页签；不做任何下单动作。
"""
import json
import os
import re
import threading
import time
from datetime import date, datetime

import pandas as pd

from . import em_client, em_grid, em_ocr, secrets, store
from .bonds import fetch_comparison
from .log import get_logger
# 复用交易模块的配置读写（同一个 store.db，避免重复实现）
# 审计 C12：改用公开 API config_get/config_set，不再导入下划线成员
from .trading import config_get, config_set

# 模块日志器
log = get_logger("em_sync")

# 面板截图保存目录（随 data_cache 一起清理，不进项目源码目录）
SNAPSHOT_DIR = os.path.join(store.CACHE_DIR, "em_snapshots")
# 账号/密码在 trade_config 里的键名
KEY_ACCOUNT = "em_trade_account"
KEY_PASSWORD = "em_trade_password"
KEY_REMEMBER = "em_trade_remember"
# 自动登录总开关：安全考虑默认关闭，需用户显式开启（重启保持，不随凭据保存而开启）
KEY_AUTOLOGIN = "em_auto_login_enabled"
# 每个线程只需建表一次
_schema_ready = threading.local()

# 建表语句：持仓/资金/委托/成交/同步日志
_SCHEMA = """
CREATE TABLE IF NOT EXISTS em_position(
  code TEXT PRIMARY KEY, name TEXT, num INTEGER, avail INTEGER,
  cost REAL, buy_price REAL, last REAL,
  pnl_amt REAL, pnl_pct REAL, day_pnl REAL, day_pnl_pct REAL,
  updated_at TEXT);
CREATE TABLE IF NOT EXISTS em_account(
  ts TEXT PRIMARY KEY, total REAL, avail REAL, market_value REAL,
  withdraw REAL, position_pnl REAL, day_pnl REAL, raw TEXT);
CREATE TABLE IF NOT EXISTS em_order(
  id INTEGER PRIMARY KEY AUTOINCREMENT, trade_date TEXT, ts TEXT,
  code TEXT, name TEXT, side TEXT, price REAL, num INTEGER, status TEXT,
  order_no TEXT, filled_num INTEGER, filled_amount REAL, avg_price REAL,
  market TEXT, raw TEXT);
CREATE TABLE IF NOT EXISTS em_deal(
  id INTEGER PRIMARY KEY AUTOINCREMENT, trade_date TEXT, ts TEXT,
  code TEXT, name TEXT, side TEXT, price REAL, num INTEGER, amount REAL,
  deal_no TEXT, order_no TEXT, market TEXT, shareholder TEXT, raw TEXT);
CREATE TABLE IF NOT EXISTS em_sync_log(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, kind TEXT, ok INTEGER, msg TEXT);
CREATE TABLE IF NOT EXISTS gui_audit(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, action TEXT,
  ok INTEGER, seconds REAL, detail TEXT);
"""

# ---- 增量识别状态（P0，2026-11-30）----
# 目标：界面连续无变化时避免重复完整 OCR（性能验收：100 次无变化 → OCR 仅 1 次）。
# 机制：后台截图 → 帧指纹（em_client.frame_fingerprint，抗光标/高亮抖动）→
#   指纹一致且 TTL 内 → 直接返回上次结果（skipped=True），不 click_tab 不 OCR；
#   指纹变化 → 走原有完整 OCR 流程并刷新缓存。
# 底线保护不变：不完整识别只增不删、OCR 失败不覆盖旧持仓（_check_pane_text）。
_FP_TTL = 5.0                                        # 指纹有效期（秒）
_fp_cache: dict[str, tuple[float, bytes]] = {}       # tab → (时间戳, 指纹)
_last_result: dict[str, dict] = {}                   # tab → 上次完整同步结果
_current_tab: str | None = None                      # 面板当前停留页签
_state_lock = threading.Lock()                       # 保护上述三个状态


def reset_incremental():
    """清空增量识别缓存（客户端重启/页签被外部切换/测试隔离时调用）。"""
    global _current_tab
    with _state_lock:
        _fp_cache.clear()
        _last_result.clear()
        _current_tab = None
    log.debug("增量识别缓存已重置")


def _audit_gui(action: str, seconds: float, ok: bool, detail: str = ""):
    """GUI 操作审计落库（P2）：只记流程名/耗时/成败，绝不写账号密码与持仓明细。"""
    try:
        with _conn() as c:
            c.execute("INSERT INTO gui_audit(ts,action,ok,seconds,detail) VALUES (?,?,?,?,?)",
                      (_now(), action, int(ok), seconds, detail[:200]))
    except Exception as exc:
        # 审计失败绝不影响业务主流程
        log.warning("gui_audit 写入失败（忽略）：%s", exc)


def _conn():
    """获取数据库连接（复用 store 的线程内 WAL 连接），并确保 em_* 表存在。

    审计 C12：原先借用 trading._conn()，属于跨模块私有成员耦合；现改为
    直接使用统一的连接工厂 store.connect()，只负责本模块的 em_* 建表。

    返回:
        sqlite3.Connection。
    """
    conn = store.connect()
    if not getattr(_schema_ready, "done", False):
        conn.executescript(_SCHEMA)
        additions = {
            "em_account": ("withdraw REAL", "position_pnl REAL", "day_pnl REAL"),
            "em_order": ("order_no TEXT", "filled_num INTEGER", "filled_amount REAL",
                         "avg_price REAL", "market TEXT"),
            "em_deal": ("deal_no TEXT", "order_no TEXT", "market TEXT", "shareholder TEXT"),
        }
        columns = {table: {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
                   for table in additions}
        for table, definitions in additions.items():
            for definition in definitions:
                if definition.split()[0] not in columns[table]:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {definition}")
        conn.commit()
        _schema_ready.done = True
    return conn


def _now() -> str:
    """当前时间字符串（秒级），用于落库与展示。"""
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _log_sync(kind: str, ok: bool, msg: str):
    """写一条同步日志。

    参数:
        kind: 同步类型（credentials/login/positions/orders/deals/account）。
        ok: 是否成功。
        msg: 中文说明。
    """
    try:
        with _conn() as c:
            c.execute("INSERT INTO em_sync_log(ts,kind,ok,msg) VALUES (?,?,?,?)",
                      (_now(), kind, 1 if ok else 0, msg[:500]))
    except Exception:
        log.exception("写同步日志失败 kind=%s", kind)
    # 同步输出到模块日志，便于排查
    (log.info if ok else log.warning)("同步[%s] %s：%s", kind, "成功" if ok else "失败", msg)


# ---------------- 账号密码配置 ----------------

def set_credentials(account: str, password: str = "", remember: bool = True) -> dict:
    """保存资金账号与交易密码。

    参数:
        account: 资金账号（6~20 位数字）。
        password: 交易密码明文；传空字符串表示“只更新账号，保留原密码”。
        remember: 是否记住账号（仅影响客户端默认勾选，配置始终落库）。
    返回:
        {ok, masked, has_password}。
    """
    account = (account or "").strip()
    if not re.fullmatch(r"\d{6,20}", account):
        raise ValueError("资金账号需为 6~20 位数字")
    config_set(KEY_ACCOUNT, account)
    if password:
        # 明文只在这里出现一次，落库的是 DPAPI 密文
        config_set(KEY_PASSWORD, secrets.encrypt(password))
    config_set(KEY_REMEMBER, bool(remember))
    info = credential_info()
    _log_sync("credentials", True, f"已保存资金账号 {info['masked']}，"
                                   f"{'已更新密码' if password else '密码未变更'}")
    return {"ok": True, **info}


def get_credentials():
    """读取账号与解密后的密码。

    返回:
        (account, password)；缺账号或密码时对应位置为 None。
    """
    account = config_get(KEY_ACCOUNT)
    token = config_get(KEY_PASSWORD)
    password = None
    if token:
        try:
            password = secrets.decrypt(token)
        except Exception as exc:
            log.error("交易密码解密失败：%s", exc)
            password = None
    return account, password


def credential_info() -> dict:
    """返回可安全展示的凭据信息（绝不返回密码明文）。

    返回:
        {account, masked, has_account, has_password, remember}。
    """
    account = config_get(KEY_ACCOUNT)
    return {
        "account": account,
        "masked": secrets.mask_account(account) if account else None,
        "has_account": bool(account),
        "has_password": bool(config_get(KEY_PASSWORD)),
        "remember": bool(config_get(KEY_REMEMBER, True)),
    }


def clear_credentials() -> dict:
    """清除已保存的资金账号与交易密码密文，并关闭自动登录。

    设计文档要求提供「清除已保存密码」入口：换机器、交还设备、或不再希望
    密码留存在本机时，必须能一键抹掉。清除后自动登录随之失效。
    """
    with _conn() as c:
        for key in (KEY_ACCOUNT, KEY_PASSWORD, KEY_REMEMBER):
            c.execute("DELETE FROM trade_config WHERE key=?", (key,))
        c.execute("INSERT OR REPLACE INTO trade_config VALUES (?,?)",
                  (KEY_AUTOLOGIN, json.dumps(False)))
    _log_sync("credentials", True, "已清除保存的资金账号与交易密码，自动登录已关闭")
    return {"ok": True, "msg": "已清除保存的账号与密码，自动登录已关闭"}


# ---------------- 登录辅助 ----------------

def panel_status() -> dict:
    """查询窗口与缓存状态，不打开数据库或触发 OCR。"""
    main = em_client.find_main_hwnd()
    pane = em_client.find_trade_pane(main) if main else None
    dialog = em_client.find_login_dialog()
    if dialog:
        # 交易登录弹窗在，说明交易未登录（无论面板是否已开）
        state = "login"
    elif pane:
        # 只读缓存，避免每次轮询都跑一次很慢的 OCR
        state = em_client.cached_state()
    else:
        state = "closed"
    return dict(running=main is not None, pane_open=pane is not None, login_dialog=dialog is not None,
                rect=list(em_client.pane_rect(pane)) if pane else None, state=state)


def client_status() -> dict:
    """客户端与交易面板的即时状态（不跑 OCR，供前端轮询）。"""
    status = panel_status()
    pos = _conn().execute("SELECT MAX(updated_at) FROM em_position").fetchone()
    positions_as_of = pos[0] if pos else None
    account = latest_account()
    account_as_of = account["as_of"] if account else None
    ages = [a for a in (_age_seconds(positions_as_of), _age_seconds(account_as_of)) if a is not None]
    return {
        **status,
        "positions_as_of": positions_as_of,
        "account_as_of": account_as_of,
        "stale_seconds": max(ages) if ages else None,
        **em_client.gui_busy(),
    }


def auto_login() -> dict:
    """用已保存的账号密码自动登录交易（行情登录由客户端自己完成）。

    安全约束：自动登录默认关闭（避免密码经自动化击键输入），必须先通过
    set_auto_login(True) 显式开启；关闭后引导用户回客户端按 F12 手动登录。
    """
    if not config_get(KEY_AUTOLOGIN, False):
        raise ValueError("自动登录未启用（默认关闭）：如确需自动登录，请先开启「允许自动登录」开关；"
                         "或保持关闭，在东方财富客户端按 F12 手动输入交易密码登录")
    account, password = get_credentials()
    if not account or not password:
        raise ValueError("尚未配置资金账号或交易密码，请先在「持仓同步」页保存")
    result = em_client.auto_login(account, password)
    _log_sync("login", bool(result.get("ok")), result.get("msg", ""))
    return result


def set_auto_login(enabled: bool) -> dict:
    """开启/关闭自动登录总开关，并返回当前状态。"""
    enabled = bool(enabled)
    config_set(KEY_AUTOLOGIN, enabled)
    _log_sync("autologin", True, f"自动登录已{'启用' if enabled else '关闭'}")
    return auto_login_info()


def auto_login_info() -> dict:
    return {"auto_login_enabled": bool(config_get(KEY_AUTOLOGIN, False))}


def ensure_trade_ready() -> dict:
    """需求2：把「启动交易界面」与「登录」合并为一个动作。

    流程（幂等）：
      1. 确保客户端运行并打开交易界面（面板或登录弹窗，未运行会自动启动）；
      2. 判定登录态：已登录 → 直接返回，不做任何登录动作；
      3. 未登录 → 走自动登录（受「允许自动登录」开关与凭据约束）；
         开关关闭或无凭据时不报错，界面已打开，返回手动登录指引。

    返回:
        {ok, logged_in, already, phase, msg}。
        - ok：界面是否成功打开（登录是否成功另看 logged_in）；
        - already：True 表示本来就登录、本次跳过了登录。
    """
    # 1) 打开界面 + 判定登录态（持锁，detect_state 会跑一次 OCR）
    with em_client.gui_session("启动交易界面"):
        kind, _hwnd = em_client.open_trade_ui()
        state = em_client.detect_state(ttl=0)
    # 2) 已登录：无需登录，直接返回
    if state == "trade":
        log.info("交易界面已打开且已登录，跳过登录")
        return {"ok": True, "logged_in": True, "already": True,
                "phase": "trade_ready", "msg": "交易已登录，无需重复登录"}
    # 3) 未登录：锁外尝试自动登录（auto_login 内部自持锁并会等待就绪）
    try:
        r = auto_login()
        ok = bool(r.get("ok"))
        _log_sync("open_trade", ok, r.get("msg", ""))
        return {"ok": True, "logged_in": ok, "already": False,
                "phase": "trade_ready" if ok else "login_required",
                "msg": r.get("msg", "")}
    except ValueError as exc:
        # 自动登录开关关闭 / 无凭据：界面已打开，交人工登录，不算失败
        log.info("交易界面已打开，但未自动登录：%s", exc)
        return {"ok": True, "logged_in": False, "already": False,
                "phase": "login_required",
                "msg": f"交易界面已打开，但未自动登录：{exc}"}




# ---------------- 截图与采集 ----------------

def save_snapshot(img=None) -> str:
    """保存面板截图到 data_cache/em_snapshots。

    参数:
        img: PIL 图片；不传则现场截图（后台 PrintWindow，不抢焦点）。
    返回:
        截图文件名（不含目录）。
    """
    if img is None:
        # 默认后台截图：面板可被遮挡，不再把用户的焦点抢到客户端
        img, _rect = em_client.capture_pane()
    os.makedirs(SNAPSHOT_DIR, exist_ok=True)
    name = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3] + ".png"
    path = os.path.join(SNAPSHOT_DIR, name)
    img.save(path)
    # 只保留最近 200 张截图，避免长期运行把磁盘占满
    names = sorted(n for n in os.listdir(SNAPSHOT_DIR) if n.lower().endswith(".png"))
    for old in names[:-200]:
        try:
            os.remove(os.path.join(SNAPSHOT_DIR, old))
        except OSError:
            pass
    log.info("面板截图已保存：%s", path)
    return name


def _ocr_pane(check_login: bool = True):
    """截取面板并 OCR，返回 (items, 截图文件名, 原图)。

    截图走后台 PrintWindow（不抢焦点、面板可被遮挡）；调用方此前的
    click_tab/click_pane 点击仍会短暂置前——点击无法后台化。
    A/B 实测（2026-11-09）：后台截图与置前截图的 OCR 质量一致。
    原图随 items 一并返回，供表格解析做漏识表头的放大二次 OCR 回补。

    参数:
        check_login: 是否校验“已登录”，未登录直接抛错，避免同步到空表。
    """
    img, _rect = em_client.capture_pane()
    items = em_ocr.ocr(img)
    if check_login and ("交易密码" in em_ocr.all_text(items)):
        raise RuntimeError("交易未登录，请先点击「自动登录」或在客户端按 F12 手动登录")
    name = save_snapshot(img)
    return items, name, img


def _fingerprint_gate(tab: str, force: bool = False, reanchor: bool = True):
    """增量识别门控：判断面板是否需要完整 OCR。

    路径成本（实测目标）：
      - 无变化快速路径：后台截图 + 指纹 ≈ 50~100ms（不 click_tab、不 OCR）；
      - 有变化/首次/过期/force：click_tab + 截图 + 指纹，返回新图供调用方 OCR。

    参数:
        tab: 页签名（position/order/deal）。
        force: True=无视指纹缓存，强制走完整识别（用户点「刷新」按钮时用）。
        reanchor: True=缓存过期时点页签锚定（默认）；False=自动同步专用——
            只要面板仍停留在本页签，无论缓存是否过期都不点击（零焦点干扰），
            页签被外部切走时由表格类型校验抛错，调用方降级重试 reanchor=True。
    返回:
        PIL.Image=需要 OCR；None=指纹无变化，调用方应直接返回 _last_result 缓存。"""
    global _current_tab
    with _state_lock:
        cached = _fp_cache.get(tab)
        same_tab = _current_tab == tab
        # reanchor=False 时同页签不设过期（快速路径永不过期，直到页签变化/force）
        fresh = cached is not None and ((same_tab and not reanchor)
                                        or (time.time() - cached[0]) < _FP_TTL)
    if same_tab and fresh and not force:
        img, _rect = em_client.capture_pane()
        fp = em_client.frame_fingerprint(img)
        if not em_client.frame_changed(cached[1], fp):
            log.debug("面板 %s 指纹无变化（TTL %.0fs 内），跳过 OCR", tab, _FP_TTL)
            return None
        with _state_lock:
            _fp_cache[tab] = (time.time(), fp)   # 刷新指纹；页签已正确无需再点
        return img
    # 换页签 / 首次 / 过期 / force：文本锚点优先，旧坐标仅作兼容兜底
    current, _rect = em_client.capture_pane()
    label = {"position": "资金持仓", "order": "当日委托", "deal": "当日成交"}[tab]
    if not _click_text(current, label, (0.02, 0.08, 0.13, 0.65)):
        em_client.click_tab(tab)
    else:
        time.sleep(0.5)
    img, _rect = em_client.capture_pane()
    fp = em_client.frame_fingerprint(img)
    with _state_lock:
        _fp_cache[tab] = (time.time(), fp)
        _current_tab = tab
    return img


def _price_map() -> dict:
    """取转债现价映射 {代码: 现价}；取不到时返回空字典（不阻断同步）。"""
    try:
        comp = fetch_comparison()
        if comp is None or not len(comp):
            return {}
        return {str(r["code"]): float(r["price"])
                for _, r in comp.iterrows() if pd.notna(r.get("price"))}
    except Exception as exc:
        log.warning("获取实时比价表失败，盈亏将使用客户端最新价：%s", exc)
        return {}


# ---------------- 同步：持仓 ----------------

def _check_pane_text(items, expect: tuple[str, ...], label: str) -> str:
    """校验 OCR 确实读到了目标页签的表头，否则拒绝落库。

    面板是自绘控件，OCR 一旦失焦/被弹窗遮挡就会返回空结果或残缺行。
    此时若照常写库，会把「读不到」当成「没有」，直接清空真实持仓镜像。

    参数:
        items: OCR 结果。
        expect: 表头关键字，命中任意一个即认为页签正确。
        label: 页签中文名，用于报错。
    返回:
        OCR 全文（供后续判断空表标记）。
    """
    text = em_ocr.all_text(items)
    if not any(k in text for k in expect):
        raise RuntimeError(f"未识别到「{label}」表头，疑似截图被遮挡或 OCR 失败；"
                           f"本次不落库，本地保留上次同步结果。请确认交易已登录、面板可见后重试")
    return text


_EMPTY_MARKERS = ("无数据", "没有数据", "暂无数据", "暂无记录", "无记录", "没有记录", "空仓")


def _grid_table(img, kind: str) -> dict | None:
    table = em_grid.parse_table(img, em_ocr.recognize_cell)
    if not table.get("fields"):
        return None
    if "code" not in table["fields"] or "name" not in table["fields"]:
        return None
    if table.get("table_type") != kind:
        raise RuntimeError(f"识别到「{table.get('table_type')}」表格，与目标「{kind}」页签不一致；"
                           "本次不落库，请刷新重试")
    rows = []
    for source in table["rows"]:
        row = dict(source)
        for field in ("time", "name", "side", "status", "order_no", "deal_no", "market",
                      "shareholder", "avg_price", "filled_num", "filled_amount"):
            row.setdefault(field, "" if field in ("time", "name", "side", "status", "order_no",
                                                   "deal_no", "market", "shareholder") else None)
        if str(row.get("shareholder") or "").endswith(":"):
            row["shareholder"] = row["shareholder"][:-1] + "3"
        rows.append(row)
    scores = [float(row.get("confidence", 0)) for row in rows]
    score = round(sum(scores) / len(scores), 4) if scores else None
    return {**table, "rows": rows,
            "items": [{"text": " ".join(table["fields"]), "score": score or 0.0,
                       "x": 0, "y": table.get("header_y") or 0}]}


def _grid_has_empty_marker(img, table: dict) -> bool:
    if table.get("rows"):
        return False
    y0 = int(table.get("header_y") or img.height * 0.65)
    crop = img.crop((0, max(0, y0), img.width, img.height))
    text = em_ocr.all_text(em_ocr.ocr_region(crop))
    return any(marker in text for marker in _EMPTY_MARKERS)


def sync_positions(force: bool = False, reanchor: bool = True) -> dict:
    """同步「资金持仓」页签（带增量识别门控）。

    落库前先校验 OCR 完整性：表头未识别、或存在关键字段缺失的行，一律拒绝
    写入/删除，避免把「读不到」误判成「已清仓」而抹掉真实持仓镜像。
    增量路径（P0）：面板指纹在 TTL 内无变化时直接复用上轮结果（skipped=True），
    不 click_tab 不 OCR；force=True 或指纹变化走完整流程。

    参数:
        force: True=跳过指纹门控强制完整识别（用户手动刷新时用）。
        reanchor: False=自动同步模式，页签未变时永不点击（零焦点干扰）。
    返回:
        {ok, count, snapshot, rows, degraded, skipped?}。
    """
    with em_client.gui_session("同步持仓"):
        img = _fingerprint_gate("position", force, reanchor)
        if img is None:
            last = _last_result.get("position")
            if last:
                return {**last, "skipped": True}
            # 缓存缺失（首次即被判无变化的极端时序）：兜底截图走完整流程
            img, _rect = em_client.capture_pane()
        table = _grid_table(img, "position")
        if table is not None:
            items = table["items"]
            text = "证券代码证券名称" + "".join(table["fields"])
            rows = table["rows"]
            if not rows and not _grid_has_empty_marker(img, table):
                raise RuntimeError("持仓页未解析出任何行，也未见「无数据」提示，判定为 OCR 失败；"
                                   "本次不落库，本地保留上次同步结果")
        else:
            items = em_ocr.ocr(img)
            if "交易密码" in em_ocr.all_text(items):
                raise RuntimeError("交易未登录，请先点击「自动登录」或在客户端按 F12 手动登录")
            text = _check_pane_text(items, ("资金持仓", "证券代码", "持仓数量", "当前持仓"), "资金持仓")
            rows = em_ocr.parse_positions(items, img)
            if not rows and not any(m in text for m in _EMPTY_MARKERS):
                raise RuntimeError("持仓页未解析出任何行，也未见「无数据」提示，判定为 OCR 失败；"
                                   "本次不落库，本地保留上次同步结果")
        snap = save_snapshot(img)

        prices = _price_map()
        now = _now()
        saved, incomplete = [], []
        for row in rows:
            code = row["code"]
            if not code:
                incomplete.append("缺少证券代码")
                continue
            # num 为 None 表示 OCR 没读到数量，与「客户端显示 0（已清仓）」是两回事，
            # 不能混为一谈：缺数量时用库里旧值兜底，兜不到就整行跳过并标记降级
            if row["num"] is None:
                old = _conn().execute("SELECT num, avail, cost FROM em_position WHERE code=?",
                                      (code,)).fetchone()
                if old is None:
                    incomplete.append(code)
                    continue
                num, avail, cost = int(old[0]), old[1], old[2]
                incomplete.append(code)
            else:
                num = int(row["num"])
                cost = row["cost"]
                # avail 读不到就留空，绝不臆造「全部可卖」——有在途卖单时可用数小于持仓数
                avail = int(row["avail"]) if row["avail"] is not None else None
            price = prices.get(code) or row["last"]
            # 用系统现价重算盈亏，规避 OCR 丢失负号的问题
            pnl_pct = round((price / cost - 1) * 100, 2) if price and cost else row["pnl_pct"]
            pnl_amt = round((price - cost) * num, 2) if price and cost and num else row["pnl_amt"]
            day_pnl_pct = row["day_pnl_pct"]
            if day_pnl_pct is None and row["day_pnl"] is not None and row.get("last") and num:
                previous_value = (row["last"] - row["day_pnl"] / num) * num
                if previous_value:
                    day_pnl_pct = round(row["day_pnl"] / previous_value * 100, 2)
            saved.append({"code": code, "name": row["name"], "num": num,
                          "avail": avail, "cost": cost, "price": price,
                          "pnl_pct": pnl_pct, "pnl_amt": pnl_amt,
                          "day_pnl": row["day_pnl"], "day_pnl_pct": day_pnl_pct,
                          "buy_price": row["buy_price"], "updated_at": now})

        # 只有「完整读到」才允许删除本地多出的代码；残缺读一律只增不删
        # 视口填满 8 行时可能仍有屏外持仓；没有明确空表证据时不做差集删除。
        list_complete = not rows or (len(rows) < 8 and (table is None or table.get("table_complete")))
        complete = not incomplete and list_complete
        with _conn() as c:
            for r in saved:
                c.execute("""INSERT OR REPLACE INTO em_position
                    (code,name,num,avail,cost,buy_price,last,pnl_amt,pnl_pct,day_pnl,day_pnl_pct,updated_at)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                          (r["code"], r["name"], r["num"], r["avail"], r["cost"], r["buy_price"],
                           r["price"], r["pnl_amt"], r["pnl_pct"], r["day_pnl"], r["day_pnl_pct"],
                           r["updated_at"]))
            codes = [r["code"] for r in saved]
            if complete:
                if codes:
                    marks = ",".join("?" * len(codes))
                    c.execute(f"DELETE FROM em_position WHERE code NOT IN ({marks})", codes)
                else:
                    c.execute("DELETE FROM em_position")

        # 需求1：持仓与资金在同一「资金持仓」弹窗，解析持仓的同时一并解析并落库资金。
        # 用同一张截图（必要时 _read_account 内部点「显示资金信息」开关后重截）；
        # best-effort：资金解析失败绝不影响持仓同步结果，仅标记 account_ok=False。
        account_metrics, account_meta, account_ok = None, None, False
        try:
            acc, acc_items, acc_grid, acc_img = _read_account(img)
            if acc.get("market_value") is None and saved:
                acc["market_value"] = round(sum(
                    (r["num"] or 0) * (r["price"] or r["cost"] or 0) for r in saved), 2)
            if acc.get("total") is not None and acc.get("avail") is not None:
                _persist_account(acc, now)
                account_metrics, account_ok = acc, True
                account_meta = em_ocr.with_meta(acc, "account_panel", acc_items,
                                                validated=True,
                                                method="grid_roi" if acc_grid else "rapidocr")
                # 资金区展开会改变面板指纹，刷新缓存避免下次误判「无变化」
                with _state_lock:
                    _fp_cache.pop("position", None)
            else:
                _log_sync("account", False, "持仓同步时资金信息残缺（总资产或可用未识别），本次未更新资金")
        except Exception as acc_exc:
            log.warning("持仓同步内联解析资金失败（不影响持仓）：%s", acc_exc)

        # 日志只记条数，不记真实持仓代码清单
        msg = f"同步持仓 {len(saved)} 条" + (f"，{len(incomplete)} 行字段残缺已保留旧值/跳过" if incomplete else "")
        if account_ok:
            msg += "，并同步更新资金信息"
        _log_sync("positions", True, msg)
        result = {"ok": True, "count": len(saved), "snapshot": snap, "rows": saved,
                  "degraded": incomplete, "as_of": now,
                  # 统一识别语义模型（P2）：识别条数+来源区域+时间+置信度+是否完整校验，
                  # 独立 _meta 键与业务数据并存，不覆盖原始/校验结果
                  "_meta": em_ocr.with_meta(len(saved), "holdings_table", items,
                                            validated=complete,
                                            method="grid_roi" if table else "rapidocr"),
                  # 需求1：持仓同步同时带出资金（同弹窗一次解析）
                  "account": account_metrics, "account_ok": account_ok,
                  "account_meta": account_meta,
                  "msg": msg + ("；因读取残缺或视口可能未到底，本次未删除本地多出的持仓"
                                if not complete else "")}
        with _state_lock:
            _last_result["position"] = result   # 供增量快速路径复用（不含 skipped）
        return result


# ---------------- 同步：委托 / 成交 ----------------

def _record_content(kind: str, raw: dict) -> tuple:
    def number(value):
        try:
            return float(value) if value not in (None, "") else None
        except (TypeError, ValueError):
            return None

    identity = (str(raw.get("time") or "").strip(), str(raw.get("code") or ""),
                str(raw.get("side") or "").strip())
    if kind == "deal":
        return (*identity, number(raw.get("price")), number(raw.get("num")),
                number(raw.get("amount")))
    # 查询布局没有委托编号，部分成交会改变价格/数量；用时间+代码+方向更新原委托。
    return identity


def _sync_records(kind: str, force: bool = False) -> dict:
    """同步「当日委托」或「当日成交」（两者结构相似，共用一套流程，带增量门控）。

    增量路径（P0）：面板指纹 TTL 内无变化 → 复用上轮结果（skipped=True），
    不 click_tab 不 OCR；有变化才走完整识别。表头校验保护逻辑不变。

    参数:
        kind: order（当日委托）/ deal（当日成交）。
        force: True=跳过指纹门控强制完整识别。
    返回:
        {ok, count, snapshot, rows, skipped?}。
    """
    label = "委托" if kind == "order" else "成交"
    with em_client.gui_session(f"同步当日{label}"):
        img = _fingerprint_gate(kind, force)
        if img is None:
            last = _last_result.get(kind)
            if last:
                return {**last, "skipped": True}
            img, _rect = em_client.capture_pane()
        table = _grid_table(img, kind)
        if table is not None:
            items = table["items"]
            text = "证券代码证券名称" + "".join(table["fields"])
            rows = table["rows"]
            if not rows and not _grid_has_empty_marker(img, table):
                raise RuntimeError(f"当日{label}页未解析出任何行，也未见「无数据」提示，判定为 OCR 失败；"
                                   f"本次不落库，保留上次同步结果")
        else:
            items = em_ocr.ocr(img)
            if "交易密码" in em_ocr.all_text(items):
                raise RuntimeError("交易未登录，请先点击「自动登录」或在客户端按 F12 手动登录")
            text = _check_pane_text(items, (f"当日{label}", "委托编号", "成交编号", "证券代码"), f"当日{label}")
            rows = (em_ocr.parse_orders(items, img) if kind == "order"
                    else em_ocr.parse_deals(items, img))
            if not rows and not any(m in text for m in _EMPTY_MARKERS):
                raise RuntimeError(f"当日{label}页未解析出任何行，也未见「无数据」提示，判定为 OCR 失败；"
                                   f"本次不落库，保留上次同步结果")
        snap = save_snapshot(img)
        today = date.today().isoformat()
        db_table = "em_order" if kind == "order" else "em_deal"

        with _conn() as c:
            batch = c.execute("INSERT INTO em_sync_log(ts,kind,ok,msg) VALUES (?,?,1,?)",
                              (_now(), kind, f"同步当日{label} {len(rows)} 条")).lastrowid
            key = "order_no" if kind == "order" else "deal_no"
            existing = c.execute(f"SELECT id,raw,{key} FROM {db_table} WHERE trade_date=?",
                                 (today,)).fetchall()
            by_identifier = {}
            by_content = {}
            for row_id, raw_text, stored_no in existing:
                try:
                    raw = json.loads(raw_text or "{}")
                except (TypeError, ValueError):
                    raw = {}
                if not isinstance(raw, dict):
                    raw = {}
                identifier = str(stored_no or raw.get(key) or "")
                if identifier:
                    by_identifier[identifier] = row_id
                if not identifier:
                    by_content.setdefault(_record_content(kind, raw), row_id)
            for r in rows:
                raw = json.dumps({**(r.get("raw") or {}), "_sync_id": batch}, ensure_ascii=False)
                num = int(r["num"]) if r.get("num") else None
                if kind == "order":
                    identifier = str(r.get("order_no") or "")
                    content = (str(r.get("time") or "").strip(), str(r.get("code") or ""),
                               str(r.get("side") or "").strip())
                    row_id = by_identifier.get(identifier) if identifier else None
                    if row_id is None and not identifier:
                        row_id = by_content.get(content)
                    values = (r.get("time"), r.get("code"), r.get("name"), r.get("side"),
                              r.get("price"), num, r.get("status"), identifier or None,
                              int(r["filled_num"]) if r.get("filled_num") not in (None, "") else None,
                              r.get("filled_amount"), r.get("avg_price"), r.get("market"), raw)
                    if row_id is None:
                        c.execute("""INSERT INTO em_order(trade_date,ts,code,name,side,price,num,status,
                                     order_no,filled_num,filled_amount,avg_price,market,raw)
                                     VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", (today, *values))
                    else:
                        c.execute("""UPDATE em_order SET ts=?,code=?,name=?,side=?,price=?,num=?,status=?,
                                     order_no=?,filled_num=?,filled_amount=?,avg_price=?,market=?,raw=?
                                     WHERE id=?""", (*values, row_id))
                else:
                    identifier = str(r.get("deal_no") or "")
                    content = (r.get("time"), r.get("code"), r.get("side"),
                               r.get("price"), num, r.get("amount"))
                    row_id = by_identifier.get(identifier) if identifier else None
                    if row_id is None and not identifier:
                        row_id = by_content.get(content)
                    values = (r.get("time"), r.get("code"), r.get("name"), r.get("side"),
                              r.get("price"), num, r.get("amount"), identifier or None,
                              str(r.get("order_no") or "") or None, r.get("market"),
                              r.get("shareholder"), raw)
                    if row_id is None:
                        c.execute("""INSERT INTO em_deal(trade_date,ts,code,name,side,price,num,amount,
                                     deal_no,order_no,market,shareholder,raw)
                                     VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""", (today, *values))
                    else:
                        c.execute("""UPDATE em_deal SET ts=?,code=?,name=?,side=?,price=?,num=?,amount=?,
                                     deal_no=?,order_no=?,market=?,shareholder=?,raw=? WHERE id=?""",
                                  (*values, row_id))

        log.info("同步当日%s %d 条", label, len(rows))
        result = {"ok": True, "count": len(rows), "snapshot": snap, "rows": rows,
                  "as_of": _now(),
                  # 语义模型（P2）：识别条数+来源区域+置信度+校验标记，独立 _meta 并存
                  "_meta": em_ocr.with_meta(len(rows), f"{kind}s_table", items, validated=True,
                                            method="grid_roi" if table else "rapidocr")}
        with _state_lock:
            _last_result[kind] = result
        return result


def sync_orders(force: bool = False) -> dict:
    """同步「当日委托」（force=True 跳过增量门控强制识别）。"""
    return _sync_records("order", force)


def sync_deals(force: bool = False) -> dict:
    """同步「当日成交」（force=True 跳过增量门控强制识别）。"""
    return _sync_records("deal", force)


# ---------------- 同步：资金 ----------------

def _click_text(img, label: str, box: tuple[float, float, float, float]) -> bool:
    if label not in ("资金持仓", "当日委托", "当日成交", "显示资金信息"):
        raise ValueError("仅允许通过文本锚点点击只读导航控件")
    left, top, right, bottom = (int(img.width * box[0]), int(img.height * box[1]),
                                int(img.width * box[2]), int(img.height * box[3]))
    crop = img.crop((left, top, right, bottom))
    hit = next((item for item in em_ocr.ocr_region(crop)
                if label in em_ocr.normalize(item.get("text", ""))
                and 0 <= item["x"] < crop.width and 0 <= item["y"] < crop.height), None)
    if hit is None:
        return False
    import pyautogui

    pane = em_client.find_trade_pane()
    if not pane:
        raise RuntimeError("交易面板已关闭，无法执行文本锚点点击")
    em_client.focus_window(pane)
    rect = em_client.pane_rect(pane)
    pyautogui.click(rect[0] + left + int(hit["x"]), rect[1] + top + int(hit["y"]))
    return True


def _read_account(img):
    """从「资金持仓」页截图解析资金指标（持仓/资金共用同一弹窗，一次截图两用）。

    解析顺序与历史 sync_account 完全一致：
      1. 先走网格资金区（parse_account_metrics）；
      2. 网格命中但「总资产」没读到 → 点「显示资金信息」开关后重截再解析；
      3. 仍读不全（无网格 / 总资产或可用缺失）→ 整窗 OCR 兜底（pick_metrics 主+备两套表头）。

    参数:
        img: 资金持仓页截图（PIL）。
    返回:
        (metrics, items, grid, img_final)；img_final 可能是开关后重截的新图。
    异常:
        RuntimeError: 整窗兜底时识别到「交易密码」，判定未登录。
    """
    metrics, items, grid = em_grid.parse_account_metrics(img, em_ocr.ocr_region)
    if grid is not None and "总资产" not in em_ocr.all_text(items):
        # 资金区在但数值被折叠：点开关展开后重新截图解析
        found_toggle = (_click_text(img, "显示资金信息", (0.55, 0.08, 0.99, 0.35))
                        or _click_text(img, "显示资金信息", (0.60, 0.53, 0.99, 0.615)))
        if found_toggle:
            time.sleep(0.8)
            img, _rect = em_client.capture_pane()
            metrics, items, grid = em_grid.parse_account_metrics(img, em_ocr.ocr_region)
    if grid is None or metrics.get("total") is None or metrics.get("avail") is None:
        # 网格/资金区没读全 → 整窗 OCR 兜底
        grid = None
        items = em_ocr.ocr(img)
        if "交易密码" in em_ocr.all_text(items):
            raise RuntimeError("交易未登录，请先登录后同步资金")
        metrics = em_ocr.pick_metrics(items, {
            "total": "总资产", "avail": "可用", "market_value": "总市值",
            "withdraw": "可取资金", "position_pnl": "持仓盈亏", "day_pnl": "当日参考盈亏",
        })
        backup = em_ocr.pick_metrics(items, {
            "total": "资产总值", "avail": "可用资金", "market_value": "证券市值",
            "withdraw": "可取", "position_pnl": "持仓盈亏", "day_pnl": "当日盈亏",
        })
        for key, value in backup.items():
            metrics.setdefault(key, value)
    return metrics, items, grid, img


def _persist_account(metrics: dict, ts: str):
    """把资金指标写入 em_account，并裁剪只保留最近 500 条。

    参数:
        metrics: 资金指标字典（total/avail/market_value/withdraw/position_pnl/day_pnl）。
        ts: 落库时间字符串。
    """
    with _conn() as c:
        c.execute("""INSERT OR REPLACE INTO em_account
                     (ts,total,avail,market_value,withdraw,position_pnl,day_pnl,raw)
                     VALUES (?,?,?,?,?,?,?,?)""",
                  (ts, metrics.get("total"), metrics.get("avail"), metrics.get("market_value"),
                   metrics.get("withdraw"), metrics.get("position_pnl"), metrics.get("day_pnl"),
                   json.dumps(metrics, ensure_ascii=False)))
        c.execute("DELETE FROM em_account WHERE ts NOT IN "
                  "(SELECT ts FROM em_account ORDER BY ts DESC LIMIT 500)")


def sync_account() -> dict:
    """同步资金信息（总资产 / 可用 / 市值）。

    注意：「显示资金信息」按钮只在“资金持仓”页签的工具栏出现，
    所以在读取资金信息前必须先切回资金持仓页签。解析逻辑已抽到
    :func:`_read_account`，与持仓同步共用（同一弹窗一次截图两用）。
    """
    with em_client.gui_session("同步资金"):
        img, _rect = em_client.capture_pane()
        if not _click_text(img, "资金持仓", (0.02, 0.08, 0.13, 0.65)):
            raise RuntimeError("未定位到「资金持仓」页签，已停止；请确认交易面板可见")
        time.sleep(0.5)
        img, _rect = em_client.capture_pane()
        metrics, items, grid, img = _read_account(img)
        snap = save_snapshot(img)

        if "market_value" not in metrics:
            rows = list_positions()
            if rows:
                metrics["market_value"] = round(sum(
                    (r["num"] or 0) * (r["last"] or r["cost"] or 0) for r in rows), 2)

        if not metrics:
            _log_sync("account", False, "未识别到资金信息，请确认交易已登录且资金面板可见")
            return {"ok": False, "msg": "未识别到资金信息", "snapshot": snap, "metrics": {}}
        if metrics.get("total") is None or metrics.get("avail") is None:
            _log_sync("account", False, "资金信息残缺（总资产或可用未识别），本次不落库")
            return {"ok": False, "msg": "资金信息读取不完整，已保留上次同步结果",
                    "snapshot": snap, "metrics": metrics}

        ts = _now()
        _persist_account(metrics, ts)
        _log_sync("account", True, "同步资金信息成功")
        return {"ok": True, "snapshot": snap, "metrics": metrics, "ts": ts, "as_of": ts,
                "_meta": em_ocr.with_meta(metrics, "account_panel", items, validated=True,
                                          method="grid_roi" if grid else "rapidocr")}


# ---------------- 撤销全部在途委托（A2.7，2026-11-10 实测链路） ----------------
# 交互事实（2026-11-10 00:31 撤单 14729 实测）：
#   - 指令 22 在交易面板打开撤单页：工具栏「撤单C/全撤A/撤买/撤卖/C+刷新」，
#     表格行首是勾选框；「全撤A」= 撤销全部可撤委托；
#   - 点全撤A → 弹「您确定要撤销这笔委托吗？」确认框（按钮是(Y)/否(N)，
#     另有「撤单后继续买入」选项——保持不勾）；
#   - 撤单成功后刷新撤单页显示「暂无撤单数据」。
# 安全设计（与旧项目「22+三连回车全撤」的区别）：每一步 OCR/读回校验，
# 读不到预期立即停止；绝不盲发回车；撤后双重验证（撤单页 + 当日委托读回）。

# 撤单页工具栏/表格区坐标（交易面板 1214x552 基准，OCR 定位优先，坐标兜底）
CANCEL_TOOLBAR_REFRESH_XY = (563, 66)


def cancel_all_orders() -> dict:
    """撤销全部在途（可撤）委托——走「撤单页 → 全撤A → 是(Y) → 双重读回验证」。

    返回:
        {ok, cancelled, remaining, msg, orders_before}。
        ok 判据：撤单页显示「暂无撤单数据」且当日委托读回无未终态单。
    """
    before = pending_orders()
    if not before["orders"]:
        return {"ok": True, "cancelled": 0, "remaining": 0,
                "msg": "当前无在途委托，无需撤销", "orders_before": []}

    import pyautogui

    with em_client.gui_session("撤销全部在途委托"):
        pane = em_client.open_trade_pane()
        # 1) 指令 22 打开撤单页（send_hotkey 会在主窗口发键盘精灵指令）
        r = em_client.send_hotkey("22")
        if not r.get("ok"):
            raise RuntimeError(r.get("msg", "打开撤单界面失败"))
        time.sleep(1.5)

        # 2) OCR 定位工具栏「全撤A」按钮（按文本定位，布局变化也稳）
        em_client.focus_window(pane)
        img = em_client.print_window_capture(pane)
        items = em_ocr.ocr(img)
        text = em_ocr.all_text(items)
        if "暂无撤单数据" in text:
            _log_sync("cancel", True, "撤单页无在途委托（可能已被手动撤销）")
            return {"ok": True, "cancelled": 0, "remaining": 0,
                    "msg": "撤单页已无在途委托（可能刚被手动撤销），本次未执行",
                    "orders_before": [o["code"] for o in before["orders"]]}
        btn = next((it for it in items if "全撤" in it["text"]
                    and it["y"] < 110), None)      # 工具栏区域（表格上方）
        if btn is None:
            raise RuntimeError("撤单页未找到「全撤A」按钮（OCR 未识别），已停止；"
                               "请到客户端手动撤单")
        rect = em_client.pane_rect(pane)
        pyautogui.click(rect[0] + int(btn["x"]), rect[1] + int(btn["y"]))
        time.sleep(1.2)

        # 3) 确认弹窗：读文本必须像撤单确认，点「是(Y)」；「撤单后继续买入」保持不勾
        confirm = em_client.find_confirm_dialog(timeout=4.0)
        if confirm is None:
            raise RuntimeError("点击全撤后未出现确认弹窗，已停止；请到客户端核对")
        from pywinauto.application import Application
        app = Application(backend="uia").connect(handle=confirm)
        dlg = app.window(handle=confirm)
        texts, buttons = [], []
        for child in dlg.descendants():
            try:
                t = child.window_text()
            except Exception:
                continue
            if child.element_info.control_type == "Button":
                buttons.append((t, child))
            elif t and t != "提示":
                texts.append(t)
        dialog_text = " ".join(texts)[:200]
        if "撤" not in dialog_text:
            raise RuntimeError(f"确认弹窗文本异常（不含「撤」字）：{dialog_text}，已停止")
        yes = next((b for t, b in buttons if t and t.startswith("是")), None)
        if yes is None:
            raise RuntimeError(f"确认弹窗无「是(Y)」按钮：{dialog_text}，已停止")
        yes.click_input()
        time.sleep(1.5)

        # 4) 验证一：刷新撤单页，必须显示「暂无撤单数据」
        em_client.focus_window(pane)
        pyautogui.click(rect[0] + CANCEL_TOOLBAR_REFRESH_XY[0],
                        rect[1] + CANCEL_TOOLBAR_REFRESH_XY[1])
        time.sleep(1.2)
        img2 = em_client.print_window_capture(pane)
        text2 = em_ocr.all_text(em_ocr.ocr(img2))
        if "暂无撤单数据" not in text2:
            _log_sync("cancel", False, f"撤单后页面仍显示可撤数据：{text2[:80]}")
            return {"ok": False, "cancelled": 0,
                    "msg": "撤单指令已提交，但撤单页仍显示可撤数据，请到客户端人工核对",
                    "orders_before": [o["code"] for o in before["orders"]]}

    # 5) 验证二：当日委托读回，未终态单必须清零（读回失败如实返回待核对）
    try:
        sync_orders()
        after = pending_orders()
        remaining = len(after["orders"])
    except Exception as exc:
        _log_sync("cancel", False, f"撤单读回验证失败：{exc}")
        return {"ok": False, "cancelled": len(before["orders"]), "remaining": None,
                "msg": f"撤单页已确认清空，但委托读回失败（{exc}），请到客户端核对",
                "orders_before": [o["code"] for o in before["orders"]]}
    n = len(before["orders"])
    if remaining:
        _log_sync("cancel", False, f"撤单后仍有 {remaining} 笔在途")
        return {"ok": False, "cancelled": n - remaining, "remaining": remaining,
                "msg": f"部分撤单成功，仍有 {remaining} 笔在途，请到客户端核对",
                "orders_before": [o["code"] for o in before["orders"]]}
    _log_sync("cancel", True, f"撤销全部在途委托 {n} 笔")
    return {"ok": True, "cancelled": n, "remaining": 0,
            "msg": f"已撤销全部在途委托 {n} 笔（撤单页与当日委托双重验证通过）",
            "orders_before": [o["code"] for o in before["orders"]]}


# ---------------- 一键同步 ----------------

def sync_all() -> dict:
    """依次同步持仓（含资金）、委托、成交（整段持 GUI 锁，不被下单流程插队）。

    需求1：持仓与资金同在「资金持仓」弹窗，sync_positions 已内联解析并落库资金，
    故不再单独跑一遍 sync_account（避免重复切页签/截图/点开关）。仅当持仓同步
    未能带出完整资金时，才补一次独立 sync_account 兜底。

    单个环节失败不影响其它环节，最终汇总返回。
    ok 的判据是「持仓与资金都成功」——这两个是盯盘与止损的数据源。

    返回:
        {ok, results: {环节: 结果/错误}, failed: [环节名]}。
    """
    results = {}
    with em_client.gui_session("一键同步"):
        for name, func in (("positions", sync_positions),
                           ("orders", sync_orders), ("deals", sync_deals)):
            try:
                results[name] = func()
            except Exception as exc:
                log.exception("同步 %s 失败", name)
                _log_sync(name, False, str(exc))
                results[name] = {"ok": False, "msg": str(exc)}
        # 资金状态取自持仓同步的内联结果；未带出完整资金时补一次独立同步兜底
        pos = results.get("positions") or {}
        if pos.get("account_ok"):
            results["account"] = {"ok": True, "metrics": pos.get("account"),
                                  "as_of": pos.get("as_of"), "inline": True}
        else:
            try:
                results["account"] = sync_account()
            except Exception as exc:
                log.exception("同步 account 失败", )
                _log_sync("account", False, str(exc))
                results["account"] = {"ok": False, "msg": str(exc)}
    failed = [k for k, v in results.items() if not (isinstance(v, dict) and v.get("ok"))]
    core_ok = all(k not in failed for k in ("account", "positions"))
    return {"ok": core_ok and not failed, "results": results, "failed": failed,
            "msg": "同步完成" if not failed else f"部分失败：{'、'.join(failed)}（本地保留上次成功数据）"}


# ---------------- 持仓/资金自动同步线程（需求3，2026-12-01） ----------------
# 用户要求：持仓与收益数据每 1 分钟同步一次保证正确性。
# 成本保障：sync_positions(reanchor=False) 走零点击快速路径——页签未变时只做
# 后台 PrintWindow 截图+帧指纹（~100ms），有变化才 OCR（v6 引擎 ~4s）；
# 资金随持仓内联更新（需求1）。非交易时段/客户端未启动/GUI 被占用时自动跳过。
KEY_AUTO_SYNC = "em_auto_sync_enabled"             # 总开关（默认开：用户明确要求）
KEY_AUTO_SYNC_SECONDS = "em_auto_sync_seconds"     # 同步周期（默认 60 秒）
AUTO_SYNC_DEFAULT_SECONDS = 60
_auto_sync_thread: threading.Thread | None = None  # 同步线程句柄
_auto_sync_stop: threading.Event | None = None     # 停止信号
_auto_sync_info = {"last_ts": None, "last_ok": None, "last_msg": ""}  # 最近一轮结果


def auto_sync_config() -> dict:
    """读取自动同步配置（开关 + 周期秒数）。"""
    try:
        seconds = int(config_get(KEY_AUTO_SYNC_SECONDS, AUTO_SYNC_DEFAULT_SECONDS))
    except (TypeError, ValueError):
        seconds = AUTO_SYNC_DEFAULT_SECONDS
    return {"enabled": bool(config_get(KEY_AUTO_SYNC, True)),
            "seconds": seconds if seconds >= 10 else AUTO_SYNC_DEFAULT_SECONDS}


def _auto_sync_loop(stop: threading.Event):
    """自动同步主循环：每周期现读配置（改开关/周期即时生效，无需重启）。"""
    log.info("持仓自动同步线程已启动（默认每 %d 秒一轮，交易时段内执行）",
             AUTO_SYNC_DEFAULT_SECONDS)
    while not stop.is_set():
        cfg = auto_sync_config()
        if stop.wait(cfg["seconds"]):
            break
        if not cfg["enabled"] or not store.is_trading_time():
            continue
        if not em_client.find_main_hwnd():
            continue                      # 客户端未启动：静默跳过（不自动拉起客户端）
        if em_client.gui_busy()["busy"]:
            continue                      # 手动流程占用 GUI：让路，本轮跳过
        try:
            r = sync_positions(reanchor=False)   # 零点击快速路径优先
            _auto_sync_info.update(last_ts=_now(), last_ok=True,
                                   msg=f"{r.get('count', 0)} 条"
                                       + ("（无变化复用）" if r.get("skipped") else ""))
        except Exception as exc:
            # 页签可能被外部切走（reanchor=False 下表格类型校验会拒绝）→ 锚定重试一次
            log.debug("持仓自动同步快速路径失败，改锚定页签重试：%s", exc)
            try:
                r = sync_positions(reanchor=True)
                _auto_sync_info.update(last_ts=_now(), last_ok=True,
                                       msg=f"锚定页签后同步 {r.get('count', 0)} 条")
            except Exception as exc2:
                log.warning("持仓自动同步失败（下轮重试）：%s", exc2)
                _auto_sync_info.update(last_ts=_now(), last_ok=False,
                                       msg=str(exc2)[:120])
    log.info("持仓自动同步线程已退出")


def start_position_auto_sync() -> bool:
    """启动自动同步线程（幂等）；由 server.state 后台服务入口调用。"""
    global _auto_sync_thread, _auto_sync_stop
    if _auto_sync_thread is not None and _auto_sync_thread.is_alive():
        return False
    _auto_sync_stop = threading.Event()
    _auto_sync_thread = threading.Thread(target=_auto_sync_loop, args=(_auto_sync_stop,),
                                         daemon=True, name="em-position-auto-sync")
    _auto_sync_thread.start()
    return True


def stop_position_auto_sync(timeout: float = 5.0) -> bool:
    """停止自动同步线程（服务关停/测试隔离用）；可安全重复调用。"""
    global _auto_sync_thread, _auto_sync_stop
    if _auto_sync_stop is not None:
        _auto_sync_stop.set()
    thread = _auto_sync_thread
    if thread is not None:
        thread.join(max(0.0, timeout))
    _auto_sync_thread = None
    return thread is None or not thread.is_alive()


def set_position_auto_sync(enabled: bool | None = None, seconds: int | None = None) -> dict:
    """更新自动同步配置；周期下限 10 秒（OCR 单轮 ~4s，再快会重叠）。"""
    if enabled is not None:
        config_set(KEY_AUTO_SYNC, bool(enabled))
    if seconds is not None:
        seconds = int(seconds)
        if seconds < 10:
            raise ValueError("自动同步周期不得小于 10 秒")
        config_set(KEY_AUTO_SYNC_SECONDS, seconds)
    return auto_sync_status()


def auto_sync_status() -> dict:
    """自动同步状态（供前端展示：开关/周期/线程存活/最近结果）。"""
    cfg = auto_sync_config()
    return {"ok": True, **cfg,
            "thread_alive": bool(_auto_sync_thread and _auto_sync_thread.is_alive()),
            **_auto_sync_info}


# ---------------- 查询 ----------------

def _age_seconds(ts: str | None) -> int | None:
    """把落库时间字符串换算成「距今多少秒」；解析不了返回 None。"""
    if not ts:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            return max(0, int((datetime.now() - datetime.strptime(ts, fmt)).total_seconds()))
        except ValueError:
            continue
    return None


def list_positions(*, connection=None) -> list:
    """读取本地持仓（已含现价重算的盈亏）。

    num==0 的行是「当日已清仓」，客户端仍会显示以保留当日盈亏，
    这里用 cleared 标记出来，前端不应把它当成在持仓位。
    """
    rows = (connection if connection is not None else _conn()).execute(
        "SELECT code,name,num,avail,cost,buy_price,last,pnl_amt,pnl_pct,"
        "day_pnl,day_pnl_pct,updated_at FROM em_position ORDER BY code").fetchall()
    keys = ["code", "name", "num", "avail", "cost", "buy_price", "last", "pnl_amt",
            "pnl_pct", "day_pnl", "day_pnl_pct", "updated_at"]
    out = []
    for r in rows:
        d = store.row_to_dict(keys, r)
        d["cleared"] = not d["num"]
        d["as_of"] = d["updated_at"]
        d["stale_seconds"] = _age_seconds(d["updated_at"])
        out.append(d)
    return out


def live_held_codes(max_age_seconds: float = 180.0) -> set[str] | None:
    """返回客户端真实在持（num>0）的转债代码集合；数据不新鲜时返回 None。

    用途（止损预警平仓清理，2026-12-01）：止损监控以本函数为「实际持仓」的
    唯一权威来源——em_position 由 1 分钟自动同步线程刷新，卖出/清仓后代码会
    立即离开集合。返回 None 表示同步从未跑或数据过旧（>max_age 秒），调用方
    必须跳过清理与过滤，绝不能把「没同步到」当成「没持仓」而误清预警。

    参数:
        max_age_seconds: 新鲜度上限（默认 180 秒 = 自动同步 3 个周期的容差）。
    返回:
        在持代码集合（可能为空集=确实清仓）；不可判定返回 None。
    """
    row = _conn().execute("SELECT MAX(updated_at) FROM em_position").fetchone()
    if not row or not row[0]:
        return None
    age = _age_seconds(row[0])
    if age is None or age > max_age_seconds:
        return None
    return {str(r[0]) for r in _conn().execute(
        "SELECT code FROM em_position WHERE num > 0")}


def latest_account(*, connection=None):
    """读取最近一次资金快照；没有则返回 None。"""
    row = (connection if connection is not None else _conn()).execute(
        "SELECT ts,total,avail,market_value,withdraw,position_pnl,day_pnl "
        "FROM em_account ORDER BY ts DESC LIMIT 1").fetchone()
    if not row:
        return None
    d = store.row_to_dict(["ts", "total", "avail", "market_value", "withdraw",
                           "position_pnl", "day_pnl"], row)
    d["as_of"] = d["ts"]
    d["stale_seconds"] = _age_seconds(d["ts"])
    return d


# 终态关键字：命中任一即视为该委托已结束（成交/撤单/废单）
_ORDER_DONE = ("已成", "全成", "已撤", "部撤", "全撤", "废单")


def _clean_clock(ts: str | None) -> str:
    """清掉 OCR 在时间里插入的空格（"14: 49:20" -> "14:49:20"）。"""
    return re.sub(r"\s+", "", ts or "")


def pending_orders() -> dict:
    """当日未结束委托 + 冻结数量估算（挂单会占用可用资金/可用券）。

    返回:
        {as_of, stale_seconds, orders:[{code,name,side,price,num,status,ts,
         age_minutes,frozen}], frozen_total, buy_frozen_amount}。
    """
    today = date.today().isoformat()
    rows = _conn().execute(
        "SELECT ts,code,name,side,price,num,status FROM em_order "
        "WHERE trade_date=? ORDER BY id DESC", (today,)).fetchall()
    last = _conn().execute(
        "SELECT ts FROM em_sync_log WHERE kind='order' AND ok=1 ORDER BY id DESC LIMIT 1").fetchone()
    as_of = last[0] if last else None
    orders, frozen_total, buy_amount = [], 0, 0.0
    now = datetime.now()
    for ts, code, name, side, price, num, status in rows:
        status = status or ""
        if any(k in status for k in _ORDER_DONE):
            continue
        clock = _clean_clock(ts)
        age = None
        try:
            age = round((now - datetime.strptime(f"{today} {clock}", "%Y-%m-%d %H:%M:%S")).total_seconds() / 60, 1)
        except ValueError:
            pass
        # 部成时无法从 OCR 得知已成交部分，按全额冻结估算（偏保守，提示用户去客户端核对）
        frozen = int(num or 0)
        orders.append({"code": code, "name": name, "side": side, "price": price,
                       "num": num, "status": status, "ts": clock,
                       "age_minutes": age, "frozen": frozen})
        frozen_total += frozen
        if side and "买" in side and price:
            buy_amount += frozen * float(price)
    return {"as_of": as_of, "stale_seconds": _age_seconds(as_of), "orders": orders,
            "frozen_total": frozen_total, "buy_frozen_amount": round(buy_amount, 2)}


def list_orders(limit: int = 100) -> list:
    """读取当日委托记录（按时间倒序），并暴露 OCR 捕获的券商委托编号。"""
    rows = _conn().execute(
        "SELECT trade_date,ts,code,name,side,price,num,status,order_no,filled_num,"
        "filled_amount,avg_price,market,raw FROM em_order ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    keys = ["trade_date", "ts", "code", "name", "side", "price", "num", "status", "order_no",
            "filled_num", "filled_amount", "avg_price", "market", "raw"]
    out = []
    for r in rows:
        d = store.row_to_dict(keys, r)
        raw = d.pop("raw", None)
        try:
            raw_data = json.loads(raw) if raw else {}
        except (TypeError, ValueError):
            raw_data = {}
        if not isinstance(raw_data, dict):
            raw_data = {}
        d["order_no"] = str(raw_data.get("order_no") or raw_data.get("委托编号") or "").strip()
        d["ts"] = _clean_clock(d["ts"])
        d["pending"] = not any(k in (d["status"] or "") for k in _ORDER_DONE)
        out.append(d)
    return out


def list_deals(limit: int = 100) -> list:
    """读取当日成交记录（按时间倒序）。"""
    rows = _conn().execute(
        "SELECT trade_date,ts,code,name,side,price,num,amount,deal_no,order_no,market,shareholder "
        "FROM em_deal ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    keys = ["trade_date", "ts", "code", "name", "side", "price", "num", "amount", "deal_no",
            "order_no", "market", "shareholder"]
    return [store.row_to_dict(keys, r) for r in rows]


def list_sync_log(limit: int = 50) -> list:
    """读取同步日志（最新在前）。"""
    rows = _conn().execute(
        "SELECT ts,kind,ok,msg FROM em_sync_log ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [{"ts": r[0], "kind": r[1], "ok": bool(r[2]), "msg": r[3]} for r in rows]


def latest_snapshot():
    """返回最近一张截图文件名；没有则 None。

    直接取目录中文件名最大的 png（文件名带毫秒时间戳，天然有序）。
    """
    if not os.path.isdir(SNAPSHOT_DIR):
        return None
    names = [n for n in os.listdir(SNAPSHOT_DIR) if n.lower().endswith(".png")]
    return max(names) if names else None


# ---- GUI 操作审计接线（P2）----
# em_sync 导入 em_client（单向依赖成立），在模块加载时把审计回调注册进
# em_client.gui_session 的结束钩子；所有 GUI 流程（同步/登录/面板操作）
# 自动落 gui_audit 表，供运维页审计。
em_client.set_audit_hook(_audit_gui)
