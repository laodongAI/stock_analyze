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
import re
import subprocess
import threading
import time
from contextlib import contextmanager

import numpy as np
try:
    import win32con
    import win32gui
    import win32ui
except ImportError:  # 允许 Linux CI 导入服务与测试；实际桌面自动化仍仅支持 Windows
    class _WindowsGuiUnavailable:
        def __getattr__(self, name):
            def unavailable(*args, **kwargs):
                raise RuntimeError("东方财富客户端 GUI 自动化仅支持安装了 pywin32 的 Windows 环境")
            return unavailable

    win32con = win32gui = win32ui = _WindowsGuiUnavailable()
from PIL import Image, ImageGrab

from . import em_cdp, em_ocr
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

# ---- GUI 操作审计钩子（P2，2026-11-30）----
# em_client 不能反向 import em_sync（循环依赖），由 em_sync 在模块加载时
# 注册回调；gui_session 结束时统一触发，只记流程名/耗时/成败，不落敏感信息。
_audit_hook = None


def set_audit_hook(fn):
    """注册 GUI 操作审计回调 fn(action, seconds, ok)。传 None 可摘除。"""
    global _audit_hook
    _audit_hook = fn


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
    ok = True
    try:
        yield
    except Exception:
        ok = False   # 审计需要区分流程成败（异常照常上抛）
        raise
    finally:
        _gui_depth -= 1
        if _gui_depth == 0:
            elapsed = time.time() - _gui_since
            log.info("GUI 流程结束：%s（%.1fs）", name, elapsed)
            # 审计钩子：任何异常不能影响业务主流程
            if _audit_hook:
                try:
                    _audit_hook(name, round(elapsed, 2), ok)
                except Exception as exc:
                    log.warning("GUI 审计落库失败（忽略）：%s", exc)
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


# DPI 是否已初始化（幂等标记）：审计 C14 要求 import 期不得有副作用，
# 改为由 init() 显式初始化，或在首次 GUI 操作时惰性初始化
_INITED = False


def init():
    """显式初始化 GUI 层（幂等）。

    必须在任何截图/点击之前完成：DPI 感知没设置时，系统会按缩放比换算窗口坐标，
    导致截图区域与点击位置整体偏移。入口（app 启动、GUI 操作）都会调用本函数，
    重复调用无副作用。
    """
    global _INITED
    if _INITED:
        return
    _INITED = True
    ensure_dpi_aware()


def _system_dpi_scale() -> float:
    """系统 DPI 缩放系数（1.0=100%，1.25=125%，1.5=150%…）。

    用途：窗口「尺寸阈值」判定（闪屏/登录框/面板的最小最大像素）必须按物理
    像素缩放，否则 125%/150% 屏幕上登录框会被误判成闪屏、验证窗会超出上限。
    坐标点击不受此影响（_scaled 按实际窗口尺寸换算）。
    """
    try:
        return ctypes.windll.shcore.GetScaleFactorForDevice(0) / 100.0
    except Exception:
        try:
            return ctypes.windll.user32.GetDpiForSystem() / 96.0
        except Exception:
            return 1.0


# 导入时评估一次（DPI 设置运行中极少变化；进程本身 per-monitor aware，
# GetWindowRect 返回物理像素，所有阈值按此系数换算）
DPI_SCALE = _system_dpi_scale()


def _window_area(hwnd) -> int:
    """返回窗口面积（用于同名窗口里挑出真正的主窗口）。"""
    try:
        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        return max(0, right - left) * max(0, bottom - top)
    except Exception:
        return 0


# ---- 主窗口句柄缓存（P1 优化，2026-11-30）----
# client_state 每 10 秒轮询 + 各 GUI 流程都要找主窗口，全量 EnumWindows 是纯浪费。
# 缓存 TTL 2 秒；命中前必须三重校验（句柄有效 + 标题一致 + 可见），
# 客户端退出/重启/窗口重建时校验失败立即回退全量枚举，绝不返回死句柄。
_hwnd_cache = (0.0, None)      # (缓存时间戳, 句柄)
HWND_CACHE_TTL = 2.0


def invalidate_hwnd_cache():
    """主动失效句柄缓存（客户端退出、窗口重建等已知变化点调用）。"""
    global _hwnd_cache
    _hwnd_cache = (0.0, None)


