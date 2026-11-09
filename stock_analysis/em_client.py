# -*- coding: utf-8 -*-
"""东方财富终端 GUI 控制：窗口定位、F12 打开交易面板、截图、自动登录、页签切换。

实测结论（决定了本模块的实现方式）：
  - 主窗口标题「东方财富终端」，类名以 ``Afx:`` 开头；
  - 交易面板是主窗口的子窗口：标题「东方财富证券」、类名 ``#32770``、约 1214x552；
  - 面板内部全部自绘，UIA 读不到控件，剪贴板/右键/数据导出都拿不到数据，
    因此只能“截图 + OCR”（见 :mod:`stock_analysis.em_ocr`）；
  - 面板内坐标以面板左上角为原点，下列常量均为实测值；
  - 两次登录：第一次是行情登录（客户端自己会记住账号，AutoLogon=1），
    第二次是交易登录（橙色卡片，需资金账号 + 交易密码）。

安全边界：
  - 本模块只会点击“登录”按钮与页签/资金信息按钮，绝不点击买入、卖出、全仓等交易按钮；
  - 密码只从内存传入，日志中不出现账号与密码明文；
  - 所有 GUI 操作串行（模块级锁），避免多请求同时抢占鼠标键盘。
"""
import ctypes
import os
import subprocess
import threading
import time
from contextlib import contextmanager

import win32con
import win32gui
from PIL import ImageGrab

from . import em_ocr
from .log import get_logger

# 模块日志器
log = get_logger("em_client")

# 客户端主窗口标题
CLIENT_TITLE = "东方财富终端"
# 交易面板窗口标题（主窗口的子窗口）
TRADE_PANE_TITLE = "东方财富证券"
# 交易面板最小有效尺寸，用于排除同名小弹窗
PANE_MIN_W, PANE_MIN_H = 600, 300
# 行情主窗口最小有效尺寸：启动瞬间会先出现 480x310 的闪屏（标题同为「东方财富终端」），
# 用尺寸下限把它排除掉，避免把闪屏当主窗口去按 F12
MAIN_MIN_W, MAIN_MIN_H = 900, 600
# 交易登录弹窗最小尺寸：启动闪屏约 480x310，登录弹窗约 558x385，用下限区分两者
LOGIN_MIN_W, LOGIN_MIN_H = 520, 330
# 实测基准尺寸：下列面板内坐标都是在这个尺寸下量出来的
BASE_W, BASE_H = 1214, 552

# ---- 面板内坐标（左上角为原点，实测值） ----
LOGIN_ACCOUNT_XY = (604, 237)     # 资金账号输入框中心
LOGIN_PASSWORD_XY = (600, 277)    # 交易密码输入框中心
LOGIN_SUBMIT_XY = (599, 377)      # 「登录」按钮中心
TAB_POSITION_XY = (257, 389)      # 「资金持仓」页签（OCR 实测文本中心）
TAB_ORDER_XY = (344, 389)         # 「当日委托」页签
TAB_DEAL_XY = (431, 389)          # 「当日成交」页签
FUND_TOGGLE_XY = (1053, 394)      # 「显示资金信息」按钮（仅资金持仓页签有此按钮）

# ---- 交易登录弹窗（客户端重启后按 F12 先弹出这个 558x385 的独立窗口）----
# 弹窗标题与主窗口同名（CLIENT_TITLE），只能靠类名 #32770 + 尺寸区间区分
DIALOG_W, DIALOG_H = 558, 385     # 实测弹窗尺寸（基准坐标对应的尺寸）
DLG_ACCOUNT_XY = (290, 155)       # 资金账号输入框中心
DLG_PASSWORD_XY = (290, 204)      # 交易密码输入框中心
DLG_SUBMIT_XY = (280, 300)        # 「登录」按钮中心

# GUI 操作串行锁：同一时刻只允许一个流程动鼠标键盘
gui_lock = threading.RLock()
# 界面状态缓存：(时间戳, 状态)，避免 status 轮询反复跑 OCR
_state_cache = (0.0, "unknown")
# 当前占用 GUI 的流程名与起始时间，供前端展示「客户端操作中，请勿动鼠标键盘」
_gui_owner = None
_gui_since = 0.0
_gui_depth = 0
# 等待 GUI 锁的最长时间：卡死的流程不能把 HTTP 请求永久挂住
GUI_LOCK_TIMEOUT = 90.0


@contextmanager
def gui_session(name: str, timeout: float = GUI_LOCK_TIMEOUT):
    """整段 GUI 流程的互斥入口。

    与直接用 gui_lock 的区别：持锁期间对外暴露占用者，前端可据此禁用所有
    GUI 按钮；并且获取锁有超时，避免一个卡住的流程拖死全部请求。
    可重入（同一线程嵌套调用只记最外层流程名）。

    参数:
        name: 流程名，用于占用提示与日志。
        timeout: 等待锁的秒数，超时抛 TimeoutError。
    """
    global _gui_owner, _gui_since, _gui_depth
    if not gui_lock.acquire(timeout=timeout):
        raise TimeoutError(f"客户端正被「{_gui_owner or '其它流程'}」占用，请稍后再试")
    if _gui_depth == 0:
        _gui_owner, _gui_since = name, time.time()
        log.info("GUI 流程开始：%s", name)
    _gui_depth += 1
    try:
        yield
    finally:
        _gui_depth -= 1
        if _gui_depth == 0:
            log.info("GUI 流程结束：%s（%.1fs）", name, time.time() - _gui_since)
            _gui_owner, _gui_since = None, 0.0
        gui_lock.release()


