"""
panels/hotkey_core.py — 全局热键的纯逻辑（无 Qt / 无 Win32 / 无数据库）

对应 ADR-013 §9.3、§9.6.1 与 D8–D11：
  - 解析 Ctrl+Alt+M 这类键位，显式区分 MOD_* 与 VK；
  - 注册失败（第三方占用）→ 只上报冲突，不重试、不抢占、不结束他人进程；
  - 改键：先注销旧键 → 试注册新键 → 失败回滚旧键并提示「旧键仍生效」；
  - 「测试」用独立 slot 临时注册后立即注销，不影响当前生效键；
  - 锁屏 / RDP 恢复后**不重复注册**（ensure_registered 幂等）；
  - 300ms 去抖，长按不写多条（MOD_NOREPEAT 由 Win32 侧再加一层）。

Qt 胶水在 `panels/hotkey.py`，Win32 注入在 `panels/keyinject.py`。
"""

from __future__ import annotations

import time
from dataclasses import dataclass

# ---------------------------------------------------------------
# Win32 常量（只做键位语义，不在这里调用任何 API）
# ---------------------------------------------------------------

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

ERROR_HOTKEY_ALREADY_REGISTERED = 1409

# 修饰键 → 显式 VK。**绝不能**把 MOD_* 当成 VK 注入：
# MOD_ALT(1)=VK_LBUTTON、MOD_CONTROL(2)=VK_RBUTTON，会点鼠标（R-13-03）。
MODIFIER_VK = {
    "ctrl": 0xA2,       # VK_LCONTROL
    "alt": 0xA4,        # VK_LMENU
    "shift": 0xA0,      # VK_LSHIFT
    "win": 0x5B,        # VK_LWIN
}
MODIFIER_BITS = {
    "ctrl": MOD_CONTROL,
    "alt": MOD_ALT,
    "shift": MOD_SHIFT,
    "win": MOD_WIN,
}
_MODIFIER_ORDER = ("ctrl", "alt", "shift", "win")
_MODIFIER_LABEL = {"ctrl": "Ctrl", "alt": "Alt", "shift": "Shift", "win": "Win"}

_KEY_VK = {}
for _i in range(10):
    _KEY_VK[str(_i)] = 0x30 + _i
for _i in range(26):
    _ch = chr(ord("A") + _i)
    _KEY_VK[_ch] = ord(_ch)
for _i in range(1, 25):
    _KEY_VK["F%d" % _i] = 0x6F + _i
_KEY_VK.update({
    "SPACE": 0x20,
    "TAB": 0x09,
    "ENTER": 0x0D,
    "ESC": 0x1B,
    "BACKSPACE": 0x08,
    "DELETE": 0x2E,
    "INSERT": 0x2D,
    "HOME": 0x24,
    "END": 0x23,
    "PAGEUP": 0x21,
    "PAGEDOWN": 0x22,
    "UP": 0x26,
    "DOWN": 0x28,
    "LEFT": 0x25,
    "RIGHT": 0x27,
})
_VK_KEY = {v: k for k, v in _KEY_VK.items()}

# 「换键」候选（ADR-013 §9.6.1）；避开 Ctrl+Alt+方向键、Ctrl+Shift+字母
CANDIDATE_HOTKEYS = ("Ctrl+Alt+M", "Ctrl+Alt+N", "Ctrl+Shift+Space", "Ctrl+Alt+F9")
DEFAULT_HOTKEY = CANDIDATE_HOTKEYS[0]

# 鼠标虚拟键码：回归用例要保证注入时绝不出现（R-13-03）
MOUSE_VKS = frozenset({0x01, 0x02, 0x04, 0x05, 0x06})   # L/R/M/X1/X2


class HotkeyError(ValueError):
    """键位字符串非法。"""


class HotkeyConflict(RuntimeError):
    """系统拒绝注册（通常是被第三方占用）。"""

    def __init__(self, code=ERROR_HOTKEY_ALREADY_REGISTERED, message=""):
        self.code = int(code)
        self.message = message or "热键已被其他程序占用"
        super().__init__(self.message)


class HotkeyUnsupported(RuntimeError):
    """当前平台没有可用的热键后端（非 Windows / Qt 缺失）。"""


