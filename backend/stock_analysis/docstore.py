# -*- coding: utf-8 -*-
"""MongoDB 文档存储：只存「追加型」数据（预警历史 / 扫描快照 / 运维审计）。

为什么只存这些：
  - 行情主数据仍是 SQLite（关系型主键查询更快，避免双引擎写同一份数据）；
  - 预警、扫描快照、审计日志是天然文档型数据，字段随策略演进而变化，
    正好发挥 MongoDB 免迁移 schema 的优势；
  - 所有写入都是 best-effort：Mongo 不可用时只记 WARNING，绝不影响主流程。
"""
import os
import threading
import time
from datetime import datetime

from .log import get_logger

# 模块日志器
log = get_logger("docstore")

# MongoDB 连接参数（可用环境变量覆盖，默认本机 27017）
MONGO_HOST = os.environ.get("SA_MONGO_HOST", "127.0.0.1")
MONGO_PORT = int(os.environ.get("SA_MONGO_PORT", "27017"))
MONGO_DB = os.environ.get("SA_MONGO_DB", "stock_analysis")
MONGO_USER = os.environ.get("SA_MONGO_USER") or None
MONGO_PASSWORD = os.environ.get("SA_MONGO_PASSWORD") or None
# 选主超时（毫秒）：宁可快速失败，也不让页面等待
SELECT_TIMEOUT_MS = 1500
# 失败冷却时长（秒），期间不再尝试连接
FAIL_COOLDOWN = 30

# 集合名常量，避免各处硬编码字符串
COL_ALERTS = "alerts"                 # 预警历史
COL_SCANS = "scan_snapshots"          # 每轮扫描快照
COL_AUDIT = "audit_logs"              # 运维/配置操作审计

# 全局 Mongo 客户端
_client = None
# 最近一次失败时间戳
_fail_at = 0.0
# 保护 _client / _fail_at 的可重入锁：_get_db 内部会在持锁状态下调用 _mark_failed
_lock = threading.RLock()


def _mark_failed(reason: str) -> None:
    """记录一次 MongoDB 失败并进入冷却期。

    参数:
        reason: 失败摘要，仅写日志。
    """
    global _client, _fail_at
    with _lock:
        _client = None
        _fail_at = time.time()
    log.warning("MongoDB 不可用，归档功能暂停（%s）", reason)


def _get_db():
    """获取可用的数据库句柄；不可用返回 None。

    返回:
        pymongo Database 实例，或 None。
    """
    global _client
    if time.time() - _fail_at < FAIL_COOLDOWN:
        return None
    with _lock:
        if _client is not None:
            return _client[MONGO_DB]
        try:
            from pymongo import MongoClient, ASCENDING, DESCENDING  # 延迟导入，未安装也不影响主流程

            client = MongoClient(
                host=MONGO_HOST, port=MONGO_PORT, username=MONGO_USER,
                password=MONGO_PASSWORD, serverSelectionTimeoutMS=SELECT_TIMEOUT_MS)
            # ping 成功才认为可用
            client.admin.command("ping")
            # 首次连接时建索引：预警按时间倒序、按代码过滤；审计按时间倒序
            client[MONGO_DB][COL_ALERTS].create_index([("created_at", DESCENDING)])
            client[MONGO_DB][COL_ALERTS].create_index([("code", ASCENDING), ("created_at", DESCENDING)])
            client[MONGO_DB][COL_AUDIT].create_index([("created_at", DESCENDING)])
            _client = client
            log.info("MongoDB 连接成功 %s:%s db=%s", MONGO_HOST, MONGO_PORT, MONGO_DB)
            return _client[MONGO_DB]
        except Exception as exc:  # 未安装 pymongo、服务未启动等
            _mark_failed(f"{type(exc).__name__}: {exc}")
            return None


def available() -> bool:
    """MongoDB 当前是否可写（供状态接口使用）。"""
    return _get_db() is not None


def _safe_insert(collection: str, doc: dict) -> bool:
    """内部通用写入：补时间戳、吞掉异常、返回是否成功。

    参数:
        collection: 集合名。
        doc: 待写入的文档。
    返回:
        True 表示写入成功。
    """
    db = _get_db()
    if db is None:
        return False
    try:
        payload = dict(doc)
        payload.setdefault("created_at", datetime.now())
        db[collection].insert_one(payload)
        return True
    except Exception as exc:
        _mark_failed(f"insert {collection}: {type(exc).__name__}")
        return False