def gui_busy() -> dict:
    """GUI 占用状态（只读，不加锁，供状态轮询）。"""
    owner = _gui_owner
    return {"busy": owner is not None, "owner": owner,
            "seconds": round(time.time() - _gui_since, 1) if owner else 0.0}


def ensure_dpi_aware():
    """把当前进程设为 DPI 感知。

    不设置的话，系统会对窗口坐标做缩放，导致截图区域与点击位置整体偏移。
    """
    try:
        # 2 = PROCESS_PER_MONITOR_DPI_AWARE，多屏不同缩放比下最准确
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        log.debug("已设置进程 DPI 感知（per-monitor）")
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
            log.debug("已设置进程 DPI 感知（system）")
        except Exception as exc:
            log.warning("设置 DPI 感知失败：%s", exc)


# 模块导入即生效：必须在任何截图/点击之前完成
ensure_dpi_aware()


def _window_area(hwnd) -> int:
    """返回窗口面积（用于同名窗口里挑出真正的主窗口）。"""
    try:
        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        return max(0, right - left) * max(0, bottom - top)
    except Exception:
        return 0


def find_main_hwnd():
    """查找东方财富终端主窗口句柄。

    只有尺寸达到 MAIN_MIN_W x MAIN_MIN_H 的同名窗口才算主窗口：
    客户端启动前几秒会先出现一个 480x310 的启动闪屏，标题同样是「东方财富终端」，
    如果把它当主窗口去按 F12，按键会被闪屏吞掉，导致“按了 F12 没反应”。

    返回:
        窗口句柄 int；未启动（或仍在启动闪屏阶段）时返回 None。
    """
    found = []

    def _enum(hwnd, _param):
        """EnumWindows 回调：收集标题匹配且尺寸达标的可见窗口。"""
        if not win32gui.IsWindowVisible(hwnd) or win32gui.GetWindowText(hwnd) != CLIENT_TITLE:
            return True
        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        if (right - left) >= MAIN_MIN_W and (bottom - top) >= MAIN_MIN_H:
            found.append(hwnd)
        return True

    win32gui.EnumWindows(_enum, None)
    if not found:
        # 状态接口每 10 秒轮询一次，这里用 debug 级别避免刷屏
        log.debug("未找到「%s」主窗口", CLIENT_TITLE)
        return None
    hwnd = max(found, key=_window_area)
    log.debug("主窗口句柄=%s 面积=%s", hwnd, _window_area(hwnd))
    return hwnd


def _is_trade_pane(hwnd) -> bool:
    """判断某个窗口句柄是否为交易面板。

    实测：交易面板是**独立顶层窗口**（标题「东方财富证券」、类名 #32770、1214x552），
    并不是主窗口的子窗口；这里同时兼容“停靠为子窗口”的旧版布局。

    参数:
        hwnd: 待判断的窗口句柄。
    返回:
        True 表示是可见且尺寸合格的交易面板。
    """
    if not win32gui.IsWindowVisible(hwnd):
        return False
    if win32gui.GetWindowText(hwnd) != TRADE_PANE_TITLE:
        return False
    if win32gui.GetClassName(hwnd) != "#32770":
        return False
    left, top, right, bottom = win32gui.GetWindowRect(hwnd)
    return (right - left) >= PANE_MIN_W and (bottom - top) >= PANE_MIN_H


def find_trade_pane(main_hwnd=None):
    """查找交易面板窗口。

    参数:
        main_hwnd: 主窗口句柄；不传则自动查找（仅用于子窗口兜底）。
    返回:
        交易面板句柄 int；未打开（或隐藏）时返回 None。
    """
    # 1) 首选：作为顶层窗口查找（当前客户端版本的真实结构）
    tops = []

    def _enum_top(hwnd, _param):
        """EnumWindows 回调：收集所有符合特征的顶层窗口。"""
        if _is_trade_pane(hwnd):
            tops.append(hwnd)
        return True

    win32gui.EnumWindows(_enum_top, None)
    if tops:
        return max(tops, key=_window_area)

    # 2) 兜底：旧版/某些行情模式下面板会停靠成主窗口的子窗口
    main = main_hwnd or find_main_hwnd()
    if not main:
        return None
    subs = []

    def _enum_child(hwnd, _param):
        """EnumChildWindows 回调：收集停靠形态的交易面板。"""
        if _is_trade_pane(hwnd):
            subs.append(hwnd)
        return True

    win32gui.EnumChildWindows(main, _enum_child, None)
    return max(subs, key=_window_area) if subs else None


