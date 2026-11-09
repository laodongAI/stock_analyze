# -*- coding: utf-8 -*-
"""两级缓存：L1 进程内字典（由 store 维护）+ L2 Redis（本模块维护）。

设计原则：
  - Redis 只做 L2，不替代进程内缓存，命中率优先、网络往返其次；
  - Redis 不可用时**自动降级**为仅内存缓存，业务不报错、不阻塞；
  - 序列化使用 pickle，仅在本机回环使用，不跨信任边界；
  - 连续失败进入冷却期，避免每次请求都白等一次连接超时。
"""
import hashlib
import hmac
import os
import pickle
import secrets as _pysecrets
import threading
import time

from .log import get_logger

# 模块日志器
log = get_logger("cache")

# Redis 连接参数（可用环境变量覆盖，默认本机 6379）
REDIS_HOST = os.environ.get("SA_REDIS_HOST", "127.0.0.1")
REDIS_PORT = int(os.environ.get("SA_REDIS_PORT", "6379"))
REDIS_DB = int(os.environ.get("SA_REDIS_DB", "0"))
REDIS_PASSWORD = os.environ.get("SA_REDIS_PASSWORD") or None
# 所有缓存键统一前缀，避免与其它应用混用同一个库
KEY_PREFIX = "sa:"
# 连接与读写超时（秒）：宁可降级，也不让业务等 Redis
SOCKET_TIMEOUT = 0.5
# 失败后的冷却时长（秒）：期间直接走内存缓存，不再尝试连接
FAIL_COOLDOWN = 30
# 单条缓存值序列化后的体积上限（字节），超过则不写入 Redis，防止大对象拖垮内存
MAX_VALUE_BYTES = 16 * 1024 * 1024

# 未命中哨兵：用于区分“缓存里存的是 None”和“缓存不存在”
MISS = object()

# 值签名：写入时附带 HMAC（密钥每次启动随机），读取时先验签再反序列化。
# 防止同机进程向无密码的 Redis 写入恶意 pickle 触发任意代码执行；
# 重启后密钥轮换，旧缓存验签失败按未命中处理（TTL 本就很短，代价可忽略）。
_MAGIC = b"SA1"
_MAC_LEN = 32
_MAC_SECRET = _pysecrets.token_bytes(32)


def _sign(payload: bytes) -> bytes:
    return _MAGIC + hmac.new(_MAC_SECRET, payload, hashlib.sha256).digest() + payload


def _verify(blob: bytes) -> bytes | None:
    """校验并剥出原始 pickle 字节；格式/签名不符返回 None。"""
    if not isinstance(blob, (bytes, bytearray)) or len(blob) < len(_MAGIC) + _MAC_LEN:
        return None
    blob = bytes(blob)
    if not blob.startswith(_MAGIC):
        return None
    mac, payload = blob[len(_MAGIC):len(_MAGIC) + _MAC_LEN], blob[len(_MAGIC) + _MAC_LEN:]
    if not hmac.compare_digest(mac, hmac.new(_MAC_SECRET, payload, hashlib.sha256).digest()):
        return None
    return payload

# 全局 Redis 客户端（懒加载）
_client = None
# 最近一次失败时间戳，用于冷却判断
_fail_at = 0.0
# 保护 _client / _fail_at 的可重入锁：_get_client 内部会在持锁状态下调用 _mark_failed
_lock = threading.RLock()


def _mark_failed(reason: str) -> None:
    """记录一次 Redis 失败并进入冷却期。

    参数:
        reason: 失败原因摘要，只用于日志，不包含敏感信息。
    """
    global _fail_at, _client
    with _lock:
        _fail_at = time.time()
        _client = None
    log.warning("Redis 不可用，降级为内存缓存（%s）", reason)


def _get_client():
    """获取可用的 Redis 客户端；不可用时返回 None（调用方需降级）。

    返回:
        redis.Redis 实例，或 None 表示当前应使用内存缓存。
    """
    global _client
    # 冷却期内不再尝试连接，避免每个请求都等超时
    if time.time() - _fail_at < FAIL_COOLDOWN:
        return None
    with _lock:
        if _client is not None:
            return _client
        try:
            import redis  # 延迟导入：未安装依赖时也不影响主流程

            client = redis.Redis(
                host=REDIS_HOST, port=REDIS_PORT, db=REDIS_DB,
                password=REDIS_PASSWORD, socket_connect_timeout=SOCKET_TIMEOUT,
                socket_timeout=SOCKET_TIMEOUT, decode_responses=False)
            # ping 成功才算可用，避免“连上了但没服务”
            client.ping()
            _client = client
            log.info("Redis 连接成功 %s:%s db=%s", REDIS_HOST, REDIS_PORT, REDIS_DB)
            return _client
        except Exception as exc:  # 连接失败、未安装 redis 库等
            _mark_failed(f"{type(exc).__name__}: {exc}")
            return None