def find_main_hwnd(use_cache: bool = True):
    """查找东方财富终端主窗口句柄（带 2 秒缓存）。

    只有尺寸达到 MAIN_MIN_W x MAIN_MIN_H 的同名窗口才算主窗口：
    客户端启动前几秒会先出现一个 480x310 的启动闪屏，标题同样是「东方财富终端」，
    如果把它当主窗口去按 F12，按键会被闪屏吞掉，导致“按了 F12 没反应”。

    参数:
        use_cache: True=优先用缓存（TTL 内且校验通过）；False=强制全量枚举。
    返回:
        窗口句柄 int；未启动（或仍在启动闪屏阶段）时返回 None。
    """
    global _hwnd_cache
    # ---- 缓存命中路径：三重校验 ----
    if use_cache and _hwnd_cache[1] is not None and time.time() - _hwnd_cache[0] < HWND_CACHE_TTL:
        cached = _hwnd_cache[1]
        try:
            if win32gui.IsWindow(cached) and win32gui.IsWindowVisible(cached) \
                    and win32gui.GetWindowText(cached) == CLIENT_TITLE:
                return cached
        except Exception:
            pass
        invalidate_hwnd_cache()   # 校验失败：句柄已死/标题变了，回退枚举

    found = []

    def _enum(hwnd, _param):
        """EnumWindows 回调：收集标题匹配且尺寸达标的可见窗口。"""
        if not win32gui.IsWindowVisible(hwnd) or win32gui.GetWindowText(hwnd) != CLIENT_TITLE:
            return True
        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        if ((right - left) >= MAIN_MIN_W * DPI_SCALE
                and (bottom - top) >= MAIN_MIN_H * DPI_SCALE):
            found.append(hwnd)
        return True

    win32gui.EnumWindows(_enum, None)
    if not found:
        # 状态接口每 10 秒轮询一次，这里用 debug 级别避免刷屏
        log.debug("未找到「%s」主窗口", CLIENT_TITLE)
        invalidate_hwnd_cache()
        return None
    hwnd = max(found, key=_window_area)
    _hwnd_cache = (time.time(), hwnd)
    log.debug("主窗口句柄=%s 面积=%s（已缓存 %.0fs）", hwnd, _window_area(hwnd), HWND_CACHE_TTL)
    return hwnd


# ---- 帧指纹与差异检测（P0 增量识别的基石，2026-11-30）----
# 设计要点（对应用户要求「不能简单只用整图哈希」）：
#   行情闪动、光标闪烁、选中行高亮都会改变原始像素，但对「灰度 + 等比缩小
#   + 粗量化」后的低分辨率指纹影响极小；真实数据变化（持仓行增减、价格数字
#   变化）则会让量化像素显著翻转。tol=2% 在 160 宽指纹上实测可区分两者。