def pane_rect(pane_hwnd) -> tuple:
    """取交易面板的屏幕坐标（含边框），格式 (left, top, right, bottom)。"""
    left, top, right, bottom = win32gui.GetWindowRect(pane_hwnd)
    return int(left), int(top), int(right), int(bottom)


def _scaled(hwnd, x: int, y: int, base_w=BASE_W, base_h=BASE_H) -> tuple:
    """把基准尺寸下的窗口内坐标换算到窗口当前尺寸。

    参数:
        hwnd: 窗口句柄（交易面板或交易登录弹窗）。
        x, y: 基准尺寸下的窗口内坐标。
        base_w, base_h: 该坐标对应的基准窗口宽高。
    返回:
        当前尺寸下仍以窗口左上角为原点的坐标。
    """
    left, top, right, bottom = pane_rect(hwnd)
    width, height = right - left, bottom - top
    return (int(x * width / base_w), int(y * height / base_h))


def focus_window(hwnd):
    """把指定窗口提到前台（截图与点击前必须调用，否则可能截到被遮挡的画面）。

    参数:
        hwnd: 需要置前的窗口句柄（主窗口或交易面板）。
    返回:
        传入的句柄。
    """
    if not hwnd or not win32gui.IsWindow(hwnd):
        raise RuntimeError("窗口不存在，请先启动东方财富客户端")
    if win32gui.IsIconic(hwnd):
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        time.sleep(0.4)
    try:
        win32gui.SetForegroundWindow(hwnd)
    except Exception:
        # 前台锁被其他进程占用时，用 ALT 键解锁后再试一次
        try:
            ctypes.windll.user32.keybd_event(win32con.VK_MENU, 0, 0, 0)
            ctypes.windll.user32.keybd_event(win32con.VK_MENU, 0, 2, 0)
            win32gui.SetForegroundWindow(hwnd)
        except Exception as exc:
            log.warning("置前窗口失败（可能被系统前台锁限制）：%s", exc)
    win32gui.BringWindowToTop(hwnd)
    time.sleep(0.3)
    return hwnd


def find_boot_splash():
    """查找客户端启动闪屏（480x310 的同名 #32770 窗口）。

    启动期为「闪屏 → 行情主窗口」两段，闪屏阶段按 F12 无效，必须先等它消失。
    尺寸约束为「小于登录弹窗下限」：登录弹窗（558x385，>=LOGIN_MIN_W/H）
    与闪屏同标题同类名，只能靠尺寸区分（实测：登录框会被误判成闪屏，
    导致状态机在弹登录框时显示 booting）。

    返回:
        闪屏句柄 int；不在启动阶段时返回 None。
    """
    found = []

    def _enum(hwnd, _param):
        """EnumWindows 回调：标题相同、类名 #32770、尺寸小于登录弹窗下限。"""
        if not win32gui.IsWindowVisible(hwnd) or win32gui.GetWindowText(hwnd) != CLIENT_TITLE:
            return True
        if win32gui.GetClassName(hwnd) != "#32770":
            return True
        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        w, h = right - left, bottom - top
        if w < LOGIN_MIN_W and h < LOGIN_MIN_H:
            found.append(hwnd)
        return True

    win32gui.EnumWindows(_enum, None)
    return max(found, key=_window_area) if found else None


def press_f12():
    """向当前前台窗口发送一次 F12。

    实测：``pyautogui.press("f12")`` 在本客户端上经常不生效（客户端有时会丢掉注入的
    按键），而 ``keybd_event`` 稳定生效，因此这里改用 Win32 按键事件。
    """
    ctypes.windll.user32.keybd_event(win32con.VK_F12, 0, 0, 0)
    time.sleep(0.08)
    ctypes.windll.user32.keybd_event(win32con.VK_F12, 0, win32con.KEYEVENTF_KEYUP, 0)
    log.info("已发送 F12（前台窗口=%s）",
             win32gui.GetWindowText(win32gui.GetForegroundWindow()))


def find_login_dialog():
    """查找交易登录弹窗。

    实测：客户端重启后第一次按 F12，弹出的是独立窗口
    （标题「东方财富终端」、类名 #32770、约 558x385），
    登录成功后它关闭、1214x552 的交易面板才出现。

    返回:
        弹窗句柄 int；不存在时返回 None。
    """
    found = []

    def _enum(hwnd, _param):
        """EnumWindows 回调：按标题+类名+尺寸区间筛选登录弹窗。"""
        if not win32gui.IsWindowVisible(hwnd):
            return True
        if win32gui.GetWindowText(hwnd) != CLIENT_TITLE:
            return True
        if win32gui.GetClassName(hwnd) != "#32770":
            return True
        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        width, height = right - left, bottom - top
        # 下限 LOGIN_MIN_W/H 用来排除 480x310 的启动闪屏；上限保证明显小于交易面板
        if LOGIN_MIN_W <= width <= 820 and LOGIN_MIN_H <= height <= 520:
            found.append(hwnd)
        return True

    win32gui.EnumWindows(_enum, None)
    return max(found, key=_window_area) if found else None


