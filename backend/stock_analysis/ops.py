# -*- coding: utf-8 -*-
"""系统运维：Redis / MongoDB / SQLite 的状态探测与启停控制。

安全约束（重要）：
  - 只针对**白名单服务**操作，可执行文件路径来自固定常量（可用环境变量覆盖），
    绝不接受前端传入任意路径或任意命令，避免命令注入；
  - 停止优先走服务自身的优雅退出（Redis SHUTDOWN / Mongo shutdown 命令），
    优雅失败才回退到按 PID 结束进程，并记录 WARNING 级别日志；
  - 所有操作串行执行（模块级锁），避免并发启停互相踩踏。
"""
import os
import re
import socket
import subprocess
import sys
import threading
import time
from datetime import datetime

import psutil

from . import cache, docstore, store
from .log import LOG_FILE, get_logger

# 模块日志器
log = get_logger("ops")

# Redis 安装目录（可用环境变量覆盖）
REDIS_HOME = os.environ.get("SA_REDIS_HOME", r"D:\tools\Redis-x64-3.2.100")
# Redis 服务端可执行文件
REDIS_EXE = os.path.join(REDIS_HOME, "redis-server.exe")
# Redis 独立日志文件（启动时把 stdout/stderr 重定向到这里）
REDIS_LOG = os.path.join(REDIS_HOME, "redis.log")
# Redis 监听端口
REDIS_PORT = int(os.environ.get("SA_REDIS_PORT", "6379"))

# MongoDB 安装目录（可用环境变量覆盖）
MONGO_HOME = os.environ.get("SA_MONGO_HOME", r"D:\Program Files\MongoDB\Server\7.0")
# 用户提供的启动脚本
MONGO_BAT = os.path.join(MONGO_HOME, "bin", "mongodb_start.bat")
# MongoDB 服务端可执行文件
MONGO_EXE = os.path.join(MONGO_HOME, "bin", "mongod.exe")
# MongoDB 配置文件（用于读取日志路径与校验安装完整性）
MONGO_CFG = os.path.join(MONGO_HOME, "bin", "mongod.cfg")
# MongoDB 监听端口
MONGO_PORT = int(os.environ.get("SA_MONGO_PORT", "27017"))
# MongoDB 启动失败时的输出捕获文件（放在本项目日志目录，避免污染客户端安装目录）
MONGO_START_LOG = os.path.join(store.CACHE_DIR, "logs", "mongod_start.log")

# Redis/mongod 均为控制台程序：隐藏控制台窗口 + 独立进程组（防 Ctrl+C 连带杀掉服务）
# 两处启动逻辑共用同一 flags，避免逐字重复定义
DETACH_FLAGS = (getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200))

# 启动后等待服务可用的最长时间（秒）
START_TIMEOUT = 20
# 停止后等待端口释放的最长时间（秒）
STOP_TIMEOUT = 10
# 服务名白名单：接口只允许这三个取值
SERVICES = ("redis", "mongodb", "sqlite")

# 串行化所有启停操作，避免两个请求同时启动/停止同一个服务
_op_lock = threading.Lock()

# 是否允许自动拉起服务（默认开启；设 SA_AUTOSTART=0 可关闭）
AUTO_START_ENABLED = os.environ.get("SA_AUTOSTART", "1").lower() not in ("0", "false", "off", "no")
# 后台巡检间隔（秒）：每轮检查服务是否存活，掉线则自动拉起
SUPERVISOR_INTERVAL = int(os.environ.get("SA_SUPERVISOR_INTERVAL", "30"))
# 自动拉起失败后的首次重试间隔（秒），之后按指数退避
AUTO_RETRY_BASE = 60
# 自动拉起重试间隔上限（秒），避免对无法启动的服务（如权限不足）无限高频重试
AUTO_RETRY_MAX = 3600

