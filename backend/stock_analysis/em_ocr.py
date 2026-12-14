# -*- coding: utf-8 -*-
"""RapidOCR 封装 + 东方财富交易面板表格解析。

为什么必须 OCR：
    东方财富交易面板内部的表格全部是自绘控件，UIA 拿不到任何单元格；
    Ctrl+A / Ctrl+C、右键菜单、数据导出按钮实测均无效，所以“截图 + OCR”是唯一可读通道。

解析思路（不依赖固定列坐标，换页签也能用）：
    1. 把 OCR 结果按 y 聚类成“行”；
    2. 在行中找出表头行（能匹配到最多已知表头词的那一行）；
    3. 数据行的每个文本块按 x 距离归到最近的表头列，得到 {字段: 文本}。
    这样「资金持仓 / 当日委托 / 当日成交」三张表可共用同一套解析逻辑。
"""
import os
import re
import threading
from datetime import datetime

import numpy as np
from PIL import Image

from .log import get_logger

# 模块日志器
log = get_logger("em_ocr")

# OCR 引擎单例：首次调用才加载模型，避免拖慢 Web 服务启动
_engine = None
# 保护引擎初始化的线程锁（模型加载不是线程安全的）
_engine_lock = threading.Lock()

# 表头识别规则：顺序很重要，长词必须排在短词前面
# （否则“持仓盈亏比例”会先命中“持仓盈亏”，导致列含义错位）
_FIELD_RULES = [
    ("持仓盈亏比例", "pnl_pct"),      # 持仓盈亏比例（%）
    ("当日盈亏比例", "day_pnl_pct"),  # 当日盈亏比例（%）
    ("持仓盈亏", "pnl_amt"),          # 持仓盈亏金额
    ("当日盈亏", "day_pnl"),          # 当日盈亏金额
    ("证券代码", "code"),             # 证券代码
    ("证券名称", "name"),             # 证券名称
    ("持仓数量", "num"),              # 持仓数量
    ("股票余额", "num"),              # 股票余额（个股页签叫法）
    ("可用数量", "avail"),            # 可用数量
    ("可卖数量", "avail"),            # 可卖数量
    ("成本价", "cost"),               # 成本价
    ("最新价", "last"),               # 最新价
    ("买入均价", "buy_price"),        # 买入均价
    ("成交时间", "time"),             # 成交时间
    ("委托时间", "time"),             # 委托时间
    ("成交价格", "price"),            # 成交价格
    ("委托价格", "price"),            # 委托价格
    ("成交数量", "num"),              # 成交数量
    ("委托数量", "num"),              # 委托数量
    ("成交金额", "amount"),           # 成交金额
    ("委托编号", "order_no"),         # 委托编号
    ("买卖标志", "side"),             # 买卖标志
    ("操作", "side"),                 # 操作（买/卖）
    ("方向", "side"),                 # 方向
    ("委托状态", "status"),           # 委托状态
    ("状态", "status"),               # 状态
    ("手续费", "fee"),                # 手续费
    ("备注", "remark"),               # 备注
    ("序号", "seq"),                  # 序号
    ("序", "seq"),                    # 序（窄列常被截断）
]

# 数字提取：允许负号、千分位、百分号、全角负号
_NUM_RE = re.compile(r"-?\d+(?:\.\d+)?")


