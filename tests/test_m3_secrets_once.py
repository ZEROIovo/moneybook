"""
tests/test_m3_secrets_once.py — M3「密码本一次性查看」验收用例（stdlib unittest，无需 GUI）

覆盖（需求文档 v1.3 §12.5 / ADR-013 D-4 §5.4–§5.7）：
  - 三态判定：SAME（token / 文本指纹）、DIFFERENT（换内容 / 非文本）、UNKNOWN（读不到）
  - UNKNOWN 默认「不清 + 提示」，置 secret_clip_clear_on_unknown=1 才盲清
  - 清除重试 3 次仍失败 → 保留 guard 供重试，并提示手动清空
  - 复制失败不启动计时；连续复制以最后一次为准并重置计时
  - clear_sec=0 不挂计时，但锁定 / 退出仍会清
  - 落盘只写 {token, expires_at}，不写指纹 / 密码
  - 启动兜底：过期且 token 匹配才清，不匹配只删兜底行；未过期重新挂计时
  - 应用级会话：解锁 / 活动 / 锁定顺序（先清剪贴板再清零密钥）、监听者通知
  - 自动锁判据：页面闲置、系统闲置、锁屏、休眠恢复时钟跳变
  - 设置项默认值与非法值回退（查看 5/10/30、清空 0/15/30/60/120、自动锁 30–3600）
  - 页面模块可导入、遮罩常量与 NAV 契约不变
"""

import json
import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import db  # noqa: E402
import settings  # noqa: E402
import winapi  # noqa: E402
import winclip  # noqa: E402
from services import clipboard_guard as cg  # noqa: E402
from services import secrets_session as ss  # noqa: E402


class Sandbox:
    """把 db 的三个路径全局量指向临时目录，测试之间互不影响。"""

    def __enter__(self):
        self.dir = tempfile.mkdtemp(prefix="moneybook-m3-")
        self.old = (db.DATA_DIR, db.DB_PATH, db.ATTACHMENTS_DIR)
        db.DATA_DIR = self.dir
        db.DB_PATH = os.path.join(self.dir, "moneybook.db")
        db.ATTACHMENTS_DIR = os.path.join(self.dir, "attachments")
        return self

    def __exit__(self, *exc):
        db.DATA_DIR, db.DB_PATH, db.ATTACHMENTS_DIR = self.old
        shutil.rmtree(self.dir, ignore_errors=True)


class FakeClock:
    def __init__(self, value=1000.0):
        self.value = value

    def __call__(self):
        return self.value

    def advance(self, delta):
        self.value += delta


class FakeTimer:
    def __init__(self, interval, fn):
        self.interval = interval
        self.fn = fn
        self.cancelled = False
        self.started = False

    def start(self):
        self.started = True

    def cancel(self):
        self.cancelled = True

    def fire(self):
        if not self.cancelled:
            self.fn()


class TimerFactory:
    def __init__(self):
        self.timers = []

    def __call__(self, interval, fn):
        timer = FakeTimer(interval, fn)
        self.timers.append(timer)
        return timer

    @property
    def last(self):
        return self.timers[-1] if self.timers else None


class FakeClipboard:
    """模拟 winclip 的三种结果，不碰真实剪贴板。"""

    def __init__(self):
        self.text = None
        self.token = None
        self.supported = True
        self.write_ok = True
        self.read_ok = True
        self.clear_results = []
        self.default_clear = True
        self.write_calls = 0
        self.read_calls = 0
        self.clear_calls = 0

    def available(self):
        return self.supported

    def write(self, text, token):
        self.write_calls += 1
        if not self.write_ok:
            return False
        self.text, self.token = text, token
        return True

    def read(self):
        self.read_calls += 1
        if not self.read_ok:
            return winclip.Reading(False)
        return winclip.Reading(True, self.token, self.text is not None,
                               self.text)

    def clear(self):
        self.clear_calls += 1
        ok = self.clear_results.pop(0) if self.clear_results else \
            self.default_clear
        if ok:
            self.text, self.token = None, None
        return ok


class GuardTestBase(unittest.TestCase):
    def setUp(self):
        self._sandbox = Sandbox().__enter__()
        db.init_db()
        self.backend = FakeClipboard()
        self.clock = FakeClock()
        self.timers = TimerFactory()
        self.events = []
        self.guard = cg.ClipboardGuard(
            backend=self.backend,
            clock=self.clock,
            timer_factory=self.timers,
            sleep=lambda _s: None,
        )
        self.guard.add_listener(lambda name, data: self.events.append(name))

    def tearDown(self):
        self._sandbox.__exit__(None, None, None)

    def stored(self):
        return db.get_setting(cg.GUARD_SETTING)


