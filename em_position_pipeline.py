# -*- coding: utf-8 -*-
"""持仓转债多周期构建流水线（用户任务 11-27）。

流程（每只持仓转债）：
  1) 持仓获取：优先 em_sync.sync_positions()（客户端 OCR 实时同步），
     失败降级 em_sync.list_positions()（本地镜像）；只保留可转债（11/12 开头）。
  2) 客户端 GUI：跳转该券 → 尝试切 1分钟K线（失败降级当前周期）→
     OCR 右上角最新价（大字），与后端 1分钟收盘交叉校验。
  3) 自建周期柱：fetch_bond_kline(code, "1") 取 1分钟数据 →
     按交易时段聚合出 5分钟 / 15分钟 OHLCV（不依赖客户端/东财 5/15 接口）→
     indicators.macd / kdj 计算指标。
  4) 保存：data_cache/position_pipeline/YYYYMMDD/{code}_{period}.csv。
  5) 汇总：各子步耗时 + 成功率表。

运行：python em_position_pipeline.py
"""
import os
import re
import sys
import time
from datetime import datetime

sys.path.insert(0, ".")
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent / "backend"))

import pandas as pd
import pyautogui
from PIL import ImageGrab

from stock_analysis import em_client, em_ocr, em_sync
from stock_analysis.bonds import fetch_bond_kline
from stock_analysis.indicators import macd, kdj
from stock_analysis.log import get_logger

log = get_logger("pipeline")

# 输出目录：按日期归档
OUT_DIR = os.path.join("data_cache", "position_pipeline", datetime.now().strftime("%Y%m%d"))

# 转债代码特征：沪 11xxxx、深 12xxxx
BOND_RE = re.compile(r"^(11|12)\d{4}$")

# 客户端右上角最新价条带（2566 宽窗口实测：大字价格 x≈0.93-1.0w，y≈0.06-0.10h）
PRICE_BAND = (0.925, 0.055, 1.0, 0.105)


# ---------------- 1) 持仓获取 ----------------

def get_bond_positions() -> tuple[list, dict]:
    """获取持仓转债列表（OCR 实时同步优先，本地镜像兜底）。

    返回:
        (转债持仓行列表, {步骤: 成功bool})。"""
    info = {}
    rows = None
    try:
        t0 = time.time()
        r = em_sync.sync_positions()
        rows = r.get("rows") or []
        info["sync_ocr"] = True
        log.info("持仓 OCR 同步成功：%d 行，耗时 %.2fs", len(rows), time.time() - t0)
    except Exception as exc:
        info["sync_ocr"] = False
        log.warning("持仓 OCR 同步失败（降级本地镜像）：%s", exc)
    if rows is None:
        try:
            rows = em_sync.list_positions()
            info["mirror"] = True
            log.info("本地持仓镜像读取成功：%d 行", len(rows))
        except Exception as exc:
            info["mirror"] = False
            log.error("本地持仓镜像也失败：%s", exc)
            return [], info
    bonds = [r for r in rows if BOND_RE.match(str(r.get("code", "")))
             and (r.get("num") or 0) > 0]
    log.info("持仓转债（在持）：%d 只：%s", len(bonds),
             [f"{r['code']}({r.get('name','')})" for r in bonds])
    return bonds, info


# ---------------- 2) 客户端读价 ----------------

