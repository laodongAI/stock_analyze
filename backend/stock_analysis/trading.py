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
from collections import Counter
import sqlite3
import threading
import time
import traceback
from datetime import datetime
from decimal import Decimal, InvalidOperation
from enum import Enum
from typing import TypedDict

from infrastructure.persistence.sqlite import connect_sqlite

from . import store
from .bonds import comparison_last_ok_age, fetch_comparison
from .bond_trading_rules import validate_quantity
from .bond_lifecycle import load_bond_lifecycle
from .log import get_logger
from .execution_authorization import require_live_submission, authorization_snapshot

log = get_logger("trading")


class TradeMode(str, Enum):
    """交易模式（审计 C15：关键契约用枚举，避免裸字符串拼写漂移）。

    PAPER: 模拟盘，只写本地账本，不碰客户端；
    LIVE:  实盘，真实下单，进程重启后自动回落 PAPER（安全默认）。
    """
    PAPER = "paper"
    LIVE = "live"

    def __str__(self) -> str:
        """让 f-string / 日志 / 文案里都显示纸面值（paper / live）。"""
        return self.value


class OrderSide(str, Enum):
    """下单方向枚举（买入 / 卖出）。"""
    BUY = "buy"
    SELL = "sell"

    def __str__(self) -> str:
        """让日志与拼接文案显示 buy / sell，而不是枚举成员名。"""
        return self.value


class OrderResult(TypedDict, total=False):
    """下单结果契约（模拟与实盘共用，字段含义见 TradeManager.place_order）。

    用 TypedDict 固定字段名，避免前后端各自猜 key（审计 C15）。
    """
    ok: bool                    # 是否成功（实盘只有读回确认才是 True）
    mode: str                   # paper / live
    msg: str                    # 面向用户的中文结果说明
    order_id: int               # 本地审计表 trade_order 的主键
    verify_status: str          # 实盘读回状态：confirmed/failed/unverified
    detail: str                 # 读回或成交明细
    estimated_num: int | None   # 估算张数
    estimated_amount: float | None  # 估算金额（元）
    price: float | None         # 保护价；模拟单为成交价


RATIO_BUTTONS = {"1/4": "1/4仓", "1/3": "1/3仓", "1/2": "1/2仓", "1": "全仓"}
RATIO_FRAC = {"1/4": 0.25, "1/3": 1 / 3, "1/2": 0.5, "1": 1.0}
ORDER_COOLDOWN = 10          # 同代码同方向最短间隔（秒）
STOPLOSS_INTERVAL = 10       # 止损监控轮询（秒）
PAPER_CASH = 10000           # 模拟模式基准资金（元），按仓位比例折算
LOT_SIZE = 10                # 转债 1 手 = 10 张
BOND_COMMISSION = 0.00005    # 转债佣金（单边），无印花税
DEFAULT_MAX_SLIPPAGE = 0.005  # 滑点保护默认阈值：现价相对预估价偏离 0.5% 即拒单（A3.3）
DEFAULT_MAX_QUOTE_AGE_SECONDS = 15  # 实盘下单允许的行情最大年龄；超时 fail-closed

# 客户端确认弹窗里出现这些字样，说明委托被拒绝，不能当成已提交
_ORDER_REJECT_WORDS = ("失败", "错误", "不足", "超出", "超过", "无效", "禁止", "不允许",
                       "未登录", "请先", "不能", "废单", "风险测评", "非交易")

_schema_lock = threading.Lock()
_schema_done = False

# 交易模块的表结构：连接复用 store 的线程内 WAL 连接（全项目单一连接工厂），
# 这里只负责确保自己的三张表存在
_TRADING_SCHEMA = """
CREATE TABLE IF NOT EXISTS trade_order(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, mode TEXT, side TEXT,
  code TEXT, name TEXT, ratio TEXT, status TEXT, msg TEXT);
CREATE TABLE IF NOT EXISTS trade_position(
  code TEXT NOT NULL, name TEXT, cost REAL, num INTEGER, updated_at TEXT,
  mode TEXT NOT NULL DEFAULT 'live', source TEXT NOT NULL DEFAULT 'manual',
  PRIMARY KEY(code, mode));
CREATE TABLE IF NOT EXISTS trade_config(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS trade_order_audit(
  id INTEGER PRIMARY KEY AUTOINCREMENT, order_id INTEGER NOT NULL,
  ts TEXT NOT NULL, action TEXT NOT NULL, from_status TEXT, to_status TEXT,
  reason TEXT NOT NULL DEFAULT '');
"""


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
        dst = connect_sqlite(backup, row_factory=None)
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
    """交易库连接：复用 store 的线程内 WAL 连接，避免两套连接工厂并存。

    建表与持仓表迁移只在进程内做一次（幂等）。
    """
    global _schema_done
    conn = store.connect()
    if not _schema_done:
        with _schema_lock:
            if not _schema_done:
                conn.executescript(_TRADING_SCHEMA)
                conn.commit()
                _migrate_position_table(conn)
                _schema_done = True
    return conn


def config_get(key, default=None):
    """读取交易模块的配置项（存于 trade_config 表，值为 JSON）。

    审计 C12：原私有函数 _config_get 改为公开 API，em_sync 等模块读写
    交易配置时不再引用下划线成员。

    参数:
        key: 配置键名（如 stoploss_enabled）。
        default: 键不存在时返回的默认值。
    返回:
        反序列化后的配置值，或 default。
    """
    row = _conn().execute("SELECT value FROM trade_config WHERE key=?", (key,)).fetchone()
    return json.loads(row[0]) if row else default


def config_set(key, value):
    """写入交易模块的配置项（JSON 序列化后落 trade_config 表）。

    参数:
        key: 配置键名。
        value: 可 JSON 序列化的任意值（bool/数字/字符串等）。
    """
    with _conn() as c:
        c.execute("INSERT OR REPLACE INTO trade_config VALUES (?,?)", (key, json.dumps(value)))