# 自动拉起运行状态：每个服务记录失败次数、下次可重试时间、上次结果
# disabled=True 表示用户在运维页手动停止过，自动拉起暂停，直到手动启动或重启应用
# starting=True 表示拉起线程正在执行（仅靠 Thread.is_alive() 无法防住“已创建未 start”的竞态）
_auto_state = {
    "redis": {"fails": 0, "last_try": 0.0, "next_try": 0.0, "last_msg": "", "disabled": False, "starting": False},
    "mongodb": {"fails": 0, "last_try": 0.0, "next_try": 0.0, "last_msg": "", "disabled": False, "starting": False},
}
# 保护 _auto_state / _supervisor_thread 的锁
_auto_lock = threading.Lock()
# 后台巡检线程句柄
_supervisor_thread = None
_supervisor_stop = threading.Event()


def _port_open(port: int, host: str = "127.0.0.1", timeout: float = 0.6) -> bool:
    """探测本机端口是否处于监听状态。

    参数:
        port: 端口号。
        host: 目标地址，默认回环。
        timeout: 连接超时秒数。
    返回:
        True 表示端口可连接。
    """
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _wait_port(port: int, expect_open: bool, timeout: int) -> bool:
    """轮询等待端口变为期望状态。

    参数:
        port: 端口号。
        expect_open: True 等待端口打开，False 等待端口关闭。
        timeout: 最长等待秒数。
    返回:
        是否在超时前达到期望状态。
    """
    deadline = time.time() + timeout
    while time.time() < deadline:
        if _port_open(port) == expect_open:
            return True
        time.sleep(0.4)
    return False


def _wait_ready(port: int, proc, timeout: int) -> bool:
    """等待服务端口就绪；若子进程提前退出则立即返回，避免白等超时。

    参数:
        port: 服务监听端口。
        proc: subprocess.Popen 实例，可为 None（不监控进程状态）。
        timeout: 最长等待秒数。
    返回:
        True 表示端口已就绪。
    """
    deadline = time.time() + timeout
    while time.time() < deadline:
        if _port_open(port):
            return True
        if proc is not None and proc.poll() is not None:
            # 进程已退出，继续等待毫无意义（例如 mongod 配置/权限错误会立刻退出）
            return False
        time.sleep(0.4)
    return False


def _pid_by_port(port: int):
    """通过监听端口反查进程 PID。

    参数:
        port: 监听端口号。
    返回:
        进程 PID，找不到返回 None。
    """
    try:
        for conn in psutil.net_connections(kind="inet"):
            if conn.status == psutil.CONN_LISTEN and conn.laddr and conn.laddr.port == port:
                return conn.pid
    except (psutil.AccessDenied, OSError):
        pass
    return None


def _proc_detail(pid):
    """读取进程基础信息，用于前端展示。

    参数:
        pid: 进程 PID。
    返回:
        dict（name / memory_mb / uptime_seconds），失败时返回空 dict。
    """
    if not pid:
        return {}
    try:
        proc = psutil.Process(pid)
        return {
            "pid": pid,
            "process_name": proc.name(),
            "memory_mb": round(proc.memory_info().rss / 1024 / 1024, 1),
            "uptime_seconds": int(time.time() - proc.create_time()),
        }
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return {}


def _redis_info() -> dict:
    """读取 Redis INFO 指标（连接超时 1 秒，失败返回空）。"""
    try:
        import redis

        client = redis.Redis(host="127.0.0.1", port=REDIS_PORT,
                             socket_connect_timeout=1, socket_timeout=1,
                             decode_responses=True)
        info = client.info()
        # 只统计本系统前缀的键，避免把同机其它应用的缓存算进来
        mine = sum(1 for _ in client.scan_iter(match="sa:*", count=500))
        return {
            "version": info.get("redis_version"),
            "uptime_seconds": info.get("uptime_in_seconds"),
            "used_memory_human": info.get("used_memory_human"),
            "connected_clients": info.get("connected_clients"),
            "total_commands_processed": info.get("total_commands_processed"),
            "keys": mine,
        }
    except Exception:
        return {}