def read_client_price(hwnd, code: str, stats: dict) -> tuple[float | None, str]:
    """客户端跳转证券 → 尝试 1分钟K线 → OCR 右上角最新价。

    参数:
        hwnd: 主窗口句柄。
        code: 6 位转债代码。
        stats: 成功率统计 dict（就地更新）。
    返回:
        (OCR 价格或 None, 周期说明)。"""
    from em_gui_verify import jump_to_bond, pick_period, current_period, grab_main

    ok = jump_to_bond(hwnd, code)
    stats["jump"] = stats.get("jump", 0) + (1 if ok else 0)
    if not ok:
        return None, "跳转失败"
    ok_p, how = pick_period(hwnd, "1")
    cur = current_period(hwnd)
    period_desc = cur or "未知"
    if ok_p and cur == "1分钟线":
        stats["period_1m"] = stats.get("period_1m", 0) + 1
    # 右上角最新价条带 OCR（屏幕抓取：价格大字在窗口内，PrintWindow 也可，
    # 统一 grab_main 保持坐标系一致）
    img, rect = grab_main(hwnd)
    w, h = rect[2] - rect[0], rect[3] - rect[1]
    x0, y0, x1, y1 = PRICE_BAND
    band = img.crop((int(w * x0), int(h * y0), int(w * x1), int(h * y1)))
    price = None
    for it in sorted(em_ocr.ocr(band), key=lambda d: -len(d["text"])):
        m = re.search(r"\d{2,3}\.\d{2,3}", em_ocr.normalize(it["text"]))
        if m:
            price = float(m.group())
            break
    stats["price_ocr"] = stats.get("price_ocr", 0) + (1 if price else 0)
    return price, period_desc


# ---------------- 3) 自建 5/15 分钟柱 + 指标 ----------------

def _trading_minute_index(ts: pd.Series) -> pd.Series:
    """把分钟时间戳映射为「当日交易分钟序号」：09:30(竞价)=0，09:31=1 …
    11:30=120，13:01=121 … 15:00=240（午休不占序号，与东财柱切分口径一致）。"""
    t = pd.to_datetime(ts)
    mins = t.dt.hour * 60 + t.dt.minute
    am = (mins >= 570) & (mins <= 690)          # 09:30-11:30
    pm = (mins >= 781) & (mins <= 900)          # 13:01-15:00
    idx = mins - 570                            # 上午：09:30→0 … 11:30→120
    idx = idx.where(am, mins - 690 + 120)       # 下午：13:01→121 … 15:00→240
    return idx.where(am | pm, -1)