class _V6Adapter:
    """PP-OCRv6 引擎适配器（新版 rapidocr 包 → 旧版返回结构）。

    背景：下游 ocr()/recognize_cell() 全部按旧版 rapidocr_onnxruntime 的
    `(result, elapse)` 元组解析，v6 接入红线是「返回结构不许改」。
    本适配器把新版 RapidOCROutput 对象转换成同样的元组：
      - 整图模式（use_det=True）：result = [[四点坐标, 文本, 置信度], ...]
      - 单元格模式（use_det=False）：result = [[文本, 置信度], ...]
    """

    def __init__(self, engine):
        """保存新版引擎实例。

        参数:
            engine: rapidocr.RapidOCR 实例（已按 model_type 配置好 v6 模型）。
        """
        self._engine = engine

    def __call__(self, arr, use_det: bool = True, use_cls: bool = True, use_rec: bool = True):
        """执行识别并转换成旧版返回结构。

        参数:
            arr: BGR numpy 数组（与旧版输入约定一致）。
            use_det: 是否跑文本检测（False=仅识别，单元格模式）。
            use_cls: 是否跑方向分类。
            use_rec: 是否跑文本识别。
        返回:
            (result, None)，result 结构见类注释；无结果时返回 (None, None)。
        """
        out = self._engine(arr, use_det=use_det, use_cls=use_cls, use_rec=use_rec)
        txts = getattr(out, "txts", None)
        if use_det:
            boxes, scores = getattr(out, "boxes", None), getattr(out, "scores", None)
            if txts is None or boxes is None or scores is None:
                return None, None
            # 整图：每行 [box(4x2), text, score]，与旧版逐字段对齐
            return [[np.asarray(b, dtype=np.float32), t, float(s)]
                    for b, t, s in zip(boxes, txts, scores, strict=False)], None
        # 仅识别：每行 [text, score]（recognize_cell 依赖此结构）
        if txts is None or getattr(out, "scores", None) is None:
            return None, None
        return [[t, float(s)] for t, s in zip(txts, out.scores, strict=False)], None


def _get_engine():
    """懒加载 OCR 引擎（进程内单例），支持 SA_OCR_ENGINE 环境变量切换。

    引擎档位（A/B 评测结论见 docs/agent_sync.md 工作日志）：
      - v6_small（默认）：新版 rapidocr 包 + PP-OCRv6 small 检测/识别模型，
        实测 P50 5.26s→3.82s、可疑字段率 16.3%→5.0%，经 _V6Adapter 保持返回结构不变；
      - v5：rapidocr_onnxruntime + PP-OCRv5 模型，原现网基线（回退档位）；
      - v6_medium：实测 60.9s/张且可疑率不降反升，仅留档不再推荐。
    注意：单例只在首次调用时按环境变量定型，运行中改环境变量需重启进程。

    返回:
        可调用引擎实例（旧版 RapidOCR 或 _V6Adapter）。
    """
    global _engine
    if _engine is None:
        with _engine_lock:
            if _engine is None:
                # 引擎开关：唯一接线点就在本函数（协调区约定）
                # 默认 v6_small：10 张真实截图 A/B 全面优于 v5（2026-12-01，
                # 报告 data_cache/ocr_benchmark/），需回退时设 SA_OCR_ENGINE=v5
                tag = (os.environ.get("SA_OCR_ENGINE") or "v6_small").strip().lower()
                if tag in ("v6_small", "v6_medium"):
                    from rapidocr import ModelType, RapidOCR
                    log.info("正在加载 PP-OCRv6 %s 模型…", tag.split("_", 1)[1])
                    mt = ModelType(tag.split("_", 1)[1])
                    # det/rec 同步升档；cls 沿用默认（面板文字均水平，方向分类影响极小）
                    raw = RapidOCR(params={"Det.model_type": mt, "Rec.model_type": mt})
                    _engine = _V6Adapter(raw)
                    log.info("PP-OCRv6 %s 模型加载完成（适配器模式）", tag)
                else:
                    if tag != "v5":
                        log.warning("未知 SA_OCR_ENGINE=%r，回退 v5 基线引擎", tag)
                    from rapidocr_onnxruntime import RapidOCR
                    log.info("正在加载 RapidOCR(v5) 模型…")
                    _engine = RapidOCR()
                    log.info("RapidOCR(v5) 模型加载完成")
    return _engine