class EMClient:
    """pywinauto 控制东方财富终端。所有 GUI 操作串行，失败不重试。"""

    def __init__(self):
        # pywinauto Application 句柄；None 表示尚未 attach 客户端
        self._app = None

    @property
    def connected(self) -> bool:
        """是否已 attach 到客户端进程（公开只读属性，替代外部访问 _app）。"""
        return self._app is not None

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
        """主窗口 UIA 包装（仅供状态探测；下单流程已改走闪电面板，不依赖此方法）。"""
        if self._app is None:
            raise RuntimeError("客户端未连接：请先在页面顶部客户端引导中启动客户端")
        return self._app.top_window()

    def login_state(self) -> str:
        """login / traded / unknown。窗口级判定（不按键、不输密码）。

        2026-11-10 重写：旧版按主窗口 UIA 找「交易密码 Text / 闪买 Pane」——
        当前客户端版本这些节点不存在（闪电面板是独立自绘对话框），旧逻辑恒返回
        unknown。新逻辑：登录弹窗/验证窗口存在即未登录；交易面板在则用带缓存的
        OCR 状态；面板未开时无法证明已登录，如实返回 unknown（fail-closed）。
        """
        from . import em_client as ec
        if ec.find_login_dialog():
            return "login"
        if ec.find_verify_dialog():
            return "login"      # 验证窗（验证码/短信/证书）视同未登录，需人工
        if ec.find_trade_pane():
            raw = ec.detect_state(ttl=20)
            return {"trade": "traded", "login": "login"}.get(raw, "unknown")
        return "unknown"

    def _read_confirm_dialog(self, hwnd):
        """读取「提示」确认对话框的文本与肯定按钮（标准 #32770，UIA 可读）。

        弹窗文本是判断委托被拒的唯一即时线索（资金不足/超出涨跌幅/未登录等），
        必须读出来，不能一律点确定后当作成功。
        按钮标题实测有「确定」「是(Y)」「否(N)」等变体（下单/撤单弹窗），
        按「确定/是」前缀枚举匹配，不做精确相等比较。
        """
        from pywinauto.application import Application

        try:
            app = Application(backend="uia").connect(handle=hwnd)
            dlg = app.window(handle=hwnd)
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
            btn = None
            for t, b in buttons:
                if t and (t.startswith("确定") or t.startswith("是")):
                    btn = b
                    break
            clean = [t for t in texts if not (t or "").startswith(("是(", "否(", "确定"))]
            return " ".join(clean)[:300], btn
        except Exception as exc:
            log.warning("读取确认弹窗失败：%s", exc)
            return None, None

    def place_order(self, side: str, code: str, ratio: str, price: float | None = None) -> dict:
        """闪电面板下单（2026-11-10 重写）。side: buy/sell，无重试。

        price: 可选保护价。传入时改写面板委托价格并 OCR 回读校验——夜间
        隔夜单/预埋单必须用远离市价的保护价，避免次日开盘按最新价成交。

        实测结论：21/23 打开的闪电面板是独立顶层对话框 FlashTradeDlgDlg（自绘，
        UIA 无子控件），且**主窗口处于标的行情页时打开面板会自动带出
        代码/名称/限价/可买(卖)数量**——旧版「主窗口 UIA 找闪买 Pane + 键盘精灵
        手输代码」的选择器在本版本全部失效，已整体替换。

        新流程（每一步 fail-closed）：
          1. 关掉已有面板 → 主窗口跳到标的页 → 21/23 开面板（自动带码）；
          2. OCR 校验：账户信息（登录态）、面板方向、代码一致性——任一不符立即
             关面板并拒绝；
          3. 可选改写保护价（OCR 回读校验）；
          4. 点仓位按钮 → OCR 回读数量：空/0 拒绝（资金或持仓不足一手）；
          5. 点买入/卖出 → 等待「提示」确认弹窗 → 读文本，命中拒绝词抛错，
             确定按钮缺失抛错，点确定；无弹窗交给 TradeManager.verify_order 读回判定。

        返回:
            {clicked, rejected, dialog_text, qty, price}。clicked 只代表「按钮点下去了」，
            是否真的进了委托队列由 TradeManager 读回客户端确认。
        """
        from . import em_client as ec
        side_text = "买入" if side == "buy" else "卖出"
        hwnd = ec.open_flash_dialog(side, code)     # 含跳标的页与关旧面板
        try:
            # ---- OCR 校验（读不到/对不上都不下单）----
            text, _items = ec.flash_read_text(hwnd)
            if "账户选择" not in text:
                raise RuntimeError("闪电面板未读到账户信息：交易可能未登录，已拒绝下单；"
                                   "请在客户端按 F12 登录交易后重试")
            price_label = "买入价格" if side == "buy" else "卖出价格"
            if price_label not in text:
                raise RuntimeError(f"打开的面板不是{side_text}面板，已拒绝下单")
            if code not in text.replace(" ", ""):
                raise RuntimeError(f"面板带出的代码与目标 {code} 不一致，已拒绝下单"
                                   "（请检查主窗口当前标的页）")
            avail_label = "可买数量" if side == "buy" else "可卖数量"
            if avail_label not in text:
                raise RuntimeError(f"未读到{avail_label}，面板信息不完整，已拒绝下单")

            # 委托面板实际价格必须符合0.001元最小变动单位；不传保护价时校验客户端带出价。
            panel_price_match = re.search(
                rf"{price_label}\s*[:：]?\s*([0-9]+(?:\.[0-9]+)?)", text)
            panel_price = panel_price_match.group(1) if panel_price_match else None
            checked_price = price if price is not None else panel_price
            if checked_price is None:
                raise RuntimeError("未能从交易面板确认委托价格，已拒绝下单")
            try:
                checked_decimal = Decimal(str(checked_price))
            except (InvalidOperation, TypeError, ValueError):
                raise RuntimeError("交易面板委托价格无效，已拒绝下单") from None
            if checked_decimal <= 0 or checked_decimal != checked_decimal.quantize(Decimal("0.001")):
                raise RuntimeError("交易面板委托价格不符合0.001元最小变动单位，已拒绝下单")

            # ---- 可选：改写保护价（OCR 回读校验，失败即拒单）----
            if price is not None:
                if not 0 < float(price) < 100000:
                    raise ValueError(f"保护价 {price} 不合法")
                ec.flash_set_price(hwnd, price)

            # ---- 仓位：点比例按钮并回读数量（空/0 拒绝，资金或持仓不足一手）----
            ec.click_flash(hwnd, *ec.FLASH_RATIO_XY[ratio])
            qty = ec.flash_read_qty(hwnd)
            if qty is None or qty <= 0:
                raise RuntimeError(f"按 {ratio} 折算后委托数量为空或 0，已拒绝下单"
                                   "（资金/持仓不足一手时请调整仓位或到客户端手动下单）")
            available_match = re.search(rf"{avail_label}\s*[:：]?\s*([0-9,]+)", text)
            available_qty = (int(available_match.group(1).replace(",", ""))
                             if available_match else None)
            quantity_rule = validate_quantity(code, side, qty, available_qty)
            if not quantity_rule["allowed"]:
                raise RuntimeError(f"可转债数量规则门禁：{quantity_rule['reason']}")
            log.info("闪电面板就绪：%s %s 仓位=%s 数量=%d 张 价格=%s",
                     side_text, code, ratio, qty, f"{price:.3f}" if price else "自动带出")

            # ---- 提交：点买入/卖出，确认弹窗只处理一次，不递归不重试 ----
            ec.click_flash(hwnd, *ec.FLASH_SUBMIT_XY)
            confirm = ec.find_confirm_dialog(timeout=3.0)
            dialog_text = ""
            if confirm is not None:
                dialog_text, btn = self._read_confirm_dialog(confirm)
                if dialog_text and any(w in dialog_text for w in _ORDER_REJECT_WORDS):
                    # 客户端拒绝：点掉弹窗（恢复界面）后抛错
                    if btn is not None:
                        try:
                            btn.click_input()
                        except Exception:
                            pass
                    raise RuntimeError(f"客户端拒绝委托：{dialog_text}")
                if btn is None:
                    raise RuntimeError(f"确认弹窗没有可点击的「确定」按钮：{dialog_text or '(无文本)'}。"
                                       "已停止自动化，请人工处理")
                try:
                    btn.click_input()
                except Exception as exc:
                    # 点不下去就是没提交，绝不能静默当作成功
                    raise RuntimeError(f"确认弹窗点击失败，委托可能未提交，请到客户端核对：{exc}") from exc
                time.sleep(0.8)
                confirm2 = ec.find_confirm_dialog(timeout=1.5)
                if confirm2 is not None:
                    text2, btn2 = self._read_confirm_dialog(confirm2)
                    # 成功回执（实测 2026-11-10）："委托已成功提交,委托编号:xxx"
                    # 点掉回执弹窗并把编号带回去——这是比 OCR 读回更直接的提交证据
                    if text2 and ("委托已成功提交" in text2 or "委托编号" in text2):
                        if btn2 is not None:
                            try:
                                btn2.click_input()
                            except Exception:
                                pass
                        log.info("客户端回执：%s", text2)
                        return {"clicked": True, "rejected": False,
                                "dialog_text": dialog_text, "receipt": text2,
                                "qty": qty, "price": price}
                    raise RuntimeError(f"确认后仍有弹窗未处理：{text2 or '(无文本)'}。"
                                       "为避免误点，已停止自动化，请到客户端人工核对")
            # 无确认弹窗：部分场景直接进委托队列，交由 TradeManager.verify_order 读回判定
            return {"clicked": True, "rejected": False, "dialog_text": dialog_text,
                    "qty": qty, "price": price}
        except Exception:
            # 异常路径尽量把面板关掉，不留一个带预填数量的危险窗口
            try:
                ec.close_flash_dialog(hwnd)
            except Exception:
                pass
            raise

    @staticmethod
    def _order_fingerprint(row: dict) -> tuple:
        """用于比较委托同步前后的新增记录；不把可变化的委托状态纳入指纹。"""
        order_no = str(row.get("order_no") or "").strip()
        if order_no:
            return ("order_no", order_no)
        try:
            price = round(float(row.get("price") or 0), 3)
        except (TypeError, ValueError):
            price = 0.0
        try:
            num = int(float(row.get("num") or 0))
        except (TypeError, ValueError):
            num = 0
        return (str(row.get("trade_date") or ""), str(row.get("ts") or ""),
                str(row.get("code") or ""), str(row.get("side") or ""), num, price)

    def verify_order(self, side: str, code: str, *, submitted_at: datetime | None = None,
                     baseline_counts: Counter | None = None, expected_num: int | None = None,
                     expected_price: float | None = None, receipt: str | None = None) -> tuple[str, str]:
        """同步委托并验证本次新增记录，禁止仅凭代码/方向/近5分钟旧委托误报成功。

        优先使用客户端成功回执中的委托编号；没有编号时，必须是同步前基线中
        不存在的新增记录，并同时匹配提交时间、数量及可用的委托价格。
        """
        from . import em_sync
        want = "买" if side == "buy" else "卖"
        baseline_counts = baseline_counts or Counter()
        receipt_no = ""
        if receipt:
            import re as _re
            match = _re.search(r"(?:委托编号|委托号)\s*[:：]?\s*([A-Za-z0-9-]+)", receipt)
            receipt_no = match.group(1) if match else ""
        try:
            res = em_sync.sync_orders()
        except Exception as exc:
            log.warning("委托读回失败：%s", exc)
            return "unverified", f"委托读回失败（{exc}），无法确认是否提交成功，请立即到客户端核对"
        if not res.get("ok"):
            return "unverified", "委托读回未成功，无法确认是否提交成功，请立即到客户端核对"
        rows = em_sync.list_orders(200)
        after_counts = Counter(self._order_fingerprint(row) for row in rows)
        remaining = Counter({key: max(0, count - baseline_counts.get(key, 0))
                             for key, count in after_counts.items()})
        new_rows = []
        for row in rows:  # list_orders 为时间倒序
            fingerprint = self._order_fingerprint(row)
            if remaining[fingerprint] > 0:
                new_rows.append(row)
                remaining[fingerprint] -= 1

        now = datetime.now()
        candidates = []
        for row in new_rows:
            if row.get("code") != code or want not in (row.get("side") or ""):
                continue
            if receipt_no and str(row.get("order_no") or "") != receipt_no:
                continue
            try:
                ts = datetime.strptime(f"{row['trade_date']} {row['ts']}", "%Y-%m-%d %H:%M:%S")
            except (ValueError, KeyError, TypeError):
                continue
            if submitted_at is not None and ts < submitted_at.replace(microsecond=0):
                continue
            if (now - ts).total_seconds() > 90 or (now - ts).total_seconds() < -5:
                continue
            if expected_num is not None:
                try:
                    if int(float(row.get("num") or 0)) != int(expected_num):
                        continue
                except (TypeError, ValueError):
                    continue
            if expected_price is not None:
                try:
                    if abs(float(row.get("price") or 0) - float(expected_price)) > 0.002:
                        continue
                except (TypeError, ValueError):
                    continue
            candidates.append(row)

        if len(candidates) != 1:
            reason = "没有找到符合本次提交时间、代码、方向、数量和价格的唯一新增委托" if not candidates else (
                f"匹配到 {len(candidates)} 条候选委托，无法唯一关联本次提交")
            return "unverified", f"{reason}；可能已提交，请立即到客户端核对，系统不会自动重试"
        matched = candidates[0]
        status = str(matched.get("status") or "")
        detail = (f"已读到本次新增委托：{matched['ts']} {matched['side']} "
                  f"{matched['num']}张 @ {matched['price']} 状态「{status}」"
                  + (f" 委托编号 {matched['order_no']}" if matched.get("order_no") else ""))
        if any(word in status for word in ("废单", "拒绝", "失败")):
            return "failed", f"客户端返回废单：{detail}"
        return "confirmed", detail


