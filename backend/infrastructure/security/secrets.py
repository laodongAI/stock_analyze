# -*- coding: utf-8 -*-
"""交易密码本地加密存储（Windows DPAPI）。

设计原则：
  - 使用 Windows 自带的 DPAPI（CryptProtectData / CryptUnprotectData）加密，
    密钥由系统按“当前登录用户”派生，磁盘上不保存任何主密钥；
  - 密文以 Base64 文本落到 SQLite 的 trade_config 表，明文只在内存中短暂存在；
  - 非 Windows 或系统调用失败时直接抛异常，绝不退化为明文存储；
  - 同一用户、同一台机器才能解密；换用户/换机器后需重新配置密码。
"""
import base64
import ctypes
import sys
from ctypes import wintypes

from infrastructure.observability.logging import get_logger

# 模块日志器：记录加解密调用结果，不记录任何明文/密文内容
log = get_logger("secrets")

# CRYPTPROTECT_UI_FORBIDDEN：禁止弹出系统 UI，出错直接返回错误码
CRYPTPROTECT_UI_FORBIDDEN = 0x1


class _DataBlob(ctypes.Structure):
    """DPAPI 使用的二进制块结构（长度 + 指针）。"""

    _fields_ = [
        ("cbData", wintypes.DWORD),                 # 数据长度（字节）
        ("pbData", ctypes.POINTER(ctypes.c_char)),  # 数据首地址
    ]


def _to_blob(data: bytes):
    """把 Python bytes 包装成 DATA_BLOB。

    参数:
        data: 待包装的原始字节。
    返回:
        (DATA_BLOB, 底层缓冲区) 元组；缓冲区必须由调用方持有，防止被 GC 回收。
    """
    # 创建带 NUL 结尾的缓冲区，保证指针在调用期间有效
    buf = ctypes.create_string_buffer(data, len(data))
    blob = _DataBlob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    return blob, buf


def _from_blob(blob) -> bytes:
    """从 DATA_BLOB 取出字节，并释放系统分配的内存。

    参数:
        blob: DPAPI 回填的 DATA_BLOB。
    返回:
        解密/加密后的字节串。
    """
    try:
        return ctypes.string_at(blob.pbData, blob.cbData)
    finally:
        # DPAPI 内部分配的内存必须用 LocalFree 释放，否则会泄漏
        ctypes.windll.kernel32.LocalFree(blob.pbData)


def _check_platform():
    """校验当前系统是否支持 DPAPI（仅 Windows）。"""
    if sys.platform != "win32":
        raise RuntimeError("交易密码加密仅支持 Windows（依赖系统 DPAPI）")


def encrypt(plain: str) -> str:
    """用当前 Windows 用户的 DPAPI 密钥加密明文密码。

    参数:
        plain: 明文密码。
    返回:
        Base64 编码的密文字符串，可直接存入 SQLite 文本字段。
    """
    _check_platform()
    if plain is None or plain == "":
        raise ValueError("密码不能为空")

    blob_in, _keep = _to_blob(plain.encode("utf-8"))
    blob_out = _DataBlob()
    ok = ctypes.windll.crypt32.CryptProtectData(
        ctypes.byref(blob_in),          # 待加密数据
        None,                           # 描述文本，可空
        None, None, None,               # 附加熵/保留参数，均不需要
        CRYPTPROTECT_UI_FORBIDDEN,      # 禁止弹窗
        ctypes.byref(blob_out),         # 输出缓冲区
    )
    if not ok:
        err = ctypes.get_last_error()
        log.error("DPAPI 加密失败，GetLastError=%s", err)
        raise OSError(f"DPAPI 加密失败（错误码 {err}）")

    token = base64.b64encode(_from_blob(blob_out)).decode("ascii")
    log.info("交易密码加密成功")
    return token


def decrypt(token: str) -> str:
    """解密由 :func:`encrypt` 生成的密文。

    参数:
        token: Base64 编码的 DPAPI 密文。
    返回:
        明文密码字符串。
    """
    _check_platform()
    if not token:
        raise ValueError("密文为空，无法解密")

    try:
        raw = base64.b64decode(token, validate=True)
    except Exception as exc:
        log.error("密文 Base64 解码失败：%s", exc)
        raise ValueError("密文格式不正确") from exc

    blob_in, _keep = _to_blob(raw)
    blob_out = _DataBlob()
    ok = ctypes.windll.crypt32.CryptUnprotectData(
        ctypes.byref(blob_in),          # 待解密数据
        None, None, None, None,         # 描述/熵/保留参数，均不需要
        CRYPTPROTECT_UI_FORBIDDEN,      # 禁止弹窗
        ctypes.byref(blob_out),         # 输出缓冲区
    )
    if not ok:
        err = ctypes.get_last_error()
        log.error("DPAPI 解密失败，GetLastError=%s（可能换了 Windows 用户或机器）", err)
        raise OSError(f"DPAPI 解密失败（错误码 {err}），请重新配置交易密码")

    plain = _from_blob(blob_out).decode("utf-8")
    log.info("交易密码解密成功")
    return plain


def mask_account(account: str) -> str:
    """把资金账号打码后再展示（保留前 4 位与后 4 位）。

    参数:
        account: 完整资金账号。
    返回:
        形如 ``1234****5678`` 的打码结果；长度不足时退化为首尾各 2 位。
    """
    text = (account or "").strip()
    if len(text) <= 8:
        if len(text) <= 4:
            return text[:1] + "***"
        return text[:2] + "***" + text[-2:]
    return f"{text[:4]}****{text[-4:]}"
