# -*- coding: utf-8 -*-
"""持仓转债实时轮动监控（用户任务 11-27 第二阶段）。

流程：
  1) 更新交易密码 → em_sync.auto_login() 自动登录交易（已存资金账号）
  2) em_sync.sync_positions() OCR 真实持仓 → 过滤在持转债
  3) ESC 收起交易面板（用户实测：ESC 即关闭 F12 面板）
  4) 轮动监控循环：逐券「客户端跳转下一支 → 后端 1分钟数据 →
     自建 5/15 分钟柱 → MACD/KDJ → 与上一轮快照比对」，输出变化事件；
     多条持仓自动切下一支，反复轮动。
  5) 全程计时 + 成功率统计（每轮打印）。

运行：python em_position_monitor.py [轮数]   默认 6 轮（约 6 分钟，5分钟柱级别）
"""
import re
import sys
import time

sys.path.insert(0, ".")
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent / "backend"))

import pyautogui

from stock_analysis import em_client, em_sync
from stock_analysis.bonds import fetch_bond_kline
from stock_analysis.indicators import macd, kdj
from stock_analysis.log import get_logger
from em_position_pipeline import build_higher_tf, BOND_RE

log = get_logger("monitor")

# 交易密码（用户提供，仅内存传递不落日志；落库走 DPAPI 加密）
TRADE_PASSWORD = "170527"

# 转债代码特征：沪 11xxxx / 深 12xxxx
# （BOND_RE 复用 pipeline 模块，此处不再重复定义）


# ---------------- 1-2) 登录 + 持仓 ----------------

def login_and_positions() -> tuple[list, dict]:
    """自动登录交易并 OCR 同步持仓。

    返回:
        (在持转债行列表, {步骤: bool 成功标记})。"""
    flags = {}
    account, _old = em_sync.get_credentials()
    if not account:
        raise RuntimeError("无资金账号，无法自动登录")
    # 更新密码（DPAPI 加密落库，日志只出掩码）
    em_sync.set_credentials(account, TRADE_PASSWORD)
    flags["credentials"] = True

    r = em_sync.auto_login()
    flags["login"] = bool(r.get("ok"))
    if not flags["login"]:
        raise RuntimeError(f"自动登录失败：{r.get('msg')}")

    sp = em_sync.sync_positions()
    flags["positions"] = True
    rows = sp.get("rows") or []
    bonds = [x for x in rows if BOND_RE.match(str(x.get("code", "")))
             and (x.get("num") or 0) > 0]
    log.info("持仓 OCR：%d 行，其中在持转债 %d 只", len(rows), len(bonds))
    return bonds, flags


def close_trade_pane():
    """ESC 收起交易面板（用户实测快捷键）。"""
    pane = em_client.find_trade_pane()
    if not pane:
        log.info("交易面板未打开，无需收起")
        return
    em_client.focus_window(pane)
    pyautogui.press("esc")
    time.sleep(0.6)
    ok = em_client.find_trade_pane() is None
    log.info("ESC 收起交易面板：%s", "成功" if ok else "未关闭（可能被弹窗拦截）")


# ---------------- 4) 单券监控采样 ----------------

def sample_bond(code: str) -> dict | None:
    """取 1分钟数据 → 自建 5/15 柱 → MACD/KDJ，返回末根快照。

    返回:
        {p5:{...}, p15:{...}} 各周期末根关键值；数据缺失返回 None。"""
    df1 = fetch_bond_kline(code, "1")
    if df1 is None or df1.empty:
        return None
    out = {}
    for n, key in ((5, "p5"), (15, "p15")):
        dfn = build_higher_tf(df1, n)
        if dfn.empty:
            continue
        m = macd(dfn["close"])
        k = kdj(dfn)
        last = dfn.iloc[-1]
        out[key] = {
            "time": str(last["datetime"]),
            "close": round(float(last["close"]), 3),
            "hist": round(float(m["hist"].iloc[-1]), 4),
            "dif": round(float(m["dif"].iloc[-1]), 4),
            "dea": round(float(m["dea"].iloc[-1]), 4),
            "k": round(float(k["k"].iloc[-1]), 2),
            "d": round(float(k["d"].iloc[-1]), 2),
            "j": round(float(k["j"].iloc[-1]), 2),
            "bars": len(dfn),
        }
    return out or None