def ocr(img) -> list:
    """对 PIL 图片做一次 OCR。

    参数:
        img: PIL.Image 对象（RGB 即可，内部转 BGR）。
    返回:
        文本块列表，每项为
        {text: 文本, score: 置信度, x: 中心x, y: 中心y, left: 左边界, right: 右边界}。
    """
    engine = _get_engine()
    # RapidOCR 的 numpy 输入按 BGR 解释，PIL 是 RGB，这里翻转通道
    arr = np.array(img.convert("RGB"))[:, :, ::-1]
    out = engine(arr)
    result = out[0] if isinstance(out, tuple) else out
    items = []
    for row in (result or []):
        # 兼容不同版本：标准结构为 [四点坐标, 文本, 置信度]
        if not isinstance(row, (list, tuple)) or len(row) < 3:
            continue
        box, text, score = row[0], row[1], row[2]
        try:
            xs = [float(p[0]) for p in box]
            ys = [float(p[1]) for p in box]
        except Exception:
            continue
        text = str(text).strip()
        if not text:
            continue
        items.append({
            "text": text,
            "score": float(score),
            "x": sum(xs) / len(xs),
            "y": sum(ys) / len(ys),
            "left": min(xs),
            "right": max(xs),
        })
    log.debug("OCR 完成，识别文本块 %d 个", len(items))
    return items


def recognize_cell(img) -> tuple[str, float]:
    """识别单个单元格，跳过文本检测与方向分类。"""
    engine = _get_engine()
    scale = 2
    crop = img.convert("RGB").resize(
        (max(img.width * scale, 8), max(img.height * scale, 8)), Image.Resampling.LANCZOS,
    )
    arr = np.array(crop)[:, :, ::-1]
    out = engine(arr, use_det=False, use_cls=False)
    result = out[0] if isinstance(out, tuple) else out
    if not result:
        return "", 0.0
    text, score = result[0][0], result[0][1]
    return str(text or "").strip(), float(score or 0.0)


def ocr_region(img) -> list:
    """仅对指定区域做检测 OCR，坐标相对于输入图片。"""
    if img.width < 4 or img.height < 4:
        return []
    return ocr(img)


def normalize(text: str) -> str:
    """去掉空格、全角空格与冒号，便于表头/关键字比对。

    参数:
        text: 原始文本。
    返回:
        归一化后的文本。
    """
    return re.sub(r"[\s\u3000:：]+", "", text or "")


def all_text(items) -> str:
    """把 OCR 结果拼成一段连续文本，用于判断当前界面状态。

    参数:
        items: :func:`ocr` 的返回值。
    返回:
        拼接后的归一化文本（无分隔符）。
    """
    return "".join(normalize(it["text"]) for it in items)


def group_rows(items, y_tol: float = 14.0) -> list:
    """按 y 坐标把文本块聚成行。

    参数:
        items: OCR 文本块列表。
        y_tol: 同一行允许的 y 偏差（像素）。实测同一表头行的文本块 y 最多相差约 11px，
                而相邻数据行间距约 25px，所以取 14 既不会拆行也不会并行。
    返回:
        行列表，每项 {y: 行中心y, cells: 按 x 从左到右排好的文本块}。
    """
    rows = []
    for item in sorted(items, key=lambda d: (d["y"], d["x"])):
        if rows and abs(item["y"] - rows[-1]["y"]) <= y_tol:
            rows[-1]["cells"].append(item)
            # 行 y 用首个文本块的位置代表，避免逐次平均产生漂移
        else:
            rows.append({"y": item["y"], "cells": [item]})
    for row in rows:
        row["cells"].sort(key=lambda d: d["x"])
    return rows


def field_of(text: str):
    """把表头文本映射为统一字段名。

    参数:
        text: 表头单元格文本。
    返回:
        统一字段名（如 code/name/num），无法识别时返回 None。
    """
    norm = normalize(text)
    for key, field in _FIELD_RULES:
        if key in norm:
            return field
    return None


def _recover_header_items(img, header_y: float) -> list:
    """对表头条带做放大二次 OCR，找回整图 OCR 漏识的表头文字。

    实测（2026-11-09）：「资金持仓」表头“持仓数量↓”带排序箭头，1x 整图
    RapidOCR 整块漏识，导致该列数据被并入右侧“可用数量”（两张 140 拼成
    140140）。条带放大 3 倍后可稳定识别。

    参数:
        img: 整块面板的 PIL 图片。
        header_y: 首轮解析得到的表头行 y 坐标。
    返回:
        回补的文本块列表（坐标已换算回原图），失败返回空列表。
    """
    try:
        scale = 3
        y0 = max(0, int(header_y - 12))
        y1 = min(img.height, int(header_y + 14))
        if y1 - y0 < 8:
            return []
        strip = img.crop((0, y0, img.width, y1))
        strip = strip.resize((strip.width * scale, strip.height * scale),
                             Image.LANCZOS if hasattr(Image, "LANCZOS") else Image.BICUBIC)
        found = []
        for it in ocr(strip):
            # 置信度过低的条带块不可信（箭头/边框噪声）
            if it["score"] < 0.8:
                continue
            found.append({**it, "x": it["x"] / scale,
                          "left": it["left"] / scale, "right": it["right"] / scale,
                          "y": it["y"] / scale + y0})
        return found
    except Exception as exc:
        log.warning("表头条带二次 OCR 失败：%s", exc)
        return []


