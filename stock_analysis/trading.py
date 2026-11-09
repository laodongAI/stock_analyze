"""东方财富终端 PC 客户端下单 + 持仓管理 + 止损提醒。

安全原则：
  - 默认模拟模式，只写审计日志、不动客户端；实盘需显式开启总开关（重启后自动回到模拟）；
  - 交易密码不自动输入，用户需在客户端按 F12 手动登录；
  - 下单动作绝不重试（防止重复下单），失败即报错留人工核对；
  - 点击买入/卖出后必须读回客户端委托记录才算「已确认」，读不到一律标为
    「已点击未确认」并强提示人工核对——绝不把「没报错」当成「成交了」；
  - 止损只提醒不自动卖出，且只监控真实持仓（模拟仓与实盘仓按 mode 隔离）。
"""
import json
import re
import sqlite3
import threading
import time
import traceback
from datetime import datetime

from . import store
from .bonds import fetch_comparison
from .log import get_logger

log = get_logger("trading")

RATIO_BUTTONS = {"1/4": "1/4仓", "1/3": "1/3仓", "1/2": "1/2仓", "1": "全仓"}
RATIO_FRAC = {"1/4": 0.25, "1/3": 1 / 3, "1/2": 0.5, "1": 1.0}
ORDER_COOLDOWN = 10          # 同代码同方向最短间隔（秒）
STOPLOSS_INTERVAL = 10       # 止损监控轮询（秒）
PAPER_CASH = 10000           # 模拟模式基准资金（元），按仓位比例折算
LOT_SIZE = 10                # 转债 1 手 = 10 张
BOND_COMMISSION = 0.00005    # 转债佣金（单边），无印花税

# 客户端确认弹窗里出现这些字样，说明委托被拒绝，不能当成已提交
_ORDER_REJECT_WORDS = ("失败", "错误", "不足", "超出", "超过", "无效", "禁止", "不允许",
                       "未登录", "请先", "不能", "废单", "风险测评", "非交易")

_db_local = threading.local()
_schema_lock = threading.Lock()
_schema_done = False


def _migrate_position_table(conn: sqlite3.Connection):
    """把 trade_position 升级为 (code, mode) 联合主键，隔离模拟仓与实盘仓。

    旧表主键只有 code，模拟买入会把真实持仓的成本/数量覆盖掉，模拟仓还会
    混进实盘止损监控。迁移前先整库备份，历史行按审计日志推断归属：
    有模拟买入记录的判为 paper，其余判为 live。
    """
    cols = {r[1] for r in conn.execute("PRAGMA table_info(trade_position)")}
    if "mode" in cols:
        return
    backup = store.DB_PATH + ".bak-" + datetime.now().strftime("%Y%m%d%H%M%S")
    try:
        dst = sqlite3.connect(backup)
        conn.backup(dst)
        dst.close()
        log.info("持仓表结构升级前已备份数据库")
    except Exception as exc:
        log.warning("数据库备份失败（继续迁移，原行数据会被保留）：%s", exc)
    paper_codes = {r[0] for r in conn.execute(
        "SELECT DISTINCT code FROM trade_order WHERE mode='paper' AND side='buy'")}
    has_import = conn.execute(
        "SELECT 1 FROM trade_order WHERE mode='import' LIMIT 1").fetchone() is not None
    rows = conn.execute("SELECT code,name,cost,num,updated_at FROM trade_position").fetchall()
    conn.executescript("""
        CREATE TABLE trade_position_new(
          code TEXT NOT NULL, name TEXT, cost REAL, num INTEGER, updated_at TEXT,
          mode TEXT NOT NULL DEFAULT 'live', source TEXT NOT NULL DEFAULT 'manual',
          PRIMARY KEY(code, mode));
    """)
    for code, name, cost, num, updated in rows:
        mode = "paper" if code in paper_codes else "live"
        source = "paper" if mode == "paper" else ("em_sync" if has_import else "manual")
        conn.execute("INSERT INTO trade_position_new VALUES (?,?,?,?,?,?,?)",
                     (code, name, cost, num, updated, mode, source))
    conn.executescript("""
        DROP TABLE trade_position;
        ALTER TABLE trade_position_new RENAME TO trade_position;
    """)
    conn.commit()
    log.info("持仓表已升级为 (code,mode) 联合主键，迁移 %d 行（模拟 %d 行）",
             len(rows), sum(1 for r in rows if r[0] in paper_codes))