# ---------------------------------------------------------------
# 三态判定
# ---------------------------------------------------------------

class VerdictTests(GuardTestBase):

    def test_same_by_token(self):
        self.assertEqual(self.guard.copy("s3cret"), cg.COPY_OK)
        self.assertEqual(self.guard.verdict(self.backend.read()), cg.SAME)

    def test_same_by_digest_when_token_lost(self):
        self.guard.copy("s3cret")
        self.backend.token = None            # 别的程序重建了剪贴板
        self.assertEqual(self.guard.verdict(self.backend.read()), cg.SAME)
        result = self.guard.check_and_clear(retries=1)
        self.assertEqual(result.outcome, cg.OUTCOME_CLEARED)
        self.assertEqual(result.verdict, cg.SAME)

    def test_different_when_text_changed(self):
        self.guard.copy("s3cret")
        self.backend.text, self.backend.token = "我自己复制的内容", None
        self.assertEqual(self.guard.verdict(self.backend.read()), cg.DIFFERENT)
        result = self.guard.check_and_clear(retries=1)
        self.assertEqual(result.outcome, cg.OUTCOME_KEPT)
        self.assertEqual(self.backend.text, "我自己复制的内容")
        self.assertEqual(self.backend.clear_calls, 0)
        self.assertIn(cg.EVENT_KEPT, self.events)

    def test_different_when_non_text_content(self):
        self.guard.copy("s3cret")
        # 用户复制了一张图片：token 随 EmptyClipboard 一起消失，且没有文本
        self.backend.text = None
        self.backend.token = None
        self.assertEqual(self.guard.verdict(self.backend.read()), cg.DIFFERENT)
        self.guard.check_and_clear(retries=1)
        self.assertEqual(self.backend.clear_calls, 0)

    def test_unknown_when_clipboard_busy(self):
        self.guard.copy("s3cret")
        self.backend.read_ok = False
        self.assertEqual(self.guard.verdict(self.backend.read()), cg.UNKNOWN)

    def test_legacy_mode_without_content_check_clears(self):
        """secret_clip_clear_only_if_same=0：只看「有没有文本」，属高风险旧语义。"""
        settings.set_("secret_clip_clear_only_if_same", "0")
        self.guard.copy("s3cret")
        self.backend.text, self.backend.token = "别人的内容", None
        self.assertEqual(self.guard.verdict(self.backend.read()), cg.SAME)


# ---------------------------------------------------------------
# UNKNOWN 策略与重试
# ---------------------------------------------------------------

class UnknownAndRetryTests(GuardTestBase):
    def test_unknown_default_keeps_clipboard_and_warns(self):
        self.guard.copy("s3cret")
        self.backend.read_ok = False
        result = self.guard.check_and_clear(retries=3)
        self.assertEqual(result.outcome, cg.OUTCOME_UNKNOWN)
        self.assertEqual(self.backend.clear_calls, 0)
        self.assertIn(cg.EVENT_UNKNOWN, self.events)
        # guard 保留，供「重试」按钮再清一次
        self.assertTrue(self.guard.pending)
        self.assertEqual(self.backend.read_calls, 3)  # 3 次重读均失败

    def test_unknown_blind_clear_when_setting_enabled(self):
        settings.set_("secret_clip_clear_on_unknown", "1")
        self.guard.copy("s3cret")
        self.backend.read_ok = False
        result = self.guard.check_and_clear(retries=1)
        self.assertEqual(result.outcome, cg.OUTCOME_CLEARED)
        self.assertEqual(self.backend.clear_calls, 1)

    def test_clear_retries_three_times(self):
        self.guard.copy("s3cret")
        self.backend.clear_results = [False, False, True]
        result = self.guard.check_and_clear(retries=3)
        self.assertEqual(result.outcome, cg.OUTCOME_CLEARED)
        self.assertEqual(self.backend.clear_calls, 3)

    def test_clear_failure_keeps_guard_for_retry(self):
        self.guard.copy("s3cret")
        self.backend.default_clear = False
        result = self.guard.check_and_clear(retries=3)
        self.assertEqual(result.outcome, cg.OUTCOME_FAILED)
        self.assertEqual(self.backend.clear_calls, 3)
        self.assertIn(cg.EVENT_FAILED, self.events)
        self.assertTrue(self.guard.pending)


# ---------------------------------------------------------------
# 复制、计时与落盘
# ---------------------------------------------------------------

