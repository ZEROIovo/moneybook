"""
panels/keyinject.py — 合成键盘输入的唯一入口（替代有缺陷的 winput 注入路径）

背景（ADR-013 §9.3 / R-13-03）：
  原型的 winput 把 `MOD_CONTROL(0x0002)` / `MOD_ALT(0x0001)` 当成虚拟键码
  写进 `INPUT.wVk`。这两个值恰好是 `VK_RBUTTON` / `VK_LBUTTON`，于是
  「按一下热键」变成了「在目标窗口点一下鼠标」，光标与选区被破坏（D9）。

本模块的硬约束：
  - 修饰键只映射到显式 VK（VK_LCONTROL / VK_LMENU / VK_LSHIFT / VK_LWIN）；
  - 文本一律走 `KEYEVENTF_UNICODE`（wVk=0），不经过键盘布局；
  - **任何路径都不构造鼠标事件**（`INPUT.type` 恒为 1=KEYBOARD）；
  - 不调用 `SetCursorPos` / `mouse_event` / `SendInput` 的 MOUSEEVENTF 分支。

`build_*` 函数是纯 Python（返回 dict 列表），Linux 单测可直接断言；
只有 `send_inputs()` 在 Windows 上真正调用 user32.SendInput，其他平台安全 no-op。
"""

from __future__ import annotations

import ctypes
import os
import sys

from panels.hotkey_core import HotkeySpec, modifier_vks

INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004


def _key(vk, flags):
    return {"type": INPUT_KEYBOARD, "wVk": int(vk), "wScan": 0,
            "dwFlags": int(flags), "time": 0, "dwExtraInfo": 0}


def build_unicode_inputs(text) -> list[dict]:
    """任意文本 → 键盘记录（Unicode 扫描码；不碰键盘布局，不产生鼠标事件）。"""
    records = []
    for ch in str(text or ""):
        code = ord(ch)
        # 代理对（emoji 等）拆成 UTF-16 单元，SendInput 要求逐单元投递
        if code > 0xFFFF:
            code -= 0x10000
            units = [0xD800 + (code >> 10), 0xDC00 + (code & 0x3FF)]
        else:
            units = [code]
        for unit in units:
            records.append(_key(0, KEYEVENTF_UNICODE))
            records[-1]["wScan"] = unit
            records.append(_key(0, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP))
            records[-1]["wScan"] = unit
    return records


def build_hotkey_inputs(spec: HotkeySpec) -> list[dict]:
    """把 HotkeySpec 合成为按键序列（显式 VK；修饰键绝不用 MOD_*）。"""
    mods = modifier_vks(spec)
    records = [_key(vk, 0) for vk in mods]
    records.append(_key(spec.vk, 0))
    records.append(_key(spec.vk, KEYEVENTF_KEYUP))
    records.extend(_key(vk, KEYEVENTF_KEYUP) for vk in reversed(mods))
    return records


def build_text_inputs(text) -> list[dict]:
    """对外统一入口：文本只走 Unicode 路径。"""
    return build_unicode_inputs(text)


def mouse_records(records) -> list[dict]:
    """回归辅助：返回被误当成鼠标事件的记录（应为空）。

    只看 INPUT.type；键盘的 KEYUP/UNICODE 标志与鼠标标志数值重叠，
    不能用 dwFlags 判断类型。
    """
    return [rec for rec in records or []
            if int(rec.get("type", INPUT_KEYBOARD)) != INPUT_KEYBOARD]


def illegal_vks(records) -> list[int]:
    """回归辅助：返回被误当虚拟键码的 MOD_* / 鼠标 VK（应为空）。"""
    from panels.hotkey_core import (MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN,
                                    MOUSE_VKS)
    forbidden = {MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN} | set(MOUSE_VKS)
    return [int(r.get("wVk", 0)) for r in records or []
            if int(r.get("wVk", 0)) in forbidden]


# ---------------------------------------------------------------
# Win32 SendInput（只在 Windows 真正执行；其他平台 no-op）
# ---------------------------------------------------------------

if os.name == "nt":                                  # pragma: no cover - Windows
    ULONG_PTR = ctypes.c_ulonglong if sys.maxsize > 2 ** 32 else ctypes.c_ulong

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", ctypes.c_ushort), ("wScan", ctypes.c_ushort),
                    ("dwFlags", ctypes.c_uint), ("time", ctypes.c_uint),
                    ("dwExtraInfo", ULONG_PTR)]

    class MOUSEINPUT(ctypes.Structure):              # 仅为对齐 INPUT 联合体而声明
        _fields_ = [("dx", ctypes.c_long), ("dy", ctypes.c_long),
                    ("mouseData", ctypes.c_uint), ("dwFlags", ctypes.c_uint),
                    ("time", ctypes.c_uint), ("dwExtraInfo", ULONG_PTR)]

    class HARDWAREINPUT(ctypes.Structure):
        _fields_ = [("uMsg", ctypes.c_uint), ("wParamL", ctypes.c_ushort),
                    ("wParamH", ctypes.c_ushort)]

    class _INPUTUNION(ctypes.Union):
        _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT), ("hi", HARDWAREINPUT)]

    class INPUT(ctypes.Structure):
        _anonymous_ = ("u",)
        _fields_ = [("type", ctypes.c_uint), ("u", _INPUTUNION)]


def send_inputs(records) -> int:
    """发送键盘记录；非 Windows 返回 0（安全 no-op，D19）。"""
    if os.name != "nt":
        return 0
    if not records:
        return 0
    import ctypes as _ct
    array = (INPUT * len(records))()
    for i, rec in enumerate(records):
        if int(rec.get("type", INPUT_KEYBOARD)) != INPUT_KEYBOARD:
            raise ValueError("拒绝发送非键盘事件")
        array[i].type = INPUT_KEYBOARD
        array[i].ki = KEYBDINPUT(wVk=int(rec.get("wVk", 0)),
                                 wScan=int(rec.get("wScan", 0)),
                                 dwFlags=int(rec.get("dwFlags", 0)),
                                 time=0, dwExtraInfo=0)
    sent = _ct.windll.user32.SendInput(len(records), array, _ct.sizeof(INPUT))
    return int(sent or 0)


def send_text(text) -> int:
    """打字：只走 Unicode 键盘事件，绝不产生鼠标点击。"""
    return send_inputs(build_unicode_inputs(text))