def _mongo_info() -> dict:
    """读取 MongoDB serverStatus 关键指标（失败返回空）。"""
    try:
        from pymongo import MongoClient

        client = MongoClient(host="127.0.0.1", port=MONGO_PORT, serverSelectionTimeoutMS=1200)
        status = client.admin.command("serverStatus")
        return {
            "version": status.get("version"),
            "uptime_seconds": status.get("uptime"),
            "connections_current": status.get("connections", {}).get("current"),
            "memory_mb": round(status.get("mem", {}).get("resident", 0), 1),
        }
    except Exception:
        return {}


def _mongo_log_path():
    """从 mongod.cfg 解析日志文件路径。

    返回:
        日志绝对路径；解析失败返回空字符串。
    """
    try:
        with open(MONGO_CFG, "r", encoding="utf-8", errors="ignore") as fh:
            text = fh.read()
        # 只取 systemLog 段的 path: 行
        match = re.search(r"systemLog:\s*(?:.|\n)*?path:\s*(\S+)", text)
        return match.group(1).strip().strip('"') if match else ""
    except OSError:
        return ""


def _sqlite_stats() -> dict:
    """统计 SQLite 主库与 WAL 文件体积，用于判断是否需要归档。"""
    out = {"path": store.DB_PATH}
    for suffix, key in (("", "size_mb"), ("-wal", "wal_mb"), ("-shm", "shm_mb")):
        path = store.DB_PATH + suffix
        try:
            out[key] = round(os.path.getsize(path) / 1024 / 1024, 2)
        except OSError:
            out[key] = 0.0
    return out


def status(name: str) -> dict:
    """查询单个服务状态。

    参数:
        name: 服务名，必须是 SERVICES 中的一员。
    返回:
        状态字典（running / port / pid / 指标 / 可启动性）。
    异常:
        ValueError: 服务名不在白名单内。
    """
    if name not in SERVICES:
        raise ValueError(f"未知服务：{name}")
    if name == "sqlite":
        return {"name": "sqlite", "label": "SQLite", "running": os.path.exists(store.DB_PATH),
                "port": None, "startable": False, "stoppable": False, "detail": _sqlite_stats()}

    if name == "redis":
        running = _port_open(REDIS_PORT)
        info = _redis_info() if running else {}
        return {"name": "redis", "label": "Redis", "running": running, "port": REDIS_PORT,
                "responsive": bool(info),
                "exe": REDIS_EXE, "exe_exists": os.path.exists(REDIS_EXE),
                "startable": os.path.exists(REDIS_EXE), "stoppable": running,
                "detail": {**info, **_proc_detail(_pid_by_port(REDIS_PORT))}}

    running = _port_open(MONGO_PORT)
    info = _mongo_info() if running else {}
    exe = MONGO_EXE if os.path.exists(MONGO_EXE) else MONGO_BAT
    return {"name": "mongodb", "label": "MongoDB", "running": running, "port": MONGO_PORT,
            "responsive": bool(info),
            "exe": exe, "exe_exists": os.path.exists(exe),
            "startable": os.path.exists(exe), "stoppable": running,
            "detail": {**info, **_proc_detail(_pid_by_port(MONGO_PORT))}}