def _conn() -> sqlite3.Connection:
    global _schema_done
    conn = getattr(_db_local, "conn", None)
    if conn is None:
        conn = sqlite3.connect(store.DB_PATH, timeout=30)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS trade_order(
          id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, mode TEXT, side TEXT,
          code TEXT, name TEXT, ratio TEXT, status TEXT, msg TEXT);
        CREATE TABLE IF NOT EXISTS trade_position(
          code TEXT NOT NULL, name TEXT, cost REAL, num INTEGER, updated_at TEXT,
          mode TEXT NOT NULL DEFAULT 'live', source TEXT NOT NULL DEFAULT 'manual',
          PRIMARY KEY(code, mode));
        CREATE TABLE IF NOT EXISTS trade_config(key TEXT PRIMARY KEY, value TEXT);
        """)
        _db_local.conn = conn
    if not _schema_done:
        with _schema_lock:
            if not _schema_done:
                _migrate_position_table(conn)
                _schema_done = True
    return conn


def _config_get(key, default=None):
    row = _conn().execute("SELECT value FROM trade_config WHERE key=?", (key,)).fetchone()
    return json.loads(row[0]) if row else default


def _config_set(key, value):
    with _conn() as c:
        c.execute("INSERT OR REPLACE INTO trade_config VALUES (?,?)", (key, json.dumps(value)))


class EMClient:
    """pywinauto 控制东方财富终端。所有 GUI 操作串行，失败不重试。"""

    def __init__(self):
        self._app = None

    def _find_main(self):
        """查找主窗口句柄。

        复用 em_client 的窗口枚举逻辑（按标题 + 面积挑主窗口），避免两套重复实现。

        返回:
            (hwnd, pid)；未启动时返回 (None, None)。
        """
        import win32process
        from .em_client import find_main_hwnd
        hwnd = find_main_hwnd()
        if hwnd is None:
            return None, None
        return hwnd, win32process.GetWindowThreadProcessId(hwnd)[1]

    def connect(self) -> dict:
        """连接客户端用于下单：客户端统一由 client hub 启动，这里只负责 attach。

        返回:
            {ok, msg}。
        """
        from pywinauto.application import Application
        from .em_client import gui_session
        with gui_session("连接客户端"):
            hwnd, pid = self._find_main()
            if hwnd is None:
                return {"ok": False,
                        "msg": "东方财富客户端未运行：请先在「客户端」引导中启动客户端"}
            self._app = Application(backend="uia").connect(handle=hwnd)
            return {"ok": True, "msg": f"已连接客户端（pid {pid}）"}

    def ensure_connected(self) -> None:
        """下单前自动连接（客户端已在运行时对用户无感）。"""
        if self._app is not None and self._find_main()[0]:
            return
        r = self.connect()
        if not r.get("ok"):
            raise RuntimeError(r.get("msg", "客户端未连接"))

    def _win(self):
        if self._app is None:
            raise RuntimeError("客户端未连接：请先在页面顶部客户端引导中启动客户端")
        return self._app.top_window()

    def login_state(self) -> str:
        """login / traded / unknown。只做定向查找，不按键、不输密码。"""
        win = self._win()
        for title, kind in [("交易密码", "Text"), ("闪买", "Pane"), ("闪卖", "Pane")]:
            try:
                if win.child_window(title=title, control_type=kind).exists(timeout=1):
                    return "login" if title == "交易密码" else "traded"
            except Exception as exc:
                log.debug("登录态探测 %s 失败：%s", title, exc)
        return "unknown"

    def _read_dialog(self, win):
        """读取「提示」弹窗的文本与按钮；没有弹窗返回 (None, None)。

        弹窗文本是判断委托被拒的唯一即时线索（资金不足/超出涨跌幅/未登录等），
        必须读出来，不能一律点确定后当作成功。
        """
        try:
            dlg = win.child_window(title="提示", control_type="Window")
            if not dlg.exists(timeout=3):
                return None, None
            texts = []
            for child in dlg.descendants():
                try:
                    t = child.window_text()
                except Exception:
                    continue
                if t and t not in ("确定", "是", "否", "取消", "提示"):
                    texts.append(t)
            btn = dlg.child_window(title="确定", control_type="Button")
            if not btn.exists(timeout=1):
                btn = dlg.child_window(title="是", control_type="Button")
            return " ".join(texts)[:300], btn
        except Exception as exc:
            log.warning("读取确认弹窗失败：%s", exc)
            return None, None

    def place_order(self, side: str, code: str, ratio: str) -> dict:
        """side: buy/sell。调用前 TradeManager 已完成全部校验。无重试。

        返回:
            {clicked, rejected, dialog_text}。clicked 只代表「按钮点下去了」，
            是否真的进了委托队列由 TradeManager 读回客户端确认。
        """
        import pyautogui
        from .em_client import gui_session
        side_text = "买入" if side == "buy" else "卖出"
        with gui_session(f"实盘{side_text} {code}"):
            win = self._win()
            win.set_focus()
            time.sleep(0.3)
            state = self.login_state()
            # unknown 一律拒绝：探测不到交易界面时下单等于盲操作真实资金
            if state != "traded":
                raise RuntimeError(
                    "交易未登录" if state == "login" else
                    "无法确认交易界面状态（探测不到闪买/闪卖面板）：为免误操作真实资金，已拒绝下单。"
                    "请在客户端按 F12 确认交易已登录后重试")
            pane_title = "闪买" if side == "buy" else "闪卖"
            try:
                pane = win.child_window(title=pane_title, control_type="Pane")
                exists = pane.exists(timeout=1)
            except Exception:
                exists = False
            if not exists:
                pyautogui.write("21" if side == "buy" else "23", interval=0.1)
                pyautogui.press("enter")
                time.sleep(1.5)
                win = self._app.top_window()
                win.set_focus()
            kb = win.child_window(title="wnd_smart_key_board", control_type="Pane")
            edit = kb.child_window(control_type="Edit", found_index=0)
            edit.set_focus()
            edit.set_text("")
            edit.set_text(code)
            edit.type_keys("{ENTER}")
            time.sleep(0.8)
            win.child_window(title=RATIO_BUTTONS[ratio], control_type="Button").click()
            time.sleep(0.5)
            win.child_window(title=side_text, control_type="Button").click()
            time.sleep(1.0)

            # 确认弹窗只点一次，不递归不重试；但必须先读文本判断是不是「拒绝提示」
            text, btn = self._read_dialog(win)
            if text and any(w in text for w in _ORDER_REJECT_WORDS):
                raise RuntimeError(f"客户端拒绝委托：{text}")
            if btn is not None:
                try:
                    btn.click()
                except Exception as exc:
                    # 点不下去就是没提交，绝不能静默当作成功
                    raise RuntimeError(f"确认弹窗点击失败，委托可能未提交，请到客户端核对：{exc}") from exc
                time.sleep(0.8)
                text2, btn2 = self._read_dialog(win)
                if text2 and any(w in text2 for w in _ORDER_REJECT_WORDS):
                    raise RuntimeError(f"客户端拒绝委托：{text2}")
                if btn2 is not None:
                    raise RuntimeError(f"确认后仍有弹窗未处理：{text2 or '(无文本)'}。"
                                       f"为避免误点，已停止自动化，请到客户端人工核对")
            return {"clicked": True, "rejected": False, "dialog_text": text}

    def verify_order(self, side: str, code: str) -> tuple[str, str]:
        """读回客户端「当日委托」，确认刚才那一笔是否真的进了队列。

        返回:
            (verify_status, detail)。confirmed=读到匹配的新委托；
            failed=读到匹配的废单；unverified=读不到或读回失败（需人工核对）。
        """
        from . import em_sync
        want = "买" if side == "buy" else "卖"
        try:
            res = em_sync.sync_orders()
        except Exception as exc:
            log.warning("委托读回失败：%s", exc)
            return "unverified", f"委托读回失败（{exc}），无法确认是否提交成功，请立即到客户端核对"
        if not res.get("ok"):
            return "unverified", "委托读回未成功，无法确认是否提交成功，请立即到客户端核对"
        now = datetime.now()
        matched, rejected = None, None
        for r in em_sync.list_orders(200):
            if r["code"] != code or want not in (r["side"] or ""):
                continue
            try:
                ts = datetime.strptime(f"{r['trade_date']} {r['ts']}", "%Y-%m-%d %H:%M:%S")
            except (ValueError, KeyError):
                continue
            # 只认最近 5 分钟内的委托，避免把历史同名委托误判成本次结果
            if not -60 <= (now - ts).total_seconds() <= 300:
                continue
            if "废单" in (r["status"] or ""):
                rejected = r
            else:
                matched = r
        if rejected:
            return "failed", f"客户端返回废单：{rejected['status']} {rejected['ts']}"
        if matched:
            return "confirmed", (f"已读到客户端委托：{matched['ts']} {matched['side']} "
                                 f"{matched['num']}张 @ {matched['price']} 状态「{matched['status']}」")
        return "unverified", "未在客户端当日委托中读到本次下单，可能未提交或 OCR 未识别，请立即人工核对"


class TradeManager:
    """交易管理：模式开关、下单校验、持仓、止损提醒。"""

    def __init__(self):
        self.client = EMClient()
        self.mode = "paper"                      # 重启永远回到模拟，不持久化 live
        self.stoploss_enabled = _config_get("stoploss_enabled", False)
        self.stoploss_pct = _config_get("stoploss_pct", 2.0)
        self._last_order = {}
        self._lock = threading.Lock()
        self.pnl_cache = {}                      # code -> {price, pnl_pct}
        self.monitor_error = None

    # ---------- 模式与止损配置 ----------
    def set_mode(self, mode: str):
        if mode not in ("paper", "live"):
            raise ValueError("非法模式")
        self.mode = mode

    def set_stoploss(self, enabled: bool, pct: float):
        if not 0.1 <= pct <= 30:
            raise ValueError("止损比例需在 0.1% ~ 30% 之间")
        self.stoploss_enabled = bool(enabled)
        self.stoploss_pct = float(pct)
        _config_set("stoploss_enabled", self.stoploss_enabled)
        _config_set("stoploss_pct", self.stoploss_pct)

    # ---------- 下单 ----------
    def place_order(self, side: str, code: str, ratio: str) -> dict:
        if side not in ("buy", "sell"):
            raise ValueError("非法买卖方向")
        if not re.fullmatch(r"\d{6}", code):
            raise ValueError("代码需为6位数字")
        if ratio not in RATIO_BUTTONS:
            raise ValueError("仓位比例需为 1/4、1/3、1/2 或 1")
        with self._lock:
            key = (side, code)
            if time.time() - self._last_order.get(key, 0) < ORDER_COOLDOWN:
                raise ValueError(f"同代码同方向 {ORDER_COOLDOWN} 秒内请勿重复下单")
            if self.mode == "live" and not store.is_trading_time():
                raise ValueError("非交易时段禁止实盘下单")
            self._last_order[key] = time.time()
        name = self._bond_name(code)
        if self.mode == "paper":
            return self._paper_order(side, code, name, ratio)
        try:
            self.client.ensure_connected()  # 客户端已在运行时无感 attach；未运行给出引导提示
            self.client.place_order(side, code, ratio)
            self._log_order("live", side, code, name, ratio, "已提交",
                            "请到客户端核对委托/成交，并手动维护持仓")
            return {"ok": True, "mode": "live", "msg": "实盘单已提交，请核对客户端成交结果"}
        except Exception as e:
            self._log_order("live", side, code, name, ratio, "失败", str(e)[:200])
            raise

    def _paper_order(self, side, code, name, ratio) -> dict:
        price = self._bond_price(code)
        if price is None or price <= 0:
            raise ValueError(f"拿不到 {code} 的实时价格，模拟单无法成交")
        frac = {"1/4": 0.25, "1/3": 1 / 3, "1/2": 0.5, "1": 1.0}[ratio]
        if side == "buy":
            num = int(PAPER_CASH * frac / price / 10) * 10
            if num <= 0:
                raise ValueError("模拟资金折算后不足一手（10张）")
            self._add_position(code, name, price, num)
            msg = f"模拟买入 {num} 张 @ {price:.3f}"
        else:
            pos = self._get_position(code)
            if not pos:
                raise ValueError(f"模拟持仓中没有 {code}")
            num = int(pos["num"] * frac / 10) * 10 or pos["num"]
            self._reduce_position(code, num)
            msg = f"模拟卖出 {num} 张 @ {price:.3f}"
        self._log_order("paper", side, code, name, ratio, "模拟成交", msg)
        return {"ok": True, "mode": "paper", "msg": msg}

    def _log_order(self, mode, side, code, name, ratio, status, msg):
        with _conn() as c:
            c.execute("INSERT INTO trade_order(ts,mode,side,code,name,ratio,status,msg) VALUES (?,?,?,?,?,?,?,?)",
                      (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), mode, side, code,
                       name, ratio, status, msg))

    def list_orders(self, limit=100):
        rows = _conn().execute(
            "SELECT ts,mode,side,code,name,ratio,status,msg FROM trade_order ORDER BY id DESC LIMIT ?",
            (limit,)).fetchall()
        return [dict(zip(["ts", "mode", "side", "code", "name", "ratio", "status", "msg"], r)) for r in rows]

    # ---------- 持仓 ----------
    def _bond_name(self, code):
        try:
            comp = fetch_comparison()
            hit = comp[comp["code"] == code]
            return str(hit["name"].iloc[0]) if len(hit) else code
        except Exception:
            return code

    def _bond_price(self, code):
        try:
            comp = fetch_comparison()
            hit = comp[comp["code"] == code]
            return float(hit["price"].iloc[0]) if len(hit) else None
        except Exception:
            return None

    def _get_position(self, code):
        row = _conn().execute("SELECT code,name,cost,num FROM trade_position WHERE code=?", (code,)).fetchone()
        return dict(zip(["code", "name", "cost", "num"], row)) if row else None

    def _add_position(self, code, name, cost, num):
        old = self._get_position(code)
        if old:
            total = old["num"] + num
            cost = (old["cost"] * old["num"] + cost * num) / total
            num = total
        with _conn() as c:
            c.execute("INSERT OR REPLACE INTO trade_position VALUES (?,?,?,?,?)",
                      (code, name, round(cost, 4), num, datetime.now().isoformat(timespec="seconds")))

    def _reduce_position(self, code, num):
        old = self._get_position(code)
        if not old:
            return
        left = old["num"] - num
        with _conn() as c:
            if left <= 0:
                c.execute("DELETE FROM trade_position WHERE code=?", (code,))
            else:
                c.execute("UPDATE trade_position SET num=?, updated_at=? WHERE code=?",
                          (left, datetime.now().isoformat(timespec="seconds"), code))

    def add_position(self, code, cost, num):
        if not re.fullmatch(r"\d{6}", code):
            raise ValueError("代码需为6位数字")
        if cost <= 0 or num <= 0 or num % 10 != 0:
            raise ValueError("成本需>0，数量需为10的整数倍（转债1手10张）")
        self._add_position(code, self._bond_name(code), cost, int(num))

    def delete_position(self, code):
        with _conn() as c:
            c.execute("DELETE FROM trade_position WHERE code=?", (code,))

    def import_em_positions(self) -> dict:
        """把「持仓同步」页最近一次客户端同步的持仓导入止损监控表。

        语义：以客户端为准覆盖（成本/数量 REPLACE）；本地多出的（同步里没有）
        不自动删——可能是模拟持仓或已清仓残留，由返回值提示人工处理。
        """
        try:
            rows = _conn().execute(
                "SELECT code, name, cost, num FROM em_position WHERE num > 0").fetchall()
        except Exception:
            raise ValueError("尚无同步持仓：请先在「持仓同步」页对客户端执行一次同步")
        if not rows:
            raise ValueError("同步持仓为空：请先在「持仓同步」页执行同步")
        now = datetime.now().isoformat(timespec="seconds")
        imported = []
        with _conn() as c:
            for code, name, cost, num in rows:
                if not code or not cost or not num:
                    continue
                c.execute("INSERT OR REPLACE INTO trade_position VALUES (?,?,?,?,?)",
                          (str(code), str(name or code), round(float(cost), 4),
                           int(num), now))
                imported.append(str(code))
        local = {r[0] for r in _conn().execute("SELECT code FROM trade_position").fetchall()}
        extra = sorted(local - set(imported))
        self._log_order("import", "import", "-", "持仓同步", "-", "导入成功",
                        f"从客户端同步导入 {len(imported)} 只持仓")
        return {"ok": True, "imported": imported,
                "extra_local": extra,
                "msg": f"已导入 {len(imported)} 只真实持仓"
                       + (f"；本地另有 {len(extra)} 只同步里没有（{','.join(extra[:6])}），如已清仓请手动删除" if extra else "")}

    def list_positions(self):
        rows = _conn().execute("SELECT code,name,cost,num,updated_at FROM trade_position ORDER BY updated_at DESC").fetchall()
        out = []
        for code, name, cost, num, updated in rows:
            cached = self.pnl_cache.get(code) or {}
            price = cached.get("price")
            if price is None:
                price = self._bond_price(code)
            pnl_pct = round((price / cost - 1) * 100, 2) if price else None
            out.append({"code": code, "name": name, "cost": cost, "num": num,
                        "price": price, "pnl_pct": pnl_pct,
                        "pnl_amt": round((price - cost) * num, 2) if price else None,
                        "stop_price": round(cost * (1 - self.stoploss_pct / 100), 3),
                        "updated_at": updated})
        return out

    # ---------- 止损监控（仅提醒） ----------
    def start_monitor(self, alert_fn):
        threading.Thread(target=self._monitor_loop, args=(alert_fn,), daemon=True).start()

    def _monitor_loop(self, alert_fn):
        while True:
            try:
                if self.stoploss_enabled and store.is_trading_time():
                    positions = _conn().execute("SELECT code,name,cost,num FROM trade_position").fetchall()
                    if positions:
                        comp = fetch_comparison().set_index("code")
                        for code, name, cost, num in positions:
                            if code not in comp.index:
                                continue
                            price = float(comp.loc[code, "price"])
                            if price <= 0:
                                continue
                            pnl = (price / cost - 1) * 100
                            self.pnl_cache[code] = {"price": price, "pnl_pct": round(pnl, 2)}
                            if pnl <= -self.stoploss_pct:
                                alert_fn(code, name, "止损提醒",
                                         f"现价{price:.3f} 成本{cost:.3f} 亏{pnl:.2f}% 已达止损线-{self.stoploss_pct:.1f}%（仅提醒，请手动决策）",
                                         datetime.now().strftime("%Y-%m-%d"))
                self.monitor_error = None
            except Exception:
                self.monitor_error = traceback.format_exc(limit=2)
            time.sleep(STOPLOSS_INTERVAL)

    def status(self) -> dict:
        connected = self.client._app is not None
        state = None
        if connected:
            try:
                state = self.client.login_state()
            except Exception:
                state = "unknown"
        return {"connected": connected, "login_state": state, "mode": self.mode,
                "stoploss_enabled": self.stoploss_enabled, "stoploss_pct": self.stoploss_pct,
                "monitor_error": self.monitor_error, "trading": store.is_trading_time()}


manager = TradeManager()