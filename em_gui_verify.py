# -*- coding: utf-8 -*-
"""东方财富客户端 GUI 链路验证脚本（用户任务：1分钟K线右侧成交OCR + 15分钟K线悬停弹框OCR）。

实测布局（1777x916 窗口，2026-11-27 截图确认）：
  - 周期页签行：y≈50，横排「分时 1分 5分 15分 30分 60分 日K 周K 月K」，x≈1520-1800；
  - 右侧分时成交面板：x≈86.5%-100% 窗口宽，表头「成交时间 价格 成交量 笔数」；
  - K线绘图区：x≈2%-84%，最后一根K线贴着绘图区右缘（x≈82%）；
  - 悬停数据行：十字光标触发后，绘图区顶部 y≈5.5%-10% 显示
    「时间:xxx 开:xxx 高:xxx 低:xxx 收盘:xxx 涨幅:xxx 量:xxx」单行数据框。

流程：
  步骤1  launch_client() 幂等启动（已运行则直接拿句柄），计时
  步骤2  跳转 118062（带弹窗清理+OCR校验重试）→ 点「1分」页签 → OCR 右侧分时成交，计时
  步骤3  点「15分」页签 → 鼠标移到最后一根K线 → 截屏 OCR 顶部悬停数据行，计时

探测模式（--probe）：跳转后全窗 OCR + 截图存档，用于校准坐标布局。
"""
import ctypes
import re
import sys
import time

sys.path.insert(0, ".")
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent / "backend"))

import pyautogui
import win32con
import win32gui
from PIL import ImageGrab

from stock_analysis import em_client, em_ocr
from stock_analysis.log import get_logger

log = get_logger("em_gui_verify")

# 验证用转债代码（天准转债，方法论示例券）
BOND_CODE = "118062"


def set_topmost(hwnd, on: bool = True):
    """强制客户端窗口置顶/取消置顶（绕过系统前台锁）。

    实测（2026-11-27）：SetForegroundWindow/BringWindowToTop 受前台锁限制时，
    IDE 窗口仍盖在客户端左半部，全屏截图+裁剪会裁到 IDE 内容导致 OCR 校验失败。
    HWND_TOPMOST 是唯一可靠的置顶手段；脚本结束前必须恢复 NOTOPMOST。

    参数:
        hwnd: 主窗口句柄。
        on: True=置顶，False=取消置顶。"""
    flag = win32con.HWND_TOPMOST if on else win32con.HWND_NOTOPMOST
    # SWP_NOMOVE|NOSIZE|NOACTIVATE=0x1|0x2|0x10：只改层级不动位置尺寸不抢激活
    win32gui.SetWindowPos(hwnd, flag, 0, 0, 0, 0, 0x1 | 0x2 | 0x10)
    log.info("客户端置顶=%s", on)

# ---- 窗口内相对布局常量（2026-11-27 1分钟K线页截图实测，按比例）----
TAB_ROW_Y = 0.062          # 周期页签行 y（窗口高占比）
DEAL_STRIP_X0 = 0.780      # 右侧分时成交面板左缘 x 占比（五档行情之后、个股讨论之前）
DEAL_STRIP_X1 = 0.935      # 分时成交面板右缘 x 占比
KLINE_LAST_X = 0.755       # 最后一根K线的 x 占比（绘图区右缘内侧）
KLINE_MID_Y = 0.31         # 悬停时鼠标 y 占比（K线主体垂直中部）
HOVER_BAND = (0.008, 0.040, 0.60, 0.115)  # 悬停数据行条带 (x0,y0,x1,y1) 占比
                           # 加宽覆盖：页签行(0.05)→标题(0.066)→十字光标数据行(0.074~0.09)→MA行

# ---- K线周期切换策略（官方快捷键手册 2026-11-27 校订）----
# 手册确认：05/F5 = K线图与分时图切换（不是1分钟！之前"05 生效"是因为恰好
# 切回上次停留的K线周期页）。周期唯一入口是页签行「5日/5分钟/15分钟/30分钟/
# 60分钟/日线/周线/月线/更多周期」，1分钟在「更多周期」菜单内（别名表内置于
# find_tab）。十字光标：← → 移动（比鼠标坐标稳定）；01/F1 = 个股成交明细。


