# -*- coding: utf-8 -*-
"""FastAPI 服务入口（与 Flask app.py 并行的重构版；单实例锁同样生效）。

启动：python main_fastapi.py  ->  http://127.0.0.1:8000
单实例锁 data_cache/app.pid 与 Flask 版共用——同一时刻只能有一个 Web 进程。
"""
from server.state import main

if __name__ == "__main__":
    main()
