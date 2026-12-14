"""单实例守卫：同一时刻只允许一个服务进程持有下单与 GUI 控制权。

为什么必须有：em_client 的 GUI 锁是 threading.RLock，只在进程内有效。
两个进程（例如 :8000 与 :8001）同时运行时，下单冷却、GUI 串行、止损监控
全部失效——交替请求两个端口还能绕过 10 秒冷却重复下单，直接威胁真实资金。

实现：对锁文件的一个字节加操作系统级强制锁。进程正常退出或崩溃时由操作
系统自动释放，不会留下需要人工清理的死锁文件；文件内写入持有者 pid 与
启动时间，供状态接口展示「谁在占用」。
"""
import json
import os
import threading
from datetime import datetime

from .log import get_logger

log = get_logger("singleton")

CACHE_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "data_cache")
LOCK_PATH = os.path.join(CACHE_DIR, "app.pid")

_fh = None
_owner = False
_path = LOCK_PATH
_lock = threading.Lock()


class AlreadyRunningError(RuntimeError):
    """已有另一个服务进程持有单实例锁。"""

    def __init__(self, pid: int | None, path: str):
        self.pid = pid
        self.path = path
        super().__init__(
            f"已有服务进程在运行（pid {pid or '未知'}，锁文件 {path}）。"
            f"本进程拒绝启动：两个进程会互抢交易面板并绕过下单冷却。"
            f"如确认对方已崩溃，请删除该锁文件后重试；否则请先停止对方进程。")


def _try_os_lock(fh) -> bool:
    """对文件首字节加非阻塞强制锁；成功返回 True。"""
    fh.seek(0)
    try:
        import msvcrt
        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        return True
    except ImportError:
        import fcntl
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            return False
    except OSError:
        return False


def holder_pid(path: str | None = None) -> int | None:
    """读取锁文件里记录的持有者 pid（文件不存在或损坏时返回 None）。"""
    try:
        with open(path or _path, "rb") as f:
            return int(json.loads(f.read().decode("utf-8") or "{}").get("pid"))
    except Exception:
        return None


def acquire(path: str | None = None) -> None:
    """抢占单实例锁；已被占用时抛 AlreadyRunningError。

    参数:
        path: 锁文件路径；不传用默认 data_cache/app.pid。
    """
    global _fh, _owner, _path
    with _lock:
        if _owner:
            return
        _path = path or LOCK_PATH
        os.makedirs(os.path.dirname(_path), exist_ok=True)
        # O_CREAT|O_RDWR 不截断：他人正持有锁时截断会破坏锁字节与 pid 记录
        fh = os.fdopen(os.open(_path, os.O_CREAT | os.O_RDWR, 0o600), "r+b")
        if not _try_os_lock(fh):
            pid = holder_pid(_path)
            fh.close()
            _owner = False
            raise AlreadyRunningError(pid, _path)
        _fh = fh
        _owner = True
        fh.seek(0)
        fh.truncate()
        fh.write(json.dumps({"pid": os.getpid(),
                             "since": datetime.now().isoformat(timespec="seconds")}).encode("utf-8"))
        fh.flush()
        log.info("已获得单实例锁（pid %d，%s）", os.getpid(), _path)


def release() -> None:
    """释放单实例锁（进程退出时调用；崩溃时由操作系统兜底释放）。"""
    global _fh, _owner
    with _lock:
        if _fh is not None:
            try:
                _fh.seek(0)
                import msvcrt
                msvcrt.locking(_fh.fileno(), msvcrt.LK_UNLCK, 1)
            except Exception:
                pass
            _fh.close()
            _fh = None
        _owner = False


def instance_info() -> dict:
    """本进程是否为唯一实例，以及锁文件记录的持有者。"""
    return {"owner": _owner, "pid": holder_pid(), "lock_path": _path}
