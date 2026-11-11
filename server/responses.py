# -*- coding: utf-8 -*-
"""统一响应契约（Flask http.py 的 FastAPI 版）。

全站成功响应直接 return dict（FastAPI 自动序列化，含 {"ok": true} 字段由调用方自带）；
失败响应统一 {"ok": false, "error": "<面向用户的中文描述>"} + 非 2xx 状态码。
前端 api 层只读 error 字段判失败。
"""
from fastapi.responses import JSONResponse


def err(message, code: int = 400) -> JSONResponse:
    """统一错误响应。message 可以是异常对象或字符串，一律转成用户可读文本。"""
    return JSONResponse(status_code=code, content={"ok": False, "error": str(message)})


def ok(data: dict | None = None) -> dict:
    """统一成功响应体（默认带 ok: true，调用方传入的 data 键优先）。"""
    out = {"ok": True}
    if data:
        out.update(data)
    return out