def _start_redis() -> dict:
    """启动 Redis 服务（隐藏控制台窗口，日志由 Redis 自己写入 redis.log）。

    说明：Windows 版 redis-server 是控制台程序，用 DETACHED_PROCESS 启动会因没有
    控制台而很快退出（实测约数秒），因此这里改用 CREATE_NO_WINDOW 创建隐藏控制台。
    """
    if _port_open(REDIS_PORT):
        # 端口通不代表服务可用（可能是僵死进程或其它程序占用），必须用协议探针确认
        if _redis_info():
            return {"ok": True, "msg": "Redis 已在运行"}
        return {"ok": False,
                "msg": f"端口 {REDIS_PORT} 已被占用但 Redis 无响应，请先手动排查占用进程"}
    if not os.path.exists(REDIS_EXE):
        return {"ok": False, "msg": f"找不到 redis-server.exe：{REDIS_EXE}"}
    # 优先使用随附配置文件，再用命令行覆盖端口与日志文件，保证与本系统配置一致
    args = [REDIS_EXE]
    conf = os.path.join(REDIS_HOME, "redis.windows.conf")
    if os.path.exists(conf):
        args.append(conf)
    args += ["--port", str(REDIS_PORT), "--logfile", REDIS_LOG]
    flags = DETACH_FLAGS  # 隐藏控制台窗口 + 独立进程组（模块级常量，两处启动共用）
    proc = subprocess.Popen(args, cwd=REDIS_HOME, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            creationflags=flags, close_fds=True)
    ready = _wait_ready(REDIS_PORT, proc, START_TIMEOUT)
    # 仅在缓存此前不可用时重置连接（审计 B8）：Redis 本就健康时反复 reset
    # 会丢连接池并触发上千次无意义重连
    cache.reset_if_was_down()
    if ready:
        return {"ok": True, "msg": "Redis 启动成功"}
    # 未就绪时读取 Redis 自身日志末尾，给出可读原因（例如端口占用、配置错误）
    tail = []
    try:
        with open(REDIS_LOG, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            fh.seek(max(0, fh.tell() - 4096))
            tail = fh.read().decode("utf-8", errors="ignore").strip().splitlines()[-5:]
    except OSError:
        pass
    return {"ok": False, "msg": "Redis 进程已拉起但端口未就绪", "detail": "\n".join(tail)}


def _start_mongo() -> dict:
    """启动 MongoDB：优先直连 mongod.exe --config，缺少配置时回退执行 bat 脚本。

    启动输出会写入 data_cache/logs/mongod_start.log，失败时把关键错误回传前端，
    便于快速定位“权限不足 / 日志被占用 / 端口占用”等问题。
    """
    if _port_open(MONGO_PORT):
        # 同 Redis：端口占用但协议不通视为异常，不能误报“已在运行”
        if _mongo_info():
            return {"ok": True, "msg": "MongoDB 已在运行"}
        return {"ok": False,
                "msg": f"端口 {MONGO_PORT} 已被占用但 MongoDB 无响应，请先手动排查占用进程"}
    if os.path.exists(MONGO_EXE) and os.path.exists(MONGO_CFG):
        cmd = [MONGO_EXE, "--config", MONGO_CFG]
    elif os.path.exists(MONGO_BAT):
        cmd = ["cmd", "/c", MONGO_BAT]
    else:
        return {"ok": False, "msg": f"找不到 mongod.exe 或启动脚本（{MONGO_HOME}）"}

    os.makedirs(os.path.dirname(MONGO_START_LOG), exist_ok=True)
    # 每次启动覆盖上次的捕获输出，避免历史错误干扰判断
    handle = open(MONGO_START_LOG, "wb")
    # 与 Redis 同理：mongod 也是控制台程序，用 CREATE_NO_WINDOW 而非 DETACHED_PROCESS
    flags = DETACH_FLAGS  # 隐藏控制台窗口 + 独立进程组（模块级常量，两处启动共用）
    proc = subprocess.Popen(cmd, cwd=os.path.dirname(MONGO_EXE), stdout=handle, stderr=handle,
                            creationflags=flags, close_fds=True)
    ready = _wait_ready(MONGO_PORT, proc, START_TIMEOUT)
    handle.close()
    docstore.reset()
    if ready:
        return {"ok": True, "msg": "MongoDB 启动成功"}

    # 未就绪：读取捕获输出，提取第一条可行动的错误
    captured = ""
    try:
        with open(MONGO_START_LOG, "rb") as fh:
            captured = fh.read().decode("utf-8", errors="ignore")
    except OSError:
        pass
    hint = _diagnose_mongo_error(captured)
    log.warning("MongoDB 启动失败 pid=%s 诊断=%s", proc.pid, hint)
    return {"ok": False, "msg": f"MongoDB 未就绪：{hint}", "detail": captured[-600:]}


def _diagnose_mongo_error(text: str) -> str:
    """把 mongod 的原始报错翻译成可执行的中文建议。

    参数:
        text: 启动过程中捕获的 stdout/stderr 文本。
    返回:
        一条中文诊断结论。
    """
    lowered = (text or "").lower()
    if "failed to open" in lowered and "log" in lowered:
        return ("无法写入日志文件（通常是对 D:\\Program Files 下文件没有写权限，"
                "或日志文件被其它进程占用）。建议以管理员身份运行本服务，"
                "或把 mongod.cfg 的 systemLog.path 改到可写目录后再启动")
    if "address already in use" in lowered:
        return f"端口 {MONGO_PORT} 已被占用，请先确认是否已有 mongod 在运行"
    if "dbpath" in lowered or "data directory" in lowered:
        return "数据目录不可用（不存在或无写权限），请检查 mongod.cfg 的 storage.dbPath"
    if "permission" in lowered or "access is denied" in lowered:
        return "权限不足，请以管理员身份运行本服务，或调整安装目录权限"
    if not text.strip():
        return "进程启动后没有任何输出且端口未监听，请手动执行 mongodb_start.bat 确认"
    # 兜底：返回最后一行非空内容，避免前端看到空信息
    lines = [x.strip() for x in text.strip().splitlines() if x.strip()]
    return (lines[-1][:200] if lines else "未知原因")


def _stop_redis() -> dict:
    """停止 Redis：优先 SHUTDOWN NOSAVE，失败回退按 PID 结束。"""
    if not _port_open(REDIS_PORT):
        return {"ok": True, "msg": "Redis 未在运行"}
    graceful = False
    try:
        import redis

        client = redis.Redis(host="127.0.0.1", port=REDIS_PORT,
                             socket_connect_timeout=1, socket_timeout=1)
        client.shutdown(save=False, nosave=True)
    except Exception:
        # SHUTDOWN 会让连接立即断开，抛异常属于正常现象，用端口是否关闭来判定
        graceful = not _port_open(REDIS_PORT)
    graceful = graceful or _wait_port(REDIS_PORT, False, 3)
    if not graceful:
        pid = _pid_by_port(REDIS_PORT)
        if pid:
            log.warning("Redis 优雅退出失败，回退结束进程 pid=%s", pid)
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                           capture_output=True, check=False)
            _wait_port(REDIS_PORT, False, 3)
    cache.reset()
    ok = not _port_open(REDIS_PORT)
    return {"ok": ok, "msg": "Redis 已停止" if ok else "Redis 停止失败，端口仍在监听"}