def parse_table(items, img=None) -> dict:
    """从 OCR 结果中解析一张表格。

    参数:
        items: :func:`ocr` 的返回值（整块面板）。
        img: 对应的原图（可选）。传入时若发现「同一数据行的多块纯数字文本被
            拼进同一表头列」（典型原因：某表头带排序箭头被 OCR 漏识，其列数据
            全部落到最近的右侧表头），会对表头条带放大 3 倍做二次 OCR，回补
            漏识的表头列后重新解析。不传保持原行为（便于单测与低配环境）。
    返回:
        {fields: 识别到的字段顺序, rows: [{字段: 文本}], header_y: 表头 y 坐标}。
    """
    def _parse(blocks):
        rows = group_rows(blocks)
        # 1) 找出表头行：能映射出最多字段的那一行
        best_idx, best_mapped = None, []
        for idx, row in enumerate(rows):
            mapped = [(field_of(c["text"]), c) for c in row["cells"]]
            mapped = [(f, c) for f, c in mapped if f]
            if len(mapped) >= 2 and len(mapped) > len(best_mapped):
                best_idx, best_mapped = idx, mapped
        if best_idx is None:
            log.warning("未识别到表头行，OCR 文本=%s", all_text(blocks)[:120])
            return {"fields": [], "rows": [], "header_y": None, "numeric_concat": False}

        header_row = rows[best_idx]
        # 2) 表头列按 x 排序；同一字段重复出现时只保留最左侧那列
        seen = {}
        for field, cell in sorted(best_mapped, key=lambda p: p[1]["x"]):
            seen.setdefault(field, cell["x"])
        fields = sorted(seen.items(), key=lambda p: p[1])
        log.debug("表头识别：%s", [f for f, _ in fields])

        # 3) 表头以下的行按“最近表头列”归类
        #    第一列表头左侧是客户端的左侧菜单（历史成交/银证转账…），必须整体排除，
        #    否则菜单文字会被并进证券代码列。
        first_col_x = fields[0][1] if fields else 0
        out_rows = []
        numeric_concat = False
        for row in rows[best_idx + 1:]:
            if row["y"] - header_row["y"] < 10:
                continue
            record = {}
            hit_fields = {}
            for cell in row["cells"]:
                if cell["x"] < first_col_x - 30:
                    continue
                field = min(fields, key=lambda p: abs(p[1] - cell["x"]))[0]
                # 同一列出现多块文本时按顺序拼接（例如名称被拆成两段）
                record[field] = (record.get(field, "") + cell["text"]).strip()
                hit_fields.setdefault(field, []).append(cell)
            # 症状检测：同一字段收到 ≥2 块**纯数字**文本。文字列（名称）拼接是
            # 正常现象；数字被拼接只有「该列本属一个漏识的表头」一种解释。
            for _field, cells in hit_fields.items():  # 只检查每字段的块数，字段名本身不用（B007）
                if len(cells) >= 2 and all(to_num(c["text"]) is not None for c in cells):
                    numeric_concat = True
            if record:
                out_rows.append(record)
        log.debug("表格解析完成，字段=%d 数据行=%d", len(fields), len(out_rows))
        return {"fields": [f for f, _ in fields], "rows": out_rows,
                "header_y": header_row["y"], "numeric_concat": numeric_concat}

    result = _parse(items)
    if img is None or result["header_y"] is None or not result["rows"]:
        return result
    if not result.pop("numeric_concat", False):
        return result

    # ---- 漏识表头回补：条带二次 OCR，只接受「映射出当前缺失字段」的新块 ----
    existing_fields = {f for f in result["fields"]}
    existing_x = {x for x in _header_x(items)}
    extra = []
    for it in _recover_header_items(img, result["header_y"]):
        field = field_of(it["text"])
        if not field or field in existing_fields:
            continue
        # 新列必须落在既有表头之外的空白带（距任一既有表头 ≥18px），防误插
        if any(abs(it["x"] - x) < 18 for x in existing_x):
            continue
        extra.append(it)
    if not extra:
        return result
    recovered = _parse(items + extra)
    recovered.pop("numeric_concat", None)
    new_fields = [f for f in recovered["fields"] if f not in existing_fields]
    if new_fields:
        log.info("表头条带二次 OCR 回补了漏识表头：%s", new_fields)
        return recovered
    return result


