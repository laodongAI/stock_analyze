# -*- coding: utf-8 -*-
"""FastAPI 服务入口（2026-11-12 重构后唯一 Web 入口，旧 Flask app.py 已退役删除）。

启动：python main_fastapi.py  ->  http://127.0.0.1:8000
单实例锁 data_cache/app.pid——同一时刻只能有一个 Web 进程（双进程 = 双预警引擎）。
"""
from server.state import main

if __name__ == "__main__":
    main()