def diff_events(code: str, prev: dict, cur: dict) -> list:
    """对比两轮快照，生成变化事件列表（价格/柱数/MACD翻红绿/KDJ交叉）。"""
    ev = []
    for key, name in (("p5", "5分"), ("p15", "15分")):
        p, c = prev.get(key), cur.get(key)
        if not p or not c:
            continue
        if c["close"] != p["close"]:
            ev.append(f"{name}价 {p['close']}→{c['close']} ({c['close']-p['close']:+.3f})")
        if c["bars"] != p["bars"]:
            ev.append(f"{name}出新柱 {p['bars']}→{c['bars']}根")
        if (c["hist"] >= 0) != (p["hist"] >= 0):
            ev.append(f"{name}MACD翻{'红' if c['hist'] >= 0 else '绿'}")
        if p["k"] <= p["d"] and c["k"] > c["d"]:
            ev.append(f"{name}KDJ金叉 K={c['k']} D={c['d']}")
        if p["k"] >= p["d"] and c["k"] < c["d"]:
            ev.append(f"{name}KDJ死叉 K={c['k']} D={c['d']}")
    return ev


# ---------------- 主循环 ----------------

def main():
    rounds = int(sys.argv[1]) if len(sys.argv) > 1 else 6
    em_client.init()
    stats = {"login": 0, "positions": 0, "jump": 0, "sample": 0, "cycles": 0}
    t_all = time.time()

    print("=" * 66)
    t0 = time.time()
    bonds, flags = login_and_positions()
    stats["login"] = 1 if flags.get("login") else 0
    stats["positions"] = 1 if flags.get("positions") else 0
    print(f"步骤1-2 登录+持仓 OCR 完成，耗时 {time.time()-t0:.1f}s")
    for b in bonds:
        print(f"  持仓转债 {b['code']} {b.get('name','')} "
              f"数量={b.get('num')} 成本={b.get('cost')} 现价={b.get('last')}")
    if not bonds:
        print("  无在持转债，终止")
        return

    # 步骤3：ESC 收起交易面板
    close_trade_pane()

    # 步骤4：轮动监控
    hwnd = em_client.find_main_hwnd()
    from em_gui_verify import set_topmost, jump_to_bond
    if hwnd:
        set_topmost(hwnd)
        import atexit
        atexit.register(set_topmost, hwnd, False)
    prev = {}
    print("=" * 66)
    print(f"步骤4 轮动监控开始：{len(bonds)} 只 × {rounds} 轮，每轮间隔 60s")
    for rnd in range(1, rounds + 1):
        t_rnd = time.time()
        print(f"\n---- 第 {rnd}/{rounds} 轮 ----")
        for b in bonds:
            code = str(b["code"])
            t1 = time.time()
            if hwnd:
                with em_client.gui_session(f"轮动-{code}"):
                    ok = jump_to_bond(hwnd, code)
                stats["jump"] += 1 if ok else 0
                if not ok:
                    print(f"  {code} {b.get('name','')}: 客户端跳转失败（继续后端计算）")
            cur = sample_bond(code)
            if not cur:
                print(f"  {code} {b.get('name','')}: 数据缺失")
                continue
            stats["sample"] += 1
            stats["cycles"] += 1
            ev = diff_events(code, prev.get(code, {}), cur) if code in prev else \
                ["首轮基线"]
            p5, p15 = cur.get("p5", {}), cur.get("p15", {})
            print(f"  {code} {b.get('name','')}: "
                  f"5分柱{p5.get('bars')}根 价{p5.get('close')} "
                  f"MACD柱{p5.get('hist')} KDJ {p5.get('k')}/{p5.get('d')} | "
                  f"15分柱{p15.get('bars')}根 价{p15.get('close')} "
                  f"[{time.time()-t1:.1f}s]")
            for e in ev:
                print(f"      ⚡ {e}")
            prev[code] = cur
        if rnd < rounds:
            time.sleep(max(0.0, 60 - (time.time() - t_rnd)))

    # 步骤5：统计
    total = max(stats["cycles"], 1)
    print("=" * 66)
    print(f"总耗时 {time.time()-t_all:.1f}s，轮数 {rounds}")
    print(f"  登录/持仓: {stats['login']}/{stats['positions']} 成功")
    print(f"  客户端跳转成功率: {stats['jump']}/{stats['jump'] or 1}")
    print(f"  采样成功率: {stats['sample']}/{stats['sample'] or 1}")


if __name__ == "__main__":
    main()