# ---------------- 提示框 / 验证窗口（登录流程的异常路径） ----------------

def _client_pids() -> set:
    """客户端（主窗口所属进程）的全部 PID。窗口枚举用它过滤，避免误碰其他应用的对话框。"""
    import win32process

    pids = set()
    main = find_main_hwnd()
    if main:
        pids.add(win32process.GetWindowThreadProcessId(main)[1])
    return pids


def _client_dialogs():
    """枚举客户端进程内的 #32770 对话框（不含主窗口/交易面板/登录弹窗/启动闪屏）。

    返回:
        [(hwnd, 标题, 宽, 高)]，按面积降序。
    """
    import win32process

    pids = _client_pids()
    out = []

    def _enum(hwnd, _param):
        if not win32gui.IsWindowVisible(hwnd) or win32gui.GetClassName(hwnd) != "#32770":
            return True
        if win32process.GetWindowThreadProcessId(hwnd)[1] not in pids:
            return True
        title = win32gui.GetWindowText(hwnd)
        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        w, h = right - left, bottom - top
        # 排除已知的三个角色：交易面板(>=600x300且标题不同)、登录弹窗(520~820x330~520同标题)、闪屏(同标题且更小)
        if title == TRADE_PANE_TITLE and w >= PANE_MIN_W and h >= PANE_MIN_H:
            return True
        if title == CLIENT_TITLE:
            return True  # 登录弹窗与启动闪屏都叫这个标题，交给专门函数处理
        out.append((hwnd, title, w, h))
        return True

    win32gui.EnumWindows(_enum, None)
    return sorted(out, key=lambda x: x[2] * x[3], reverse=True)


def dismiss_notice_popups(max_rounds: int = 2) -> list:
    """关闭行情登录后弹出的公告/提示框（ESC，可安全关闭的那类）。

    只对客户端进程内的未知 #32770 对话框发 ESC，不点击任何坐标；
    两轮后仍存在的（需要点 X 或含交互内容）如实返回给调用方提示用户手动处理。

    返回:
        未能关闭的弹窗列表 [(hwnd, 标题, 宽, 高)]。
    """
    import pyautogui

    remaining = []
    for _ in range(max_rounds):
        popups = _client_dialogs()
        if not popups:
            return []
        for hwnd, title, _w, _h in popups:
            try:
                focus_window(hwnd)
                pyautogui.press("esc")
                time.sleep(0.4)
                log.info("已向提示框发送 ESC（标题=%r）", title[:20])
            except Exception as exc:
                log.warning("处理提示框失败 hwnd=%s：%s", hwnd, exc)
    remaining = _client_dialogs()
    if remaining:
        log.warning("有 %d 个提示框 ESC 无法关闭（需手动处理）：%s",
                    len(remaining), [r[1][:16] for r in remaining])
    return remaining


# 验证窗口的 OCR 关键词：命中任意一个即认为交易登录需要人工介入
VERIFY_KEYWORDS = ("验证码", "校验码", "动态口令", "短信验证", "安全认证", "证书密码", "请输入验证")


def find_verify_dialog():
    """检测交易登录后出现的验证窗口（图形验证码/短信/证书确认等）。

    两级判断：先按窗口特征筛候选（客户端进程内新出现的 #32770 对话框，
    且不是提示框能 ESC 关掉的那类尺寸特征——验证窗通常 300x180~520x400），
    再截图 OCR 用关键词确认，避免误判。

    返回:
        (hwnd, 标题) 或 None。
    """
    for hwnd, title, w, h in _client_dialogs():
        if not (240 <= w <= 620 and 140 <= h <= 440):
            continue
        try:
            from PIL import ImageGrab

            rect = pane_rect(hwnd)
            img = ImageGrab.grab(bbox=rect, all_screens=True)
            text = em_ocr.all_text(em_ocr.ocr(img))
            if any(kw in text for kw in VERIFY_KEYWORDS):
                log.error("检测到交易验证窗口：%r 文本片段=%s", title[:20], text[:60])
                return hwnd, title
        except Exception as exc:
            log.warning("验证窗口 OCR 失败 hwnd=%s：%s", hwnd, exc)
    return None


