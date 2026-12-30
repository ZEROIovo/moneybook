"""
panels/host.py — MoneyBook 原生宿主入口（PySide6，一进程多窗，零数据库依赖）

ADR-013 §3.3 / §9.1：
  - 不 import db、不打开 SQLite；几何、分类、账户全部由主程序推送；
  - 一进程多窗：快速记账输入条 + 悬浮文件中转小窗（file_shelf）共用一条 IPC；
  - 主 → 宿主：show / hide / toggle / set_context / set_theme / set_hotkey /
    test_hotkey / set_hotkey_enabled / entry_result / shelf_show / shelf_hide /
    shelf_toggle / shelf_config / archive_result / ping / shutdown
  - 宿主 → 主：host_ready / hotkey_pressed / hotkey_conflict / hotkey_result /
    hotkey_test / quick_entry_submit / quick_entry_dismissed / drop_received /
    geometry_changed / shelf_visibility / host_exiting
  - 启动参数 --data-dir 与 --db 必须自洽，否则拒绝启动（防两个库）。

启动（开发态）：
    python panels/host.py --data-dir . --db ./moneybook.db --hotkey Ctrl+Alt+M --enable-hotkey

打包态入口：MoneyBookPanels.exe（MoneyBook.spec 的 PANELS_SCRIPT 指向本文件）。
"""

from __future__ import annotations

import argparse
import os
import sys
import threading
import time

# 允许 `python panels/host.py` 直接运行（把仓库根加入 sys.path）
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtWidgets import QApplication

from panels.file_shelf import FileShelfWindow
from panels.host_args import validate as validate_host_args
from panels.hotkey import (HOTKEY_ID_MAIN, MessageWindow, NullHotkeyBackend,
                           Win32HotkeyBackend)
from panels.hotkey_core import (DEFAULT_HOTKEY, HotkeyError, HotkeyManager,
                                parse_hotkey)
from panels.quick_entry_window import QuickEntryWindow
from services import ipc


def validate_args(args):
    """返回错误文案或 None。宿主与主程序必须指向同一个数据目录/库。"""
    return validate_host_args(args.data_dir, args.db, args.hotkey)


