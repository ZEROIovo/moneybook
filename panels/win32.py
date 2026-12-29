"""panels/win32.py — 宿主用到的 Win32 原生能力（非 Windows 全部安全空操作）。

覆盖 ADR-013 §9.2 的四个硬约束：
  1. `attach_to_desktop()`：`SetParent` 到 `Progman` 下的 `WorkerW`，Win+D 后仍可见；
  2. `mark_no_activate()`：`WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW`，点击不抢前台、不进任务栏；
  3. `force_native_rect()`：挂 WorkerW 后 Qt 记录的 rect 与真实物理矩形会脱节，
     统一用 `SetWindowPos` 以**物理像素**校正（R-13-02）；
  4. `enable_dpi_awareness()`：构造 QApplication 之前设为 Per-Monitor V2，避免被系统缩放拉伸。

约束：本模块只在 Windows 生效；其他平台所有函数返回「未生效」，绝不抛异常，
这样 Linux 上 `python -m unittest discover -s tests` 可以照常跑（ADR-013 D19）。
"""

from __future__ import annotations

import logging
import sys
from typing import Optional

from . import geometry as geo

logger = logging.getLogger("moneybook.panels.win32")

IS_WINDOWS = sys.platform.startswith("win")

# —— 常量（避免依赖 pywin32）——
WM_MOUSEACTIVATE = 0x0021
MA_NOACTIVATE = 3
GWL_EXSTYLE = -20
WS_EX_NOACTIVATE = 0x08000000
WS_EX_TOOLWINDOW = 0x00000080
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020
SWP_NOOWNERZORDER = 0x0200
SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN = 76, 77
SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN = 78, 79


def enable_dpi_awareness() -> str:
    """Per-Monitor V2 → Per-Monitor → System，逐级降级；返回实际生效档位。"""
    if not IS_WINDOWS:
        return "none"
    try:                                            # Win10 1703+
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 == -4
        if _user32().SetProcessDpiAwarenessContext(-4):
            return "per-monitor-v2"
    except Exception:
        pass
    try:                                            # Win8.1+
        import ctypes

        if ctypes.windll.shcore.SetProcessDpiAwareness(2) == 0:
            return "per-monitor"
    except Exception:
        pass
    try:
        if _user32().SetProcessDPIAware():
            return "system"
    except Exception:
        pass
    return "none"


def _user32():
    import ctypes

    return ctypes.windll.user32


def hwnd_of(widget) -> Optional[int]:
    """QWidget → HWND；拿不到返回 None（非 Windows 也返回 None）。"""
    if not IS_WINDOWS or widget is None:
        return None
    try:
        value = int(widget.winId())
        return value or None
    except Exception:
        return None


def mark_no_activate(hwnd: Optional[int]) -> bool:
    """加 `WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW`：点击不激活、不进任务栏与 Alt+Tab。"""
    if not IS_WINDOWS or not hwnd:
        return False
    try:
        user32 = _user32()
        getter = getattr(user32, "GetWindowLongPtrW", None) or user32.GetWindowLongW
        setter = getattr(user32, "SetWindowLongPtrW", None) or user32.SetWindowLongW
        style = getter(hwnd, GWL_EXSTYLE) or 0
        setter(hwnd, GWL_EXSTYLE, style | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW)
        return True
    except Exception as exc:                        # pragma: no cover - 仅 Windows
        logger.warning("设置 WS_EX_NOACTIVATE 失败：%r", exc)
        return False


def find_workerw() -> Optional[int]:
    """定位桌面层 WorkerW。

    先给 Progman 发 0x052C 让它生出 WorkerW（Win10/11 的常见做法），
    再找挂着 `SHELLDLL_DefView` 的窗口的**下一个** WorkerW 兄弟；找不到就退回 Progman。
    """
    if not IS_WINDOWS:
        return None
    try:
        import ctypes

        user32 = _user32()
        progman = user32.FindWindowW("Progman", None)
        if progman:
            result = ctypes.c_ulong()
            user32.SendMessageTimeoutW(progman, 0x052C, 0, 0, 0, 1000,
                                       ctypes.byref(result))
        holder = []

        @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        def _enum(hwnd, _param):
            if user32.FindWindowExW(hwnd, None, "SHELLDLL_DefView", None):
                worker = user32.FindWindowExW(None, hwnd, "WorkerW", None)
                if worker:
                    holder.append(worker)
                    return False
            return True

        user32.EnumWindows(_enum, 0)
        if holder:
            return int(holder[0])
        return int(progman) if progman else None
    except Exception as exc:                        # pragma: no cover - 仅 Windows
        logger.warning("查找 WorkerW 失败：%r", exc)
        return None


