# -*- coding: utf-8 -*-
"""东方财富自绘表格的网格定位与单元格识别。"""
import re
from dataclasses import dataclass

import cv2
import numpy as np


@dataclass(frozen=True)
class Grid:
    xs: tuple[int, ...]
    ys: tuple[int, ...]

    @property
    def complete(self) -> bool:
        return len(self.xs) >= 4 and len(self.ys) >= 3


_HEADER_ALIASES = {
    "seq": ("序号", "序"),
    "code": ("证券代码",),
    "name": ("证券名称",),
    "num": ("持仓数量", "股票余额", "委托数量", "成交数量"),
    "avail": ("可用数量", "可卖数量"),
    "cost": ("成本价",),
    "last": ("最新价",),
    "pnl_pct": ("持仓盈亏比例",),
    "pnl_amt": ("持仓盈亏",),
    "day_pnl_pct": ("当日盈亏比例",),
    "day_pnl": ("当日盈亏",),
    "buy_price": ("买入均价",),
    "position_pct": ("个股仓", "个股仓位"),
    "time": ("委托时间", "成交时间"),
    "side": ("委托方向", "买卖标志", "操作", "方向"),
    "price": ("委托价格", "成交价格"),
    "status": ("委托状态", "状态"),
    "amount": ("成交金额",),
    "order_no": ("委托编号",),
    "deal_no": ("成交编号",),
    "market": ("交易市场",),
    "shareholder": ("股东账号",),
    "avg_price": ("成交均价",),
    "filled_num": ("成交数量",),
    "filled_amount": ("成交金额",),
    "cancelable_num": ("可撤数量",),
}

_METRIC_LABELS = {
    "total": ("总资产", "资产总值"),
    "market_value": ("证券市值", "总市值"),
    "avail": ("可用资金", "可用"),
    "withdraw": ("可取资金",),
    "position_pnl": ("持仓盈亏",),
    "day_pnl": ("当日参考盈亏", "当日盈亏"),
}

_NUMERIC_FIELDS = {
    "num", "avail", "cost", "last", "pnl_pct", "pnl_amt", "day_pnl_pct", "day_pnl",
    "buy_price", "position_pct", "price", "amount", "avg_price", "filled_num",
    "filled_amount", "cancelable_num",
}


def _normalize(text: str) -> str:
    return re.sub(r"[\s\u3000:：]+", "", text or "")


def _to_num(text):
    cleaned = re.sub(r"[\s\u3000]", "", str(text or ""))
    cleaned = (cleaned.replace(",", "").replace("，", "").replace("%", "")
               .replace("－", "-").replace("—", "-").replace("−", "-"))
    match = re.search(r"-?\d+(?:\.\d+)?", cleaned)
    return float(match.group()) if match else None


def _pick_code(text):
    match = re.search(r"\d{6}", re.sub(r"\s+", "", str(text or "")))
    return match.group() if match else None


def _line_centers(projection: np.ndarray, minimum: int, gap: int) -> tuple[int, ...]:
    indexes = np.flatnonzero(projection >= minimum)
    if not len(indexes):
        return ()
    groups = [[int(indexes[0])]]
    for index in indexes[1:]:
        index = int(index)
        if index - groups[-1][-1] <= gap:
            groups[-1].append(index)
        else:
            groups.append([index])
    return tuple(int(round(float(np.median(group)))) for group in groups)