def _stop_mongo() -> dict:
    """停止 MongoDB：优先 admin shutdown 命令，失败回退按 PID 结束。"""
    if not _port_open(MONGO_PORT):
        return {"ok": True, "msg": "MongoDB 未在运行"}
    graceful = False
    try:
        from pymongo import MongoClient

        client = MongoClient(host="127.0.0.1", port=MONGO_PORT, serverSelectionTimeoutMS=1000)
        client.admin.command("shutdown")
    except Exception:
        # shutdown 命令执行后连接断开，抛异常属于正常现象
        graceful = not _port_open(MONGO_PORT)
    graceful = graceful or _wait_port(MONGO_PORT, False, STOP_TIMEOUT)
    if not graceful:
        pid = _pid_by_port(MONGO_PORT)
        if pid:
            log.warning("MongoDB 优雅退出失败，回退结束进程 pid=%s", pid)
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                           capture_output=True, check=False)
            _wait_port(MONGO_PORT, False, 3)
    docstore.reset()
    ok = not _port_open(MONGO_PORT)
    return {"ok": ok, "msg": "MongoDB 已停止" if ok else "MongoDB 停止失败，端口仍在监听"}


def _service_alive(name: str) -> bool:
    """判断服务是否真正可用：端口 + 协议双探针。

    参数:
        name: redis / mongodb。
    返回:
        True 表示端口在监听且协议能正常响应。
    """
    if name == "redis":
        return _port_open(REDIS_PORT) and bool(_redis_info())
    if name == "mongodb":
        return _port_open(MONGO_PORT) and bool(_mongo_info())
    return False


