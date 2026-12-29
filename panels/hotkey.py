"""
panels/hotkey.py — PySide6 / Win32 全局热键胶水（RegisterHotKey + 会话通知）

ADR-013 §9.3 定稿：
  - 用不显示的 QWidget（Qt.Tool）持有 HWND 接收 WM_HOTKEY，不依赖线程消息队列；
  - MOD_NOREPEAT + 业务侧 300ms 去抖；
  - 注册失败 = 冲突，只上报不重试、不抢占；
  - WTS 会话通知：锁屏不弹、恢复后不重复注册（交给 HotkeyManager.ensure_registered）；
  - 不使用 winput / 低级键盘钩子（杀软与合规风险）。

纯逻辑在 panels/hotkey_core.py；本文件只做 API 绑定。
"""

from __future__ import annotations

import ctypes
import os
from ctypes import wintypes

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QWidget

from panels.hotkey_core import (HotkeyBackend, HotkeyConflict, HotkeySpec,
                                HotkeyUnsupported)

WM_HOTKEY = 0x0312
WM_WTSSESSION_CHANGE = 0x02B1
WTS_SESSION_LOCK = 0x7
WTS_SESSION_UNLOCK = 0x8
WTS_SESSION_REMOTE_CONTROL = 0x9

GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000
NOTIFY_FOR_THIS_SESSION = 0

HOTKEY_ID_MAIN = 0xB001
HOTKEY_ID_PROBE = 0xB002


class MessageWindow(QWidget):
    """隐藏消息窗：接收 WM_HOTKEY / WM_WTSSESSION_CHANGE。"""

    hotkey_pressed = Signal(int)
    session_changed = Signal(int)

    def __init__(self):
        super().__init__(None)
        self.setWindowFlags(Qt.Tool | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_DontShowOnScreen, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.resize(1, 1)
        self.move(-10000, -10000)
        self._hwnd = int(self.winId())
        self._apply_no_activate()

    def _apply_no_activate(self):
        if os.name != "nt":                          # pragma: no cover - Windows
            return
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        style = user32.GetWindowLongW(wintypes.HWND(self._hwnd), GWL_EXSTYLE)
        user32.SetWindowLongW(wintypes.HWND(self._hwnd), GWL_EXSTYLE,
                              style | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE)

    @property
    def hwnd(self):
        return self._hwnd

    def nativeEvent(self, event_type, message):
        try:
            msg = wintypes.MSG.from_address(int(message))
            if msg.message == WM_HOTKEY:
                self.hotkey_pressed.emit(int(msg.wParam))
            elif msg.message == WM_WTSSESSION_CHANGE:
                self.session_changed.emit(int(msg.wParam))
        except Exception:
            pass
        return False, 0


class Win32HotkeyBackend(HotkeyBackend):
    """RegisterHotKey 后端；仅在 Windows + Qt 可用的宿主里实例化。"""

    def __init__(self, window: MessageWindow):
        if os.name != "nt":
            raise HotkeyUnsupported("当前系统不支持全局热键（仅 Windows）")
        self.window = window
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.user32.RegisterHotKey.argtypes = [
            wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
        self.user32.RegisterHotKey.restype = wintypes.BOOL
        self.user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
        self.user32.UnregisterHotKey.restype = wintypes.BOOL
        self._ids = {"main": HOTKEY_ID_MAIN, "probe": HOTKEY_ID_PROBE}
        self._active = {}

    def register(self, spec: HotkeySpec, slot: str = "main"):
        hotkey_id = self._ids.get(slot, HOTKEY_ID_MAIN)
        ok = self.user32.RegisterHotKey(
            wintypes.HWND(self.window.hwnd), hotkey_id,
            spec.mods_with_norepeat, spec.vk)
        if not ok:
            code = ctypes.get_last_error() or 1409
            raise HotkeyConflict(code)
        self._active[slot] = hotkey_id

    def unregister(self, spec: HotkeySpec, slot: str = "main"):
        hotkey_id = self._active.pop(slot, self._ids.get(slot, HOTKEY_ID_MAIN))
        self.user32.UnregisterHotKey(wintypes.HWND(self.window.hwnd), hotkey_id)

    def watch_session(self):
        """注册 WTS 会话通知；失败不影响热键本身。"""
        try:
            self.user32.WTSRegisterSessionNotification.argtypes = [
                wintypes.HWND, wintypes.DWORD]
            self.user32.WTSRegisterSessionNotification(
                wintypes.HWND(self.window.hwnd), NOTIFY_FOR_THIS_SESSION)
        except Exception:
            pass

    def unwatch_session(self):
        try:
            self.user32.WTSUnRegisterSessionNotification.argtypes = [wintypes.HWND]
            self.user32.WTSUnRegisterSessionNotification(
                wintypes.HWND(self.window.hwnd))
        except Exception:
            pass


class NullHotkeyBackend(HotkeyBackend):
    """非 Windows / 无 Qt 环境：import 安全，注册时明确报不支持。"""

    def register(self, spec: HotkeySpec, slot: str = "main"):
        raise HotkeyUnsupported("当前系统不支持全局热键（仅 Windows）")

    def unregister(self, spec: HotkeySpec, slot: str = "main"):
        return None

    def watch_session(self):
        return None

    def unwatch_session(self):
        return None