def step(label: str, fn, *args, **kw):
    """执行一个步骤并计时，返回 (结果, 耗时秒)。

    参数:
        label: 步骤名（日志输出用）。
        fn: 被计时函数。
    返回:
        (函数返回值, 耗时秒 float)。"""
    t0 = time.time()
    try:
        r = fn(*args, **kw)
    except Exception as exc:
        dt = time.time() - t0
        log.error("步骤[%s] 失败（%.2fs）：%s", label, dt, exc)
        raise
    dt = time.time() - t0
    log.info("步骤[%s] 完成，耗时 %.2fs", label, dt)
    return r, dt


def grab_main(main_hwnd):
    """截取主窗口画面（PrintWindow 后台截图，窗口坐标系）。

    实测（2026-11-27 双屏 4480x1440）：
      - ImageGrab.grab(bbox=副屏区域) 返回全黑；
      - 全屏抓取+按窗口坐标裁剪在双屏下原点错位（截到另一屏的 IDE）；
      - PrintWindow 不受遮挡与屏幕位置影响，是唯一稳定通道。
    悬停十字光标数据行是窗口内自绘覆盖层，PrintWindow 一并捕获。

    参数:
        main_hwnd: 主窗口句柄。
    返回:
        (PIL.Image, (left, top, right, bottom))——图片坐标原点即 rect 左上角。"""
    rect = em_client.pane_rect(main_hwnd)
    img = em_client.print_window_capture(main_hwnd)
    if img is not None:
        return img, rect
    # 兜底：置前后全屏抓取裁剪（PrintWindow 偶发失败时）
    em_client.focus_window(main_hwnd)
    full = ImageGrab.grab(all_screens=True)
    l, t, r, b = rect
    box = (max(0, l), max(0, t), min(full.width, r), min(full.height, b))
    return full.crop(box), box


def find_tab(items, label: str, rect, y_max_ratio: float = 0.10):
    """在 OCR 结果中找周期页签，返回屏幕坐标中心。

    实测（2026-11-27）：页签行常被 OCR 拼成一大块
    「5日5分钟15分钟30分钟60分钟日线周线月线更多周期」，
    因此两级策略：
      1) 独立文本块 fullmatch（"1分"/"15分钟" 等）；
      2) 在大块内按字符数等分估算目标页签的水平中心。

    参数:
        items: OCR 文本块列表（图片坐标系）。
        label: 页签匹配词（含别名，如 "1分"/"1分钟"）。
        rect: 截图对应屏幕区域，用于图片坐标→屏幕坐标换算。
        y_max_ratio: 只在窗口顶部该高度比例内找（页签行专属区域）。
    返回:
        (screen_x, screen_y) 或 None。"""
    norm = em_ocr.normalize
    h = rect[3] - rect[1]
    top_items = [it for it in items if it["y"] <= h * y_max_ratio]

    # 别名表：页签在不同客户端版本显示 "1分" 或 "1分钟"
    aliases = {"1": ("1分", "1分钟"), "5": ("5分", "5分钟"),
               "15": ("15分", "15分钟"), "30": ("30分", "30分钟"),
               "60": ("60分", "60分钟")}.get(label, (label,))

    # 1) 独立块精确匹配
    for it in top_items:
        if norm(it["text"]) in aliases:
            return rect[0] + int(it["x"]), rect[1] + int(it["y"])

    # 2) 大块内字符等分估算：找包含目标词的最长块
    best = None
    for it in top_items:
        n = norm(it["text"])
        for a in aliases:
            # 防 "1分钟" 误命中 "15分钟"：要求前面不是数字
            pos = n.find(a)
            while pos != -1:
                if pos == 0 or not n[pos - 1].isdigit():
                    cand = (it, a, pos)
                    if best is None or len(n) > len(norm(best[0]["text"])):
                        best = cand
                    break
                pos = n.find(a, pos + 1)
    if best:
        it, alias, pos = best
        n = norm(it["text"])
        # 块水平范围按字符数等分估算目标中心
        x0 = it["left"] if "left" in it else it["x"] - 60
        x1 = it["right"] if "right" in it else it["x"] + 60
        cw = (x1 - x0) / max(len(n), 1)
        cx = x0 + cw * (pos + len(alias) / 2)
        return rect[0] + int(cx), rect[1] + int(it["y"])
    return None