def cache_get(key: str):
    """从 L2 Redis 读取缓存。

    参数:
        key: 业务键名（不含前缀）。
    返回:
        缓存值；未命中或 Redis 不可用返回 MISS 哨兵。
    """
    client = _get_client()
    if client is None:
        return MISS
    try:
        raw = client.get(KEY_PREFIX + key)
        if raw is None:
            return MISS
        payload = _verify(raw)
        if payload is None:
            # 签名不符（旧版本数据或被注入的脏数据）：按未命中处理并删除
            log.warning("Redis 缓存值签名校验失败，已丢弃 key=%s", key)
            try:
                client.delete(KEY_PREFIX + key)
            except Exception:
                pass
            return MISS
        return pickle.loads(payload)
    except Exception as exc:
        _mark_failed(f"get {key}: {type(exc).__name__}")
        return MISS


def cache_set(key: str, value, ttl_seconds: float) -> bool:
    """写入 L2 Redis 缓存。

    参数:
        key: 业务键名（不含前缀）。
        value: 任意可 pickle 的对象（DataFrame/list/dict 均可）。
        ttl_seconds: 过期秒数，必须大于 0。
    返回:
        True 表示写入成功；False 表示跳过或失败（不影响业务）。
    """
    if ttl_seconds <= 0:
        return False
    client = _get_client()
    if client is None:
        return False
    try:
        payload = pickle.dumps(value, protocol=4)
        if len(payload) > MAX_VALUE_BYTES:
            log.warning("缓存值过大，跳过 Redis 写入 key=%s bytes=%s", key, len(payload))
            return False
        client.setex(KEY_PREFIX + key, int(ttl_seconds), _sign(payload))
        return True
    except Exception as exc:
        _mark_failed(f"set {key}: {type(exc).__name__}")
        return False


def cache_delete(key: str) -> None:
    """删除一条缓存（Redis 与内存都由调用方决定是否同步清理）。"""
    client = _get_client()
    if client is None:
        return
    try:
        client.delete(KEY_PREFIX + key)
    except Exception as exc:
        _mark_failed(f"delete {key}: {type(exc).__name__}")


def _count_prefix_keys(client) -> int:
    """统计本系统前缀下的键数量（Redis 可能与本机其它应用共用，不能直接用 dbsize）。

    参数:
        client: Redis 客户端。
    返回:
        本系统缓存键数量；统计失败返回 -1。
    """
    try:
        count = 0
        for _ in client.scan_iter(match=KEY_PREFIX + "*", count=500):
            count += 1
        return count
    except Exception:
        return -1


def status() -> dict:
    """返回缓存层状态，供运维页展示。

    返回:
        包含 available / host / port / 统计信息 / 冷却剩余秒数的字典。
    """
    client = _get_client()
    out = {
        "backend": "redis+memory",
        "available": client is not None,
        "host": REDIS_HOST,
        "port": REDIS_PORT,
        "db": REDIS_DB,
        "cooldown_left": max(0, int(FAIL_COOLDOWN - (time.time() - _fail_at))),
    }
    if client is None:
        out["backend"] = "memory-only"
        out["message"] = "Redis 未运行或连接失败，当前仅使用进程内缓存"
        return out
    try:
        info = client.info()
        out["used_memory_human"] = info.get("used_memory_human")
        out["connected_clients"] = info.get("connected_clients")
        out["total_commands_processed"] = info.get("total_commands_processed")
        out["uptime_seconds"] = info.get("uptime_in_seconds")
        out["keys"] = _count_prefix_keys(client)
    except Exception as exc:
        out["message"] = f"读取 Redis 统计失败：{exc}"
    return out


def reset() -> None:
    """重置连接与冷却状态（运维页启停服务后调用，便于立即重连）。"""
    global _client, _fail_at
    with _lock:
        _client = None
        _fail_at = 0.0
    log.info("缓存连接状态已重置")