def open_trade_ui(timeout: float = 10.0):
    """确保交易相关界面已打开（交易面板或交易登录弹窗）。

    实测的坑（都在这一个函数里处理掉）：
      1. 客户端刚启动时先有 480x310 闪屏，此时按 F12 会被吞掉 → 先等闪屏消失；
      2. 启动期主窗口句柄会变化 → 每轮重试都重新查找主窗口，不复用旧句柄；
      3. pyautogui 发 F12 偶发无效 → 改用 keybd_event（:func:`press_f12`）。

    参数:
        timeout: 等待交易界面出现的最长秒数（含等待客户端启动就绪）。
    返回:
        ("pane", 面板句柄) 或 ("login", 登录弹窗句柄)。
    """
    pane = find_trade_pane()
    if pane:
        log.info("交易面板已打开，句柄=%s", pane)
        return "pane", pane
    dialog = find_login_dialog()
    if dialog:
        log.info("交易登录弹窗已存在，句柄=%s", dialog)
        return "login", dialog

    # 两个都没有：先等客户端从“启动闪屏”进入“行情主窗口”
    deadline = time.time() + timeout
    main = find_main_hwnd()
    while not main and time.time() < deadline:
        if find_boot_splash():
            log.debug("客户端仍在启动闪屏阶段，等待行情界面")
        time.sleep(0.5)
        main = find_main_hwnd()
    if not main:
        raise RuntimeError("未找到东方财富终端主窗口，请手动启动客户端并确认行情界面正常显示")

    # F12 是行情主窗口的快捷键：置前后再发，最多重试 3 轮（句柄可能在启动期变化）
    for attempt in range(3):
        if time.time() >= deadline:
            break
        # 行情登录后常弹公告/提示框：抢焦点会吞掉 F12，每轮发送前先清理
        stuck = dismiss_notice_popups()
        main = find_main_hwnd()
        if not main:
            raise RuntimeError("东方财富客户端已退出，请重新启动并确认行情可正常登录")
        focus_window(main)
        log.info("交易界面未打开，发送 F12（第 %d 次）", attempt + 1)
        press_f12()
        # 每轮最多观察 5 秒
        round_deadline = min(deadline, time.time() + 5.0)
        while time.time() < round_deadline:
            time.sleep(0.5)
            pane = find_trade_pane()
            if pane:
                log.info("交易面板已打开，句柄=%s", pane)
                return "pane", pane
            dialog = find_login_dialog()
            if dialog:
                log.info("交易登录弹窗已打开，句柄=%s", dialog)
                return "login", dialog
        if stuck:
            log.warning("存在 ESC 关不掉的提示框，可能拦截 F12：%s", [r[1][:16] for r in stuck])
    raise RuntimeError("按 F12 后仍未出现交易面板或登录弹窗；"
                       "若客户端启动后自行退出，多为行情登录失败，请手动启动并确认行情界面正常；"
                       "若有公告/提示弹窗挡住，请手动关闭后重试")


def open_trade_pane(timeout: float = 10.0):
    """确保交易面板（已登录）可用。

    参数:
        timeout: 等待秒数。
    返回:
        交易面板句柄；只有登录弹窗时抛错，提示先登录。
    """
    kind, hwnd = open_trade_ui(timeout)
    if kind == "login":
        raise RuntimeError("交易未登录：请点击「自动登录交易」或在登录弹窗中手动登录")
    return hwnd


def capture_pane(pane_hwnd=None, focus: bool = True):
    """截取交易面板画面。

    参数:
        pane_hwnd: 面板句柄；不传则自动查找（未打开会尝试按 F12）。
        focus: 是否先把交易面板置前（默认 True）。
    返回:
        (PIL.Image, (left, top, right, bottom))。
    """
    with gui_session("面板截图"):
        pane = pane_hwnd or open_trade_pane()
        if focus:
            # 交易面板是独立顶层窗口，必须单独置前，否则会截到主窗口
            focus_window(pane)
        rect = pane_rect(pane)
        # all_screens=True 才能截到位于副屏（负坐标）的窗口
        img = ImageGrab.grab(bbox=rect, all_screens=True)
        log.debug("截图完成 rect=%s size=%s", rect, img.size)
        return img, rect


def click_window(hwnd, x: int, y: int, base_w: int = BASE_W, base_h: int = BASE_H):
    """在指定窗口内点击（交易面板与登录弹窗共用同一套换算逻辑）。

    参数:
        hwnd: 目标窗口句柄。
        x, y: 基准尺寸下的窗口内坐标。
        base_w, base_h: 该坐标对应的基准窗口宽高。
    """
    import pyautogui
    focus_window(hwnd)
    left, top, _right, _bottom = pane_rect(hwnd)
    sx, sy = _scaled(hwnd, x, y, base_w, base_h)
    pyautogui.click(left + sx, top + sy)
    log.info("点击窗口坐标 (%d,%d) -> 屏幕 (%d,%d)", x, y, left + sx, top + sy)
    time.sleep(0.2)


def click_pane(x: int, y: int, pane_hwnd=None):
    """在交易面板内点击。

    参数:
        x, y: 基准尺寸下的面板内坐标。
        pane_hwnd: 面板句柄；不传则自动查找。
    """
    with gui_session("面板点击"):
        pane = pane_hwnd or open_trade_pane()
        click_window(pane, x, y)


def click_tab(name: str, pane_hwnd=None):
    """切换到指定页签。

    参数:
        name: position / order / deal，分别对应资金持仓 / 当日委托 / 当日成交。
        pane_hwnd: 面板句柄。
    """
    coords = {"position": TAB_POSITION_XY, "order": TAB_ORDER_XY, "deal": TAB_DEAL_XY}
    if name not in coords:
        raise ValueError(f"未知页签：{name}")
    click_pane(*coords[name], pane_hwnd=pane_hwnd)
    # 等表格重绘完成
    time.sleep(0.8)


