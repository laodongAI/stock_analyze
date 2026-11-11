"""HTTP 响应公共契约（审计 C9）。

全站错误统一为 ``{"ok": false, "error": "<面向用户的中文描述>"}`` + 非 2xx 状态码。
前端只读 ``error`` 字段判失败；成功详情统一用 ``msg`` 字段（审计 C15：
历史上 ops 用 message、其余模块用 msg，现已全站收敛为 msg）。
"""
from flask import Response, jsonify


def error_response(message, code: int = 400) -> tuple[Response, int]:
    """统一错误响应。message 可以是异常对象或字符串，一律转成用户可读文本。"""
    return jsonify({"ok": False, "error": str(message)}), code