def detect_grid(img) -> Grid | None:
    if img is None or img.width < 400 or img.height < 200:
        return None
    gray = cv2.cvtColor(np.asarray(img.convert("RGB")), cv2.COLOR_RGB2GRAY)
    height, width = gray.shape
    left, top = int(width * 0.12), int(height * 0.12)
    roi = gray[top:height, left:width]
    if roi.size == 0:
        return None
    horizontal_hits = []
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (max(30, int(roi.shape[1] * 0.06)), 1))
    for threshold in (220, 235, 245):
        binary = cv2.threshold(roi, threshold, 255, cv2.THRESH_BINARY_INV)[1]
        horizontal = cv2.morphologyEx(binary, cv2.MORPH_OPEN, kernel)
        horizontal_hits.extend(_line_centers(
            (horizontal > 0).sum(axis=1), int(roi.shape[1] * 0.25), 3,
        ))
    ys = _line_centers(np.isin(np.arange(roi.shape[0]), horizontal_hits).astype(np.uint8), 1, 3)
    if len(ys) < 3:
        return None
    binary = cv2.threshold(roi, 235, 255, cv2.THRESH_BINARY_INV)[1]
    vertical = cv2.morphologyEx(
        binary, cv2.MORPH_OPEN,
        cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(15, int((ys[-1] - ys[0]) * 0.12)))),
    )
    xs = _line_centers((vertical > 0).sum(axis=0),
                       max(12, int((ys[-1] - ys[0]) * 0.25)), 8)
    grid = Grid(tuple(x + left for x in xs), tuple(y + top for y in ys))
    return grid if grid.complete else None


def _table_type(header_text: str) -> str:
    if "委托时间" in header_text or ("委托编号" in header_text and "委托状态" in header_text):
        return "order"
    if "成交时间" in header_text or "成交编号" in header_text:
        return "deal"
    return "position"


def _field_for(text: str, table_type: str) -> str | None:
    norm = _normalize(text)
    if not norm:
        return None
    if table_type == "order":
        priority = ("filled_num", "filled_amount", "avg_price", "cancelable_num",
                    "order_no", "market", "status", "side", "time", "price", "num",
                    "amount", "code", "name", "seq")
    elif table_type == "deal":
        priority = ("deal_no", "order_no", "market", "shareholder", "amount", "price",
                    "num", "side", "time", "code", "name", "seq")
    else:
        priority = ("pnl_pct", "day_pnl_pct", "pnl_amt", "day_pnl", "buy_price",
                    "position_pct", "code", "name", "num", "avail", "cost", "last", "seq")
    for field in priority:
        if any(alias in norm for alias in _HEADER_ALIASES[field]):
            return field
    return None


def _recognize_box(img, box, recognize):
    left, top, right, bottom = box
    crop = img.crop((left + 2, top + 2, right - 1, bottom - 1))
    if crop.width < 4 or crop.height < 7:
        return "", 0.0
    gray = np.asarray(crop.convert("L"))
    ys, xs = np.nonzero(gray < 180)
    if len(xs):
        x0, x1 = max(0, int(xs.min()) - 3), min(crop.width, int(xs.max()) + 4)
        y0, y1 = max(0, int(ys.min()) - 3), min(crop.height, int(ys.max()) + 4)
        crop = crop.crop((x0, y0, x1, y1))
    text, score = recognize(crop)
    return str(text or "").strip(), float(score or 0.0)