class PositionRepo:
    """持仓仓储：trade_position 表的唯一读写入口（审计 C13：从 God Object 拆出）。

    只负责数据存取与基础校验，不涉及行情、不下单、不写审计日志，
    方便单独测试与复用（实盘仓 live 与模拟仓 paper 以 (code, mode) 隔离）。
    """

    def get(self, code, mode="live"):
        """读取单只持仓。

        参数:
            code: 6 位转债代码。
            mode: live（实盘）/ paper（模拟）。
        返回:
            {code,name,cost,num,mode,source} 或 None。
        """
        row = _conn().execute(
            "SELECT code,name,cost,num,mode,source FROM trade_position WHERE code=? AND mode=?",
            (code, mode)).fetchone()
        return store.row_to_dict(["code", "name", "cost", "num", "mode", "source"], row)

    def rows(self, mode=None):
        """读取持仓原始行（供上层拼装展示字段）。

        参数:
            mode: None 表示 live/paper 全部返回，否则只返回指定模式。
        返回:
            持仓字典列表（按 updated_at 倒序）。
        """
        if mode:
            sql = ("SELECT code,name,cost,num,updated_at,mode,source FROM trade_position "
                   "WHERE mode=? ORDER BY updated_at DESC")
            args = (mode,)
        else:
            sql = ("SELECT code,name,cost,num,updated_at,mode,source FROM trade_position "
                   "ORDER BY mode DESC, updated_at DESC")
            args = ()
        rows = _conn().execute(sql, args).fetchall()
        keys = ["code", "name", "cost", "num", "updated_at", "mode", "source"]
        return [store.row_to_dict(keys, r) for r in rows]

    def upsert(self, code, name, cost, num, mode="live", source="manual",
               replace=False, updated_at=None):
        """写入持仓。

        参数:
            code/name/cost/num: 持仓基本信息。
            mode: live / paper。
            source: 数据来源（manual/paper/em_sync）。
            replace: False=按加权平均成本累加（本地买入）；
                     True=直接覆盖成本与数量（客户端同步以客户端为准）。
            updated_at: 自定义更新时间；None 表示取当前时间。
        """
        if replace:
            new_cost, new_num = cost, num
        else:
            old = self.get(code, mode)
            if old:
                total = old["num"] + num
                new_cost = (old["cost"] * old["num"] + cost * num) / total
                new_num = total
            else:
                new_cost, new_num = cost, num
        stamp = updated_at or datetime.now().isoformat(timespec="seconds")
        with _conn() as c:
            c.execute("""INSERT INTO trade_position(code,name,cost,num,updated_at,mode,source)
                         VALUES (?,?,?,?,?,?,?)
                         ON CONFLICT(code,mode) DO UPDATE SET name=excluded.name,
                           cost=excluded.cost, num=excluded.num,
                           updated_at=excluded.updated_at, source=excluded.source""",
                      (code, name, round(new_cost, 4), new_num, stamp, mode, source))

    def reduce(self, code, num, mode="live"):
        """减少持仓数量；减到 0 及以下时删除该行。

        参数:
            code: 转债代码。
            num: 要减少的张数。
            mode: live / paper。
        """
        old = self.get(code, mode)
        if not old:
            return
        left = old["num"] - num
        with _conn() as c:
            if left <= 0:
                c.execute("DELETE FROM trade_position WHERE code=? AND mode=?", (code, mode))
            else:
                c.execute("UPDATE trade_position SET num=?, updated_at=? WHERE code=? AND mode=?",
                          (left, datetime.now().isoformat(timespec="seconds"), code, mode))

    def delete(self, code, mode=None):
        """删除持仓（mode 为 None 时删除该代码的全部模式）。"""
        with _conn() as c:
            if mode:
                c.execute("DELETE FROM trade_position WHERE code=? AND mode=?", (code, mode))
            else:
                c.execute("DELETE FROM trade_position WHERE code=?", (code,))