def ensure_service(name: str) -> bool:
    """确保服务可用：发现未运行则在后台尝试启动（不阻塞调用方）。

    参数:
        name: redis / mongodb。
    返回:
        True 表示本次已发起一个后台拉起任务；False 表示无需处理或已在执行。
    """
    if not AUTO_START_ENABLED or name not in ("redis", "mongodb"):
        return False
    # 用户手动停止过的服务，自动拉起保持暂停，尊重用户操作
    with _auto_lock:
        if _auto_state[name]["disabled"]:
            return False
    # 已在运行：仅在业务层连接此前失效时重建连接，让其立即恢复使用。
    # 每轮无条件 reset 会丢弃连接池，并产生 30 秒一条的重连日志（审计 B8 残留）
    if _service_alive(name):
        if name == "redis":
            cache.reset_if_was_down()
        else:
            docstore.reset_if_was_down()
        with _auto_lock:
            st = _auto_state[name]
            st["fails"] = 0
            st["next_try"] = 0.0
        return False

    now = time.time()
    with _auto_lock:
        st = _auto_state[name]
        # 已有拉起任务在执行（含“已创建线程但尚未 start”的瞬间），直接返回避免重复拉起
        if st["starting"]:
            return False
        # 处于退避期时不再尝试
        if now < st["next_try"]:
            return False
        st["last_try"] = now
        st["starting"] = True
        runner = threading.Thread(target=_ensure_worker, args=(name,), daemon=True,
                                  name=f"autostart-{name}")
    log.info("检测到 %s 未运行，后台尝试自动启动", name)
    runner.start()
    return True


def _ensure_worker(name: str) -> None:
    """自动拉起的实际执行体：启动服务并按结果计算下次重试时间。

    参数:
        name: redis / mongodb。
    """
    ok = False
    message = ""
    try:
        result = start(name)
        ok = bool(result.get("ok"))
        message = result.get("msg", "")
    except Exception as exc:  # 兜底：自动拉起线程不允许把异常抛到外面
        message = f"异常：{exc}"
        log.error("自动启动 %s 发生异常：%s", name, exc, exc_info=True)
    finally:
        # 无论成功失败都要释放“正在拉起”标记，否则该服务再也不会被自动拉起
        with _auto_lock:
            _auto_state[name]["starting"] = False

    with _auto_lock:
        st = _auto_state[name]
        st["last_msg"] = message
        if ok:
            st["fails"] = 0
            st["next_try"] = 0.0
            delay = 0
        else:
            st["fails"] += 1
            # 指数退避：60s、120s、240s…… 最多 1 小时，避免对无法启动的服务反复重试
            delay = min(AUTO_RETRY_MAX, AUTO_RETRY_BASE * (2 ** (st["fails"] - 1)))
            st["next_try"] = time.time() + delay
        fails = st["fails"]

    if ok:
        log.info("自动启动 %s 成功", name)
    else:
        log.warning("自动启动 %s 失败（连续第 %s 次），%s 秒后重试：%s", name, fails, delay, message)


def ensure_services() -> None:
    """检查全部可托管服务并尝试拉起（应用启动预热与巡检共用）。"""
    for name in ("redis", "mongodb"):
        ensure_service(name)


def _supervisor_loop(interval: int) -> None:
    """后台巡检循环：周期性检查服务，发现掉线则自动拉起。

    参数:
        interval: 巡检间隔秒数。
    """
    while not _supervisor_stop.is_set():
        try:
            ensure_services()
        except Exception as exc:  # 巡检线程必须长期存活，任何异常都只记录
            log.error("服务巡检异常：%s", exc, exc_info=True)
        if _supervisor_stop.wait(max(0.1, float(interval))):
            break


