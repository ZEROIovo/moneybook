"""
services/clipboard_guard.py — 复制后「条件清空」剪贴板

需求：需求文档 v1.3 §12.5；安全设计：ADR-013 D-4 §5.3–§5.5。

规则（三态判定，清空前必须有内容证据）：
  SAME       自定义 token 匹配，或 token 丢失但文本指纹一致 → 清空
  DIFFERENT  文本指纹不同 / 剪贴板为空 / 只有图片等非文本   → 不清（避免误删）
  UNKNOWN    打不开剪贴板读不到内容                          → 默认不清，只提示；
             置 secret_clip_clear_on_unknown=1 才盲清（需求 P-2 旧语义）

落盘的只有 {token, expires_at}，绝不写密码或可离线爆破的指纹；
运行期比对用的文本指纹只在内存。

本模块不依赖 Flet，计时用 threading.Timer，到点即判定；应用退出用
atexit 兜底，休眠/恢复由主程序轮询（见 services/secrets_session.py）。
"""

import atexit
import hashlib
import json
import logging
import secrets as _secrets
import threading
import time
from typing import NamedTuple, Optional

import settings
import winclip

logger = logging.getLogger("moneybook.clipboard")

# 三态判定结果
SAME = "same"
DIFFERENT = "different"
UNKNOWN = "unknown"

# copy() 返回值
COPY_OK = "ok"
COPY_FAILED = "failed"

# check_and_clear() 结果
OUTCOME_CLEARED = "cleared"     # 已清空
OUTCOME_KEPT = "kept"           # 判定为别人的内容，不动
OUTCOME_UNKNOWN = "unknown"     # 读不到且策略为「不清」
OUTCOME_FAILED = "failed"       # 该清但重试后仍失败
OUTCOME_IDLE = "idle"           # 没有待清的复制
OUTCOME_ARMED = "armed"         # 启动兜底：未过期，重新挂计时

# 事件（供页面 toast）
EVENT_COPIED = "copied"
EVENT_CLEARED = "cleared"
EVENT_KEPT = "kept"
EVENT_UNKNOWN = "unknown"
EVENT_FAILED = "failed"
EVENT_COPY_FAILED = "copy_failed"

GUARD_SETTING = "secret_clip_guard"


class ClearResult(NamedTuple):
    outcome: str
    verdict: Optional[str] = None


def digest_of(text: str) -> str:
    """文本指纹（仅内存比对，不落盘）。"""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _daemon_timer(interval, fn):
    timer = threading.Timer(interval, fn)
    timer.daemon = True
    return timer