def detect_state(img=None, ttl: float = 8.0) -> str:
    """判断交易面板当前状态。

    参数:
        img: 已截好的面板图片；不传则现场截图。
        ttl: 状态缓存有效期（秒），仅在不传 img 时生效，避免轮询反复 OCR。
    返回:
        ``login``（登录卡片）/ ``trade``（已登录的交易界面）/ ``unknown``。
    """
    global _state_cache
    if img is None and _state_cache[0] and time.time() - _state_cache[0] < ttl:
        return _state_cache[1]
    # 登录弹窗优先：存在即代表未登录（窗口判断极快，无需 OCR）
    if find_login_dialog():
        _state_cache = (time.time(), "login")
        log.info("检测到交易登录弹窗，状态=login")
        return "login"
    if img is None:
        img, _rect = capture_pane()
    items = em_ocr.ocr(img)
    text = em_ocr.all_text(items)
    # 登录卡片优先判断：它盖在交易界面上方，底部页签可能仍然可见
    if "交易密码" in text or "资金账号" in text or "交易登录" in text:
        state = "login"
    elif "资金持仓" in text or "当日委托" in text or "当日成交" in text:
        state = "trade"
    else:
        state = "unknown"
    _state_cache = (time.time(), state)
    log.info("交易面板状态=%s（OCR 文本 %d 字，内容不落日志以免泄露账户信息）", state, len(text))
    return state


def cached_state(ttl: float = 8.0) -> str:
    """只读最近一次 OCR 得到的状态，不触发新的 OCR（供状态轮询接口使用）。

    参数:
        ttl: 缓存有效期（秒），过期返回 unknown。
    返回:
        login / trade / unknown。
    """
    if _state_cache[0] and time.time() - _state_cache[0] < ttl:
        return _state_cache[1]
    return "unknown"


def wait_trade_ready(timeout: float = 60.0, check_verify: bool = True):
    """等待交易界面就绪（登录成功后表格出现）。

    异常路径：
      - 交易服务器响应慢是常态，默认等 60 秒，期间每 10 秒记录一次进度日志；
      - 检测到验证窗口（图形验证码/短信/证书确认）立即抛 RuntimeError——
        自动化不应也无法代填验证，必须人工在客户端完成。

    参数:
        timeout: 最长等待秒数；单次 OCR 较慢，内部按 2 秒间隔轮询。
        check_verify: 是否轮询验证窗口（窗口枚举很快，有候选才 OCR，不拖慢常规路径）。
    返回:
        就绪返回 True，超时返回 False。
    异常:
        RuntimeError: 检测到验证窗口，提示人工处理。
    """
    started = time.time()
    deadline = started + timeout
    while time.time() < deadline:
        if check_verify:
            v = find_verify_dialog()
            if v:
                raise RuntimeError("交易登录需要人工验证（验证码/短信/证书确认），"
                                   "已停止自动等待：请在客户端完成验证，登录成功后再回来同步")
        if detect_state(ttl=0) == "trade":
            return True
        elapsed = time.time() - started
        if int(elapsed) % 10 < 2:
            log.info("等待交易界面就绪（已 %.0f 秒，登录响应慢属正常）", elapsed)
        time.sleep(2.0)
    return False


def auto_login(account: str, password: str, timeout: float = 40.0) -> dict:
    """用已保存的账号密码自动完成交易登录。

    参数:
        account: 资金账号。
        password: 交易密码明文（仅在本函数内存中存在）。
        timeout: 点击登录后等待交易界面出现的秒数。
    返回:
        {ok: bool, msg: 中文提示}。
    """
    if not account or not password:
        raise ValueError("资金账号与交易密码都不能为空")

    with gui_session("自动登录"):
        kind, hwnd = open_trade_ui()
        # 输入坐标前清掉面板上可能盖着的提示框，避免点击/输入落在提示框里
        dismiss_notice_popups()
        if kind == "pane":
            state = detect_state(ttl=0)
            if state == "trade":
                log.info("交易已登录，跳过自动登录")
                return {"ok": True, "msg": "交易已登录，无需重复登录"}
            if state == "unknown":
                # 状态未知时继续尝试，避免 OCR 偶发失败导致功能不可用
                log.warning("登录前状态未知，仍按面板登录卡片流程执行")
            log.info("开始自动登录交易（面板卡片形态），账号=%s",
                     account[:4] + "****" + account[-4:])
            import pyautogui
            # 1) 资金账号：点击输入框 → 全选 → 覆盖输入
            click_window(hwnd, *LOGIN_ACCOUNT_XY)
            pyautogui.hotkey("ctrl", "a")
            pyautogui.write(str(account), interval=0.08)
            # 2) 交易密码
            click_window(hwnd, *LOGIN_PASSWORD_XY)
            pyautogui.hotkey("ctrl", "a")
            pyautogui.write(str(password), interval=0.08)
            # 3) 点「登录」
            click_window(hwnd, *LOGIN_SUBMIT_XY)
        else:
            log.info("开始自动登录交易（独立登录弹窗形态），账号=%s",
                     account[:4] + "****" + account[-4:])
            import pyautogui
            # 登录弹窗是另一套坐标：558x385 基准，账号/密码/登录按钮位置见常量
            click_window(hwnd, *DLG_ACCOUNT_XY, DIALOG_W, DIALOG_H)
            pyautogui.hotkey("ctrl", "a")
            pyautogui.write(str(account), interval=0.08)
            click_window(hwnd, *DLG_PASSWORD_XY, DIALOG_W, DIALOG_H)
            pyautogui.hotkey("ctrl", "a")
            pyautogui.write(str(password), interval=0.08)
            click_window(hwnd, *DLG_SUBMIT_XY, DIALOG_W, DIALOG_H)

    # 登录动作已提交，释放锁后再等待（OCR 很慢，不应长期占锁）
    try:
        if wait_trade_ready(timeout):
            log.info("交易自动登录成功")
            return {"ok": True, "msg": "交易登录成功"}
    except RuntimeError as exc:
        # 验证窗口：自动化到此为止，交还人工
        return {"ok": False, "msg": str(exc)}
    log.error("交易自动登录超时：%d 秒内未出现交易界面", timeout)
    return {"ok": False, "msg": f"登录提交后 {int(timeout)} 秒仍未进入交易界面："
                                "若客户端正弹出验证窗口请人工完成验证；"
                                "交易服务器响应慢可稍等后点「识别登录状态」确认"}