@dataclass(frozen=True)
class HotkeySpec:
    mods: int
    vk: int
    text: str

    @property
    def mods_with_norepeat(self) -> int:
        return self.mods | MOD_NOREPEAT


def parse_hotkey(text) -> HotkeySpec:
    """'Ctrl+Alt+M' → HotkeySpec；格式非法抛 HotkeyError（文案可直接展示）。"""
    raw = str(text or "").strip()
    if not raw:
        raise HotkeyError("请选择热键")
    parts = [p.strip() for p in raw.replace("＋", "+").split("+") if p.strip()]
    if len(parts) < 2:
        raise HotkeyError("热键至少需要一个修饰键，例如 Ctrl+Alt+M")
    mods = 0
    found = []
    key_name = None
    for part in parts:
        low = part.lower()
        alias = {"control": "ctrl", "ctl": "ctrl", "meta": "win",
                 "super": "win", "option": "alt"}.get(low, low)
        if alias in MODIFIER_BITS:
            if alias in found:
                raise HotkeyError("修饰键重复：%s" % _MODIFIER_LABEL[alias])
            found.append(alias)
            mods |= MODIFIER_BITS[alias]
        elif key_name is not None:
            raise HotkeyError("只能包含一个主键：%s" % raw)
        else:
            key_name = part.upper()
    if not found:
        raise HotkeyError("热键至少需要一个修饰键，例如 Ctrl+Alt+M")
    if not key_name or key_name not in _KEY_VK:
        raise HotkeyError("不支持这个主键：%s" % (key_name or "空"))
    text_out = "+".join([_MODIFIER_LABEL[m] for m in _MODIFIER_ORDER if m in found]
                        + [_label_for_vk(_KEY_VK[key_name])])
    return HotkeySpec(mods=mods, vk=_KEY_VK[key_name], text=text_out)


def _label_for_vk(vk: int) -> str:
    name = _VK_KEY.get(vk, "?")
    return {"SPACE": "Space", "ENTER": "Enter", "ESC": "Esc",
            "TAB": "Tab", "UP": "Up", "DOWN": "Down",
            "LEFT": "Left", "RIGHT": "Right",
            "PAGEUP": "PageUp", "PAGEDOWN": "PageDown",
            "BACKSPACE": "Backspace", "DELETE": "Delete",
            "INSERT": "Insert", "HOME": "Home", "END": "End"}.get(name, name)


def modifier_vks(spec: HotkeySpec) -> list[int]:
    """修饰位 → 显式 VK 列表（供 SendInput 使用；绝不返回 MOD_*）。"""
    return [MODIFIER_VK[name] for name in _MODIFIER_ORDER
            if spec.mods & MODIFIER_BITS[name]]


# ---------------------------------------------------------------
# 注册 / 冲突 / 回滚 / 会话恢复
# ---------------------------------------------------------------

class HotkeyBackend:
    """后端接口：Qt/Win32 实现放 panels/hotkey.py；测试用 FakeBackend。"""

    def register(self, spec: HotkeySpec, slot: str = "main"):
        raise NotImplementedError

    def unregister(self, spec: HotkeySpec, slot: str = "main"):
        raise NotImplementedError


def _ok(spec, **extra):
    out = {"ok": True, "hotkey": spec.text if spec else None,
           "conflict": False, "rolled_back": False}
    out.update(extra)
    return out


def _conflict(err: HotkeyConflict, **extra):
    out = {"ok": False, "conflict": True, "code": err.code,
           "error": err.message, "rolled_back": False}
    out.update(extra)
    return out