def _header_x(items):
    """从 OCR 块里提取首行表头各列的 x 坐标（供回补防重判定复用）。"""
    for row in group_rows(items):
        mapped = [(field_of(c["text"]), c["x"]) for c in row["cells"]]
        return [x for f, x in mapped if f]
    return []


def mean_score(items) -> float | None:
    """OCR 文本块平均置信度（供语义模型标注；空输入返回 None）。

    参数:
        items: :func:`ocr` 的返回值。
    返回:
        平均 score（0~1），无文本块时 None。"""
    scores = [it.get("score") for it in (items or []) if it.get("score") is not None]
    return round(sum(scores) / len(scores), 4) if scores else None


def with_meta(value, source: str, items=None, validated: bool = False,
              method: str = "rapidocr") -> dict:
    """统一识别语义模型（P2，2026-11-30）。

    把「识别值、来源区域、识别时间、置信度、是否业务校验、识别方法」
    封装为独立元数据对象。约定：
      - 原始数据、识别结果、业务校验结果分别保存，绝不互相覆盖；
      - 调用方把本对象挂在结果的 `_meta` 键下（向后兼容，只增不改）。

    参数:
        value: 识别/业务值（如行数、字段值）。
        source: 来源区域标识（holdings_table / orders_table / deals_table /
                depth_panel / account_panel …）。
        items: 对应的 OCR 文本块（用于计算平均置信度，可 None）。
        validated: 是否已通过业务校验（表头完整、价格区间、数量区间等）。
        method: 识别方法标识（默认 rapidocr，未来混合识别可区分来源）。
    返回:
        {value, source, recognized_at, confidence, validated, method}。"""
    return {
        "value": value,                                   # 识别/业务值
        "source": source,                                 # 来源窗口区域
        "recognized_at": datetime.now().isoformat(timespec="seconds"),  # 识别时间
        "confidence": mean_score(items),                  # OCR 平均置信度
        "validated": bool(validated),                     # 是否经业务校验
        "method": method,                                 # 识别方法
    }


def to_num(text):
    """从文本中提取数字。

    参数:
        text: 形如 ``1,234.56``、``-0.39%``、``--`` 的文本。
    返回:
        float 或 None（无法解析时）。
    """
    if text is None:
        return None
    # OCR 常在数字中间插入空格（如 "-0. 391%"、"212. 788"），必须先全部去掉
    cleaned = re.sub(r"[\s\u3000]", "", str(text))
    cleaned = (cleaned.replace(",", "").replace("，", "")
               .replace("%", "").replace("－", "-").replace("—", "-")
               .replace("−", "-"))
    match = _NUM_RE.search(cleaned)
    return float(match.group()) if match else None


def pick_code(text):
    """从文本中提取 6 位证券代码。

    参数:
        text: 代码列文本（可能带 OCR 噪声）。
    返回:
        6 位代码字符串，或 None。
    """
    if not text:
        return None
    match = re.search(r"\d{6}", str(text).replace(" ", ""))
    return match.group() if match else None