def start_supervisor(interval: int = None) -> bool:
    """启动服务巡检线程（幂等，重复调用不会创建第二个线程）。

    参数:
        interval: 巡检间隔秒数，默认取 SUPERVISOR_INTERVAL。
    返回:
        True 表示本次真正启动了巡检线程。
    """
    global _supervisor_thread
    if not AUTO_START_ENABLED:
        log.info("自动拉起已禁用（SA_AUTOSTART=0），不启动服务巡检线程")
        return False
    with _auto_lock:
        if _supervisor_thread is not None and _supervisor_thread.is_alive():
            return False
        _supervisor_stop.clear()
        iv = interval or SUPERVISOR_INTERVAL
        _supervisor_thread = threading.Thread(target=_supervisor_loop, args=(iv,),
                                             daemon=True, name="svc-supervisor")
        # Start while holding the lock so stop_supervisor cannot observe a
        # created-but-not-started thread and accidentally miss the shutdown.
        _supervisor_thread.start()
    log.info("服务巡检线程已启动，间隔 %s 秒", iv)
    return True


def stop_supervisor(timeout: float = 5.0) -> bool:
    """停止服务巡检线程；线程超时未退出时返回 False，不伪报停止完成。"""
    global _supervisor_thread
    with _auto_lock:
        thread = _supervisor_thread
        if thread is None or not thread.is_alive():
            _supervisor_thread = None
            return True
        _supervisor_stop.set()
    thread.join(max(0.0, float(timeout)))
    stopped = not thread.is_alive()
    if stopped:
        with _auto_lock:
            if _supervisor_thread is thread:
                _supervisor_thread = None
    return stopped


def autostart_state() -> dict:
    """返回自动拉起状态，供运维页展示。

    返回:
        包含 enabled / 巡检线程状态 / 各服务失败次数与重试倒计时。
    """
    now = time.time()
    with _auto_lock:
        supervisor_running = _supervisor_thread is not None and _supervisor_thread.is_alive()
        items = {}
        for name, st in _auto_state.items():
            items[name] = {
                "fails": st["fails"],
                "last_msg": st["last_msg"],
                "disabled": st["disabled"],
                "retry_in": max(0, int(st["next_try"] - now)) if st["next_try"] else 0,
            }
    return {"enabled": AUTO_START_ENABLED, "supervisor_running": supervisor_running,
            "interval_sec": SUPERVISOR_INTERVAL, "services": items}


def _audit(action: str, result: dict) -> None:
    """启停/运维操作审计：先落 SQLite（被停的可能正是 MongoDB），Mongo 仅补充。

    旧实现直接写 Mongo 审计：停止 MongoDB 的操作写进「正被停止的库」必然丢失
    （审计 B15）。SQLite 是本机永远在场的兜底，Mongo 可用时的副本只用于查询便利。
    """
    import json as _json
    from datetime import datetime as _dt

    try:
        with store.connect() as c:
            c.execute("""CREATE TABLE IF NOT EXISTS ops_audit(
              id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, action TEXT,
              ok INTEGER, detail TEXT)""")
            c.execute("INSERT INTO ops_audit(ts,action,ok,detail) VALUES (?,?,?,?)",
                      (_dt.now().strftime("%Y-%m-%d %H:%M:%S"), action,
                       1 if result.get("ok") else 0,
                       _json.dumps(result, ensure_ascii=False, default=str)[:800]))
            c.commit()
    except Exception as exc:
        log.warning("启停审计写 SQLite 失败 action=%s：%s", action, exc)
    # Mongo 副本：best-effort，失败不影响主流程
    try:
        docstore.insert_audit(action, result)
    except Exception:
        pass


def start(name: str) -> dict:
    """启动指定服务。

    参数:
        name: redis / mongodb。
    返回:
        {"ok": bool, "msg": str, "status": 启动后的状态}。
    """
    if name not in ("redis", "mongodb"):
        return {"ok": False, "msg": "该服务不支持启动操作"}
    with _op_lock:
        log.info("请求启动服务 %s", name)
        result = _start_redis() if name == "redis" else _start_mongo()
        # 手动启动视为恢复自动拉起（解除因手动停止产生的暂停）
        with _auto_lock:
            st = _auto_state[name]
            st["disabled"] = False
            if result.get("ok"):
                st["fails"] = 0
                st["next_try"] = 0.0
            st["last_msg"] = result.get("msg", "")
        # 启停属于敏感操作，写入 MongoDB 审计（Mongo 自己刚启动时可能尚未就绪，失败无妨）
        _audit(f"ops.start.{name}", result)
        log.info("启动服务 %s 结果：%s", name, result)
        result["status"] = status(name)
        return result