class CopyAndTimerTests(GuardTestBase):

    def test_copy_starts_timer_with_configured_ttl(self):
        self.assertEqual(self.guard.copy("s3cret"), cg.COPY_OK)
        self.assertEqual(len(self.timers.timers), 1)
        self.assertAlmostEqual(self.timers.last.interval, 30)
        self.assertAlmostEqual(self.guard.remaining(), 30)
        self.assertEqual(self.events[-1], cg.EVENT_COPIED)

    def test_timer_fire_clears_same_content(self):
        self.guard.copy("s3cret")
        self.timers.last.fire()
        self.assertIsNone(self.backend.text)
        self.assertFalse(self.guard.pending)
        self.assertEqual(self.stored(), "")
        self.assertIn(cg.EVENT_CLEARED, self.events)

    def test_copy_failure_does_not_start_timer(self):
        self.backend.write_ok = False
        self.assertEqual(self.guard.copy("s3cret"), cg.COPY_FAILED)
        self.assertEqual(self.timers.timers, [])
        self.assertFalse(self.guard.pending)
        self.assertIn(cg.EVENT_COPY_FAILED, self.events)

    def test_unsupported_platform_does_not_pretend(self):
        self.backend.supported = False
        self.assertEqual(self.guard.copy("s3cret"), cg.COPY_FAILED)
        self.assertEqual(self.timers.timers, [])

    def test_consecutive_copy_resets_timer(self):
        self.guard.copy("first")
        first_timer = self.timers.last
        self.clock.advance(5)
        self.guard.copy("second")
        self.assertTrue(first_timer.cancelled)
        self.assertEqual(len(self.timers.timers), 2)
        self.assertAlmostEqual(self.guard.remaining(), 30)
        self.timers.last.fire()
        self.assertIsNone(self.backend.text)

    def test_zero_ttl_arms_no_timer_but_lock_still_clears(self):
        settings.set_("secret_clip_clear_sec", "0")
        self.guard.copy("s3cret")
        self.assertEqual(self.timers.timers, [])
        self.assertEqual(self.guard.remaining(), 0)
        result = self.guard.check_and_clear(reason="lock", retries=1)
        self.assertEqual(result.outcome, cg.OUTCOME_CLEARED)
        self.assertIsNone(self.backend.text)

    def test_persisted_row_has_no_fingerprint(self):
        self.guard.copy("s3cret")
        raw = self.stored()
        row = json.loads(raw)
        self.assertEqual(set(row), {"token", "expires_at"})
        self.assertNotIn("s3cret", raw)
        self.assertNotIn("digest", raw)
        self.assertNotIn(self.guard._guard["digest"], raw)

    def test_exit_flush_clears(self):
        self.guard.copy("s3cret")
        result = self.guard.flush_on_exit()
        self.assertEqual(result.outcome, cg.OUTCOME_CLEARED)
        self.assertIsNone(self.backend.text)
        self.assertEqual(self.stored(), "")

    def test_no_guard_is_noop(self):
        self.assertEqual(self.guard.check_and_clear().outcome, cg.OUTCOME_IDLE)


# ---------------------------------------------------------------
# 启动兜底（强杀 / 断电）
# ---------------------------------------------------------------

class RecoverTests(GuardTestBase):

    def _row(self, token, expires_at):
        db.set_setting(cg.GUARD_SETTING, json.dumps(
            {"token": token, "expires_at": expires_at}))

    def test_expired_and_token_matched_clears(self):
        self._row("t0k3n", self.clock.value - 5)
        self.backend.text, self.backend.token = "残留密码", "t0k3n"
        self.assertEqual(self.guard.recover_on_start(), cg.OUTCOME_CLEARED)
        self.assertIsNone(self.backend.text)
        self.assertEqual(self.stored(), "")

    def test_expired_but_token_mismatch_only_drops_row(self):
        self._row("t0k3n", self.clock.value - 5)
        self.backend.text, self.backend.token = "别人的内容", "other"
        self.assertEqual(self.guard.recover_on_start(), cg.OUTCOME_KEPT)
        self.assertEqual(self.backend.text, "别人的内容")
        self.assertEqual(self.stored(), "")

    def test_not_expired_rearms_remaining(self):
        self._row("t0k3n", self.clock.value + 12)
        self.backend.text, self.backend.token = "残留密码", "t0k3n"
        self.assertEqual(self.guard.recover_on_start(), cg.OUTCOME_ARMED)
        self.assertTrue(self.guard.pending)
        self.assertAlmostEqual(self.timers.last.interval, 12)
        self.assertIn("t0k3n", self.stored())

    def test_corrupted_row_is_dropped(self):
        db.set_setting(cg.GUARD_SETTING, "not-json")
        self.assertEqual(self.guard.recover_on_start(), cg.OUTCOME_IDLE)
        self.assertEqual(self.stored(), "")


