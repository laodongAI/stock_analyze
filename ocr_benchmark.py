# -*- coding: utf-8 -*-
"""OCR 引擎 A/B 评测工具（L3 路线，用户批准 2026-11-30）。

用途：对 data_cache/em_snapshots 的真实东方财富面板截图做同图对比评测——
  - 基线：当前引擎（rapidocr_onnxruntime + v5 模型）
  - 候选：网格 ROI 模式（HungerG 的 em_grid 落地后接入）
  - 候选：rapidocr 新版 + PP-OCRv6_small / v6_medium（接口就绪后接入）

指标（每引擎一份报告）：
  1. 耗时分布：P50/P95/max（单图端到端 OCR 秒数）；
  2. 表头命中率：能命中 资金持仓/当日委托/当日成交/证券代码 任一的图片比例；
  3. 解析行数：parse_positions/orders/deals 平均行数；
  4. 字段异常率：可疑数值占比（盈亏比例绝对值>500、疑似负号丢失 0.xxx% 等）。

红线（协调区约定）：本工具只读截图与调用 em_ocr 公开接口，绝不修改任何引擎文件；
v6 接入点唯一约定在 em_ocr._get_engine() 的 SA_OCR_ENGINE 开关。

运行：
    python ocr_benchmark.py                # 默认抽样 20 张，引擎=当前
    python ocr_benchmark.py --n 50         # 加大样本
    python ocr_benchmark.py --engine v6_small   # 候选引擎（需 em_ocr 已支持）
"""
import argparse
import glob
import json
import os
import re
import statistics
import sys
import time

sys.path.insert(0, ".")

from PIL import Image

from stock_analysis import em_ocr
from stock_analysis.em_sync import SNAPSHOT_DIR

# 表头关键字（与 em_sync._check_pane_text 的口径一致）
_HEADER_KEYS = ("资金持仓", "当日委托", "当日成交", "证券代码")
# 可疑数值：盈亏比例绝对值超 500%（真实转债持仓极少超过）、疑似负号丢失形态
_SUSPICIOUS_PCT = re.compile(r"(?<![-\d])0\.\d{1,3}%")


def _sample_images(n: int) -> list:
    """从 em_snapshots 均匀抽样 n 张（按时间序等距取，覆盖不同时段/页签）。"""
    files = sorted(glob.glob(os.path.join(SNAPSHOT_DIR, "*.png")))
    if not files:
        return []
    step = max(1, len(files) // n)
    return files[::step][:n]


def _quality_metrics(items) -> dict:
    """对单图 OCR 结果计算质量指标。"""
    text = em_ocr.all_text(items)
    header_hit = any(k in text for k in _HEADER_KEYS)
    rows_p = em_ocr.parse_positions(items)
    rows_o = em_ocr.parse_orders(items)
    rows_d = em_ocr.parse_deals(items)
    # 可疑字段计数：解析行里 pnl_pct 绝对值>500 或出现「0.xxx%」丢负号形态
    suspicious = 0
    total_fields = 0
    for r in rows_p:
        for key in ("pnl_pct", "day_pnl_pct"):
            v = r.get(key)
            if v is not None:
                total_fields += 1
                if abs(v) > 500:
                    suspicious += 1
    suspicious += len(_SUSPICIOUS_PCT.findall(text))
    return {"header_hit": header_hit, "rows": len(rows_p) + len(rows_o) + len(rows_d),
            "suspicious": suspicious, "fields": total_fields}


def run(engine_tag: str, n: int) -> dict:
    """跑一轮评测并返回报告 dict。

    参数:
        engine_tag: 引擎标识（baseline=当前；v6_small 等需 em_ocr 支持 SA_OCR_ENGINE）。
        n: 抽样张数。
    返回:
        报告 dict（耗时分位 + 命中率 + 行数 + 异常率）。"""
    files = _sample_images(n)
    if not files:
        print(f"em_snapshots 无截图（{SNAPSHOT_DIR}），先在客户端跑一次持仓同步")
        sys.exit(1)
    print(f"[{engine_tag}] 抽样 {len(files)} 张，逐张 OCR 计时中…")
    times, metrics = [], []
    for i, f in enumerate(files, 1):
        img = Image.open(f).convert("RGB")
        t0 = time.time()
        try:
            items = em_ocr.ocr(img)
        except Exception as exc:
            print(f"  [{i}/{len(files)}] {os.path.basename(f)} 失败: {exc}")
            continue
        dt = time.time() - t0
        times.append(dt)
        m = _quality_metrics(items)
        metrics.append(m)
        print(f"  [{i}/{len(files)}] {os.path.basename(f)} {dt:.1f}s "
              f"表头={'✓' if m['header_hit'] else '✗'} 行数={m['rows']} 可疑={m['suspicious']}")
    if not times:
        print("全部失败")
        sys.exit(1)
    times_sorted = sorted(times)
    report = {
        "engine": engine_tag, "samples": len(times),
        "seconds_p50": round(statistics.median(times_sorted), 2),
        "seconds_p95": round(times_sorted[min(len(times_sorted) - 1,
                                              int(len(times_sorted) * 0.95))], 2),
        "seconds_max": round(max(times_sorted), 2),
        "header_hit_rate": round(sum(m["header_hit"] for m in metrics) / len(metrics), 4),
        "avg_rows": round(sum(m["rows"] for m in metrics) / len(metrics), 1),
        "suspicious_fields": sum(m["suspicious"] for m in metrics),
        "checked_fields": sum(m["fields"] for m in metrics),
    }
    print(f"\n[{engine_tag}] 报告: {json.dumps(report, ensure_ascii=False)}")
    out_dir = os.path.join("data_cache", "ocr_benchmark")
    os.makedirs(out_dir, exist_ok=True)
    out = os.path.join(out_dir, f"{engine_tag}_{time.strftime('%Y%m%d_%H%M%S')}.json")
    with open(out, "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=2)
    print(f"已存: {out}")
    return report


def main():
    ap = argparse.ArgumentParser(description="OCR 引擎 A/B 评测")
    ap.add_argument("--n", type=int, default=20, help="抽样张数（默认20）")
    ap.add_argument("--engine", default="baseline_v5",
                    help="引擎标识：baseline_v5 / grid_roi / v6_small / v6_medium")
    args = ap.parse_args()
    # 引擎开关透传给 em_ocr（v6 接入后生效；当前 em_ocr 忽略未知值并警告）
    os.environ["SA_OCR_ENGINE"] = args.engine
    run(args.engine, args.n)


if __name__ == "__main__":
    main()