def find_tab_text(items, text: str, rect, y_max_ratio: float = 0.10):
    """在页签行按文本找块并返回屏幕中心坐标（用于「更多周期」按钮）。"""
    norm = em_ocr.normalize
    h = rect[3] - rect[1]
    for it in items:
        if it["y"] <= h * y_max_ratio and text in norm(it["text"]):
            return rect[0] + int(it["x"]), rect[1] + int(it["y"])
    return None


def find_tab_any(items, label: str, rect):
    """全窗口找周期页签（顶部页签行 + 底部周期工具行都扫）。

    实测（2026-11-27 截图）：客户端有两条周期入口——
      - 顶部：分时 5日 5分钟 15分钟 30分钟 60分钟 日线 周线 月线 更多周期
      - 底部工具行：分时 周K 月K 1分 3分 5分 15分 30分 60分 9分 120分 日K …
    「1分」只在底部行，故需全窗搜索。匹配优先级：
      1) 独立块 normalize 完全等于别名；
      2) 大块内字符等分估算（顶部行常被拼成一块）。

    参数:
        items: OCR 文本块列表（图坐标）。
        label: 周期别名 key（"1"/"5"/"15"/"30"/"60"）。
        rect: 屏幕区域原点，用于换算屏幕坐标。
    返回:
        (screen_x, screen_y) 或 None。"""
    norm = em_ocr.normalize
    aliases = {"1": ("1分", "1分钟"), "5": ("5分", "5分钟"),
               "15": ("15分", "15分钟"), "30": ("30分", "30分钟"),
               "60": ("60分", "60分钟")}.get(label, (label,))
    # 1) 独立块完全匹配（底部行的小块）
    for it in items:
        if norm(it["text"]) in aliases:
            return rect[0] + int(it["x"]), rect[1] + int(it["y"])
    # 2) 大块字符等分（顶部行拼接块），限页签行高度
    h = rect[3] - rect[1]
    best = None
    for it in items:
        if it["y"] > h * 0.10:
            continue
        n = norm(it["text"])
        for a in aliases:
            pos = n.find(a)
            while pos != -1:
                if pos == 0 or not n[pos - 1].isdigit():
                    if best is None or len(n) > len(norm(best[0]["text"])):
                        best = (it, a, pos)
                    break
                pos = n.find(a, pos + 1)
    if best:
        it, alias, pos = best
        n = norm(it["text"])
        cw = (it["right"] - it["left"]) / max(len(n), 1)
        cx = it["left"] + cw * (pos + len(alias) / 2)
        return rect[0] + int(cx), rect[1] + int(it["y"])
    return None


def find_tab_bottom_band(img, rect, aliases, y0=0.86, y1=0.94):
    """底部周期工具行定位：该行字号极小（约10px），整图 OCR 会漏识，
    裁出条带放大 3 倍做二次 OCR（同 em_ocr 表头回补思路），再换算回屏幕坐标。

    实测（2026-11-27）：底部行形如「分时 周K 月K 1分 3分 5分 15分 30分 60分
    9分 120分 日K …」，是 1分钟 周期的唯一可靠入口（顶部行没有 1分）。

    参数:
        img: 窗口截图（grab_main 的图）。
        rect: 屏幕区域原点。
        aliases: 目标别名元组（如 ("1分", "1分钟")）。
        y0, y1: 条带上下沿占比。
    返回:
        (screen_x, screen_y) 或 None。"""
    norm = em_ocr.normalize
    scale = 3
    h = img.height
    crop = img.crop((0, int(h * y0), img.width, int(h * y1)))
    crop = crop.resize((crop.width * scale, crop.height * scale))
    for it in em_ocr.ocr(crop):
        if norm(it["text"]) in aliases:
            sx = rect[0] + int(it["x"] / scale)
            sy = rect[1] + int(h * y0) + int(it["y"] / scale)
            return sx, sy
    return None


