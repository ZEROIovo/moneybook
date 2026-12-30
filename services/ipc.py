"""
services/ipc.py — 主程序 ↔ 原生宿主的行分隔 JSON 通道（无 Qt / 无数据库）

ADR-013 §3.3：
  - Windows 用命名管道（multiprocessing.connection AF_PIPE），其他平台用 AF_UNIX；
  - 一行一个 JSON；命令/事件都带 `type`，请求带 `req_id`，响应带 `reply_to`；
  - 主程序只接受白名单命令（由调用方判断），宿主不连数据库。

本模块只依赖标准库，宿主与主程序共用；**不 import db**。
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import threading
import time
import uuid
from multiprocessing.connection import Client, Listener

APP_ID = "MoneyBook"
AUTHKEY = b"moneybook-panels-v1"

# 宿主允许接收的命令（主程序侧发送前也按这张表校验）
HOST_COMMANDS = frozenset({
    "show", "hide", "toggle", "shutdown", "ping",
    "set_theme", "set_context", "set_hotkey", "test_hotkey",
    "set_hotkey_enabled", "entry_result",
    # 多窗口：悬浮文件中转小窗
    "shelf_show", "shelf_hide", "shelf_toggle", "shelf_config", "archive_result",
})
HOST_EVENTS = frozenset({
    "host_ready", "host_exiting", "hotkey_pressed", "hotkey_conflict",
    "hotkey_result", "hotkey_test", "quick_entry_submit", "quick_entry_dismissed",
    # 多窗口：拖入 / 几何 / 显隐
    "drop_received", "geometry_changed", "shelf_visibility",
    "pong", "log",
})


def _family():
    return "AF_PIPE" if os.name == "nt" else "AF_UNIX"


def pipe_address(data_dir) -> str:
    """按数据目录生成稳定的管道/套接字地址（同一数据目录只有一个宿主）。"""
    key = hashlib.sha1(
        os.path.normcase(os.path.realpath(str(data_dir))).encode("utf-8")
    ).hexdigest()[:12]
    if os.name == "nt":
        return r"\\.\pipe\%s.Panels.%s" % (APP_ID, key)
    return os.path.join(tempfile.gettempdir(), "moneybook-panels-%s.sock" % key)


def encode(message) -> bytes:
    return (json.dumps(message, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")


def decode(raw: bytes) -> dict:
    text = raw.decode("utf-8").strip()
    if not text:
        return {}
    data = json.loads(text)
    return data if isinstance(data, dict) else {}


class Peer:
    """一条连接；send/recv 都是单条 JSON（内部按行编码）。"""

    def __init__(self, conn):
        self.conn = conn

    def send(self, message: dict):
        self.conn.send_bytes(encode(message))

    def recv(self, timeout=None):
        """timeout 秒内没有消息返回 None。"""
        if timeout is not None and not self.conn.poll(timeout):
            return None
        return decode(self.conn.recv_bytes())

    def close(self):
        try:
            self.conn.close()
        except Exception:
            pass

    @property
    def closed(self):
        return bool(getattr(self.conn, "closed", False))


class IpcServer:
    """宿主侧监听；accept 由宿主主循环或后台线程调用。"""

    def __init__(self, address=None, data_dir=None, authkey=AUTHKEY):
        self.address = address or pipe_address(data_dir or os.getcwd())
        self.authkey = authkey
        if os.name != "nt" and os.path.exists(self.address):
            try:
                os.unlink(self.address)             # 清理上次异常退出的套接字
            except OSError:
                pass
        self._listener = Listener(self.address, family=_family(), authkey=authkey)

    def accept(self):
        return Peer(self._listener.accept())

    def close(self):
        try:
            self._listener.close()
        except Exception:
            pass
        if os.name != "nt":
            try:
                os.unlink(self.address)
            except OSError:
                pass


class IpcClient:
    """主程序侧：后台线程读事件；request() 同步等回复。"""

    def __init__(self, address, on_event=None, on_disconnect=None,
                 authkey=AUTHKEY):
        self.address = address
        self.authkey = authkey
        self.on_event = on_event
        self.on_disconnect = on_disconnect
        self._peer = None
        self._reader = None
        self._stop = threading.Event()
        self._pending = {}
        self._lock = threading.Lock()

    # ---- 连接 ----
    def connect(self, timeout=6.0, interval=0.1) -> bool:
        deadline = time.monotonic() + max(0.0, timeout)
        while time.monotonic() < deadline:
            try:
                conn = Client(self.address, family=_family(), authkey=self.authkey)
                self._peer = Peer(conn)
                break
            except (FileNotFoundError, ConnectionRefusedError, OSError):
                time.sleep(interval)
        if self._peer is None:
            return False
        self._reader = threading.Thread(
            target=self._read_loop, name="moneybook-ipc", daemon=True)
        self._reader.start()
        return True

    @property
    def connected(self):
        return self._peer is not None and not self._peer.closed

    def _read_loop(self):
        while not self._stop.is_set():
            try:
                msg = self._peer.recv(timeout=0.5) if self._peer else None
            except (EOFError, OSError, ValueError):
                break
            if msg is None:
                continue
            reply_to = msg.get("reply_to")
            if reply_to:
                with self._lock:
                    slot = self._pending.get(reply_to)
                if slot:
                    slot["data"] = msg
                    slot["event"].set()
                    continue
            if self.on_event:
                try:
                    self.on_event(msg)
                except Exception:
                    pass
        self.close()
        if self.on_disconnect:
            try:
                self.on_disconnect()
            except Exception:
                pass

    # ---- 发送 ----
    def send(self, message: dict) -> bool:
        if not self.connected:
            return False
        try:
            self._peer.send(message)
            return True
        except (OSError, EOFError):
            self.close()
            return False

    def request(self, command: str, timeout=2.0, **payload) -> dict:
        """发命令并等 `reply_to` 响应；超时返回 {ok:False,error:'宿主未响应'}。"""
        if command not in HOST_COMMANDS:
            return {"ok": False, "error": "不认识的命令：%s" % command}
        req_id = uuid.uuid4().hex
        slot = {"event": threading.Event(), "data": None}
        with self._lock:
            self._pending[req_id] = slot
        message = {"type": command, "req_id": req_id}
        message.update(payload)
        if not self.send(message):
            with self._lock:
                self._pending.pop(req_id, None)
            return {"ok": False, "error": "宿主未连接"}
        slot["event"].wait(max(0.0, timeout))
        with self._lock:
            self._pending.pop(req_id, None)
        if slot["data"] is None:
            return {"ok": False, "error": "宿主未响应"}
        return slot["data"]

    def close(self):
        self._stop.set()
        if self._peer:
            self._peer.close()
            self._peer = None