class ClipboardGuard:
    """一次复制的守卫：写 token → 计时 → 判定 → 清或不清。"""

    def __init__(self, backend=None, settings_module=None, clock=None,
                 timer_factory=None, sleep=None, log=None):
        self._backend = backend if backend is not None else winclip
        self._settings = settings_module or settings
        self._clock = clock or time.time
        self._timer_factory = timer_factory or _daemon_timer
        self._sleep = sleep or time.sleep
        self._log = log or logger
        self._lock = threading.RLock()
        self._guard = None          # {token, digest, written_at, clear_at}
        self._timer = None
        self._listeners = []

    # -----------------------------------------------------------
    # 事件与只读状态
    # -----------------------------------------------------------

    def add_listener(self, callback):
        if callback not in self._listeners:
            self._listeners.append(callback)

    def remove_listener(self, callback):
        if callback in self._listeners:
            self._listeners.remove(callback)

    def _emit(self, event, **payload):
        for callback in list(self._listeners):
            try:
                callback(event, payload)
            except Exception:                 # UI 回调异常不能影响清除
                self._log.exception("剪贴板事件回调异常：%s", event)

    def supported(self) -> bool:
        """当前平台能否带 token 读写（只有 Windows）。"""
        try:
            return bool(self._backend.available())
        except Exception:
            return False

    @property
    def pending(self) -> bool:
        return self._guard is not None

    def remaining(self) -> float:
        """距自动清空的秒数；没有计时返回 0。"""
        with self._lock:
            if not self._guard or not self._guard.get("clear_at"):
                return 0.0
            return max(0.0, self._guard["clear_at"] - self._clock())

    # -----------------------------------------------------------
    # 设置读取
    # -----------------------------------------------------------

    def clear_sec(self) -> int:
        try:
            return int(self._settings.secret_clip_clear_sec())
        except Exception:
            return 30

    def only_if_same(self) -> bool:
        try:
            return bool(self._settings.get_bool(
                "secret_clip_clear_only_if_same", True))
        except Exception:
            return True

    def clear_on_unknown(self) -> bool:
        try:
            return bool(self._settings.get_bool(
                "secret_clip_clear_on_unknown", False))
        except Exception:
            return False

    # -----------------------------------------------------------
    # 写入
    # -----------------------------------------------------------

    def copy(self, text: str) -> str:
        """写剪贴板并开始计时；失败不启动计时、也不动旧 guarding。"""
        if not text:
            self._emit(EVENT_COPY_FAILED, reason="empty")
            return COPY_FAILED
        if not self.supported():
            return COPY_FAILED
        token = _secrets.token_hex(16)
        try:
            ok = self._backend.write(text, token)
        except Exception:
            self._log.exception("写剪贴板异常")
            ok = False
        if not ok:
            self._log.warning("剪贴板写入失败：可能被其他程序占用")
            self._emit(EVENT_COPY_FAILED, reason="occupied")
            return COPY_FAILED

        ttl = self.clear_sec()
        with self._lock:
            self._cancel_timer()
            now = self._clock()
            self._guard = {
                "token": token,
                "digest": digest_of(text),
                "written_at": now,
                "clear_at": (now + ttl) if ttl > 0 else None,
            }
            self._persist()
            if ttl > 0:
                self._arm(ttl)
        self._emit(EVENT_COPIED, ttl=ttl)
        return COPY_OK

    # -----------------------------------------------------------
    # 判定
    # -----------------------------------------------------------

    def verdict(self, reading) -> str:
        """把一次读取映射成 SAME / DIFFERENT / UNKNOWN（纯函数，便于单测）。"""
        guard = self._guard
        if not guard:
            return DIFFERENT
        if not getattr(reading, "ok", False):
            return UNKNOWN
        token = getattr(reading, "token", None)
        if token and token == guard.get("token"):
            return SAME
        if getattr(reading, "has_text", False):
            # token 被其他程序重建掉了 → 退化为文本指纹（弱证据）
            if not self.only_if_same():
                return SAME
            digest = guard.get("digest")
            text = getattr(reading, "text", None)
            if digest and text is not None and digest_of(text) == digest:
                return SAME
            return DIFFERENT
        # 空剪贴板 / 只有图片、文件、HTML 等：用户换了内容类型，清空会毁数据
        return DIFFERENT

    # -----------------------------------------------------------
    # 清除
    # -----------------------------------------------------------

    def check_and_clear(self, reason="timer", retries=3, retry_delay=1.0):
        """执行一次判定 + 清除。

        retries 同时用于「读」与「清」：定时到点 3×1s；锁定 / 退出路径
        传 1，保证立即响应（ADR-013 §5.4.3 / §5.5）。
        """
        with self._lock:
            if not self._guard:
                return ClearResult(OUTCOME_IDLE)
            self._cancel_timer()
            attempts = max(1, int(retries))
            reading, verdict = self._judge(attempts, retry_delay)

            if verdict == DIFFERENT:
                self._finish()
                self._log.info("剪贴板已是其他内容（%s），不做清除", reason)
                self._emit(EVENT_KEPT)
                return ClearResult(OUTCOME_KEPT, verdict)

            if verdict == UNKNOWN and not self.clear_on_unknown():
                self._log.info("剪贴板读取失败（%s），按默认策略不清", reason)
                self._emit(EVENT_UNKNOWN)
                return ClearResult(OUTCOME_UNKNOWN, verdict)

            for i in range(attempts):
                try:
                    ok = bool(self._backend.clear())
                except Exception:
                    ok = False
                if ok:
                    self._finish()
                    self._log.info("剪贴板已清除（%s，判定 %s）", reason, verdict)
                    self._emit(EVENT_CLEARED)
                    return ClearResult(OUTCOME_CLEARED, verdict)
                if i < attempts - 1:
                    self._sleep(retry_delay)

            self._log.warning("剪贴板清除失败（%s）：%d 次均被占用",
                              reason, attempts)
            self._emit(EVENT_FAILED)
            return ClearResult(OUTCOME_FAILED, verdict)

    def _judge(self, attempts, retry_delay):
        """读取 + 判定；UNKNOWN 时按 1 秒间隔重读。"""
        reading = None
        verdict = UNKNOWN
        for i in range(attempts):
            try:
                reading = self._backend.read()
            except Exception:
                reading = winclip.Reading(False)
            verdict = self.verdict(reading)
            if verdict != UNKNOWN:
                break
            if i < attempts - 1:
                self._sleep(retry_delay)
        return reading, verdict

    def flush_on_exit(self):
        """正常退出：同步判定一次 + 最多 1 次重试后删除兜底行。"""
        try:
            return self.check_and_clear(reason="exit", retries=1)
        except Exception:
            self._log.exception("退出时清理剪贴板异常")
            return ClearResult(OUTCOME_FAILED)

    # -----------------------------------------------------------
    # 启动兜底（强杀 / 断电后）
    # -----------------------------------------------------------

    def recover_on_start(self):
        """读 setting 兜底行：只认 token，不猜内容（ADR-013 §5.5）。"""
        try:
            raw = (self._settings.get(GUARD_SETTING, "") or "").strip()
        except Exception:
            self._log.exception("读取剪贴板兜底行失败")
            return OUTCOME_IDLE
        if not raw:
            return OUTCOME_IDLE
        # 先摘掉兜底行：无论后面成败都不再引用旧 token
        self._settings.set_(GUARD_SETTING, "")
        try:
            row = json.loads(raw)
            token = str(row["token"])
            expires_at = float(row["expires_at"])
        except (ValueError, TypeError, KeyError):
            self._log.warning("剪贴板兜底行损坏，已丢弃")
            return OUTCOME_IDLE

        with self._lock:
            self._guard = {
                "token": token,
                "digest": None,           # 重启后没有指纹，只认 token
                "written_at": None,
                "clear_at": expires_at,
            }
            remain = expires_at - self._clock()
            if remain <= 0:
                return self.check_and_clear(
                    reason="restart", retries=1).outcome
            self._persist()
            self._arm(remain)
            return OUTCOME_ARMED

    # -----------------------------------------------------------
    # 内部：计时与落盘
    # -----------------------------------------------------------

    def _arm(self, interval):
        self._cancel_timer()
        timer = self._timer_factory(max(0.1, float(interval)),
                                    self._on_timer)
        try:
            timer.daemon = True
        except Exception:
            pass
        timer.start()
        self._timer = timer

    def _on_timer(self):
        try:
            self.check_and_clear(reason="timer")
        except Exception:
            self._log.exception("剪贴板定时清除异常")

    def _cancel_timer(self):
        timer, self._timer = self._timer, None
        if timer is not None:
            try:
                timer.cancel()
            except Exception:
                pass

    def _finish(self):
        """一次守卫结束：取消计时、清内存 guard、删兜底行。"""
        self._cancel_timer()
        self._guard = None
        self._persist()

    def _persist(self):
        """只落 {token, expires_at}，不落指纹、不落密码。"""
        try:
            if not self._guard:
                self._settings.set_(GUARD_SETTING, "")
                return
            payload = {
                "token": self._guard["token"],
                "expires_at": self._guard.get("clear_at")
                or self._guard["written_at"],
            }
            self._settings.set_(GUARD_SETTING,
                                json.dumps(payload, ensure_ascii=False))
        except Exception:
            self._log.exception("写剪贴板兜底行失败")


# ---------------------------------------------------------------
# 应用级单例
# ---------------------------------------------------------------

_GUARD = None
_GUARD_LOCK = threading.Lock()


def get_guard() -> ClipboardGuard:
    """全局唯一守卫；首次创建时注册 atexit 兜底。"""
    global _GUARD
    with _GUARD_LOCK:
        if _GUARD is None:
            _GUARD = ClipboardGuard()
            atexit.register(_flush_at_exit)
        return _GUARD


def _flush_at_exit():
    guard = _GUARD
    if guard is not None and guard.pending:
        guard.flush_on_exit()


def reset_for_tests(guard=None):
    """测试用：替换/清空单例（不注册 atexit）。"""
    global _GUARD
    with _GUARD_LOCK:
        _GUARD = guard
