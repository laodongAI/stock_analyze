# -*- coding: utf-8 -*-
"""统一日志配置：控制台 + 按天轮转文件，支持分级输出。

设计原则：
  - 只配置一次（幂等），重复调用不会叠加 handler；
  - 文件日志默认 DEBUG，控制台默认 INFO，便于排障又不刷屏；
  - 日志目录固定为 data_cache/logs，随项目一起清理。
"""
import logging
import os
import re
from logging.handlers import TimedRotatingFileHandler

# 日志根目录：与 SQLite 缓存同级的 data_cache/logs
LOG_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "data_cache", "logs")
# 日志文件名
LOG_FILE = os.path.join(LOG_DIR, "app.log")
# 是否已完成初始化，用于保证幂等
_initialized = False


def setup_logging(level: int = logging.INFO) -> None:
    """初始化根日志器。

    参数:
        level: 控制台输出的最低级别，默认 INFO。
    副作用:
        在 data_cache/logs/app.log 追加写日志，保留最近 7 天。
    """
    global _initialized
    if _initialized:
        return
    os.makedirs(LOG_DIR, exist_ok=True)

    # 统一日志格式：时间 + 级别 + 模块装修名 + 信息
    formatter = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(name)s: %(message)s", datefmt="%Y-%m-%d %H:%M:%S")

    # 脱敏过滤器（审计 C5）：资金账号只保留首尾各 2 位，中间打码。
    # 拦截「账号/账户/account」后紧跟 6~20 位数字的写法；密码类字段整段打码。
    _ACCOUNT_RE = re.compile(
        r"(账号|账户|account)[=:：\s]*(\d{2})\d{2,16}(\d{2})", re.IGNORECASE)
    _PASSWORD_RE = re.compile(r"(密码|password|passwd|pwd)[=:：\s*]+\S+", re.IGNORECASE)

    class _MaskFilter(logging.Filter):
        def filter(self, record: logging.LogRecord) -> bool:
            try:
                msg = record.getMessage()
                if "密码" in msg or "password" in msg.lower():
                    msg = _PASSWORD_RE.sub(r"\1=***", msg)
                if "账号" in msg or "账户" in msg or "account" in msg.lower():
                    msg = _ACCOUNT_RE.sub(r"\1\2****\3", msg)
                record.msg, record.args = msg, None
            except Exception:
                pass  # 脱敏失败不能阻断日志输出
            return True

    mask = _MaskFilter()

    # 文件处理器：每天切分一次，保留 7 份；级别 INFO（审计 C20：原 DEBUG 占 56%，排障价值低且膨胀）
    file_handler = TimedRotatingFileHandler(
        LOG_FILE, when="midnight", backupCount=7, encoding="utf-8")
    file_handler.setLevel(logging.INFO)
    file_handler.setFormatter(formatter)
    file_handler.addFilter(mask)

    # 控制台处理器
    console_handler = logging.StreamHandler()
    console_handler.setLevel(level)
    console_handler.setFormatter(formatter)
    console_handler.addFilter(mask)

    root = logging.getLogger()
    root.setLevel(logging.DEBUG)
    root.addHandler(file_handler)
    root.addHandler(console_handler)
    _initialized = True
    # 第三方库日志降噪：这些库的 DEBUG 会刷屏并快速撑大日志文件
    for name, lvl in (("urllib3", logging.WARNING), ("pymongo", logging.WARNING),
                      ("redis", logging.WARNING), ("matplotlib", logging.WARNING),
                      # 2026-11-12 重构：Web 层由 Flask/werkzeug 换为 FastAPI/uvicorn
                      ("uvicorn.access", logging.INFO), ("asyncio", logging.WARNING)):
        logging.getLogger(name).setLevel(lvl)
    logging.getLogger("stock.log").info("日志系统已初始化，文件=%s", LOG_FILE)


def get_logger(name: str) -> logging.Logger:
    """获取带统一前缀的日志器。

    参数:
        name: 模块名，例如 cache / docstore / ops。
    返回:
        名为 stock.<name> 的 logger 实例。
    """
    return logging.getLogger(f"stock.{name}")
