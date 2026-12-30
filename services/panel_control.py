"""
services/panel_control.py — 主程序侧宿主生命周期与 IPC 客户端（M3 热键）

职责：
  - 拉起 / 关闭 `MoneyBookPanels.exe`（开发态为 `python panels/host.py`）；
  - 连接命名管道，转发宿主事件（hotkey_pressed / hotkey_conflict …）；
  - 下发解析上下文与改键命令；
  - 主程序发 `shutdown`，正常退出；异常残留由下次启动顶掉（同名管道）。

本模块只在主程序使用，可以 import db / settings；宿主**不会** import 它。
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading

import db
import settings
from services import ipc

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOST_SCRIPT = os.path.join(ROOT, "panels", "host.py")


def host_launch_command(data_dir=None, db_path=None, address=None, hotkey=None,
                        enable_hotkey=True):
    """返回 (argv, error)。打包态优先找同目录 / 相邻目录的 MoneyBookPanels.exe。

    enable_hotkey=False：只为小窗拉起宿主（不注册全局热键）。
    """
    data_dir = data_dir or db.DATA_DIR
    db_path = db_path or db.DB_PATH
    address = address or ipc.pipe_address(data_dir)
    args = ["--data-dir", data_dir, "--db", db_path, "--pipe", address]
    if enable_hotkey:
        args += ["--hotkey", str(hotkey or settings.quick_hotkey()), "--enable-hotkey"]

    override = os.environ.get("MONEYBOOK_PANELS_EXE")
    if override:
        if not os.path.isfile(override):
            return None, "找不到宿主程序：%s" % override
        return [override] + args, None

    if getattr(sys, "frozen", False):
        base = os.path.dirname(os.path.abspath(sys.executable))
        candidates = [
            os.path.join(base, "MoneyBookPanels.exe"),
            os.path.join(os.path.dirname(base), "MoneyBookPanels", "MoneyBookPanels.exe"),
        ]
        for path in candidates:
            if os.path.isfile(path):
                return [path] + args, None
        return None, "找不到 MoneyBookPanels.exe（请与主程序一起安装）"

    if not os.path.isfile(HOST_SCRIPT):
        return None, "找不到宿主入口：%s" % HOST_SCRIPT
    return [sys.executable, HOST_SCRIPT] + args, None


class PanelHostControl:
    """一个宿主进程 + 一条 IPC 连接；事件回调运行在 reader 线程。"""

    def __init__(self, on_event=None, on_status=None):
        self.on_event = on_event
        self.on_status = on_status
        self.client = None
        self.process = None
        self.address = None
        self._lock = threading.Lock()

    @property
    def running(self):
        return bool(self.process and self.process.poll() is None
                    and self.client and self.client.connected)

    def _status(self, kind, message="", **extra):
        data = {"type": kind, "message": message}
        data.update(extra)
        if self.on_status:
            try:
                self.on_status(data)
            except Exception:
                pass

    def start(self, hotkey=None, enable_hotkey=True) -> dict:
        """拉起宿主；已运行则只同步热键与上下文。"""
        with self._lock:
            return self._start_locked(hotkey, enable_hotkey)

    def _start_locked(self, hotkey=None, enable_hotkey=True) -> dict:
        if self.running:
            if hotkey and enable_hotkey:
                self.client.send({"type": "set_hotkey", "hotkey": hotkey})
            self.push_context()
            return {"ok": True, "reused": True}

        argv, error = host_launch_command(
            hotkey=hotkey or settings.quick_hotkey(), enable_hotkey=enable_hotkey)
        if error:
            self._status("host_unavailable", error)
            return {"ok": False, "error": error}

        flags = 0
        if os.name == "nt":
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            self.process = subprocess.Popen(argv, cwd=ROOT, creationflags=flags)
        except OSError as exc:
            self._status("host_unavailable", "宿主启动失败：%s" % exc)
            return {"ok": False, "error": "宿主启动失败：%s" % exc}

        self.address = argv[argv.index("--pipe") + 1] if "--pipe" in argv else None
        client = ipc.IpcClient(
            self.address,
            on_event=self._dispatch,
            on_disconnect=self._disconnected,
        )
        if not client.connect(timeout=6.0):
            self._status("host_unavailable", "宿主未在 6 秒内就绪")
            self._terminate()
            return {"ok": False, "error": "宿主未在 6 秒内就绪"}
        self.client = client
        self.push_context()
        return {"ok": True, "reused": False}

    def _dispatch(self, message):
        if self.on_event:
            try:
                self.on_event(message)
            except Exception:
                pass

    def _disconnected(self):
        self._status("host_disconnected", "宿主连接已断开")

    def push_context(self):
        if not (self.client and self.client.connected):
            return False
        from services import quick_entry_service           # 延迟导入，避免测试副作用
        try:
            context = quick_entry_service.build_context()
        except Exception:
            return False
        return self.client.send({"type": "set_context", "context": context})

    def push_shelf_config(self, rect=None, theme="dark"):
        """下发小窗配置（位置、主题、归档设置、库存物品清单）。"""
        if not (self.client and self.client.connected):
            return False
        from services import shelf_service                 # 延迟导入，避免测试副作用
        try:
            config = shelf_service.build_host_config(rect=rect, theme=theme)
        except Exception:
            return False
        return self.client.send({"type": "shelf_config", "config": config})

    def shelf_show(self) -> bool:
        return self.send({"type": "shelf_show"})

    def shelf_hide(self) -> bool:
        return self.send({"type": "shelf_hide"})

    def send(self, message: dict) -> bool:
        if not (self.client and self.client.connected):
            return False
        return self.client.send(message)

    def set_hotkey(self, hotkey, timeout=2.5):
        if not (self.client and self.client.connected):
            return {"ok": False, "error": "宿主未运行"}
        return self.client.request("set_hotkey", timeout=timeout, hotkey=hotkey)

    def test_hotkey(self, hotkey, timeout=2.5):
        if not (self.client and self.client.connected):
            return {"ok": False, "error": "宿主未运行"}
        return self.client.request("test_hotkey", timeout=timeout, hotkey=hotkey)

    def _terminate(self):
        if self.process and self.process.poll() is None:
            try:
                self.process.terminate()
                self.process.wait(timeout=2)
            except Exception:
                try:
                    self.process.kill()
                except Exception:
                    pass
        self.process = None

    def stop(self):
        with self._lock:
            self._stop_locked()

    def _stop_locked(self):
        if self.client:
            try:
                self.client.request("shutdown", timeout=1.0)
            except Exception:
                pass
            self.client.close()
            self.client = None
        self._terminate()
        self.address = None