def ping() -> bool:
    """MongoDB 健康探测（供 /health；不可用属降级而非致命）。"""
    try:
        db = _get_db()
        if db is None:
            return False
        db.client.admin.command("ping")
        return True
    except Exception:
        return False


def insert_alert(alert: dict) -> bool:
    """归档一条预警。

    参数:
        alert: 预警字典，至少包含 code/name/kind（沿用 AlertEngine 的字段）。
    返回:
        是否写入成功。
    """
    return _safe_insert(COL_ALERTS, alert)


def insert_scan_snapshot(snapshot: dict) -> bool:
    """归档一轮扫描快照（用于复盘“当时为什么没触发”）。

    参数:
        snapshot: 包含时间、标的数、触发数、耗时等字段。
    """
    return _safe_insert(COL_SCANS, snapshot)


def insert_audit(action: str, detail: dict | None = None) -> bool:
    """写入一条运维审计（启停服务、清理缓存等）。

    参数:
        action: 操作名，例如 ops.start.redis。
        detail: 附加信息（结果、耗时、操作者标识等）。
    """
    doc = {"action": action, "detail": detail or {}}
    return _safe_insert(COL_AUDIT, doc)


def recent_alerts(limit: int = 100, code: str | None = None) -> list:
    """读取最近的预警历史。

    参数:
        limit: 最多返回条数（1~500）。
        code: 可选，仅返回指定转债代码。
    返回:
        文档列表；Mongo 不可用时返回空列表。
    """
    db = _get_db()
    if db is None:
        return []
    limit = max(1, min(int(limit or 100), 500))
    query = {"code": code} if code else {}
    try:
        cursor = db[COL_ALERTS].find(query).sort("created_at", -1).limit(limit)
        out = []
        for doc in cursor:
            doc["_id"] = str(doc.get("_id"))       # ObjectId 转字符串，便于 JSON 输出
            if isinstance(doc.get("created_at"), datetime):
                doc["created_at"] = doc["created_at"].strftime("%Y-%m-%d %H:%M:%S")
            out.append(doc)
        return out
    except Exception as exc:
        _mark_failed(f"query alerts: {type(exc).__name__}")
        return []


def stats() -> dict:
    """返回归档库状态与各集合文档数，供运维页展示。

    返回:
        包含 available / host / port / db / collections 的字典。
    """
    db = _get_db()
    out = {
        "available": db is not None,
        "host": MONGO_HOST,
        "port": MONGO_PORT,
        "db": MONGO_DB,
        "collections": {},
    }
    if db is None:
        out["msg"] = "MongoDB 未运行或连接失败，预警归档暂停"
        return out
    try:
        for name in (COL_ALERTS, COL_SCANS, COL_AUDIT):
            out["collections"][name] = db[name].estimated_document_count()
        info = db.client.server_info()
        out["version"] = info.get("version")
    except Exception as exc:
        out["msg"] = f"读取归档统计失败：{exc}"
    return out


def reset() -> None:
    """重置连接与冷却状态（运维页启停 MongoDB 后调用）。"""
    global _client, _fail_at
    with _lock:
        _client = None
        _fail_at = 0.0
    log.info("MongoDB 连接状态已重置")


def reset_if_was_down() -> bool:
    """仅在归档连接此前不可用时重置（审计 B8 的 Mongo 侧对齐）。

    服务巡检每 30 秒确认存活；若每个周期都无条件 reset，会丢弃已建立的
    连接（每次重建约 1.5 秒选主）并刷出大量无意义日志。只有此前确实失败
    进入冷却或从未连上时才需要重建连接。

    返回:
        True 表示此前不可用、已执行重置；False 表示连接正常、未改动。
    """
    global _client, _fail_at
    with _lock:
        # 只有确实失败过（进入冷却）才需要重建；_client 为空可能只是尚未连接
        was_down = _fail_at > 0.0
        _client = None
        _fail_at = 0.0
    if was_down:
        log.info("MongoDB 此前不可用，连接状态已重置")
    return was_down
