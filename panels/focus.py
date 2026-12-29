"""
panels/focus.py — 输入条焦点保护（Win32，非 Windows 安全 no-op）

目标（ADR-013 §9.3 / 设计 §3.3）：
  - 弹出输入条时先记下当前前台窗口（Chrome / IDE …）；
  - 输入条用 `SW_SHOWNOACTIVATE` 显示，尽量不抢前台；
  - 但输入框要能接收键盘（含中文输入法），Windows 下通常需要短暂激活；
    此时**必须**在收起/提交后把前台还给原窗口（D8：焦点回 Chrome）；
  - 全程不调用 `SetCursorPos`、不发送鼠标事件（D9）。

所有 API 通过 `FocusBackend` 注入，Linux 单测用 FakeBackend 验证调用序列。
"""

from __future__ import annotations

import ctypes
import os

SW_SHOWNOACTIVATE = 4


class FocusBackend:
    """Win32 API 的最小封装（可替换为测试桩）。"""

    def get_foreground(self) -> int:
        raise NotImplementedError

    def show_no_activate(self, hwnd: int):
        raise NotImplementedError

    def activate(self, hwnd: int):
        raise NotImplementedError

    def restore(self, hwnd: int):
        raise NotImplementedError

    def is_window(self, hwnd: int) -> bool:
        return bool(hwnd)


class Win32FocusBackend(FocusBackend):
    """只在 Windows 构造时持有 user32；其他平台调用全部 no-op。"""

    def __init__(self):
        self._user32 = None
        if os.name == "nt":                          # pragma: no cover - Windows
            self._user32 = ctypes.windll.user32

    def get_foreground(self) -> int:
        if not self._user32:
            return 0
        return int(self._user32.GetForegroundWindow() or 0)

    def show_no_activate(self, hwnd: int):
        if not self._user32 or not hwnd:
            return
        self._user32.ShowWindow(int(hwnd), SW_SHOWNOACTIVATE)

    def activate(self, hwnd: int):
        if not self._user32 or not hwnd:
            return
        # 目标窗口可能属于其他线程：AttachThreadInput 后再抢前台，
        # 这样比单独 SetForegroundWindow 稳定（Windows 前台锁）。
        target_thread = self._user32.GetWindowThreadProcessId(int(hwnd), None)
        current_thread = ctypes.windll.kernel32.GetCurrentThreadId()
        attached = False
        if target_thread and target_thread != current_thread:
            attached = bool(self._user32.AttachThreadInput(
                current_thread, target_thread, True))
        try:
            self._user32.SetForegroundWindow(int(hwnd))
            self._user32.SetFocus(int(hwnd))
        finally:
            if attached:
                self._user32.AttachThreadInput(current_thread, target_thread, False)

    def restore(self, hwnd: int):
        if not self._user32 or not hwnd:
            return
        if not self._user32.IsWindow(int(hwnd)):
            return
        current = self.get_foreground()
        if current == int(hwnd):
            return
        self.activate(int(hwnd))

    def is_window(self, hwnd: int) -> bool:
        if not self._user32 or not hwnd:
            return False
        return bool(self._user32.IsWindow(int(hwnd)))


class FocusKeeper:
    """记录 / 还原前台窗口；不触碰光标与选区。"""

    def __init__(self, backend: FocusBackend | None = None):
        self.backend = backend or Win32FocusBackend()
        self.saved = 0

    def remember(self, own_hwnd: int = 0):
        """弹出前调用：记住当前前台（不能是自己）。"""
        current = self.backend.get_foreground()
        self.saved = 0 if current and own_hwnd and current == own_hwnd else current
        return self.saved

    def present(self, own_hwnd: int, activate: bool = True):
        """无激活显示；需要键盘输入时再短暂激活（真机 R-1 的可调点）。"""
        self.backend.show_no_activate(own_hwnd)
        if activate:
            self.backend.activate(own_hwnd)

    def restore(self):
        """收起/提交后把前台还给原窗口。"""
        saved, self.saved = self.saved, 0
        if saved and self.backend.is_window(saved):
            self.backend.restore(saved)
            return True
        return False

    def clear(self):
        self.saved = 0