class PaperBroker:
    """模拟盘撮合器：只改本地账本，绝不触碰客户端（审计 C13 拆出）。

    依赖 PositionRepo 完成持仓变更；价格与张数由调用方的 estimate 结果提供，
    保证模拟盘与实盘使用同一套折算口径。
    """

    def __init__(self, repo: PositionRepo):
        """构造模拟撮合器。

        参数:
            repo: 持仓仓储实例。
        """
        self.repo = repo

    def execute(self, side, code, name, ratio, est) -> dict:
        """执行一笔模拟买卖。

        参数:
            side: buy / sell。
            code: 转债代码。
            name: 转债名称（仅用于日志/提示）。
            ratio: 仓位比例键（1/4、1/3、1/2、1）。
            est: 下单前估算结果，至少包含 price / num / amount。
        返回:
            {msg, num}：成交说明与成交张数。
        异常:
            ValueError: 拿不到价格、折算不足一手、卖出无持仓等。
        """
        price = est["price"]
        if price is None or price <= 0:
            raise ValueError(f"拿不到 {code} 的实时价格，模拟单无法成交")
        if side == "buy":
            num = est["num"] or 0
            if num <= 0:
                raise ValueError("模拟资金折算后不足一手（10张）")
            self.repo.upsert(code, name, price, num, mode="paper", source="paper")
            msg = f"模拟买入 {num} 张 @ {price:.3f}"
        else:
            pos = self.repo.get(code, "paper")
            if not pos:
                raise ValueError(f"模拟持仓中没有 {code}（真实持仓请在实盘模式下卖出）")
            num = est["num"] or 0
            # 折算不足一手时不能回退成「全部卖出」——那会把 1/4 仓变成清仓
            if num <= 0:
                if ratio == "1":
                    num = pos["num"]
                else:
                    raise ValueError(f"持仓 {pos['num']} 张按 {ratio} 折算不足一手（10张），"
                                     f"请改用更大仓位或全仓卖出")
            num = min(num, pos["num"])
            self.repo.reduce(code, num, mode="paper")
            msg = f"模拟卖出 {num} 张 @ {price:.3f}"
        return {"msg": msg, "num": num}


