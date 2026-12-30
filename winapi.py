"""
winapi.py — Windows 系统状态探测（自动锁专用，ADR-013 D-4 §5.1）

提供两个只读判断：
  - system_idle_seconds()：全系统「无键鼠输入」的秒数（GetLastInputInfo）
  - session_locked()：当前是否处于锁屏 / 安全桌面（OpenInputDesktop）

非 Windows 平台一律返回 None（= 不知道），不抛异常，保证 Linux 单测与
开发机可直接跑。为什么不叫 ADR 里的 `platform/winapi.py`：`platform` 会遮蔽
标准库同名模块，flet / cryptography 都依赖标准库 `platform`，建包会让程序
import 直接跑偏，因此平台层放在根目录的同名模块里（语义与 ADR 一致）。
"""

import ctypes
import sys

IS_WINDOWS = sys.platform == "win32"

# OpenInputDesktop 的最小访问权：只读桌面对象即可拿到桌面名
_DESKTOP_READOBJECTS = 0x0001

# UOI_NAME
_UOI_NAME = 2
_DESKTOP_NAME_MAX = 256


class _LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]


_API = None


def _api():
    """延迟加载 ctypes 绑定（非 Windows 不触碰 WinDLL）。"""
    global _API
    if not IS_WINDOWS:
        return None, None
    if _API is not None:
        return _API
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    user32.GetLastInputInfo.argtypes = [ctypes.POINTER(_LASTINPUTINFO)]
    user32.GetLastInputInfo.restype = wintypes.BOOL

    user32.OpenInputDesktop.argtypes = [
        wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    user32.OpenInputDesktop.restype = wintypes.HANDLE

    user32.GetUserObjectInformationW.argtypes = [
        wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID,
        wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    user32.GetUserObjectInformationW.restype = wintypes.BOOL

    user32.CloseDesktop.argtypes = [wintypes.HANDLE]
    user32.CloseDesktop.restype = wintypes.BOOL

    kernel32.GetTickCount64.argtypes = []
    kernel32.GetTickCount64.restype = ctypes.c_ulonglong
    _API = (user32, kernel32)
    return _API


def system_idle_seconds():
    """全系统空闲秒数；不可用返回 None。"""
    if not IS_WINDOWS:
        return None
    try:
        user32, kernel32 = _api()
        info = _LASTINPUTINFO()
        info.cbSize = ctypes.sizeof(info)
        if not user32.GetLastInputInfo(ctypes.byref(info)):
            return None
        # dwTime 是 32 位 tick，长时间开机后会回绕，按 2^32 取模相减
        now32 = kernel32.GetTickCount64() & 0xFFFFFFFF
        return ((now32 - info.dwTime) & 0xFFFFFFFF) / 1000.0
    except Exception:
        return None


def session_locked():
    """是否锁屏：True / False / None（无法判断）。

    锁屏后输入桌面切到 Winlogon 安全桌面，`OpenInputDesktop` 会失败或
    返回非 Default 桌面名；两种都按「已锁」处理——ADR-013 §5.1 要求
    「宁可多锁不可漏锁」。
    """
    if not IS_WINDOWS:
        return None
    try:
        user32, _ = _api()
    except Exception:
        return None
    handle = user32.OpenInputDesktop(0, False, _DESKTOP_READOBJECTS)
    if not handle:
        # 锁屏时打开输入桌面会 ERROR_ACCESS_DENIED；其它错误按「不知道」，
        # 避免权限受限环境里误判成一直处于锁屏、刚解锁又被锁。
        return True if ctypes.get_last_error() == 5 else None
    try:
        buf = ctypes.create_unicode_buffer(_DESKTOP_NAME_MAX)
        size = ctypes.c_uint(0)
        ok = user32.GetUserObjectInformationW(
            handle, _UOI_NAME, buf, ctypes.sizeof(buf), ctypes.byref(size))
        if not ok:
            return None
        return (buf.value or "").strip().lower() != "default"
    except Exception:
        return None
    finally:
        user32.CloseDesktop(handle)