def parse_table(img, recognize, ocr_region=None, table_type: str | None = None) -> dict:
    grid = detect_grid(img)
    empty = {"fields": [], "rows": [], "header_y": None, "table_complete": False,
             "table_type": table_type, "summary": [], "engine": "grid"}
    if grid is None:
        return empty

    region_items = []
    if ocr_region is not None:
        left, top, right, bottom = grid.xs[0], grid.ys[0], grid.xs[-1], grid.ys[-1]
        for item in ocr_region(img.crop((left, top, right, bottom))) or []:
            region_items.append({**item, "x": float(item["x"]) + left,
                                 "y": float(item["y"]) + top})

    header_idx = None
    header_fields = None
    detected_type = table_type
    best_count = 0
    for idx in range(len(grid.ys) - 1):
        y0, y1 = grid.ys[idx], grid.ys[idx + 1]
        if y1 - y0 < 10:
            continue
        if region_items:
            row_items = [item for item in region_items if y0 <= item["y"] < y1]
            header_text = "".join(str(item.get("text", "")) for item in row_items)
            candidate_type = _table_type(header_text)
            mapped = {}
            for item in row_items:
                field = _field_for(str(item.get("text", "")), candidate_type)
                if not field:
                    continue
                col = min(range(len(grid.xs) - 1),
                          key=lambda index: abs((grid.xs[index] + grid.xs[index + 1]) / 2 - item["x"]))
                previous = mapped.get(col)
                if previous is None or float(item.get("score", 0)) > previous[1]:
                    mapped[col] = (field, float(item.get("score", 0)))
            mapped = {col: value[0] for col, value in mapped.items()}
        else:
            cells = []
            for col in range(len(grid.xs) - 1):
                text, score = _recognize_box(
                    img, (grid.xs[col], y0, grid.xs[col + 1], y1), recognize,
                )
                cells.append({"col": col, "text": text, "score": score})
            header_text = "".join(cell["text"] for cell in cells)
            candidate_type = _table_type(header_text)
            mapped = {cell["col"]: _field_for(cell["text"], candidate_type) for cell in cells}
            mapped = {col: field for col, field in mapped.items() if field}
        if ("code" in mapped.values() and "name" in mapped.values()
                and len(mapped) >= 4 and len(mapped) > best_count):
            header_idx, header_fields = idx, mapped
            detected_type = candidate_type
            best_count = len(mapped)

    if header_idx is None:
        return empty

    rows = []
    for idx in range(header_idx + 1, len(grid.ys) - 1):
        y0, y1 = grid.ys[idx], grid.ys[idx + 1]
        if y1 - y0 < 10:
            continue
        code_col = next(col for col, field in header_fields.items() if field == "code")
        code_text, code_score = _recognize_box(
            img, (grid.xs[code_col], y0, grid.xs[code_col + 1], y1), recognize,
        )
        code = _pick_code(code_text)
        if not code:
            continue
        record, scores = {"code": code}, {"code": code_score}
        for col, field in header_fields.items():
            if field == "code":
                continue
            text, score = _recognize_box(
                img, (grid.xs[col], y0, grid.xs[col + 1], y1), recognize,
            )
            record[field] = text
            scores[field] = score
        raw = dict(record)
        numeric = {field: _to_num(record[field]) for field in record if field in _NUMERIC_FIELDS}
        record.update(numeric)
        record["raw"] = raw
        record["_scores"] = scores
        record["confidence"] = round(min(scores.values()), 4) if scores else 0.0
        rows.append(record)

    summary = []
    if detected_type == "position" and header_idx > 0:
        y0, y1 = grid.ys[header_idx - 1], grid.ys[header_idx]
        summary = [item for item in region_items if y0 <= item["y"] < y1]
    return {
        "fields": list(header_fields.values()),
        "rows": rows,
        "header_y": (grid.ys[header_idx] + grid.ys[header_idx + 1]) / 2,
        "table_complete": grid.ys[-1] < img.height - 3,
        "table_type": detected_type,
        "summary": summary,
        "engine": "grid",
    }


def parse_metrics(summary: list) -> dict:
    metrics = {}
    for cell in summary:
        norm = _normalize(cell.get("text", ""))
        for field, labels in _METRIC_LABELS.items():
            label = next((alias for alias in labels if alias in norm), None)
            if label:
                candidates = [other for other in summary
                              if abs(float(other.get("y", 0)) - float(cell.get("y", 0))) <= 14
                              and float(other.get("x", 0)) > float(cell.get("x", 0))]
                candidates.sort(key=lambda other: float(other.get("x", 0)))
                value = next((_to_num(other.get("text")) for other in candidates
                              if _to_num(other.get("text")) is not None), None)
                if value is None:
                    value = _to_num(norm.replace(label, "", 1))
                if value is not None:
                    metrics[field] = value
                break
    return metrics


def parse_account_metrics(img, recognize_region=None):
    """只 OCR 表头上方的资金摘要，返回 (指标, 文本块, 网格)。"""
    grid = detect_grid(img)
    if grid is None or recognize_region is None:
        return {}, [], grid
    header_top = grid.ys[0]
    if len(grid.ys) > 1 and grid.ys[1] - grid.ys[0] > 60:
        header_top = grid.ys[1]
    left = max(0, grid.xs[0] - 10)
    top = max(0, header_top - 110)
    crop = img.crop((left, top, img.width, header_top))
    items = []
    for item in recognize_region(crop) or []:
        items.append({**item, "x": float(item["x"]) + left,
                      "y": float(item["y"]) + top})
    return parse_metrics(items), items, grid