def attach_to_desktop(hwnd: Optional[int]) -> bool:
    """把窗口挂成 WorkerW 的子窗口（贴桌面层，Win+D 后仍可见）。"""
    if not IS_WINDOWS or not hwnd:
        return False
    try:
        worker = find_workerw()
        if not worker:
            return False
        ok = bool(_user32().SetParent(hwnd, worker))
        if ok:
            logger.info("小部件已挂到 WorkerW(hwnd=%s)", worker)
        return ok
    except Exception as exc:                        # pragma: no cover - 仅 Windows
        logger.warning("挂载 WorkerW 失败：%r", exc)
        return False


def detach_from_desktop(hwnd: Optional[int]) -> None:
    if not IS_WINDOWS or not hwnd:
        return
    try:
        _user32().SetParent(hwnd, 0)
    except Exception as exc:                        # pragma: no cover - 仅 Windows
        logger.warning("解除 WorkerW 挂载失败：%r", exc)


def is_attached(hwnd: Optional[int]) -> bool:
    """当前是否仍挂在 WorkerW 下（Explorer 重启后父窗口会失效，需要重挂）。"""
    if not IS_WINDOWS:
        return True                                 # 非 Windows 视为「无需重挂」，避免空转
    if not hwnd:
        return False
    try:
        parent = _user32().GetParent(hwnd)
        worker = find_workerw()
        return bool(parent) and parent == worker
    except Exception:
        return False


def window_dpi(hwnd: Optional[int], fallback: int = 96) -> int:
    """窗口所在显示器的 DPI（Win10+）；拿不到返回 fallback。"""
    if not IS_WINDOWS or not hwnd:
        return fallback
    try:
        value = _user32().GetDpiForWindow(hwnd)
        return int(value) if value else fallback
    except Exception:
        return fallback


def force_native_rect(widget, rect: geo.Rect, dpr: float = 1.0) -> bool:
    """用物理像素矩形校正原生窗口，并把结果同步回 Qt 的逻辑坐标。

    挂 WorkerW 之后 Qt 的 `geometry()` 可能与真实矩形不一致（ADR-013 §9.2），
    因此所有移动 / 改尺寸 / 吸附都以这里为唯一出口：
      - Windows：`SetWindowPos` 写物理像素，再 `setGeometry` 写逻辑像素；
      - 其他平台：直接 `setGeometry`（单测用），返回 False 表示没走原生。
    """
    if widget is None:
        return False
    x, y, w, h = int(rect.x), int(rect.y), int(rect.w), int(rect.h)
    if not IS_WINDOWS:
        widget.setGeometry(x, y, w, h)
        return False
    hwnd = hwnd_of(widget)
    if not hwnd:
        widget.setGeometry(x, y, w, h)
        return False
    try:
        flags = SWP_NOZORDER | SWP_NOACTIVATE | SWP_NOOWNERZORDER | SWP_FRAMECHANGED
        _user32().SetWindowPos(hwnd, 0, x, y, w, h, flags)
        logical = geo.logical_rect(rect, dpr)
        widget.setGeometry(logical.x, logical.y, logical.w, logical.h)
        return True
    except Exception as exc:                        # pragma: no cover - 仅 Windows
        logger.warning("force_native_rect 失败：%r", exc)
        widget.setGeometry(x, y, w, h)
        return False


def virtual_screen_rect() -> Optional[geo.Rect]:
    """整个虚拟桌面矩形（多屏总包围盒）；非 Windows 返回 None，由 Qt 的屏列表兜底。"""
    if not IS_WINDOWS:
        return None
    try:
        user32 = _user32()
        metrics = user32.GetSystemMetrics
        return geo.Rect(metrics(SM_XVIRTUALSCREEN), metrics(SM_YVIRTUALSCREEN),
                        metrics(SM_CXVIRTUALSCREEN), metrics(SM_CYVIRTUALSCREEN))
    except Exception:
        return None


def message_id(message_ptr) -> int:
    """从 nativeEvent 的 MSG 指针里取 message 字段（只读前两个字段，最小依赖）。"""
    if not IS_WINDOWS or not message_ptr:
        return 0
    try:
        import ctypes

        class _MsgHead(ctypes.Structure):
            _fields_ = [("hwnd", ctypes.c_void_p), ("message", ctypes.c_uint)]

        return int(ctypes.cast(int(message_ptr),
                               ctypes.POINTER(_MsgHead)).contents.message)
    except Exception:
        return 0


def native_mouse_activate() -> Optional[tuple]:
    """供 QWidget.nativeEvent 使用：WM_MOUSEACTIVATE → MA_NOACTIVATE。

    返回值直接 `return True, MA_NOACTIVATE`；非 Windows 返回 None（不拦截）。
    """
    if not IS_WINDOWS:
        return None
    return (True, MA_NOACTIVATE)