def frame_fingerprint(img, box=None, width: int = 160) -> bytes:
    """计算帧指纹：灰度 → 等比缩到 width → //12 粗量化 → 字节串。

    参数:
        img: PIL 图像（截图）。
        box: 可选 ROI (l, t, r, b)，只对该区域算指纹（分区采集用）。
        width: 指纹基准宽度（越小越抗噪、越粗）。
    返回:
        量化像素字节串（可直接比较，长度≈width×高比例）。"""
    g = img.convert("L")
    if box:
        g = g.crop(box)
    w = max(1, min(width, g.width))
    h = max(1, int(g.height * w / max(g.width, 1)))
    g = g.resize((w, h))
    a = (np.asarray(g, dtype=np.uint16) // 12).astype(np.uint8)
    return a.tobytes()


def frame_changed(prev: bytes | None, cur: bytes, tol: float = 0.02) -> bool:
    """两帧指纹比较：量化像素差异比例超过 tol 判定为「有变化」。

    参数:
        prev: 上一帧指纹；None 视为有变化（首次必须走完整识别）。
        cur: 当前帧指纹。
        tol: 允许的不变像素差异比例（默认 2%，抗光标/高亮/像素抖动）。
    返回:
        True=界面有实质变化，需要重新 OCR。"""
    if prev is None or len(prev) != len(cur):
        return True
    a = np.frombuffer(prev, dtype=np.uint8)
    b = np.frombuffer(cur, dtype=np.uint8)
    return float((a != b).mean()) > tol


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
    return ((right - left) >= PANE_MIN_W * DPI_SCALE
            and (bottom - top) >= PANE_MIN_H * DPI_SCALE)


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


# PrintWindow 标志：允许捕获 Direct2D/DirectUI 自绘内容（不带它只能截到标题栏）
PW_RENDERFULLCONTENT = 0x00000002


def print_window_capture(hwnd):
    """后台截取指定窗口的画面（PrintWindow，不需要窗口可见或置前）。

    实测（2026-11-09 A/B 对照）：交易面板被主窗口完全遮挡时，本方式与
    「置前 + 屏幕截图」的 OCR 质量一致（表头命中 9/10、持仓代码检出完全相同），
    因此同步持仓/资金/状态轮询可以用它做到不抢用户焦点。

    参数:
        hwnd: 目标窗口句柄。
    返回:
        PIL.Image；窗口暂不可渲染（正在销毁/尺寸为 0）时返回 None，调用方回退。
    """
    left, top, right, bottom = win32gui.GetWindowRect(hwnd)
    width, height = right - left, bottom - top
    if width <= 0 or height <= 0:
        return None
    hwnd_dc = win32gui.GetWindowDC(hwnd)
    try:
        mfc_dc = win32ui.CreateDCFromHandle(hwnd_dc)
        save_dc = mfc_dc.CreateCompatibleDC()
        bitmap = win32ui.CreateBitmap()
        bitmap.CreateCompatibleBitmap(mfc_dc, width, height)
        save_dc.SelectObject(bitmap)
        rendered = ctypes.windll.user32.PrintWindow(hwnd, save_dc.GetSafeHdc(),
                                                    PW_RENDERFULLCONTENT)
        if rendered != 1:
            save_dc.DeleteDC()
            mfc_dc.DeleteDC()
            win32gui.DeleteObject(bitmap.GetHandle())
            return None
        info = bitmap.GetInfo()
        img = Image.frombuffer("RGB", (info["bmWidth"], info["bmHeight"]),
                               bitmap.GetBitmapBits(True), "raw", "BGRX", 0, 1).copy()
        save_dc.DeleteDC()
        mfc_dc.DeleteDC()
        win32gui.DeleteObject(bitmap.GetHandle())
        return img
    finally:
        win32gui.ReleaseDC(hwnd, hwnd_dc)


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
        if w < LOGIN_MIN_W * DPI_SCALE and h < LOGIN_MIN_H * DPI_SCALE:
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
        # 下限排除启动闪屏；上限保证明显小于交易面板。阈值按 DPI 缩放：
        # 125%/150% 屏幕上物理像素等比放大，不缩放会把登录框误判成闪屏
        if (LOGIN_MIN_W * DPI_SCALE <= width <= 820 * DPI_SCALE
                and LOGIN_MIN_H * DPI_SCALE <= height <= 520 * DPI_SCALE):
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
        if not (240 * DPI_SCALE <= w <= 620 * DPI_SCALE
                and 140 * DPI_SCALE <= h <= 440 * DPI_SCALE):
            continue
        try:
            # 后台截图：验证窗常被主窗口盖住，屏幕截图会截到覆盖者的内容，
            # 导致验证关键词漏判（自动化误以为没有验证窗而继续注入按键）
            img = print_window_capture(hwnd)
            if img is None:
                img = ImageGrab.grab(bbox=pane_rect(hwnd), all_screens=True)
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
    init()   # 审计 C14：GUI 入口惰性初始化（DPI 感知），import 期不再有副作用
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


def capture_pane(pane_hwnd=None, focus: bool = False):
    """截取交易面板画面。

    参数:
        pane_hwnd: 面板句柄；不传则自动查找（未打开会尝试按 F12）。
        focus: True=置前后屏幕截图（需要所见即所得、或 PrintWindow 不可用时）；
            False=后台截图（PrintWindow，默认）：不抢焦点、面板可被其它窗口遮挡。
    返回:
        (PIL.Image, (left, top, right, bottom))。
    """
    init()   # 审计 C14：截图前确保 DPI 感知已设置，否则截取区域会偏移
    with gui_session("面板截图"):
        pane = pane_hwnd or open_trade_pane()
        if not focus:
            # 最小化时 PrintWindow 拿不到自绘内容：只能还原（还原会激活一次，不可避免）
            if win32gui.IsIconic(pane):
                win32gui.ShowWindow(pane, win32con.SW_RESTORE)
                time.sleep(0.5)
            img = print_window_capture(pane)
            if img is not None:
                log.debug("后台截图完成 rect=%s size=%s", pane_rect(pane), img.size)
                return img, pane_rect(pane)
            log.warning("PrintWindow 后台截图失败，回退置前屏幕截图")
        # 交易面板是独立顶层窗口，置前路径必须单独置前，否则会截到主窗口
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
    init()   # 审计 C14：点击前确保 DPI 感知已设置，否则换算出的屏幕坐标会偏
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

        def _ensure_foreground():
            """密码注入前的强制前台校验（审计 A3.5）。

            置前失败还继续打字 = 交易密码可能被输入到其它窗口，属于不可接受的
            安全风险；两次置前都失败就中止自动登录，交人工按 F12 登录。
            """
            import win32gui as _wg
            for _attempt in range(2):
                focus_window(hwnd)
                time.sleep(0.3)
                if _wg.GetForegroundWindow() == hwnd:
                    return
            raise RuntimeError("无法把交易登录窗口带到前台（可能被其它窗口抢占焦点），"
                               "已中止自动登录以防止密码被输入到其它窗口；"
                               "请在客户端按 F12 手动登录")

        _ensure_foreground()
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

    # 方式一：subprocess（带工作目录，独立进程组）。
    # em_cdp.launch_args() 默认为空；仅显式设置 SA_CLIENT_CDP_PORT 时才带
    # --remote-debugging-port 启动（诊断用，默认关闭以缩小攻击面，见 em_cdp 模块说明）
    try:
        subprocess.Popen([CLIENT_EXE, *em_cdp.launch_args()],
                         cwd=os.path.dirname(CLIENT_EXE),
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
# 指令来源：旧项目 handler/window_handler.py 实测（21/23/22）+ 客户端「交易快捷键说明」
# 窗口（TradeHotKeyHelpDlg，2026-11-10 实录）。白名单硬编码：接口层绝不透传任意输入，
# 防止把指令当文本输入到行情界面造成误操作。只收录「打开面板/页面」类指令，
# 不收录任何一键执行类操作（如撤单三连回车）。
HOTKEY_COMMANDS = {
    # 交易面板入口：只打开界面，不提交委托、不执行撤单。
    "21": "闪买面板", "23": "闪卖面板",
    "24": "买入委托面板", "26": "卖出委托面板", "CC": "交易资金持仓",
    # 自选、行情分类与个股资料。
    "06": "自选股", "061": "自选股1", "062": "自选股2", "063": "自选股3",
    "064": "自选股4", "065": "自选股5", "066": "自选股6", "067": "自选股7",
    "068": "自选股8", "069": "自选股9",
    "03": "上证指数走势", "04": "深证成指走势",
    "01": "个股成交明细", "02": "个股当日分价", "05": "切换K线/分时图",
    "07": "高级选股", "09": "个股深度资料", "10": "个股基本资料", "12": "委托下单入口",
    "1": "上证A股行情", "2": "上证B股行情", "3": "深证A股行情",
    "4": "深证B股行情", "5": "上证债券行情", "6": "深证债券行情",
    "7": "上证基金行情", "8": "深证基金行情", "9": "北证A股行情",
    # 板块与市场排行榜。
    "30": "全部板块列表", "301": "行业板块", "302": "概念板块", "303": "地区板块",
    "60": "沪深两市涨幅排行", "61": "上证A股涨幅排行", "62": "上证B股涨幅排行",
    "63": "深证A股涨幅排行", "64": "深证B股涨幅排行", "65": "上证债券涨幅排行",
    "66": "深证债券涨幅排行", "67": "上证基金涨幅排行", "68": "深证基金涨幅排行",
    "69": "北证A股涨幅排行",
    "80": "沪深两市综合排行", "81": "上证A股综合排行", "82": "上证B股综合排行",
    "83": "深证A股综合排行", "84": "深证B股综合排行", "85": "上证债券综合排行",
    "86": "深证债券综合排行", "87": "创业板综合排行",
    # 终端功能入口（键盘精灵支持字母代码）。
    "ZCPM": "增仓排名", "ZJLX": "资金流向", "YBZX": "研报中心",
    "YLYC": "盈利预测", "CWSJ": "财务数据", "XGQ": "选股器",
    "0": "全景图",
}


def send_hotkey(keys: str) -> dict:
    """在行情主窗口通过键盘精灵发送白名单数字/字母指令并回车。

    只允许白名单中的导航及打开界面命令；主窗口必须已就绪（行情登录完成）。
    本函数不模拟 F 键、组合键或方向键，也不执行交易/撤单动作。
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
    """撤单快捷键存在版本/语义歧义，当前禁止自动发送。

    用户提供的当前快捷键表将 22 定义为“撤当前”，而旧版本实现曾将其
    当作“打开撤单界面”。在没有本机版本实测前，不能将其当作无副作用导航。
    """
    return {"ok": False,
            "msg": "快捷键22可能直接撤销当前委托，尚未完成当前客户端版本验证；"
                   "为避免误撤单，暂不自动发送，请在东方财富客户端手动打开撤单界面"}


# ---------------- 闪电交易面板（FlashTradeDlgDlg） ----------------
# 2026-11-10 实测（关键架构结论）：
#   - 指令 21/23 打开的闪电面板是**独立顶层对话框**（类名 FlashTradeDlgDlg，365x431），
#     不在主窗口/交易面板的 UIA 树里——旧版按「主窗口 child_window('闪买')」找控件的
#     路径在本版本全部失效；
#   - 面板内部同样自绘（唯一子窗口 ContainerWnd_DC），UIA 读不到字段，
#     字段校验/按钮定位统一走「PrintWindow 后台截图 + OCR」；
#   - **自动带码链路**：主窗口处于某标的行情页时按 21/23，面板自动带出
#     证券代码/名称/限价/可买(卖)数量——不再需要旧流程的键盘精灵手输代码，
#     从根上消除「代码输错窗口」的风险；
#   - 实测（118062，可用资金约1.83万）：1/4仓→20张、1/2仓→50张、全仓→110张、
#     清空→数量为空；卖出面板布局与买入完全一致（可卖140张自动带出）。

# 闪电面板窗口类名（标题与类名同名，且买卖面板共用此类名，方向靠 OCR 区分）
FLASH_DLG_CLASS = "FlashTradeDlgDlg"
# 面板基准尺寸（下列坐标在此尺寸下实测）
FLASH_BASE_W, FLASH_BASE_H = 365, 431
# 仓位按钮中心（与 RATIO 语义对应：1=全仓）
FLASH_RATIO_XY = {"1": (62, 338), "1/2": (142, 338), "1/3": (221, 338), "1/4": (301, 338)}
# 清空按钮 / 提交按钮（买入与卖出按钮位置相同）/ 右上角关闭 X
FLASH_CLEAR_XY = (102, 386)
FLASH_SUBMIT_XY = (263, 386)
FLASH_CLOSE_XY = (352, 16)
# 委托价格输入框中心（「买入价格/卖出价格」行右侧输入框，与限价委托下拉配套）
FLASH_PRICE_XY = (185, 221)
# 数量字段的 OCR 条带（y0, y1, x0, x1）：读「买入数量/卖出数量」右侧数值
FLASH_QTY_BAND = (290, 312, 85, 250)
# 价格字段的 OCR 条带（y0, y1, x0, x1）：读「买入价格/卖出价格」右侧数值
FLASH_PRICE_BAND = (212, 232, 85, 280)
# 面板出现轮询间隔
FLASH_POLL_INTERVAL = 0.4


def find_flash_dialog():
    """查找打开中的闪电交易面板（顶层 FlashTradeDlgDlg 对话框）。

    返回:
        面板句柄 int；未打开返回 None。
    """
    found = []

    def _enum(hwnd, _param):
        if win32gui.IsWindowVisible(hwnd) and win32gui.GetClassName(hwnd) == FLASH_DLG_CLASS:
            found.append(hwnd)
        return True

    win32gui.EnumWindows(_enum, None)
    return found[0] if found else None


def close_flash_dialog(hwnd=None) -> bool:
    """关闭闪电面板（点右上角 X，等价手工关闭；无面板返回 False）。"""
    import pyautogui

    hwnd = hwnd or find_flash_dialog()
    if not hwnd:
        return False
    with gui_session("关闭闪电面板"):
        focus_window(hwnd)
        left, top, _r, _b = pane_rect(hwnd)
        sx, sy = _scaled(hwnd, *FLASH_CLOSE_XY, FLASH_BASE_W, FLASH_BASE_H)
        pyautogui.click(left + sx, top + sy)
        time.sleep(0.6)
    return find_flash_dialog() is None


def open_flash_dialog(side: str, code: str, timeout: float = 8.0):
    """跳到标的行情页并打开闪电面板（面板自动带码，无需手输代码）。

    流程：已有面板先关掉（避免旧代码残留）→ 主窗口输入 6 位代码+回车
    （键盘精灵跳页）→ 输入 21/23+回车 → 轮询等待面板出现。

    参数:
        side: buy/sell。
        code: 6 位证券代码。
        timeout: 等待面板出现的秒数。
    返回:
        面板句柄 int。
    异常:
        RuntimeError: 主窗口不存在、代码非法或面板未出现。
    """
    import pyautogui

    if side not in ("buy", "sell"):
        raise ValueError("非法买卖方向")
    if not re.fullmatch(r"\d{6}", str(code)):
        raise ValueError("代码需为6位数字")
    # 已开面板先关：面板只在打开瞬间从主窗口当前标的带码，复用旧面板会带出旧代码
    close_flash_dialog()
    main = find_main_hwnd()
    if not main:
        raise RuntimeError("东方财富客户端未运行：请先启动客户端")

    with gui_session(f"打开闪电{'买' if side == 'buy' else '卖'}面板 {code}"):
        focus_window(main)
        time.sleep(0.2)
        pyautogui.write(str(code), interval=0.06)
        time.sleep(0.15)
        pyautogui.press("enter")
        time.sleep(1.2)          # 等行情页切换完成
        pyautogui.write("21" if side == "buy" else "23", interval=0.08)
        time.sleep(0.15)
        pyautogui.press("enter")
        deadline = time.time() + timeout
        while time.time() < deadline:
            time.sleep(FLASH_POLL_INTERVAL)
            hwnd = find_flash_dialog()
            if hwnd:
                log.info("闪电面板已打开 side=%s code=%s hwnd=%s", side, code, hwnd)
                return hwnd
    raise RuntimeError("发送 21/23 后闪电面板未出现：请确认客户端交易已登录、"
                       "主窗口处于行情界面后重试")


def flash_capture(hwnd, focus: bool = False):
    """截取闪电面板画面（默认 PrintWindow 后台截图，不抢焦点）。"""
    if focus:
        focus_window(hwnd)
    img = print_window_capture(hwnd)
    if img is None:                      # 最小化等场景回退置前截屏
        focus_window(hwnd)
        from PIL import ImageGrab
        img = ImageGrab.grab(bbox=pane_rect(hwnd), all_screens=True)
    return img


def flash_read_text(hwnd):
    """OCR 闪电面板全文（归一化），供方向/登录态/代码校验。"""
    img = flash_capture(hwnd)
    items = em_ocr.ocr(img)
    return em_ocr.all_text(items), items


def _flash_band_scale(hwnd) -> float:
    """面板物理宽 / 基准宽：OCR 条带坐标按此换算（不同 DPI 屏幕下面板物理尺寸不同）。"""
    _l, _t, r, b = pane_rect(hwnd)
    return max(0.5, (r - _l) / FLASH_BASE_W)


def flash_read_qty(hwnd) -> int | None:
    """OCR 读取面板「买入数量/卖出数量」字段值；空/读不到返回 None。

    条带阈值定义在 365 宽基准空间，按面板实际物理尺寸等比换算，
    100%/125%/150% DPI 屏幕通用。
    """
    img = flash_capture(hwnd)
    k = _flash_band_scale(hwnd)
    y0, y1, x0, x1 = (v * k for v in FLASH_QTY_BAND)
    for it in em_ocr.ocr(img):
        if y0 <= it["y"] <= y1 and x0 <= it["x"] <= x1:
            num = em_ocr.to_num(it["text"])
            return int(num) if num is not None else None
    return None


def flash_set_price(hwnd, price: float) -> None:
    """尝试把面板的委托价格改写为指定值（保护价），并 OCR 回读校验。

    实测（2026-11-10）：当前客户端版本的闪电面板价格字段**不接受键盘输入与
    粘贴**——键入数字会被面板的键盘精灵路由走、ctrl+v 被忽略（价格锁跟盘口）。
    本方法保留是为客户端改版后可复用：输入后先 ESC 清场（绝不按回车——
    面板无焦点字段时回车可能触达提交按钮），再 OCR 校验，不符立即抛错拒单。

    参数:
        hwnd: 面板句柄。
        price: 目标委托价格（三位小数）。
    异常:
        RuntimeError: 读回价格与目标不符（当前版本必然触发，调用方据此拒单）。
    """
    import pyautogui

    text_price = f"{float(price):.3f}"
    with gui_session("改写委托价格"):
        click_flash(hwnd, *FLASH_PRICE_XY)
        pyautogui.hotkey("ctrl", "a")
        time.sleep(0.15)
        pyautogui.write(text_price, interval=0.05)
        time.sleep(0.3)
        pyautogui.press("esc")            # 清掉可能弹出的键盘精灵，绝不按回车
        time.sleep(0.4)
    # 回读校验：价格条带里必须出现目标价（条带按面板实际尺寸换算）
    img = flash_capture(hwnd)
    k = _flash_band_scale(hwnd)
    y0, y1, x0, x1 = (v * k for v in FLASH_PRICE_BAND)
    for it in em_ocr.ocr(img):
        if y0 <= it["y"] <= y1 and x0 <= it["x"] <= x1:
            got = em_ocr.to_num(it["text"])
            if got is not None and abs(got - float(price)) < 0.0005:
                log.info("委托价格已改写为 %s", text_price)
                return
    raise RuntimeError(
        f"委托价格改写失败：OCR 读回与目标 {text_price} 不符。"
        "当前版本闪电面板的价格字段锁跟盘口、不接受键入/粘贴，已拒绝继续下单；"
        "如需指定委托价格请到客户端手动修改")


def click_flash(hwnd, x: int, y: int, focus: bool = True):
    """在闪电面板内点击（基准坐标自动换算；点击无法后台化，需短暂置前）。"""
    import pyautogui

    if focus:
        focus_window(hwnd)
    left, top, _r, _b = pane_rect(hwnd)
    sx, sy = _scaled(hwnd, x, y, FLASH_BASE_W, FLASH_BASE_H)
    pyautogui.click(left + sx, top + sy)
    log.debug("闪电面板点击 (%d,%d) -> 屏幕 (%d,%d)", x, y, left + sx, top + sy)
    time.sleep(0.3)


def find_confirm_dialog(timeout: float = 0.0):
    """查找客户端「提示」确认对话框（#32770 顶层窗口，标准控件 UIA 可读）。

    参数:
        timeout: 大于 0 时轮询等待对话框出现。
    返回:
        对话框句柄 int；未出现返回 None。
    """
    import win32process

    deadline = time.time() + timeout
    while True:
        pids = _client_pids()
        found = []

        def _enum(hwnd, _param, pids=pids, found=found):
            # 默认参数绑定本轮的 pids/found（B023）：EnumWindows 同步回调，语义不变
            if not win32gui.IsWindowVisible(hwnd):
                return True
            if win32gui.GetClassName(hwnd) != "#32770":
                return True
            if win32gui.GetWindowText(hwnd) != "提示":
                return True
            if win32process.GetWindowThreadProcessId(hwnd)[1] not in pids:
                return True
            found.append(hwnd)
            return True

        win32gui.EnumWindows(_enum, None)
        if found:
            return found[0]
        if time.time() >= deadline:
            return None
        time.sleep(0.2)