def build_higher_tf(df1: pd.DataFrame, n: int) -> pd.DataFrame:
    """1分钟K线 → N分钟聚合柱（自建，open=首/high=max/low=min/close=last/volume=sum）。

    分组规则（实测东财时间戳为收盘时刻约定）：
      - 5分柱 09:35 = 1分柱 09:30(竞价并入)-09:35；11:30 柱 = 11:26-11:30；
      - 下午 13:05 柱 = 13:01-13:05（首柱不足 n 根属正常）；
      - 柱时间标签取柱内最后一根 1分柱时间（收盘时刻）。

    参数:
        df1: 1分钟K线表（datetime, open, close, high, low, volume）。
        n: 目标周期分钟数（5/15）。
    返回:
        聚合后的 DataFrame。"""
    df = df1.copy()
    mi = _trading_minute_index(df["datetime"])
    keep = mi >= 0
    df, mi = df[keep].copy(), mi[keep]
    # ceil(mi/n)，竞价柱(mi=0)并入首柱（g=0→1）
    df["_g"] = ((mi + n - 1) // n).clip(lower=1)
    day = pd.to_datetime(df["datetime"]).dt.date
    out = (df.groupby([day, "_g"], as_index=False)
             .agg(datetime=("datetime", "last"), open=("open", "first"),
                  high=("high", "max"), low=("low", "min"),
                  close=("close", "last"), volume=("volume", "sum")))
    return out.sort_values("datetime").reset_index(drop=True)


def process_bond(code: str, stats: dict) -> dict:
    """单只转债：1分钟数据 → 5/15分钟柱 + MACD/KDJ → 存 CSV。

    返回:
        {code, 各周期bar数, 最新指标值, 文件列表, 耗时}。"""
    t0 = time.time()
    res = {"code": code, "files": [], "bars": {}, "last_ind": {}}
    try:
        df1 = fetch_bond_kline(code, "1")
        if df1 is None or df1.empty:
            log.warning("%s 无1分钟数据", code)
            return res
        stats["data_1m"] = stats.get("data_1m", 0) + 1
        res["bars"]["1"] = len(df1)
        for n in (5, 15):
            dfn = build_higher_tf(df1, n)
            if dfn.empty:
                continue
            m = macd(dfn["close"])
            k = kdj(dfn)
            full = dfn.join(m).join(k)
            path = os.path.join(OUT_DIR, f"{code}_{n}m.csv")
            full.to_csv(path, index=False, encoding="utf-8-sig")
            res["files"].append(path)
            res["bars"][str(n)] = len(dfn)
            last = full.iloc[-1]
            res["last_ind"][f"{n}m"] = {
                "close": round(float(last["close"]), 3),
                "dif": round(float(last["dif"]), 4),
                "dea": round(float(last["dea"]), 4),
                "hist": round(float(last["hist"]), 4),
                "k": round(float(last["k"]), 2),
                "d": round(float(last["d"]), 2),
                "j": round(float(last["j"]), 2),
            }
        stats["build"] = stats.get("build", 0) + 1
    except Exception as exc:
        log.error("%s 构建失败：%s", code, exc)
    res["elapsed"] = round(time.time() - t0, 2)
    return res


# ---------------- 主流程 ----------------

def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    em_client.init()
    total_t0 = time.time()
    stats = {}

    # 步骤1：持仓
    print("=" * 66)
    print("步骤1 获取持仓转债")
    t = time.time()
    bonds, pos_info = get_bond_positions()
    step1_t = time.time() - t
    print(f"  持仓转债 {len(bonds)} 只，耗时 {step1_t:.2f}s，来源={pos_info}")
    if not bonds:
        print("  无持仓转债，终止")
        return

    # 步骤2/3：逐券 GUI 读价 + 自建周期
    hwnd = em_client.find_main_hwnd()
    from em_gui_verify import set_topmost
    results = []
    if hwnd:
        set_topmost(hwnd)
        import atexit
        atexit.register(set_topmost, hwnd, False)
    print("=" * 66)
    print("步骤2/3 逐券：客户端读价 + 自建5/15分钟柱+MACD/KDJ")
    for b in bonds:
        code = str(b["code"])
        stats["total"] = stats.get("total", 0) + 1
        line = {"code": code, "name": b.get("name")}
        if hwnd:
            with em_client.gui_session(f"pipeline-{code}"):
                price, period = read_client_price(hwnd, code, stats)
            line["client_price"] = price
            line["client_period"] = period
            # 交叉校验：客户端价 vs 后端1分钟最新收盘
            try:
                df1 = fetch_bond_kline(code, "1")
                back = float(df1["close"].iloc[-1]) if len(df1) else None
                line["backend_close"] = back
                if price and back:
                    line["price_diff"] = round(abs(price - back), 3)
            except Exception:
                pass
        r = process_bond(code, stats)
        line.update(r)
        results.append(line)
        print(f"  {code} {b.get('name','')}: 客户端价={line.get('client_price')} "
              f"周期={line.get('client_period')} 后端收盘={line.get('backend_close')} "
              f"柱数={r['bars']} 耗时={r.get('elapsed')}s")

    # 步骤4：汇总
    total = stats.get("total", 0) or 1
    print("=" * 66)
    print("步骤4 耗时与成功率汇总")
    print(f"  步骤1 持仓获取耗时: {step1_t:.2f}s")
    print(f"  全流程总耗时: {time.time() - total_t0:.2f}s")
    for key, label in (("jump", "客户端跳转"), ("period_1m", "切1分钟成功"),
                       ("price_ocr", "价格OCR"), ("data_1m", "1分钟数据"),
                       ("build", "5/15柱+指标构建")):
        c = stats.get(key, 0)
        print(f"  {label}: {c}/{total} = {c / total * 100:.0f}%")
    # 结果落盘
    with open(os.path.join(OUT_DIR, "summary.csv"), "w", encoding="utf-8-sig", newline="") as f:
        import csv as _csv
        if results:
            cols = list({k for r in results for k in r if k != "last_ind"})
            wtr = _csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
            wtr.writeheader()
            for r in results:
                wtr.writerow(r)
    print(f"  明细已存: {OUT_DIR}/  (每券 *_5m.csv / *_15m.csv + summary.csv)")


if __name__ == "__main__":
    main()