class HotkeyManager:
    """一个应用内热键槽位的状态机（当前只用于「快速记账」）。"""

    def __init__(self, backend: HotkeyBackend, spec: HotkeySpec | None = None,
                 debounce_ms=300, clock=None):
        self.backend = backend
        self.current = spec
        self.registered = False
        self.suspended = False
        self.conflict = None
        self.debounce = max(0, int(debounce_ms)) / 1000.0
        self._clock = clock or time.monotonic
        self._last_press = None

    # ---- 注册 ----
    def start(self) -> dict:
        """首次注册；失败只记录冲突，不重试。已注册时幂等返回。"""
        if not self.current:
            return {"ok": False, "conflict": False, "error": "未配置热键"}
        if self.registered:
            return _ok(self.current, already=True)
        try:
            self.backend.register(self.current)
        except HotkeyConflict as exc:
            self.registered = False
            self.conflict = _conflict(exc)
            return dict(self.conflict)
        except HotkeyUnsupported as exc:
            self.registered = False
            return {"ok": False, "conflict": False, "error": str(exc)}
        self.registered = True
        self.conflict = None
        return _ok(self.current)

    def change(self, spec: HotkeySpec | str) -> dict:
        """改键：注销旧键 → 试注册新键 → 失败回滚旧键。

        新键被占用时**不抢占、不重试**，只把旧键恢复回来（D10）。
        """
        new_spec = spec if isinstance(spec, HotkeySpec) else parse_hotkey(spec)
        old = self.current
        if old and self.registered and new_spec == old:
            return _ok(old, unchanged=True)

        if old and self.registered:
            try:
                self.backend.unregister(old)
            except Exception:
                pass
            self.registered = False

        try:
            self.backend.register(new_spec)
        except HotkeyConflict as exc:
            rolled_back = False
            if old:
                try:
                    self.backend.register(old)
                    rolled_back = True
                except (HotkeyConflict, HotkeyUnsupported):
                    rolled_back = False
            self.current = old if rolled_back else None
            self.registered = rolled_back
            self.conflict = _conflict(
                exc,
                rolled_back=rolled_back,
                hotkey=old.text if rolled_back else None,
                error=("新热键被占用，旧键仍生效：%s" % old.text) if rolled_back
                else "新热键被占用，旧键也未能恢复，请重新选择",
            )
            return dict(self.conflict)
        except HotkeyUnsupported as exc:
            self.current = old
            self.registered = False
            return {"ok": False, "conflict": False, "error": str(exc)}
        self.current = new_spec
        self.registered = True
        self.conflict = None
        return _ok(new_spec, unchanged=False)

    # ---- 测试 ----
    def test(self, spec: HotkeySpec | str) -> dict:
        """设置页「测试」：临时注册后立即注销，不落库、不影响当前生效键。"""
        test_spec = spec if isinstance(spec, HotkeySpec) else parse_hotkey(spec)
        if self.current and self.registered and test_spec == self.current:
            return _ok(test_spec, temporary=False)
        try:
            self.backend.register(test_spec, slot="probe")
        except HotkeyConflict as exc:
            return _conflict(exc, temporary=True)
        except HotkeyUnsupported as exc:
            return {"ok": False, "conflict": False, "temporary": True,
                    "error": str(exc)}
        try:
            self.backend.unregister(test_spec, slot="probe")
        except Exception:
            pass
        return _ok(test_spec, temporary=True)

    # ---- 会话恢复 ----
    def on_session_lock(self) -> dict:
        """锁屏：注册由系统保留，这里只标记挂起，不注销、不重注册。"""
        self.suspended = True
        return {"registered": self.registered, "changed": False}

    def on_session_unlock(self) -> dict:
        """解锁 / RDP 恢复：已注册时**不重复注册**（ADR-013 §9.3）。"""
        self.suspended = False
        return self.ensure_registered()

    def ensure_registered(self, retry_conflict=False) -> dict:
        """幂等注册：已注册直接返回，不会再次调用 RegisterHotKey。

        启动时已冲突的键，锁屏/RDP 恢复时默认**不重试**（避免二次失败与抢占）；
        只有用户显式重新开启（retry_conflict=True）才再试一次。
        """
        if self.registered:
            return {"ok": True, "registered": True, "changed": False,
                    "hotkey": self.current.text if self.current else None}
        if not self.current:
            return {"ok": False, "registered": False, "changed": False,
                    "error": "未配置热键"}
        if self.conflict and not retry_conflict:
            out = dict(self.conflict)
            out.update({"registered": False, "changed": False})
            return out
        res = self.start()
        res["changed"] = bool(res.get("ok"))
        return res

    # ---- 按键去抖 ----
    def allow_press(self) -> bool:
        now = self._clock()
        if self._last_press is not None and now - self._last_press < self.debounce:
            return False
        self._last_press = now
        return True