# ---------------------------------------------------------------
# 应用级会话与自动锁
# ---------------------------------------------------------------

class SessionTests(unittest.TestCase):

    def test_unlock_touch_idle_and_password(self):
        clock = FakeClock()
        sess = ss.SecretsSession(clock=clock)
        self.assertFalse(sess.unlocked)
        self.assertEqual(sess.idle(), 0)
        sess.unlock("pw-1")
        self.assertTrue(sess.unlocked)
        self.assertEqual(sess.password, "pw-1")
        clock.advance(100)
        self.assertAlmostEqual(sess.idle(), 100)
        sess.touch()
        self.assertAlmostEqual(sess.idle(), 0)

    def test_lock_wipes_and_notifies(self):
        clock = FakeClock()
        sess = ss.SecretsSession(clock=clock)
        order = []
        sess.add_pre_lock_hook(lambda reason: order.append(("pre", reason)))
        sess.add_lock_listener(lambda reason: order.append(("post", reason)))
        sess.unlock("pw-1")
        self.assertTrue(sess.lock("idle"))
        self.assertFalse(sess.unlocked)
        self.assertIsNone(sess.password)
        self.assertEqual(sess.lock_reason, "idle")
        self.assertEqual(order, [("pre", "idle"), ("post", "idle")])
        self.assertFalse(sess.lock("idle"))          # 已锁，不重复通知
        self.assertEqual(len(order), 2)

    def test_pre_lock_hook_sees_unlocked_session(self):
        """顺序契约：先清剪贴板（此时密钥还在），再清零密钥。"""
        sess = ss.SecretsSession(clock=FakeClock())
        seen = {}
        sess.add_pre_lock_hook(
            lambda reason: seen.update(
                unlocked=sess.unlocked, password=sess.password))
        sess.unlock("pw-1")
        sess.lock("manual")
        self.assertEqual(seen, {"unlocked": True, "password": "pw-1"})

    def test_empty_password_rejected(self):
        sess = ss.SecretsSession(clock=FakeClock())
        with self.assertRaises(ValueError):
            sess.unlock("")


class AutoLockMonitorTests(unittest.TestCase):

    def _monitor(self, clock=None, system_idle=None, locked=None,
                 threshold=300):
        self.sess = ss.SecretsSession(clock=FakeClock())
        self.sess.unlock("pw-1")
        self.mono = clock or FakeClock(0.0)
        return ss.AutoLockMonitor(
            sess=self.sess, clock=self.mono,
            system_idle=lambda: system_idle,
            session_locked=lambda: locked,
            threshold=threshold)

    def test_activity_does_not_lock(self):
        monitor = self._monitor(system_idle=5, locked=False)
        self.assertIsNone(monitor.tick())
        self.assertTrue(self.sess.unlocked)

    def test_page_idle_locks(self):
        monitor = self._monitor(system_idle=None, locked=False)
        self.sess._clock.advance(300)
        self.assertEqual(monitor.tick(), "idle")
        self.assertFalse(self.sess.unlocked)

    def test_system_idle_locks(self):
        monitor = self._monitor(system_idle=301, locked=False)
        self.assertEqual(monitor.tick(), "system_idle")
        self.assertFalse(self.sess.unlocked)

    def test_lock_screen_locks(self):
        monitor = self._monitor(system_idle=0, locked=True)
        self.assertEqual(monitor.tick(), "locked")
        self.assertFalse(self.sess.unlocked)

    def test_resume_clock_jump_locks(self):
        monitor = self._monitor(system_idle=None, locked=None)
        monitor.tick()
        self.mono.advance(61)
        self.assertEqual(monitor.tick(), "resume")
        self.assertFalse(self.sess.unlocked)

    def test_wall_clock_jump_locks_when_monotonic_paused(self):
        """休眠时单调时钟可能不走，墙上时钟跳变也要能判定为恢复。"""
        wall = FakeClock(1000.0)
        self.sess = ss.SecretsSession(clock=FakeClock())
        self.sess.unlock("pw-1")
        monitor = ss.AutoLockMonitor(
            sess=self.sess, clock=FakeClock(0.0),
            system_idle=lambda: None, session_locked=lambda: None,
            threshold=300, wall_clock=wall)
        monitor.tick()
        wall.advance(120)                  # 机器睡了两分钟
        self.assertEqual(monitor.tick(), "resume")
        self.assertFalse(self.sess.unlocked)

    def test_no_tick_when_locked(self):
        monitor = self._monitor(system_idle=None, locked=True)
        monitor.session.lock("manual")
        self.assertIsNone(monitor.tick())