def current_period(main_hwnd):
    """OCR 顶部数据行读当前K线周期（形如「天准转债（60分钟线,前复权）」）。

    用途：周期切换失败时降级验证——客户端会记忆上次周期，
    只要当前已是目标周期就视同成功；否则如实返回当前周期供报告。

    参数:
        main_hwnd: 主窗口句柄。
    返回:
        周期描述字符串（如 "60分钟线"），读不到返回 None。"""
    img, _rect = grab_main(main_hwnd)
    top = img.crop((0, int(img.height * 0.05), int(img.width * 0.5), int(img.height * 0.10)))
    text = em_ocr.all_text(em_ocr.ocr(top))
    m = re.search(r"(\d+分钟线|日线|周线|月线|1分钟线)", text)
    return m.group(1) if m else None


def pick_period(main_hwnd, label: str):
    """切换到指定周期K线：优先直接点页签；页签行没有该周期时走「更多周期」下拉。

    实测（2026-11-27，官方快捷键手册 + 截图校订）：
      - 顶部页签行 OCR 常拼成一大块「5日5分钟15分钟30分钟60分钟日线周线月线更多周期」，
        且没有 1分钟（05/F5 是K线/分时切换，不是1分钟）；
      - 1分钟的可靠入口是**底部周期工具行**（分时 周K 月K 1分 3分 5分 15分…），
        该行是 DirectUI 子层：PrintWindow 截不到、整图 OCR 漏识小字，
        必须屏幕抓取 + 条带放大二次 OCR；
      - 「更多周期」浮层菜单两种截图都拿不到，仅作最后兜底。

    参数:
        main_hwnd: 主窗口句柄。
        label: 周期别名 key（"1"/"5"/"15"/"30"/"60"）。
    返回:
        (是否成功, 方式描述)。"""
    aliases = {"1": ("1分", "1分钟"), "5": ("5分", "5分钟"),
               "15": ("15分", "15分钟"), "30": ("30分", "30分钟"),
               "60": ("60分", "60分钟")}.get(label, (label,))
    em_client.focus_window(main_hwnd)
    img, rect = grab_main(main_hwnd)
    items = em_ocr.ocr(img)
    # 全窗找页签：1分钟在底部周期工具行，15/30/60 顶部行就有
    xy = find_tab_any(items, label, rect)
    if xy:
        em_client.focus_window(main_hwnd)
        pyautogui.click(*xy)
        return True, "直接点页签"
    # 底部周期行小字整图 OCR 漏识 → 条带放大二次 OCR（1分钟主通道）。
    # 注意：该行是 DirectUI 子层，PrintWindow 截不到，必须用屏幕抓取
    # （窗口已置顶+主屏最大化，bbox 抓取可靠，2026-11-27 实测）。
    scr = ImageGrab.grab(bbox=rect, all_screens=True)
    xy_band = find_tab_bottom_band(scr, rect, aliases)
    if xy_band:
        em_client.focus_window(main_hwnd)
        pyautogui.click(*xy_band)
        return True, "底部周期行(放大OCR)"
    # 「更多周期」下拉兜底（1分钟唯一入口）
    xy_more = find_tab_text(items, "更多周期", rect)
    if not xy_more:
        return False, "页签与更多周期均未找到"
    em_client.focus_window(main_hwnd)
    pyautogui.click(*xy_more)
    time.sleep(1.0)
    norm = em_ocr.normalize
    # 菜单选项在 grab_main 图坐标系内（PrintWindow 窗口图），
    # 点击必须换算回屏幕坐标：screen = rect原点 + 图内坐标
    img2, rect2 = grab_main(main_hwnd)
    for it in em_ocr.ocr(img2):
        if norm(it["text"]) in aliases:
            sx = rect2[0] + int(it["x"])
            sy = rect2[1] + int(it["y"])
            pyautogui.click(sx, sy)
            return True, "更多周期下拉选择"
    return False, "更多周期下拉中未找到选项"