class Host(QObject):
    message_received = Signal(object)

    def __init__(self, app: QApplication, args):
        super().__init__()
        self.app = app
        self.args = args
        self.peer = None
        self._peer_lock = threading.Lock()
        self._stop = threading.Event()
        self._locked = False
        self._ready_sent = False

        self.server = ipc.IpcServer(args.pipe or None, data_dir=args.data_dir)
        self.window = QuickEntryWindow(mode=args.theme)
        self.window.submitted.connect(self._on_submit)
        self.window.dismissed.connect(
            lambda: self._send({"type": "quick_entry_dismissed"}))

        # 第二个窗口：悬浮文件中转小窗（拖入 + 磁吸）；同样零 DB 依赖
        self.shelf = FileShelfWindow(mode=args.theme)
        self.shelf.drop_received.connect(self._on_drop)
        self.shelf.geometry_changed.connect(self._on_shelf_geometry)
        self.shelf.visibility_changed.connect(self._on_shelf_visibility)

        # 热键最后注册：唯一可能失败的能力，失败不影响输入条本身
        self.msg_window = MessageWindow()
        self.msg_window.hotkey_pressed.connect(self._on_hotkey)
        self.msg_window.session_changed.connect(self._on_session)
        if os.name == "nt":
            self.backend = Win32HotkeyBackend(self.msg_window)
        else:
            self.backend = NullHotkeyBackend()
        self.manager = HotkeyManager(self.backend, parse_hotkey(args.hotkey))
        self.hotkey_status = {"ok": False, "conflict": False, "error": "未启用"}
        if args.enable_hotkey:
            self.hotkey_status = self.manager.start()
            if hasattr(self.backend, "watch_session"):
                self.backend.watch_session()

        self.message_received.connect(self._dispatch)
        self._accept_thread = threading.Thread(
            target=self._accept_loop, name="moneybook-panels-ipc", daemon=True)
        self._accept_thread.start()
        self.app.aboutToQuit.connect(self._cleanup)

    # -----------------------------------------------------------
    # IPC
    # -----------------------------------------------------------
    def _accept_loop(self):
        try:
            peer = self.server.accept()
        except Exception:
            return
        with self._peer_lock:
            self.peer = peer
        self.message_received.emit({"type": "_peer_connected"})
        while not self._stop.is_set():
            try:
                msg = peer.recv(timeout=0.5)
            except (EOFError, OSError, ValueError):
                break
            if msg:
                self.message_received.emit(msg)
        with self._peer_lock:
            self.peer = None
        self._ready_sent = False
        peer.close()

    def _send(self, message: dict) -> bool:
        with self._peer_lock:
            peer = self.peer
        if not peer:
            return False
        try:
            peer.send(message)
            return True
        except (OSError, EOFError):
            return False

    def _reply(self, req_id, **payload):
        data = {"reply_to": req_id}
        data.update(payload)
        self._send(data)

    def _dispatch(self, msg):
        if not isinstance(msg, dict):
            return
        typ = msg.get("type")
        if typ == "_peer_connected":
            self._announce_ready()
            return
        if typ == "ping":
            self._reply(msg.get("req_id"), type="pong", ts=time.time())
            return
        if typ == "set_context":
            self.window.set_context(msg.get("context") or {})
            return
        if typ == "set_theme":
            mode = msg.get("mode") or "dark"
            self.window.set_theme(mode)
            self.shelf.set_theme(mode)
            return
        if typ == "show":
            self.window.show_at_cursor()
            return
        if typ == "hide":
            self.window.dismiss()
            return
        if typ == "toggle":
            if self.window.isVisible():
                self.window.dismiss()
            else:
                self.window.show_at_cursor()
            return
        if typ == "set_hotkey":
            self._set_hotkey(msg)
            return
        if typ == "test_hotkey":
            self._test_hotkey(msg)
            return
        if typ == "set_hotkey_enabled":
            self._set_hotkey_enabled(msg)
            return
        if typ == "entry_result":
            if not msg.get("ok"):
                self.window.show_error(msg.get("error") or "没记上，请重试",
                                       text=msg.get("text") or self.window.draft)
            return
        if typ == "shelf_show":
            self.shelf.show_shelf()
            return
        if typ == "shelf_hide":
            self.shelf.hide_shelf()
            return
        if typ == "shelf_toggle":
            self.shelf.toggle()
            return
        if typ == "shelf_config":
            self.shelf.apply_config(msg.get("config") or {})
            return
        if typ == "archive_result":
            self.shelf.on_archive_result(msg)
            return
        if typ == "shutdown":
            self._reply(msg.get("req_id"), type="host_exiting", ok=True)
            QTimer.singleShot(30, self.app.quit)
            return

    def _announce_ready(self):
        if self._ready_sent:
            return
        self._ready_sent = True
        self._send({
            "type": "host_ready",
            "capabilities": {
                "quick_entry": True,
                "file_shelf": True,
                "hotkey": bool(self.hotkey_status.get("ok")),
            },
            "hotkey": self.manager.current.text if self.manager.current else None,
            "hotkey_conflict": bool(self.hotkey_status.get("conflict")),
            "hotkey_error": self.hotkey_status.get("error"),
        })
        # 冲突详情随 host_ready 一起上报，避免主程序弹两次提示。

    # -----------------------------------------------------------
    # 热键事件
    # -----------------------------------------------------------
    def _on_hotkey(self, hotkey_id):
        if hotkey_id != HOTKEY_ID_MAIN:
            return
        if self._locked:
            return                      # 锁屏期间不弹（§9.6.2）
        if not self.manager.allow_press():
            return                      # 长按 / 连按去抖（D11）
        self.window.show_at_cursor()

    def _on_session(self, event_code):
        # WTS: 1 console connect / 2 console disconnect / 3 remote connect /
        #      4 remote disconnect / 5 logon / 7 lock / 8 unlock / 9 remote control
        if event_code in (2, 4, 7):     # 断开或锁屏：不弹输入条
            self._locked = True
            self.manager.on_session_lock()
        elif event_code in (1, 3, 8):   # 恢复：已注册则不重复注册
            self._locked = False
            result = self.manager.on_session_unlock()
            if not result.get("ok") and result.get("conflict"):
                self._send({"type": "hotkey_conflict",
                            "error": result.get("error"),
                            "hotkey": self.manager.current.text if self.manager.current else None})

    def _set_hotkey(self, msg):
        req_id = msg.get("req_id")
        try:
            result = self.manager.change(msg.get("hotkey"))
        except (HotkeyError, ValueError) as exc:
            self._reply(req_id, type="hotkey_result", ok=False, error=str(exc))
            return
        self.hotkey_status = result
        self._reply(req_id, type="hotkey_result", **result)
        if result.get("conflict"):
            self._send({"type": "hotkey_conflict",
                        "error": result.get("error"),
                        "hotkey": result.get("hotkey")})

    def _test_hotkey(self, msg):
        req_id = msg.get("req_id")
        try:
            result = self.manager.test(msg.get("hotkey"))
        except (HotkeyError, ValueError) as exc:
            self._reply(req_id, type="hotkey_test", ok=False, error=str(exc))
            return
        self._reply(req_id, type="hotkey_test", **result)

    def _set_hotkey_enabled(self, msg):
        enabled = bool(msg.get("enabled"))
        if enabled:
            result = self.manager.ensure_registered(retry_conflict=True)
        else:
            if self.manager.registered:
                try:
                    self.backend.unregister(self.manager.current)
                except Exception:
                    pass
            self.manager.registered = False
            result = {"ok": True, "registered": False, "changed": True}
        self._reply(msg.get("req_id"), type="hotkey_result", **result)

    # -----------------------------------------------------------
    # 小窗事件（拖入 / 几何 / 显隐）
    # -----------------------------------------------------------
    def _on_drop(self, payload):
        data = {"type": "drop_received", "ts": time.time()}
        data.update(payload or {})
        self._send(data)

    def _on_shelf_geometry(self, payload):
        data = {"type": "geometry_changed", "window": "file_shelf"}
        data.update(payload or {})
        self._send(data)

    def _on_shelf_visibility(self, visible):
        self._send({"type": "shelf_visibility", "visible": bool(visible)})

    # -----------------------------------------------------------
    # 提交
    # -----------------------------------------------------------
    def _on_submit(self, payload):
        """输入条提交：text + 可选的 chip 手动选择（category / account）。"""
        data = {"type": "quick_entry_submit", "ts": time.time()}
        if isinstance(payload, dict):
            data.update(payload)
        else:
            data["text"] = str(payload or "")
        self._send(data)

    # -----------------------------------------------------------
    # 退出
    # -----------------------------------------------------------
    def _cleanup(self):
        self._stop.set()
        try:
            self.shelf.hide()
        except Exception:
            pass
        try:
            if self.manager.registered and self.manager.current:
                self.backend.unregister(self.manager.current)
        except Exception:
            pass
        if hasattr(self.backend, "unwatch_session"):
            try:
                self.backend.unwatch_session()
            except Exception:
                pass
        self.server.close()


def main(argv=None):
    parser = argparse.ArgumentParser(prog="MoneyBookPanels", add_help=True)
    parser.add_argument("--data-dir", required=True)
    parser.add_argument("--db", required=True)
    parser.add_argument("--pipe", default=None)
    parser.add_argument("--hotkey", default=DEFAULT_HOTKEY)
    parser.add_argument("--enable-hotkey", action="store_true")
    parser.add_argument("--theme", default="dark", choices=("dark", "light"))
    args = parser.parse_args(argv)

    error = validate_args(args)
    if error:
        print("[MoneyBookPanels] %s" % error, file=sys.stderr)
        return 2

    app = QApplication(sys.argv[:1])
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName("MoneyBookPanels")
    host = Host(app, args)                      # noqa: F841  （保持引用到退出）
    code = app.exec()
    host._cleanup()
    return code


if __name__ == "__main__":
    sys.exit(main())