# ---------------------------------------------------------------
# 锁定联动：先清剪贴板，再清零密钥
# ---------------------------------------------------------------

class LockIntegrationTests(GuardTestBase):

    def test_lock_clears_clipboard_and_cancels_timer(self):
        sess = ss.SecretsSession(clock=FakeClock())
        sess.add_pre_lock_hook(
            lambda reason: self.guard.check_and_clear(
                reason="lock", retries=1))
        notified = []
        sess.add_lock_listener(notified.append)
        sess.unlock("pw-1")
        self.guard.copy("s3cret")
        timer = self.timers.last

        self.assertTrue(sess.lock("manual"))
        self.assertIsNone(self.backend.text)
        self.assertFalse(self.guard.pending)
        self.assertTrue(timer.cancelled)
        self.assertEqual(notified, ["manual"])
        self.assertIsNone(sess.password)


# ---------------------------------------------------------------
# 设置项
# ---------------------------------------------------------------

class SecretSettingsTests(unittest.TestCase):

    def setUp(self):
        self._sandbox = Sandbox().__enter__()
        db.init_db()

    def tearDown(self):
        self._sandbox.__exit__(None, None, None)

    def test_defaults(self):
        self.assertEqual(settings.secret_reveal_sec(), 10)
        self.assertEqual(settings.secret_clip_clear_sec(), 30)
        self.assertEqual(settings.secret_auto_lock_sec(), 300)
        self.assertTrue(settings.secret_mask_default())
        self.assertTrue(settings.get_bool("secret_clip_clear_only_if_same"))
        self.assertTrue(settings.get_bool("secret_clip_warn_history"))
        self.assertFalse(settings.get_bool("secret_clip_clear_on_unknown"))

    def test_invalid_values_fall_back(self):
        settings.set_("secret_reveal_sec", "7")
        settings.set_("secret_clip_clear_sec", "7")
        self.assertEqual(settings.secret_reveal_sec(), 10)
        self.assertEqual(settings.secret_clip_clear_sec(), 30)

    def test_valid_options_kept(self):
        settings.set_("secret_reveal_sec", "30")
        settings.set_("secret_clip_clear_sec", "120")
        self.assertEqual(settings.secret_reveal_sec(), 30)
        self.assertEqual(settings.secret_clip_clear_sec(), 120)
        settings.set_("secret_clip_clear_sec", "0")
        self.assertEqual(settings.secret_clip_clear_sec(), 0)

    def test_auto_lock_clamped(self):
        settings.set_("secret_auto_lock_sec", "5")
        self.assertEqual(settings.secret_auto_lock_sec(), 30)
        settings.set_("secret_auto_lock_sec", "99999")
        self.assertEqual(settings.secret_auto_lock_sec(), 3600)
        settings.set_("secret_auto_lock_sec", "abc")
        self.assertEqual(settings.secret_auto_lock_sec(), 300)


# ---------------------------------------------------------------
# 非 Windows 安全空操作（C14）
# ---------------------------------------------------------------

class PlatformFallbackTests(unittest.TestCase):

    @unittest.skipIf(winclip.IS_WINDOWS, "仅验证非 Windows 开发机行为")
    def test_clipboard_is_safe_noop_off_windows(self):
        self.assertFalse(winclip.available())
        self.assertFalse(winclip.write("text", "token"))
        self.assertFalse(winclip.clear())
        self.assertFalse(winclip.read().ok)
        self.assertIsNone(winapi.system_idle_seconds())
        self.assertIsNone(winapi.session_locked())


# ---------------------------------------------------------------
# 页面模块 / 契约
# ---------------------------------------------------------------

class PageModuleTests(unittest.TestCase):

    def test_page_imports_and_mask_constant(self):
        from pages import secrets as page_mod
        self.assertEqual(page_mod.MASK, "••••••")
        self.assertTrue(hasattr(page_mod, "build"))
        self.assertTrue(hasattr(page_mod, "on_show"))
        self.assertIn("idle", page_mod.LOCK_REASON_TEXT)

    def test_touch_is_safe_when_locked(self):
        from pages import secrets as page_mod
        ss.reset_for_tests()
        try:
            page_mod.touch(object())       # 未解锁：不应抛异常
        finally:
            ss.reset_for_tests()


if __name__ == "__main__":
    unittest.main()