def parse_positions(items, img=None) -> list:
    """解析「资金持仓」表。

    参数:
        items: :func:`ocr` 的返回值。
        img: 对应原图（可选，传入时支持漏识表头回补，见 :func:`parse_table`）。
    返回:
        持仓行列表，字段：code/name/num/avail/cost/last/pnl_amt/pnl_pct/day_pnl/day_pnl_pct/buy_price。
    """
    table = parse_table(items, img)
    out = []
    for rec in table["rows"]:
        code = pick_code(rec.get("code"))
        if not code:
            continue  # 跳过“合计”等汇总行
        out.append({
            "code": code,
            "name": rec.get("name", "").strip(),
            "num": to_num(rec.get("num")),
            "avail": to_num(rec.get("avail")),
            "cost": to_num(rec.get("cost")),
            "last": to_num(rec.get("last")),
            "pnl_amt": to_num(rec.get("pnl_amt")),
            "pnl_pct": to_num(rec.get("pnl_pct")),
            "day_pnl": to_num(rec.get("day_pnl")),
            "day_pnl_pct": to_num(rec.get("day_pnl_pct")),
            "buy_price": to_num(rec.get("buy_price")),
            "raw": rec,
        })
    # 只记条数不记代码清单：持仓代码属于敏感信息，INFO 日志不落（审计 C5）
    log.info("解析持仓 %d 条", len(out))
    return out


def parse_orders(items, img=None) -> list:
    """解析「当日委托」表。

    参数:
        items: :func:`ocr` 的返回值。
        img: 对应原图（可选，传入时支持漏识表头回补，见 :func:`parse_table`）。
    返回:
        委托行列表，字段：time/code/name/side/price/num/status。
    """
    table = parse_table(items, img)
    out = []
    for rec in table["rows"]:
        code = pick_code(rec.get("code"))
        if not code:
            continue
        out.append({
            "time": rec.get("time", "").strip(),
            "code": code,
            "name": rec.get("name", "").strip(),
            "side": rec.get("side", "").strip(),
            "price": to_num(rec.get("price")),
            "num": to_num(rec.get("num")),
            "status": rec.get("status", "").strip(),
            "order_no": str(rec.get("order_no", "") or "").strip(),
            "raw": rec,
        })
    log.info("解析委托 %d 条", len(out))
    return out


def parse_deals(items, img=None) -> list:
    """解析「当日成交」表。

    参数:
        items: :func:`ocr` 的返回值。
        img: 对应原图（可选，传入时支持漏识表头回补，见 :func:`parse_table`）。
    返回:
        成交行列表，字段：time/code/name/side/price/num/amount。
    """
    table = parse_table(items, img)
    out = []
    for rec in table["rows"]:
        code = pick_code(rec.get("code"))
        if not code:
            continue
        out.append({
            "time": rec.get("time", "").strip(),
            "code": code,
            "name": rec.get("name", "").strip(),
            "side": rec.get("side", "").strip(),
            "price": to_num(rec.get("price")),
            "num": to_num(rec.get("num")),
            "amount": to_num(rec.get("amount")),
            "raw": rec,
        })
    log.info("解析成交 %d 条", len(out))
    return out


def pick_metrics(items, labels: dict) -> dict:
    """在 OCR 结果中按“标签→右侧最近数值”的方式取值（用于资金信息面板）。

    参数:
        items: :func:`ocr` 的返回值。
        labels: {字段名: 标签文本}，例如 {"total": "总资产"}。
    返回:
        {字段名: float}，未找到的字段不出现在结果里。
    """
    out = {}
    for field, label in labels.items():
        target = normalize(label)
        hits = [it for it in items if target in normalize(it["text"])]
        if not hits:
            continue
        for hit in hits:
            # 标签右侧的独立数值优先，避免把标签末尾误识的图标“0”当成指标值。
            candidates = [it for it in items
                          if abs(it["y"] - hit["y"]) <= 14 and it["x"] > hit["x"]]
            candidates.sort(key=lambda it: it["x"])
            value = next((to_num(cell["text"]) for cell in candidates
                          if to_num(cell["text"]) is not None), None)
            if value is None:
                value = to_num(hit["text"])
            if value is not None:
                out[field] = value
                break
            if field in out:
                break
    log.debug("资金指标解析：%s", out)
    return out