class TradeManager:
    """交易管理：模式开关、下单校验、持仓、止损提醒。"""

    def __init__(self):
        self.client = EMClient()
        self.mode = TradeMode.PAPER              # 重启永远回到模拟，不持久化 live
        # 审计 C13：持仓存取与模拟撮合拆为独立协作者，管理器只做编排
        self.positions = PositionRepo()
        self.paper = PaperBroker(self.positions)
        # 止损配置先给默认值，首次真正用到时才读库（审计 C14：import 期不建表/连库）
        self.stoploss_enabled = False
        self.stoploss_pct = 2.0
        self._cfg_loaded = False
        self._cfg_lock = threading.Lock()
        self._last_order = {}
        self._lock = threading.Lock()
        self.pnl_cache = {}                      # code -> {price, pnl_pct}
        self.monitor_error = None
        self._monitor_thread = None
        self._monitor_stop_event = threading.Event()
        self._monitor_lock = threading.Lock()

    def _ensure_config(self):
        """首次使用时从配置表加载止损设置（幂等，线程安全）。

        审计 C14：原实现在 __init__ 里直接读库，导致 import trading 就会建库建表。
        现在把读库推迟到真正需要配置的地方（监控线程启动、状态查询）。
        """
        if self._cfg_loaded:
            return
        with self._cfg_lock:
            if self._cfg_loaded:
                return
            self.stoploss_enabled = config_get("stoploss_enabled", False)
            self.stoploss_pct = config_get("stoploss_pct", 2.0)
            self._cfg_loaded = True
            log.debug("止损配置已加载：enabled=%s pct=%.2f",
                      self.stoploss_enabled, self.stoploss_pct)

    # ---------- 模式与止损配置 ----------
    def set_mode(self, mode: str):
        """切换交易模式（只接受 paper / live，其它值直接拒绝）。

        参数:
            mode: 目标模式字符串；内部规范化为 TradeMode 枚举。
        """
        try:
            target = TradeMode(mode)
        except ValueError as exc:
            raise ValueError("非法模式") from exc
        if target is TradeMode.LIVE:
            require_live_submission()
        self.mode = target

    def set_stoploss(self, enabled: bool, pct: float):
        if not 0.1 <= pct <= 30:
            raise ValueError("止损比例需在 0.1% ~ 30% 之间")
        self.stoploss_enabled = bool(enabled)
        self.stoploss_pct = float(pct)
        config_set("stoploss_enabled", self.stoploss_enabled)
        config_set("stoploss_pct", self.stoploss_pct)

    # ---------- 下单 ----------
    def estimate(self, side: str, code: str, ratio: str, num: int | None = None,
                 price: float | None = None) -> dict:
        """下单前估算价格/数量/金额/费用，供确认弹窗展示（避免盲下）。

        参数:
            side: buy/sell。
            code: 6 位转债代码。
            ratio: 仓位比例。
            num: 显式指定张数；不传则按仓位折算。
        返回:
            {price, num, amount, fee, ratio, basis}；价格拿不到时 price 为 None。
        """
        price = float(price) if price is not None else self._bond_price(code)
        frac = RATIO_FRAC[ratio]
        basis = "指定保护价" if price is not None else "现价"
        if num is not None:
            est = int(num)
        elif side == "buy":
            if self.mode == "live":
                # 实盘买入按客户端可用资金折算；拿不到资金就只给比例，不给虚假张数
                from . import em_sync
                acct = em_sync.latest_account()
                avail = acct.get("avail") if acct else None
                if avail and price:
                    est = int(float(avail) * frac / price / LOT_SIZE) * LOT_SIZE
                    basis = f"可用资金 {float(avail):.2f} × {ratio}"
                else:
                    est = None
                    basis = f"客户端可用资金未知，实际张数由客户端按 {ratio} 决定"
            else:
                est = int(PAPER_CASH * frac / price / LOT_SIZE) * LOT_SIZE if price else None
                basis = f"模拟资金 {PAPER_CASH} × {ratio}"
        else:
            pos = self.positions.get(code, str(self.mode))
            held = pos["num"] if pos else 0
            est = int(held * frac / LOT_SIZE) * LOT_SIZE
            if ratio == "1":
                est = held                      # 全仓卖出必须清干净，不受整手折算截断
            basis = f"持仓 {held} 张 × {ratio}"
        amount = round(est * price, 2) if est is not None and price else None
        fee = round(max(amount * BOND_COMMISSION, 0), 2) if amount is not None else None
        # A3.3：把滑点保护阈值一并返回，前端确认框明确展示「偏离超过多少会拒单」
        quote_age = comparison_last_ok_age()
        lifecycle = load_bond_lifecycle(code) if self.mode == "live" else None
        return {"price": price, "num": est, "amount": amount, "fee": fee,
                "ratio": ratio, "basis": basis,
                "source_age_seconds": quote_age,
                "max_quote_age_seconds": int(config_get("max_quote_age_seconds",
                                                       DEFAULT_MAX_QUOTE_AGE_SECONDS)),
                "max_slippage_pct": float(config_get("max_slippage_pct", DEFAULT_MAX_SLIPPAGE)),
                "lifecycle": lifecycle}

    def place_order(self, side: str, code: str, ratio: str,
                    num: int | None = None, price: float | None = None,
                    expect_price: float | None = None) -> OrderResult:
        """下单入口（模拟/实盘分流，安全校验全部前置）。

        参数:
            side/code/ratio/num/price: 同 estimate。
            expect_price: 用户在确认框看到的预估价格；传入时启用滑点保护，
                现价相对它偏离超过 max_slippage_pct 直接拒单（A3.3）。
        """
        if self.mode == "live":
            require_live_submission()
        if side not in (OrderSide.BUY, OrderSide.SELL):
            raise ValueError("非法买卖方向")
        if not re.fullmatch(r"\d{6}", code):
            raise ValueError("代码需为6位数字")
        if ratio not in RATIO_BUTTONS:
            raise ValueError("仓位比例需为 1/4、1/3、1/2 或 1")
        # 开盘 15 分钟观察期（用户规则 2026-11-20）：9:30~9:45 只观察不买入。
        # 卖出/止损不受限——风控离场必须随时可走。
        if side == OrderSide.BUY and store.in_opening_window():
            raise ValueError("开盘15分钟观察期（9:30~9:45）禁止买入：先观察，"
                             "待 9:45 首根15分钟K线收线后按「开盘上行观察」信号决策")
        if num is not None:
            quantity_rule = validate_quantity(code, side, int(num))
            if not quantity_rule["allowed"]:
                raise ValueError(f"可转债数量规则门禁：{quantity_rule['reason']}")
        if price is not None:
            try:
                limit_price = Decimal(str(price))
            except (InvalidOperation, TypeError, ValueError):
                raise ValueError("保护价必须是有效数字") from None
            if not Decimal("0") < limit_price < Decimal("100000"):
                raise ValueError("保护价需在 0 ~ 100000 之间")
            if limit_price != limit_price.quantize(Decimal("0.001")):
                raise ValueError("可转债申报价格最小变动单位为 0.001 元，请调整价格精度")
        # A3.3 滑点保护：用户确认时看到的预估价格与提交瞬间的现价偏离过大 → 拒单，
        # 避免「确认的是 100.0，实际按 101.5 成交」这类看不见的滑点损失
        if expect_price is not None:
            try:
                expect = float(expect_price)
            except (TypeError, ValueError):
                raise ValueError("预估价格非法") from None
            if not 0 < expect < 100000:
                raise ValueError("预估价格需在 0 ~ 100000 之间")
            try:
                current = self._bond_price(code)
            except Exception as exc:
                log.warning("滑点保护取价失败 %s：%s", code, exc)
                current = None
            if current is None:
                raise ValueError("无法获取现价，滑点保护无法校验，已拒绝下单（请稍后重试）")
            limit = float(config_get("max_slippage_pct", DEFAULT_MAX_SLIPPAGE))
            drift = current / expect - 1
            if abs(drift) > limit:
                raise ValueError(
                    f"滑点超限：现价 {current:.3f} 相对预估 {expect:.3f} 偏离 "
                    f"{drift * 100:+.2f}%，超过阈值 {limit * 100:.2f}%，已拒单（请刷新价格后重试）")
            log.info("滑点校验通过 %s %s：预估 %.3f / 现价 %.3f / 偏离 %+.3f%%",
                     side, code, expect, current, drift * 100)
        with self._lock:
            key = (side, code)
            if self.mode == "live":
                unresolved = _conn().execute(
                    "SELECT id,ts,status FROM trade_order WHERE mode='live' AND code=? "
                    "AND status IN ('已点击未确认','状态不确定') ORDER BY id DESC LIMIT 1",
                    (code,),
                ).fetchone()
                if unresolved:
                    raise ValueError(
                        f"存在尚未核实的实盘委托 #{unresolved[0]}（{unresolved[2]}，{unresolved[1]}），"
                        "为防止重复下单，已锁定该标的。请先同步当日委托/成交并核对客户端，"
                        "再通过人工核实流程解除锁定。"
                    )
            if time.time() - self._last_order.get(key, 0) < ORDER_COOLDOWN:
                raise ValueError(f"同代码同方向 {ORDER_COOLDOWN} 秒内请勿重复下单")
            if self.mode == "live" and not store.is_trading_time():
                raise ValueError("非交易时段禁止实盘下单")
            if self.mode == "live":
                quote_age = comparison_last_ok_age()
                max_quote_age = int(config_get("max_quote_age_seconds",
                                               DEFAULT_MAX_QUOTE_AGE_SECONDS))
                if quote_age is None or quote_age > max_quote_age:
                    age_text = "未知" if quote_age is None else f"{quote_age:.1f}秒"
                    raise ValueError(
                        f"行情已过期或不可确认（行情源最近成功 {age_text}，允许最大 "
                        f"{max_quote_age}秒），为避免使用陈旧价格，已阻止实盘下单")
                # 生命周期门禁在交易时段与行情新鲜度检查之后执行，保持既有拒单语义。
                # 仍位于客户端连接/点击之前；门禁拒绝不消耗重复下单冷却。
                lifecycle = load_bond_lifecycle(code)
                if side == OrderSide.BUY and lifecycle.get("block_buy"):
                    reasons = "；".join(lifecycle.get("blockers") or [])
                    raise ValueError(f"生命周期风险门禁：禁止新增买入。{reasons}")
                if side == OrderSide.SELL and lifecycle.get("block_sell"):
                    reasons = "；".join(lifecycle.get("blockers") or [])
                    raise ValueError(f"生命周期风险门禁：当前证券状态不允许卖出。{reasons}")
            self._last_order[key] = time.time()
        name = self._bond_name(code)
        est = self.estimate(side, code, ratio, num, price=price)
        if self.mode == "paper":
            # 审计 C13：模拟撮合交给 PaperBroker，管理器只负责记审计与组装返回
            fill = self.paper.execute(side, code, name, ratio, est)
            order_id = self._log_order("paper", side, code, name, ratio, "模拟成交", fill["msg"])
            return {"ok": True, "mode": TradeMode.PAPER.value, "msg": fill["msg"],
                    "order_id": order_id, "verify_status": "confirmed", "detail": fill["msg"],
                    "estimated_num": fill["num"], "estimated_amount": est["amount"]}
        from .em_client import gui_session
        from . import em_sync
        try:
            # 点击、基线快照、提交与读回共用 GUI 互斥，避免后台同步或其他窗口操作插入。
            with gui_session(f"实盘下单 {side} {code}"):
                self.client.ensure_connected()
                baseline = em_sync.list_orders(200)
                baseline_counts = Counter(EMClient._order_fingerprint(row) for row in baseline)
                submitted_at = datetime.now()  # 紧贴真实点击时间，缩小误匹配窗口
                client_result = self.client.place_order(side, code, ratio, price=price) or {}
                actual_num = client_result.get("qty") or est.get("num")
                actual_price = client_result.get("price") or price
                verify_status, detail = self.client.verify_order(
                    side, code, submitted_at=submitted_at, baseline_counts=baseline_counts,
                    expected_num=actual_num, expected_price=actual_price,
                    receipt=client_result.get("receipt"))
        except Exception as e:
            # GUI 提交链路异常可能发生在点击之后；没有可证明的“未提交”证据时必须锁定标的。
            message = f"交易客户端操作异常，提交状态无法证明：{str(e)[:260]}"
            self._log_order("live", side, code, name, ratio, "状态不确定", message)
            raise RuntimeError(message + "。请核对客户端当日委托/成交，核实前禁止重复下单。") from e
        status = {"confirmed": "已确认委托", "failed": "废单",
                  "unverified": "已点击未确认"}[verify_status]
        order_id = self._log_order("live", side, code, name, ratio, status, detail)
        # 只有读回确认才算成功；未确认必须让前端弹强警告，绝不显示绿色成功
        ok = verify_status == "confirmed"
        msg = {"confirmed": f"实盘委托已确认：{detail}",
               "failed": f"实盘委托被拒绝：{detail}",
               "unverified": f"⚠ 已点击下单但未能确认结果：{detail}"}[verify_status]
        if verify_status == "failed":
            raise RuntimeError(msg)
        log.info("实盘下单 %s %s 结果=%s", side, code, verify_status)
        return {"ok": ok, "mode": TradeMode.LIVE.value, "msg": msg, "order_id": order_id,
                "verify_status": verify_status, "detail": detail,
                "estimated_num": est["num"], "estimated_amount": est["amount"],
                "price": price}

    def _log_order(self, mode, side, code, name, ratio, status, msg) -> int:
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with _conn() as c:
            cur = c.execute(
                "INSERT INTO trade_order(ts,mode,side,code,name,ratio,status,msg) VALUES (?,?,?,?,?,?,?,?)",
                (now, mode, side, code, name, ratio, status, msg))
            order_id = int(cur.lastrowid)
            c.execute(
                "INSERT INTO trade_order_audit(order_id,ts,action,from_status,to_status,reason) "
                "VALUES (?,?,?,?,?,?)",
                (order_id, now, "created", None, status, str(msg)[:500]))
            return order_id

    def resolve_unverified_order(self, order_id: int, resolution: str, reason: str) -> dict:
        """人工核实不确定委托；必须明确确认券商客户端的当日委托/成交结果。"""
        if resolution not in ("submitted", "not_submitted"):
            raise ValueError("resolution 只能是 submitted 或 not_submitted")
        reason = str(reason or "").strip()
        if len(reason) < 8:
            raise ValueError("人工核实原因至少填写 8 个字符")
        with _conn() as c:
            row = c.execute(
                "SELECT status,mode,code FROM trade_order WHERE id=?", (int(order_id),)
            ).fetchone()
            if not row:
                raise ValueError("委托审计记录不存在")
            old_status, mode, code = row
            if mode != "live" or old_status not in ("已点击未确认", "状态不确定"):
                raise ValueError("该委托不是待人工核实的实盘委托")
            new_status = "人工核实-委托存在" if resolution == "submitted" else "人工核实-未提交"
            now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            c.execute(
                "UPDATE trade_order SET status=?,msg=msg || ? WHERE id=?",
                (new_status, f"；人工核实：{reason}", int(order_id)))
            c.execute(
                "INSERT INTO trade_order_audit(order_id,ts,action,from_status,to_status,reason) "
                "VALUES (?,?,?,?,?,?)",
                (int(order_id), now, f"manual_{resolution}", old_status, new_status, reason))
        return {"ok": True, "order_id": int(order_id), "code": code,
                "status": new_status, "msg": "已记录人工核实结果"}

    def list_orders(self, limit=100):
        rows = _conn().execute(
            "SELECT id,ts,mode,side,code,name,ratio,status,msg FROM trade_order ORDER BY id DESC LIMIT ?",
            (limit,)).fetchall()
        return [store.row_to_dict(["id", "ts", "mode", "side", "code", "name", "ratio", "status", "msg"], r)
                for r in rows]

    def list_order_audit(self, order_id: int, limit: int = 100) -> list[dict]:
        """读取单笔委托的不可变操作审计事件。"""
        rows = _conn().execute(
            "SELECT id,order_id,ts,action,from_status,to_status,reason "
            "FROM trade_order_audit WHERE order_id=? ORDER BY id DESC LIMIT ?",
            (int(order_id), max(1, min(int(limit), 500))),
        ).fetchall()
        keys = ["id", "order_id", "ts", "action", "from_status", "to_status", "reason"]
        return [store.row_to_dict(keys, row) for row in rows]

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

    def add_position(self, code, cost, num, mode="live"):
        """手工添加/加仓一笔持仓（成本>0、数量为整手）。"""
        if not re.fullmatch(r"\d{6}", code):
            raise ValueError("代码需为6位数字")
        if mode not in ("live", "paper"):
            raise ValueError("持仓归属需为 live 或 paper")
        if cost <= 0 or num <= 0 or num % LOT_SIZE != 0:
            raise ValueError("成本需>0，数量需为10的整数倍（转债1手10张）")
        self.positions.upsert(code, self._bond_name(code), cost, int(num), mode=mode)

    def delete_position(self, code, mode=None):
        """删除持仓（mode 为空表示该代码的全部模式）。"""
        self.positions.delete(code, mode)

    def import_em_positions(self) -> dict:
        """把「持仓同步」页最近一次客户端同步的真实持仓导入止损监控表。

        语义：以客户端为准覆盖 live 仓（成本/数量 REPLACE）；模拟仓不受影响；
        本地 live 多出的（同步里没有）不自动删，由返回值提示人工对账。
        """
        try:
            rows = _conn().execute(
                "SELECT code, name, cost, num, updated_at FROM em_position WHERE num > 0").fetchall()
        except Exception as exc:
            raise ValueError("尚无同步持仓：请先在「持仓同步」页对客户端执行一次同步") from exc
        if not rows:
            raise ValueError("同步持仓为空：请先在「持仓同步」页执行同步")
        # 同步数据本身可能已过期，导入前必须让用户知道数据是什么时候的
        as_of = max((r[4] or "" for r in rows), default="")
        age = None
        try:
            age = int((datetime.now() - datetime.strptime(as_of, "%Y-%m-%d %H:%M:%S")).total_seconds())
        except ValueError:
            pass
        if age is not None and age > 1800:
            raise ValueError(f"客户端持仓同步已是 {age // 60} 分钟前的数据，过于陈旧，拒绝导入。"
                             f"请先重新执行一次持仓同步")
        imported = []
        for code, name, cost, num, _updated in rows:
            if not code or not cost or not num:
                continue
            # 以客户端为准：replace=True 直接覆盖成本/数量，updated_at 保留同步时间
            self.positions.upsert(str(code), str(name or code), float(cost), int(num),
                                  mode="live", source="em_sync", replace=True, updated_at=as_of)
            imported.append(str(code))
        local = {r["code"] for r in self.positions.rows("live")}
        extra = sorted(local - set(imported))
        self._log_order("import", "import", "-", "持仓同步", "-", "导入成功",
                        f"从客户端同步导入 {len(imported)} 只真实持仓（数据时间 {as_of}）")
        return {"ok": True, "imported": imported, "extra_local": extra, "as_of": as_of,
                "msg": f"已导入 {len(imported)} 只真实持仓（客户端数据时间 {as_of}）"
                       + (f"；本地另有 {len(extra)} 只 live 持仓同步里没有"
                          f"（{','.join(extra[:6])}），如已清仓请手动删除" if extra else "")}

    def list_positions(self, mode=None):
        """持仓列表（含现价盈亏、止损价、冻结张数、数据新鲜度）。

        参数:
            mode: 只看 live / paper；None 表示两者都返回（前端按 mode 区分展示）。
        """
        rows = self.positions.rows(mode)
        frozen = self._frozen_map()
        out = []
        for r in rows:
            code, name, cost, num = r["code"], r["name"], r["cost"], r["num"]
            pmode, source, updated = r["mode"], r["source"], r["updated_at"]
            cached = self.pnl_cache.get(code) or {}
            price = cached.get("price")
            price_as_of = cached.get("ts")
            if price is None:
                price = self._bond_price(code)
                price_as_of = datetime.now().isoformat(timespec="seconds")
            pnl_pct = round((price / cost - 1) * 100, 2) if price else None
            age = None
            try:
                age = int((datetime.now() - datetime.fromisoformat(updated)).total_seconds())
            except (ValueError, TypeError):
                pass
            out.append({"code": code, "name": name, "cost": cost, "num": num,
                        "mode": pmode, "source": source,
                        "price": price, "price_as_of": price_as_of, "pnl_pct": pnl_pct,
                        "pnl_amt": round((price - cost) * num, 2) if price else None,
                        "stop_price": round(cost * (1 - self.stoploss_pct / 100), 3),
                        "frozen_num": frozen.get(code, 0) if pmode == "live" else 0,
                        "as_of": updated, "stale_seconds": age,
                        "updated_at": updated})
        return out

    def _frozen_map(self) -> dict:
        """在途卖单冻结的张数（按代码汇总），用于提示「可用少于持仓」。"""
        try:
            from . import em_sync
            out = {}
            for o in em_sync.pending_orders()["orders"]:
                if o["side"] and "卖" in o["side"]:
                    out[o["code"]] = out.get(o["code"], 0) + (o["frozen"] or 0)
            return out
        except Exception as exc:
            log.debug("读取冻结张数失败：%s", exc)
            return {}

    def reconcile(self) -> dict:
        """本地 live 持仓与客户端最近一次同步持仓对账。

        返回:
            {as_of, stale_seconds, matched, diff:[{code,local_num,client_num,kind}], msg}。
        """
        from . import em_sync
        client = {r["code"]: r for r in em_sync.list_positions() if not r["cleared"]}
        local = {r["code"]: r for r in self.list_positions("live")}
        if not client:
            return {"ok": False, "as_of": None, "stale_seconds": None, "diff": [],
                    "msg": "客户端尚无同步持仓，请先在「持仓同步」页执行同步后再对账"}
        as_of = max((r["as_of"] or "" for r in client.values()), default="")
        diff = []
        for code in sorted(set(client) | set(local)):
            # 客户端行与本地行（避免使用 l 作为变量名，ruff E741）
            cli, loc = client.get(code), local.get(code)
            if cli and not loc:
                diff.append({"code": code, "name": cli["name"], "local_num": 0,
                             "client_num": cli["num"], "kind": "本地缺失"})
            elif loc and not cli:
                diff.append({"code": code, "name": loc["name"], "local_num": loc["num"],
                             "client_num": 0, "kind": "客户端已清仓"})
            elif cli and loc and (cli["num"] != loc["num"] or abs((cli["cost"] or 0) - loc["cost"]) > 0.01):
                diff.append({"code": code, "name": loc["name"], "local_num": loc["num"],
                             "client_num": cli["num"], "kind": "数量或成本不一致"})
        try:
            age = int((datetime.now() - datetime.strptime(as_of, "%Y-%m-%d %H:%M:%S")).total_seconds())
        except ValueError:
            age = None
        return {"ok": True, "as_of": as_of, "stale_seconds": age,
                "matched": len(local) - sum(1 for d in diff if d["local_num"]),
                "diff": diff,
                "msg": "本地与客户端持仓一致" if not diff else f"发现 {len(diff)} 处差异，请核对后决定是否重新导入"}

    # ---------- 止损监控（仅提醒） ----------
    def start_monitor(self, alert_fn, clear_fn=None):
        """启动止损监控线程（幂等：已有线程不重复启动）。

        审计 C14：配置在此处才从库里加载，保证 import 期不碰数据库。

        参数:
            alert_fn: 推送预警回调（engine.push）。
            clear_fn: 平仓清理回调（engine.clear_alerts_for_closed_positions），
                每轮把「不再持有的券」的历史止损预警从预警流移除；None=不清理。
        """
        self._ensure_config()
        with self._monitor_lock:
            if self._monitor_thread is not None and self._monitor_thread.is_alive():
                return False
            self._monitor_stop_event.clear()
            self._monitor_thread = threading.Thread(
                target=self._monitor_loop, args=(alert_fn, clear_fn), daemon=True,
                name="trade-stoploss-monitor")
            self._monitor_thread.start()
        return True

    def stop_monitor(self, timeout: float = 10.0) -> bool:
        """停止真实持仓止损提醒线程；只停止提醒，不触发任何交易动作。"""
        self._monitor_stop_event.set()
        thread = self._monitor_thread
        if thread is None:
            return True
        thread.join(max(0.0, float(timeout)))
        stopped = not thread.is_alive()
        if stopped:
            self._monitor_thread = None
        return stopped

    def _monitor_loop(self, alert_fn, clear_fn=None):
        while not self._monitor_stop_event.is_set():
            try:
                if self.stoploss_enabled and store.is_trading_time():
                    # 只监控真实持仓：模拟仓混进来会对不存在的亏损发止损提醒，
                    # 更糟的是让用户以为真实持仓已被监控
                    positions = _conn().execute(
                        "SELECT code,name,cost,num FROM trade_position WHERE mode='live' AND num>0").fetchall()
                    # 平仓校验（2026-12-01 用户报告「持仓为0还提示止损」）：
                    # trade_position 是导入快照，卖出后可能滞后；以 em_position
                    # （客户端 1 分钟自动同步）为实际持仓权威，过滤已卖出的券。
                    # live_held_codes 返回 None=同步不新鲜/从未跑，此时不改数据不误清。
                    held = None
                    try:
                        from . import em_sync
                        held = em_sync.live_held_codes()
                    except Exception as exc:
                        log.debug("平仓校验读取实际持仓失败（本轮按 trade_position 处理）：%s", exc)
                    if positions and held is not None:
                        positions = [p for p in positions if str(p[0]) in held]
                    if positions:
                        comp = fetch_comparison().set_index("code")
                        for code, name, cost, num in positions:
                            if code not in comp.index:
                                continue
                            price = float(comp.loc[code, "price"])
                            if price <= 0:
                                continue
                            pnl = (price / cost - 1) * 100
                            self.pnl_cache[code] = {"price": price, "pnl_pct": round(pnl, 2),
                                                    "ts": datetime.now().isoformat(timespec="seconds")}
                            if pnl <= -self.stoploss_pct:
                                # 保存止损触发当时的报价与账户成本证据；旧版止损记录不会被补造。
                                captured_at = datetime.now().isoformat(timespec="seconds")
                                quote_snapshot = dict(comp.loc[code])
                                risk_snapshot = {
                                    "schema_version": 1,
                                    "snapshot_type": "stoploss_alert_context",
                                    "replay_capability": "context_only",
                                    "captured_at": captured_at,
                                    "source_as_of": quote_snapshot.get("as_of"),
                                    "code": code,
                                    "quote": quote_snapshot,
                                    "position": {
                                        "mode": "live", "cost": float(cost),
                                        "quantity": int(num), "market_price": float(price),
                                        "pnl_pct": round(float(pnl), 2),
                                        "stoploss_pct": float(self.stoploss_pct),
                                    },
                                    "source_frames": {},
                                    "limitations": [
                                        "保存止损触发时的比价表报价、账户成本和持仓数量。",
                                        "该记录没有分钟K线输入，仅能回看止损触发证据，不能重放完整技术指标。",
                                    ],
                                }
                                # 拆成多段字符串，避免超长行（ruff E501）
                                alert_fn(code, name, "止损提醒",
                                         f"现价{price:.3f} 成本{cost:.3f} 亏{pnl:.2f}% "
                                         f"已达止损线-{self.stoploss_pct:.1f}%"
                                         f"（持仓{num}张，仅提醒，请手动决策）",
                                         datetime.now().strftime("%Y-%m-%d"), risk_snapshot)
                    # 已卖出的券：把它残留的历史止损预警从预警流/库/去重表清掉，
                    # 顶部止损条带随之消失。held 为空集（确实清仓）也要执行。
                    if clear_fn is not None and held is not None:
                        try:
                            clear_fn(held)
                        except Exception as exc:
                            log.debug("平仓止损预警清理失败（忽略）：%s", exc)
                self.monitor_error = None
            except Exception:
                self.monitor_error = traceback.format_exc(limit=2)
                log.error("止损监控异常：%s", self.monitor_error)
            if self._monitor_stop_event.wait(STOPLOSS_INTERVAL):
                break

    def status(self) -> dict:
        self._ensure_config()   # 审计 C14：配置按需加载，import 期不读库
        from . import singleton
        connected = self.client.connected
        state = None
        if connected:
            try:
                state = self.client.login_state()
            except Exception:
                state = "unknown"
        try:
            from . import em_sync
            pending_count = len(em_sync.pending_orders()["orders"])
        except Exception:
            pending_count = 0
        try:
            from .bond_terms import terms_ready
            terms_ok = terms_ready()
        except Exception:
            terms_ok = False
        inst = singleton.instance_info()
        return {"connected": connected, "login_state": state, "mode": str(self.mode),
                "execution_authorization": authorization_snapshot(),
                "stoploss_enabled": self.stoploss_enabled, "stoploss_pct": self.stoploss_pct,
                "monitor_error": self.monitor_error, "trading": store.is_trading_time(),
                "pending_count": pending_count, "terms_ready": terms_ok,
                "instance": "single" if inst["owner"] else "duplicate",
                "instance_pid": inst["pid"], **em_client_busy()}


def em_client_busy() -> dict:
    """GUI 占用状态（客户端模块不可用时降级为「未知」，不阻断状态接口）。"""
    try:
        from .em_client import gui_busy
        return gui_busy()
    except Exception:
        return {"busy": False, "owner": None, "seconds": 0.0}


manager = TradeManager()
