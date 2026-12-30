"""
services/secrets_session.py — 密码本应用级会话与自动锁

需求：需求文档 v1.3 §12.5；设计：ADR-013 D-4 §5.1（原 `AUTO_LOCK_SEC` 是
页面闭包里的死代码，切页就丢，自动锁与「锁定时清剪贴板」都无处挂）。

职责划分：
  SecretsSession   单例：持有解锁状态与主密码（bytearray，仅在内存）、
                   最后一次活动时间；unlock / touch / idle / lock。
  AutoLockMonitor  主程序 2 秒轮询调用 tick()，四类判据任一成立就锁：
                   锁屏、休眠/挂起恢复（单调时钟跳变）、系统级空闲、页面级空闲。

锁定动作顺序（不可换，ADR-013 §5.1）：
  1. 锁定前钩子：立即判定并清剪贴板（pages/main 注册）
  2. 逐字节清零主密码
  3. 通知监听者清空页面控件、回到锁定视图
"""

import logging
import time

import settings
import winapi

logger = logging.getLogger("moneybook.secrets")

DEFAULT_AUTO_LOCK_SEC = 300
# 相邻两次轮询的单调时钟跳变超过这个值，判定为休眠 / 挂起 / 改表
RESUME_JUMP_SEC = 60.0


class SecretsSession:
    """应用级密码本会话（全程序唯一）。"""

    def __init__(self, clock=None):
        self._clock = clock or time.time
        self._pwd = None                 # bytearray，仅内存
        self._unlocked = False
        self._last_active = 0.0
        self._lock_listeners = []
        self._pre_lock_hooks = []
        self.lock_reason = None

    # ---- 状态 ----

    @property
    def unlocked(self) -> bool:
        return self._unlocked

    @property
    def password(self):
        """当前主密码（str）；锁定时返回 None。"""
        if not self._unlocked or not self._pwd:
            return None
        return self._pwd.decode("utf-8", "ignore")

    def idle(self, now=None) -> float:
        """距最后一次活动（页面点击/输入）的秒数；未解锁返回 0。"""
        if not self._unlocked:
            return 0.0
        now = self._clock() if now is None else now
        return max(0.0, now - self._last_active)

    # ---- 解锁 / 活动 / 锁定 ----

    def unlock(self, master_password):
        if master_password is None or master_password == "":
            raise ValueError("主密码不能为空")
        self.wipe()
        self._pwd = bytearray(str(master_password).encode("utf-8"))
        self._unlocked = True
        self._last_active = self._clock()
        self.lock_reason = None
        logger.info("密码本已解锁")

    def touch(self):
        """记录一次用户活动（点击 / 按键 / 滚动都调）。"""
        if self._unlocked:
            self._last_active = self._clock()

    def lock(self, reason="manual") -> bool:
        """锁定；返回本次是否真的从「已解锁」变为「已锁定」。"""
        if not self._unlocked:
            return False
        # 1) 先清剪贴板（钩子里做，顺序不能换）
        for hook in list(self._pre_lock_hooks):
            try:
                hook(reason)
            except Exception:
                logger.exception("锁定前钩子异常：%s", reason)
        # 2) 清零主密码
        self.wipe()
        self._unlocked = False
        self.lock_reason = reason
        logger.info("密码本已锁定（%s）", reason)
        # 3) 通知页面回到锁定视图
        for callback in list(self._lock_listeners):
            try:
                callback(reason)
            except Exception:
                logger.exception("锁定回调异常：%s", reason)
        return True

    def wipe(self):
        """逐字节清零主密码（best effort：Python 字符串副本无法控制）。"""
        pwd, self._pwd = self._pwd, None
        if pwd is not None:
            for i in range(len(pwd)):
                pwd[i] = 0
            try:
                pwd.clear()
            except Exception:
                pass
        self._unlocked = False

    # ---- 监听者 ----

    def add_lock_listener(self, callback):
        if callback not in self._lock_listeners:
            self._lock_listeners.append(callback)

    def remove_lock_listener(self, callback):
        if callback in self._lock_listeners:
            self._lock_listeners.remove(callback)

    def add_pre_lock_hook(self, hook):
        """锁定前钩子（用于「先清剪贴板」）。"""
        if hook not in self._pre_lock_hooks:
            self._pre_lock_hooks.append(hook)


class AutoLockMonitor:
    """自动锁判据（主程序 2 秒一轮，见 main.py）。"""

    def __init__(self, sess=None, clock=None, system_idle=None,
                 session_locked=None, threshold=None,
                 jump_sec=RESUME_JUMP_SEC, wall_clock=None):
        self.session = sess if sess is not None else session()
        self._clock = clock or time.monotonic
        self._wall_clock = wall_clock or time.time
        self._system_idle = system_idle or winapi.system_idle_seconds
        self._session_locked = session_locked or winapi.session_locked
        self._threshold = threshold
        self.jump_sec = jump_sec
        self._last_tick = None
        self._last_wall = None

    def threshold(self) -> int:
        if self._threshold is not None:
            return self._threshold
        try:
            return settings.secret_auto_lock_sec()
        except Exception:
            return DEFAULT_AUTO_LOCK_SEC

    @staticmethod
    def _safe(fn):
        try:
            return fn()
        except Exception:
            return None

    def tick(self):
        """跑一轮判据；触发锁定返回原因，否则返回 None。"""
        now = self._clock()
        wall = self._wall_clock()
        prev, self._last_tick = self._last_tick, now
        prev_wall, self._last_wall = self._last_wall, wall
        if not self.session.unlocked:
            return None

        if self._safe(self._session_locked) is True:
            return self._lock("locked")
        # 休眠 / 挂起 / 改表：单调时钟或墙上时钟任一跳变超过阈值都算
        if prev is not None and (now - prev) > self.jump_sec:
            return self._lock("resume")
        if prev_wall is not None and (wall - prev_wall) > self.jump_sec:
            return self._lock("resume")

        limit = self.threshold()
        system_idle = self._safe(self._system_idle)
        if system_idle is not None and system_idle >= limit:
            return self._lock("system_idle")
        if self.session.idle() >= limit:
            return self._lock("idle")
        return None

    def _lock(self, reason):
        self.session.lock(reason)
        return reason


# ---------------------------------------------------------------
# 应用级单例
# ---------------------------------------------------------------

_SESSION = SecretsSession()


def session() -> SecretsSession:
    return _SESSION


def reset_for_tests(sess=None):
    """测试用：替换会话单例。"""
    global _SESSION
    _SESSION = sess if sess is not None else SecretsSession()