# ---------------- 全局客户端中心：统一状态机与启动动作 ----------------
# 交易下单与持仓同步共用同一个客户端：状态必须全局唯一、入口必须统一。
# 这里只做窗口级判定（毫秒级，不跑 OCR）；OCR 登录态复用 cached_state 缓存。

# 客户端可执行文件（与 trading.py 保持一致；可用环境变量覆盖）
CLIENT_EXE = os.environ.get("SA_CLIENT_EXE", r"D:\Program Files\eastmoney\swc8\mainfree.exe")

# 对外状态机的取值（与 /api/client/status 契约一致，前端按此渲染引导）：
#   closed          客户端未启动
#   booting         启动中（闪屏阶段，行情尚未登录完成）
#   quote_ready     行情主窗口就绪，交易面板未打开
#   trade_pane      交易面板已打开，但登录态无法判定（OCR 未识别）
#   login_required  交易登录弹窗或面板登录卡片（未登录）
#   verify_required 出现验证码/安全认证窗口，需人工处理
#   trade_ready     交易面板已登录，下单/同步可用
#   unknown         判定异常
PHASES = ("closed", "booting", "quote_ready", "trade_pane", "login_required",
          "verify_required", "trade_ready", "unknown")


def client_state() -> dict:
    """全局客户端状态（一次窗口枚举判定 + OCR 缓存，供 /api/client/status 轮询）。"""
    state = {"phase": "closed", "pane_open": False, "notice_popups": 0,
             "popup_titles": [], "autologin_hint": False, **gui_busy()}
    try:
        if find_boot_splash():
            state["phase"] = "booting"
            return state
        main = find_main_hwnd()
        if not main:
            return state
        # 提示框数量（不影响主状态，但会干扰 F12，前端据此给关闭入口）
        popups = _client_dialogs()
        state["notice_popups"] = len(popups)
        state["popup_titles"] = [t[:12] for _h, t, _w, _hh in popups[:3]]
        # 验证窗口优先级最高：它盖住一切，自动化此时必须停手交人工
        if find_verify_dialog():
            state["phase"] = "verify_required"
            state["pane_open"] = find_trade_pane(main) is not None
            return state
        pane = find_trade_pane(main)
        state["pane_open"] = pane is not None
        if find_login_dialog():
            state["phase"] = "login_required"
            return state
        if pane:
            # 面板在：登录态用 OCR 缓存（不现场跑 OCR，轮询友好）。
            # 登录态变化频率极低，缓存窗口放宽到 120 秒；登录/登出动作会即时刷新缓存。
            # 服务重启后缓存为空：现场校准一次（一次性 2~4 秒，避免状态误报 login_required）
            raw = detect_state(ttl=0) if not _state_cache[0] else cached_state(120)
            state["phase"] = {"trade": "trade_ready", "login": "login_required"}.get(raw, "trade_pane")
            return state
        state["phase"] = "quote_ready"
        return state
    except Exception as exc:
        log.warning("客户端状态判定异常：%s", exc)
        state["phase"] = "unknown"
        return state


