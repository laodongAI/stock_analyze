# -*- coding: utf-8 -*-
"""统一日志配置：控制台 + 按天轮转文件，支持分级输出。

设计原则：
  - 只配置一次（幂等），重复调用不会叠加 handler；
  - 文件日志默认 DEBUG，控制台默认 INFO，便于排障又不刷屏；
  - 日志目录固定为 data_cache/logs，随项目一起清理。
"""
import logging
import os
from logging.handlers import TimedRotatingFileHandler

# 日志根目录：与 SQLite 缓存同级的 data_cache/logs
LOG_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data_cache", "logs")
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

    # 文件处理器：每天切分一次，保留 7 份
    file_handler = TimedRotatingFileHandler(
        LOG_FILE, when="midnight", backupCount=7, encoding="utf-8")
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(formatter)

    # 控制台处理器
    console_handler = logging.StreamHandler()
    console_handler.setLevel(level)
    console_handler.setFormatter(formatter)

    root = logging.getLogger()
    root.setLevel(logging.DEBUG)
    root.addHandler(file_handler)
    root.addHandler(console_handler)
    _initialized = True
    # 第三方库日志降噪：这些库的 DEBUG 会刷屏并快速撑大日志文件
    for name, lvl in (("urllib3", logging.WARNING), ("pymongo", logging.WARNING),
                      ("redis", logging.WARNING), ("matplotlib", logging.WARNING),
                      ("werkzeug", logging.INFO), ("asyncio", logging.WARNING)):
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