def jump_to_bond(main_hwnd, code: str, max_retry: int = 3):
    """跳转证券行情页，OCR 校验到位（弹窗会吞键盘精灵按键，实测需重试）。

    参数:
        main_hwnd: 主窗口句柄。
        code: 6 位证券代码。
        max_retry: 最多尝试次数。
    返回:
        True=页面已显示目标证券；False=重试耗尽仍未跳转成功。"""
    for attempt in range(1, max_retry + 1):
        em_client.dismiss_notice_popups()          # 先清公告/广告弹窗
        em_client.open_stock_in_client(code)
        time.sleep(2.0)
        em_client.focus_window(main_hwnd)
        time.sleep(0.4)
        img, rect = grab_main(main_hwnd)
        full = em_ocr.all_text(em_ocr.ocr(img))
        # 校验：行情页顶部一定显示 6 位代码或证券名称
        if code in full or "天准" in full:
            log.info("跳转校验通过（第 %d 次）", attempt)
            return True
        log.warning("跳转校验失败（第 %d 次）：OCR 未见 %s，重试", attempt, code)
    return False


def main():
    probe = "--probe" in sys.argv
    em_client.init()

    # ================= 步骤1：启动客户端（幂等，已运行则自动拿句柄） =================
    launch_res, t_launch = step("启动/复用客户端", em_client.launch_client)
    print(f"[1] launch_client: {launch_res}")
    main_hwnd = em_client.find_main_hwnd()
    print(f"[1] 主窗口句柄={main_hwnd} 耗时={t_launch:.2f}s")
    if not main_hwnd:
        log.error("未找到主窗口，终止")
        return
    # 移回主屏 + 最大化：实测（2026-11-27）页签行「分时 1分 5分 15分 30分 60分…」
    # 只在 2560 宽主屏最大化时完整显示；1920 宽副屏会折叠 1分 进「更多周期」，
    # 而菜单是 DirectUI 浮层截图不可靠——统一用主屏最大化布局直接点页签。
    # 遮挡问题不存在：截图走 PrintWindow（后台、不受遮挡），点击前 focus_window+置顶。
    user32 = ctypes.windll.user32
    user32.ShowWindow(main_hwnd, win32con.SW_RESTORE)
    time.sleep(0.4)
    user32.SetWindowPos(main_hwnd, 0, 10, 10, 2400, 1300, 0x0004)  # 先挪到主屏
    time.sleep(0.4)
    win32gui.ShowWindow(main_hwnd, win32con.SW_MAXIMIZE)
    time.sleep(0.8)
    set_topmost(main_hwnd)
    import atexit
    atexit.register(set_topmost, main_hwnd, False)

    if probe:
        # 探测模式：跳转 → 全窗 OCR 输出页签行与成交区文本块
        with em_client.gui_session("GUI探测"):
            ok = jump_to_bond(main_hwnd, BOND_CODE)
            print(f"[probe] 跳转成功={ok}")
            img, rect = grab_main(main_hwnd)
            items = em_ocr.ocr(img)
            w, h = rect[2] - rect[0], rect[3] - rect[1]
            print(f"[probe] rect={rect} 尺寸={w}x{h}")
            for it in sorted(items, key=lambda d: (d["y"], d["x"])):
                # 页签行 + 右侧成交区 + 悬停条带三个关键区域
                if it["y"] < h * 0.10 or it["x"] > w * DEAL_STRIP_X0:
                    print(f"  y={it['y']:6.0f} x={it['x']:6.0f} {it['text']!r}")
            img.save("em_probe.png")
            return

    # ================= 步骤2：打开 1 分钟K线 + OCR 右侧分时成交 =================
    with em_client.gui_session("GUI验证-1分钟成交OCR"):
        t2 = time.time()
        ok = jump_to_bond(main_hwnd, BOND_CODE)
        print(f"[2] 跳转 118062 成功={ok}")
        if not ok:
            log.error("跳转失败，终止（可能被弹窗/登录框干扰）")
            return

        # 切到 1 分钟K线；切换失败时降级：客户端记忆周期，验证当前即目标也算成功
        ok2, how2 = pick_period(main_hwnd, "1")
        cur2 = current_period(main_hwnd)
        if not ok2 and cur2 == "1分钟线":
            ok2, how2 = True, "页面已在1分钟(记忆周期)"
        print(f"[2] 切换1分钟K线: ok={ok2} 方式={how2} 当前周期={cur2}")
        if not ok2:
            log.warning("无法切换到 1 分钟K线，降级用当前周期 %s 继续验证成交OCR链路", cur2)
        time.sleep(1.5)  # 等K线切换重绘

        # 截图 → OCR 右侧分时成交条带（x 78%~93.5%，避开五档与个股讨论区）
        img, rect = grab_main(main_hwnd)
        w, h = rect[2] - rect[0], rect[3] - rect[1]
        right_strip = img.crop((int(w * DEAL_STRIP_X0), 0, int(w * DEAL_STRIP_X1), h))
        items, t_ocr2 = step("右侧成交区OCR", em_ocr.ocr, right_strip)
        rows = em_ocr.group_rows(items)
        # 分时成交行特征：时间 HH:MM（收盘后无秒）+ 价格 + 数量 + 买卖标记
        deal_rows = []
        for r in rows:
            joined = " ".join(c["text"] for c in r["cells"])
            if re.search(r"\d{1,2}:\d{2}(:\d{2})?\s+\d+\.\d+", joined):
                deal_rows.append(joined)
        print(f"[2] 分时成交识别行数={len(deal_rows)}（示例前10行）：")
        for r in deal_rows[:10]:
            print(f"    {r}")
        right_strip.save("em_1min_right.png")
        print(f"[2] 条带图已存 em_1min_right.png，OCR耗时={t_ocr2:.2f}s，步骤2总耗时={time.time()-t2:.2f}s")

    # ================= 步骤3：15分钟K线 + 悬停最后一根 + OCR 数据行 =================
    with em_client.gui_session("GUI验证-15分钟悬停OCR"):
        t3 = time.time()
        em_client.focus_window(main_hwnd)
        time.sleep(0.4)
        ok3pick, how3 = pick_period(main_hwnd, "15")
        cur3 = current_period(main_hwnd)
        if not ok3pick and cur3 == "15分钟线":
            ok3pick, how3 = True, "页面已在15分钟(记忆周期)"
        print(f"[3] 切换15分钟K线: ok={ok3pick} 方式={how3} 当前周期={cur3}")
        if not ok3pick:
            log.warning("无法切换到 15 分钟K线，降级用当前周期 %s 继续验证悬停OCR链路", cur3)
        time.sleep(1.5)
        rect = em_client.pane_rect(main_hwnd)

        # 鼠标移到绘图区触发十字光标；多候选位置循环（盘前K线数据偏左，
        # 单一坐标可能落在绘图区空白处不触发）
        w, h = rect[2] - rect[0], rect[3] - rect[1]
        t0 = time.time()
        bx0, by0, bx1, by1 = HOVER_BAND
        text = ""
        popup = img
        for fx, fy in ((0.755, 0.31), (0.62, 0.35), (0.70, 0.40), (0.55, 0.30)):
            pyautogui.moveTo(rect[0] + int(w * fx), rect[1] + int(h * fy), duration=0.15)
            pyautogui.moveRel(2, 0, duration=0.1)   # 强制 mousemove 触发十字光标
            time.sleep(0.6)
            # 十字光标数据行是鼠标触发的覆盖层，PrintWindow 截不到 → 屏幕抓取
            img2 = ImageGrab.grab(bbox=rect, all_screens=True)
            popup = img2.crop((int(w * bx0), int(h * by0), int(w * bx1), int(h * by1)))
            text = em_ocr.all_text(em_ocr.ocr(popup))
            if "时间" in text:
                break
        popup.save("em_15min_hover.png")
        print(f"[3] 悬停数据行全文={text[:220]}")
        # 成功判据：含「时间」+「开/高/低/收盘」≥3 个字段 + 至少一个价格数字
        keys = ["开", "高", "低", "收盘"]
        hit = [k for k in keys if k in text]
        has_price = bool(re.search(r"\d{2,3}\.\d{2,3}", text))
        ok3 = "时间" in text and len(hit) >= 3 and has_price
        print(f"[3] 命中字段=时间+{hit}（{(1 if '时间' in text else 0)+len(hit)}/5） 含价格={has_price} → {'✅ 成功' if ok3 else '❌ 失败'}")
        print(f"[3] 悬停+截图+OCR总耗时={time.time()-t0:.2f}s，步骤3总耗时={time.time()-t3:.2f}s")


if __name__ == "__main__":
    main()