def launch_client(timeout: float = 45.0) -> dict:
    """启动东方财富客户端并等待行情主窗口就绪（幂等：已在运行直接返回）。

    启动方式两级：先 subprocess（带工作目录），20 秒仍无窗口则用 ShellExecute
    （等同双击，对启动器类壳程序更可靠）再试一次。
    程序化启动后客户端可能行情登录失败自退（服务端限制），等待覆盖
    「闪屏 -> 主窗口 -> 窗口稳定 3 秒」全过程，失败给出明确指引。
    """
    if find_main_hwnd():
        return {"ok": True, "msg": "客户端已在运行", "phase": client_state()["phase"]}
    if not os.path.exists(CLIENT_EXE):
        return {"ok": False, "msg": f"未找到客户端程序：{CLIENT_EXE}"}
    log.info("启动东方财富客户端：%s", CLIENT_EXE)

    def _wait_stable(deadline_ts) -> bool:
        stable_since = None
        while time.time() < deadline_ts:
            time.sleep(1.0)
            if find_boot_splash():
                stable_since = None
                continue
            if find_main_hwnd():
                # 主窗口需稳定存在 3 秒（启动期句柄会变化，见 probe3 实测）
                if stable_since is None:
                    stable_since = time.time()
                elif time.time() - stable_since >= 3:
                    return True
            else:
                stable_since = None
        return False

    # 方式一：subprocess（带工作目录，独立进程组）
    try:
        subprocess.Popen([CLIENT_EXE], cwd=os.path.dirname(CLIENT_EXE),
                         creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    except Exception as exc:
        log.warning("subprocess 启动失败：%s，改用 ShellExecute", exc)
        os.startfile(CLIENT_EXE)
    if _wait_stable(time.time() + 20):
        phase = client_state()["phase"]
        return {"ok": True, "msg": "客户端已启动，行情界面就绪", "phase": phase}

    # 方式二：ShellExecute（等同资源管理器双击，启动器类 exe 的可靠路径）
    log.info("subprocess 方式未出现主窗口，改用 ShellExecute 重试")
    try:
        os.startfile(CLIENT_EXE)
    except Exception as exc:
        return {"ok": False, "msg": f"客户端启动失败：{exc}"}
    if _wait_stable(time.time() + timeout):
        phase = client_state()["phase"]
        return {"ok": True, "msg": "客户端已启动，行情界面就绪", "phase": phase}
    return {"ok": False,
            "msg": "客户端启动后未出现稳定的行情界面（可能行情登录失败自行退出），"
                   "请手动双击客户端图标启动并确认行情界面正常显示"}


# ---------------- 键盘精灵快捷指令（行情主窗口直接输入+回车） ----------------
# 指令来源：旧项目 handler/window_handler.py 实测（21/23/22）+ 东方财富终端公开快捷键表。
# 白名单硬编码：接口层绝不透传任意输入，防止把指令当文本输入到行情界面造成误操作。
HOTKEY_COMMANDS = {
    "21": "闪买面板", "23": "闪卖面板", "22": "撤单界面",
    "61": "沪A涨幅排名", "63": "深A涨幅排名", "65": "沪债券排名", "66": "深债券排名",
    "67": "沪深A股涨幅排名", "301": "行业板块", "302": "概念板块", "303": "地区板块",
    "0": "全景图", "1": "上证A股行情",
}


def send_hotkey(keys: str) -> dict:
    """在行情主窗口通过键盘精灵发送白名单快捷指令（数字+回车）。

    适用于 21/23/22 与各类排名/板块跳转；主窗口必须已就绪（行情登录完成）。
    """
    keys = str(keys).strip()
    if keys not in HOTKEY_COMMANDS:
        return {"ok": False, "msg": f"非法指令 {keys!r}（允许：{HOTKEY_COMMANDS}）"}
    main = find_main_hwnd()
    if not main:
        return {"ok": False, "msg": "客户端未运行：请先启动客户端"}
    import pyautogui

    with gui_session(f"键盘精灵 {keys}"):
        focus_window(main)
        time.sleep(0.2)
        pyautogui.write(keys, interval=0.08)
        time.sleep(0.15)
        pyautogui.press("enter")
    log.info("键盘精灵指令已发送：%s（%s）", keys, HOTKEY_COMMANDS[keys])
    return {"ok": True, "msg": f"已打开：{HOTKEY_COMMANDS[keys]}"}


def open_stock_in_client(code: str) -> dict:
    """在客户端打开指定证券（键盘精灵输代码+回车，主窗口跳转到该标的行情页）。"""
    import re as _re

    code = str(code).strip()
    if not _re.fullmatch(r"\d{6}", code):
        return {"ok": False, "msg": "代码需为6位数字"}
    main = find_main_hwnd()
    if not main:
        return {"ok": False, "msg": "客户端未运行：请先启动客户端"}
    import pyautogui

    with gui_session(f"跳转证券 {code}"):
        focus_window(main)
        time.sleep(0.2)
        pyautogui.write(code, interval=0.06)
        time.sleep(0.15)
        pyautogui.press("enter")
    log.info("键盘精灵跳转证券：%s", code)
    return {"ok": True, "msg": f"已在客户端打开 {code}"}


def open_cancel_ui() -> dict:
    """打开撤单界面（指令22）。

    安全设计：只打开界面不自动回车——旧项目的"22+三连回车全部撤单"
    在不同客户端版本上交互不确定，误回车可能撤掉在途订单；
    界面打开后由用户自己确认全撤/逐笔撤。
    """
    return send_hotkey("22")
