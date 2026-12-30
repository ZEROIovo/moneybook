"""
winclip.py — Windows 剪贴板读写（ADR-013 D-4 §5.3 / §5.4）

复制密码时同时写入两样东西：
  1. CF_UNICODETEXT：密码明文（用户要粘贴的东西）
  2. 自定义格式 "MoneyBook.SecretToken"：一次性随机 token（16 字节 hex）

token 只用来事后证明「剪贴板里现在这份内容是我写的」，本身不含任何
密码信息；清除判定由 services/clipboard_guard.py 负责，本模块只管
平台读写，每次调用只尝试一次（重试策略在守卫里）。

非 Windows 平台：available() 为 False，read() 返回「读不到」，
write() / clear() 返回 False —— 全部是安全空操作，不抛异常，保证
Linux 开发机与单测可跑。

为什么不放在 ADR 写的 `platform/clipboard.py`：`platform` 会遮蔽标准库
同名模块（flet / cryptography 都依赖它），见 winapi.py 顶部说明。
"""

import ctypes
import sys
import time
from typing import NamedTuple, Optional

IS_WINDOWS = sys.platform == "win32"

CF_UNICODETEXT = 13
TOKEN_FORMAT_NAME = "MoneyBook.SecretToken"

_GMEM_MOVEABLE = 0x0002

_API = None


class Reading(NamedTuple):
    """一次剪贴板读取结果。

    ok=False 表示打不开剪贴板（被别的程序占用等）→ 调用方判 UNKNOWN；
    ok=True 时：token 为自定义格式内容（可能没有）；has_text 表示当前
    是否有 CF_UNICODETEXT；text 为文本内容（可能为空串）。
    """

    ok: bool
    token: Optional[str] = None
    has_text: bool = False
    text: Optional[str] = None


def available() -> bool:
    """当前平台是否支持带 token 的读写（只有 Windows 支持）。"""
    return IS_WINDOWS


def _api():
    global _API
    if not IS_WINDOWS:
        return None
    if _API is not None:
        return _API

    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = wintypes.BOOL
    user32.EmptyClipboard.argtypes = []
    user32.EmptyClipboard.restype = wintypes.BOOL
    user32.GetClipboardData.argtypes = [wintypes.UINT]
    user32.GetClipboardData.restype = wintypes.HANDLE
    user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    user32.SetClipboardData.restype = wintypes.HANDLE
    user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
    user32.IsClipboardFormatAvailable.restype = wintypes.BOOL
    user32.RegisterClipboardFormatW.argtypes = [wintypes.LPCWSTR]
    user32.RegisterClipboardFormatW.restype = wintypes.UINT

    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = wintypes.LPVOID
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalUnlock.restype = wintypes.BOOL
    kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalFree.restype = wintypes.HGLOBAL

    _API = (user32, kernel32)
    return _API


def _put(user32, kernel32, fmt, text) -> bool:
    """把一段文本写进指定剪贴板格式（调用方必须已 OpenClipboard）。"""
    data = (text + "\0").encode("utf-16-le")
    handle = kernel32.GlobalAlloc(_GMEM_MOVEABLE, len(data))
    if not handle:
        return False
    ptr = kernel32.GlobalLock(handle)
    if not ptr:
        kernel32.GlobalFree(handle)
        return False
    try:
        ctypes.memmove(ptr, data, len(data))
    finally:
        kernel32.GlobalUnlock(handle)
    if not user32.SetClipboardData(fmt, handle):
        kernel32.GlobalFree(handle)
        return False
    # 所有权已交给系统，不能再 GlobalFree
    return True


def _get(user32, kernel32, fmt):
    """读指定剪贴板格式的文本；没有该格式返回 None。"""
    handle = user32.GetClipboardData(fmt)
    if not handle:
        return None
    ptr = kernel32.GlobalLock(handle)
    if not ptr:
        return None
    try:
        return ctypes.wstring_at(ptr)
    finally:
        kernel32.GlobalUnlock(handle)


def _write_once(text, token) -> bool:
    user32, kernel32 = _api()
    token_fmt = user32.RegisterClipboardFormatW(TOKEN_FORMAT_NAME)
    if not user32.OpenClipboard(None):
        return False
    try:
        if not user32.EmptyClipboard():
            return False
        if not _put(user32, kernel32, CF_UNICODETEXT, text):
            return False
        # token 写失败只影响「强证据」，明文已在剪贴板里，仍算复制成功
        if token_fmt:
            _put(user32, kernel32, token_fmt, token)
        return True
    finally:
        user32.CloseClipboard()


def write(text, token, retries=3, retry_delay=1.0) -> bool:
    """写入明文 + token；OpenClipboard 失败时按 3 次 / 1 秒重试。"""
    if not IS_WINDOWS or not text:
        return False
    attempts = max(1, int(retries))
    for i in range(attempts):
        try:
            if _write_once(text, token):
                return True
        except Exception:
            pass
        if i < attempts - 1:
            time.sleep(retry_delay)
    return False


def read() -> Reading:
    """读取当前剪贴板（token + 文本）；打不开返回 ok=False。"""
    if not IS_WINDOWS:
        return Reading(False)
    try:
        user32, kernel32 = _api()
        token_fmt = user32.RegisterClipboardFormatW(TOKEN_FORMAT_NAME)
        if not user32.OpenClipboard(None):
            return Reading(False)
        try:
            token = _get(user32, kernel32, token_fmt) if token_fmt else None
            if user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
                return Reading(True, token or None, True,
                               _get(user32, kernel32, CF_UNICODETEXT))
            return Reading(True, token or None, False, None)
        finally:
            user32.CloseClipboard()
    except Exception:
        return Reading(False)


def clear() -> bool:
    """清空剪贴板（不写回空串，避免覆盖成空文本）；失败返回 False。"""
    if not IS_WINDOWS:
        return False
    try:
        user32, _ = _api()
        if not user32.OpenClipboard(None):
            return False
        try:
            return bool(user32.EmptyClipboard())
        finally:
            user32.CloseClipboard()
    except Exception:
        return False