def stop(name: str) -> dict:
    """停止指定服务。

    参数:
        name: redis / mongodb。
    返回:
        {"ok": bool, "msg": str, "status": 停止后的状态}。
    """
    if name not in ("redis", "mongodb"):
        return {"ok": False, "msg": "该服务不支持停止操作"}
    with _op_lock:
        log.info("请求停止服务 %s", name)
        result = _stop_redis() if name == "redis" else _stop_mongo()
        # 手动停止后暂停自动拉起，否则巡检线程会在 30 秒内把它重新启动，违背用户意图
        if result.get("ok"):
            with _auto_lock:
                _auto_state[name]["disabled"] = True
                _auto_state[name]["last_msg"] = "已手动停止，自动拉起暂停"
        _audit(f"ops.stop.{name}", result)
        log.info("停止服务 %s 结果：%s", name, result)
        result["status"] = status(name)
        return result


def restart(name: str) -> dict:
    """重启指定服务：先停后启。

    参数:
        name: redis / mongodb。
    返回:
        {"ok": bool, "msg": str, "status": 重启后的状态}。
    """
    if name not in ("redis", "mongodb"):
        return {"ok": False, "msg": "该服务不支持重启操作"}
    with _op_lock:
        log.info("请求重启服务 %s", name)
        stop_result = _stop_redis() if name == "redis" else _stop_mongo()
        if not stop_result.get("ok"):
            return {"ok": False, "msg": f"重启失败：{stop_result['msg']}",
                    "status": status(name)}
        time.sleep(0.5)
        start_result = _start_redis() if name == "redis" else _start_mongo()
        # 重启等价于“用户希望它运行”，因此解除暂停并清零失败计数
        with _auto_lock:
            st = _auto_state[name]
            st["disabled"] = False
            st["last_msg"] = start_result.get("msg", "")
            if start_result.get("ok"):
                st["fails"] = 0
                st["next_try"] = 0.0
        docstore.insert_audit(f"ops.restart.{name}", start_result)
        log.info("重启服务 %s 结果：%s", name, start_result)
        start_result["status"] = status(name)
        return start_result


def tail_log(name: str, lines: int = 80) -> dict:
    """读取服务日志末尾若干行。

    参数:
        name: redis / mongodb / app。
        lines: 返回行数（1~200）。
    返回:
        {"path": 日志路径, "lines": [文本行], "msg": 可选说明}。
    """
    lines = max(1, min(int(lines or 80), 200))
    if name == "redis":
        path = REDIS_LOG
    elif name == "mongodb":
        path = _mongo_log_path()
    elif name == "app":
        path = LOG_FILE
    else:
        raise ValueError(f"未知日志源：{name}")
    if not path:
        return {"path": "", "lines": [], "msg": "未找到日志配置路径（mongod.cfg 中无 systemLog.path）"}
    if not os.path.exists(path):
        return {"path": path, "lines": [], "msg": "日志文件尚不存在"}
    try:
        # 只读取文件末尾 256KB，避免大日志拖慢接口
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - 256 * 1024))
            text = fh.read().decode("utf-8", errors="ignore")
        return {"path": path, "lines": text.splitlines()[-lines:]}
    except OSError as exc:
        return {"path": path, "lines": [], "msg": f"读取日志失败：{exc}"}


def overview() -> dict:
    """运维总览：应用信息 + 两级缓存状态 + 归档库状态 + 各服务状态。"""
    return {
        "server_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "app": {
            "python": sys.version.split()[0],
            "sqlite": _sqlite_stats(),
            "log_file": LOG_FILE,
            "pid": os.getpid(),
        },
        "cache": cache.status(),
        "docstore": docstore.stats(),
        "autostart": autostart_state(),
        "services": [status("redis"), status("mongodb"), status("sqlite")],
    }
