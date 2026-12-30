"""
tests/test_m3_hotkey.py — M3 全局热键快速记账验收用例（stdlib unittest，无需 GUI）

覆盖 ADR-013 §9.3 / D8–D11：
  - 自然语言解析：「午饭 15 现金」→ 支出 15、备注午饭、账户现金；
  - 只认已有分类 + 常见账户词，未命中的词留在备注、不新建账户；
  - 300ms 提交防抖；
  - 热键冲突只上报不重试/不抢占；改键失败回滚旧键；
  - 锁屏 / RDP 恢复后不重复注册；
  - 注入回归：MOD_* 绝不当 VK，提交路径不发鼠标事件、不动光标/选区；
  - 宿主与解析模块零数据库依赖（import 与 AST 双重检查）；
  - 宿主 --data-dir / --db 不一致拒绝启动；
  - IPC 行分隔 JSON 往返；
  - 主程序侧落库（临时库）。
"""

import ast
import contextlib
import glob
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import unittest.mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import db  # noqa: E402
import settings  # noqa: E402
from panels import focus as focus_mod  # noqa: E402
from panels import hotkey_core as hk  # noqa: E402
from panels import host_args  # noqa: E402
from panels import keyinject  # noqa: E402
from services import ipc  # noqa: E402
from services import quick_entry  # noqa: E402
from services import quick_entry_service  # noqa: E402


# ---------------------------------------------------------------
# 测试替身
# ---------------------------------------------------------------

class FakeBackend(hk.HotkeyBackend):
    def __init__(self, conflicts=()):
        self.conflicts = set(conflicts)
        self.calls = []
        self.active = {}

    def register(self, spec, slot="main"):
        self.calls.append(("register", slot, spec.text))
        if spec.text in self.conflicts:
            raise hk.HotkeyConflict(hk.ERROR_HOTKEY_ALREADY_REGISTERED)
        self.active[slot] = spec

    def unregister(self, spec, slot="main"):
        self.calls.append(("unregister", slot, spec.text))
        self.active.pop(slot, None)


class FakeFocusBackend(focus_mod.FocusBackend):
    def __init__(self, foreground=111):
        self.foreground = foreground
        self.calls = []
        self.alive = {111, 123, 456}

    def get_foreground(self):
        return self.foreground

    def show_no_activate(self, hwnd):
        self.calls.append(("show_no_activate", hwnd))

    def activate(self, hwnd):
        self.calls.append(("activate", hwnd))

    def restore(self, hwnd):
        self.calls.append(("restore", hwnd))

    def is_window(self, hwnd):
        return hwnd in self.alive


@contextlib.contextmanager
def sandbox_db():
    """把 db 三个路径全局量指向临时目录（与 M1/M2 用例同法）。"""
    old = (db.DATA_DIR, db.DB_PATH, db.ATTACHMENTS_DIR)
    folder = tempfile.mkdtemp(prefix="moneybook-m3-")
    db.DATA_DIR = folder
    db.DB_PATH = os.path.join(folder, "moneybook.db")
    db.ATTACHMENTS_DIR = os.path.join(folder, "attachments")
    try:
        db.init_db()
        yield folder
    finally:
        db.DATA_DIR, db.DB_PATH, db.ATTACHMENTS_DIR = old
        shutil.rmtree(folder, ignore_errors=True)


CTX = {
    "categories": {"expense": ["餐饮", "交通", "购物", "其他"],
                   "income": ["工资", "红包", "其他"]},
    "accounts": ["现金", "支付宝"],
    "last_category": "餐饮",
    "last_account": "现金",
}


# ---------------------------------------------------------------
# 1. 自然语言解析
# ---------------------------------------------------------------

class ParseTests(unittest.TestCase):

    def test_canonical_example(self):
        result = quick_entry.parse("午饭 15 现金", **CTX)
        self.assertTrue(result["ok"])
        self.assertEqual(result["type"], quick_entry.EXPENSE)
        self.assertEqual(result["amount"], 15.0)
        self.assertEqual(result["category"], "餐饮")
        self.assertEqual(result["account"], "现金")
        self.assertEqual(result["note"], "午饭")
        self.assertEqual(result["amount_text"], "−¥15.00")

    def test_default_account_works_without_history(self):
        # 新库没有账户历史，「现金」仍应被识别，且只是 ledger.account 文本
        ctx = dict(CTX, accounts=[], last_account=None)
        result = quick_entry.parse("午饭 15 现金", **ctx)
        self.assertTrue(result["ok"])
        self.assertEqual(result["account"], "现金")
        self.assertEqual(result["note"], "午饭")

    def test_unknown_account_stays_in_note(self):
        ctx = dict(CTX, accounts=["支付宝"], last_account=None)
        result = quick_entry.parse("午饭 15 云闪付", **ctx)
        self.assertTrue(result["ok"])
        self.assertIsNone(result["account"])
        self.assertIn("云闪付", result["note"])

    def test_income_marker_and_sign(self):
        marked = quick_entry.parse("工资 5000 收入", **CTX)
        self.assertEqual(marked["type"], quick_entry.INCOME)
        self.assertEqual(marked["category"], "工资")
        self.assertIsNone(marked["note"])
        self.assertEqual(marked["amount_text"], "＋¥5,000.00")

        signed = quick_entry.parse("+200 跑腿", **CTX)
        self.assertEqual(signed["type"], quick_entry.INCOME)
        self.assertEqual(signed["amount"], 200.0)
        self.assertEqual(signed["note"], "跑腿")

    def test_explicit_category_is_removed_from_note(self):
        result = quick_entry.parse("午饭 15 交通 现金", **CTX)
        self.assertEqual(result["category"], "交通")
        self.assertEqual(result["account"], "现金")
        self.assertEqual(result["note"], "午饭")

    def test_missing_category_falls_back_to_last_then_other(self):
        first = quick_entry.parse("午饭 15", **CTX)
        self.assertEqual(first["category"], "餐饮")
        ctx = dict(CTX, last_category="不存在的分类")
        second = quick_entry.parse("午饭 15", **ctx)
        self.assertEqual(second["category"], "其他")

    def test_fullwidth_and_thousand_separator(self):
        full = quick_entry.parse("午饭 １５ 现金", **CTX)
        self.assertEqual(full["amount"], 15.0)
        comma = quick_entry.parse("买书 ¥1,200", **CTX)
        self.assertEqual(comma["amount"], 1200.0)
        self.assertEqual(comma["note"], "买书")

    def test_currency_symbol_wins_over_other_numbers(self):
        result = quick_entry.parse("2 杯咖啡 ¥15", **CTX)
        self.assertEqual(result["amount"], 15.0)
        self.assertIn("2 杯咖啡", result["note"])

    def test_invalid_amounts(self):
        for text, keyword in (("午饭 15.999", "两位小数"),
                              ("午饭 0", "大于 0"),
                              ("只有文字", "没找到金额"),
                              ("", "先输入")):
            result = quick_entry.parse(text, **CTX)
            self.assertFalse(result["ok"])
            self.assertIn(keyword, result["error"])

    def test_date_injection_for_tests(self):
        result = quick_entry.parse("午饭 15", today="2026-01-02", **CTX)
        self.assertEqual(result["date"], "2026-01-02")


class SubmitGateTests(unittest.TestCase):

    def test_repeated_enter_within_300ms_is_dropped(self):
        now = [0.0]
        gate = quick_entry.SubmitGate(clock=lambda: now[0])
        self.assertTrue(gate.allow())
        now[0] = 0.2
        self.assertFalse(gate.allow())
        now[0] = 0.31
        self.assertTrue(gate.allow())


# ---------------------------------------------------------------
# 2. 热键键位 / 冲突 / 回滚 / 会话恢复
# ---------------------------------------------------------------

class HotkeySpecTests(unittest.TestCase):

    def test_parse_candidates(self):
        spec = hk.parse_hotkey("Ctrl+Alt+M")
        self.assertEqual((spec.mods, spec.vk), (hk.MOD_CONTROL | hk.MOD_ALT, 0x4D))
        self.assertEqual(spec.text, "Ctrl+Alt+M")
        self.assertTrue(spec.mods_with_norepeat & hk.MOD_NOREPEAT)
        self.assertEqual(hk.parse_hotkey("ctrl+shift+space").vk, 0x20)
        self.assertEqual(hk.parse_hotkey("Ctrl+Alt+F9").vk, 0x78)

    def test_invalid_combinations(self):
        for text in ("M", "Ctrl+", "Ctrl+Alt+M+N", "Ctrl+Alt+Unknown",
                     "Ctrl+Ctrl+M"):
            with self.assertRaises(hk.HotkeyError):
                hk.parse_hotkey(text)

    def test_modifiers_map_to_explicit_vk_never_mod_bits(self):
        spec = hk.parse_hotkey("Ctrl+Alt+Shift+Win+M")
        self.assertEqual(hk.modifier_vks(spec), [0xA2, 0xA4, 0xA0, 0x5B])
        for vk in hk.modifier_vks(spec):
            self.assertNotIn(vk, (hk.MOD_ALT, hk.MOD_CONTROL,
                                  hk.MOD_SHIFT, hk.MOD_WIN))


class HotkeyManagerTests(unittest.TestCase):

    def test_start_registers_once(self):
        backend = FakeBackend()
        manager = hk.HotkeyManager(backend, hk.parse_hotkey("Ctrl+Alt+M"))
        self.assertTrue(manager.start()["ok"])
        self.assertTrue(manager.start()["ok"])
        self.assertEqual(len(backend.calls), 1)

    def test_conflict_is_reported_without_retry_or_preempt(self):
        backend = FakeBackend(conflicts={"Ctrl+Alt+M"})
        manager = hk.HotkeyManager(backend, hk.parse_hotkey("Ctrl+Alt+M"))
        result = manager.start()
        self.assertFalse(result["ok"])
        self.assertTrue(result["conflict"])
        self.assertEqual(result["code"], hk.ERROR_HOTKEY_ALREADY_REGISTERED)
        # 只尝试了一次；没有注销 / 结束他人进程之类的抢占动作
        self.assertEqual(backend.calls, [("register", "main", "Ctrl+Alt+M")])

    def test_change_success_unregisters_old_first(self):
        backend = FakeBackend()
        manager = hk.HotkeyManager(backend, hk.parse_hotkey("Ctrl+Alt+M"))
        manager.start()
        result = manager.change("Ctrl+Alt+N")
        self.assertTrue(result["ok"])
        self.assertEqual(manager.current.text, "Ctrl+Alt+N")
        self.assertEqual(backend.calls[-2:], [("unregister", "main", "Ctrl+Alt+M"),
                                              ("register", "main", "Ctrl+Alt+N")])

    def test_change_failure_rolls_back_old_key(self):
        backend = FakeBackend()
        manager = hk.HotkeyManager(backend, hk.parse_hotkey("Ctrl+Alt+M"))
        manager.start()
        backend.conflicts.add("Ctrl+Alt+N")
        result = manager.change("Ctrl+Alt+N")
        self.assertFalse(result["ok"])
        self.assertTrue(result["conflict"])
        self.assertTrue(result["rolled_back"])
        self.assertEqual(manager.current.text, "Ctrl+Alt+M")
        self.assertTrue(manager.registered)
        self.assertEqual(backend.calls[-1], ("register", "main", "Ctrl+Alt+M"))
        self.assertIn("旧键仍生效", result["error"])

    def test_test_key_uses_probe_slot_and_does_not_change_current(self):
        backend = FakeBackend()
        manager = hk.HotkeyManager(backend, hk.parse_hotkey("Ctrl+Alt+M"))
        manager.start()
        result = manager.test("Ctrl+Alt+N")
        self.assertTrue(result["ok"])
        self.assertEqual(manager.current.text, "Ctrl+Alt+M")
        self.assertIn(("register", "probe", "Ctrl+Alt+N"), backend.calls)
        self.assertIn(("unregister", "probe", "Ctrl+Alt+N"), backend.calls)

    def test_test_key_conflict_reports_but_keeps_current(self):
        backend = FakeBackend()
        manager = hk.HotkeyManager(backend, hk.parse_hotkey("Ctrl+Alt+M"))
        manager.start()
        backend.conflicts.add("Ctrl+Alt+N")
        result = manager.test("Ctrl+Alt+N")
        self.assertFalse(result["ok"])
        self.assertTrue(result["temporary"])
        self.assertEqual(manager.current.text, "Ctrl+Alt+M")
        self.assertTrue(manager.registered)

    def test_lock_and_rdp_resume_do_not_register_again(self):
        backend = FakeBackend()
        manager = hk.HotkeyManager(backend, hk.parse_hotkey("Ctrl+Alt+M"))
        manager.start()
        calls = len(backend.calls)
        manager.on_session_lock()
        first = manager.on_session_unlock()
        second = manager.on_session_unlock()
        self.assertTrue(first["ok"])
        self.assertFalse(first["changed"])
        self.assertFalse(second["changed"])
        self.assertEqual(len(backend.calls), calls)

    def test_conflict_is_not_retried_after_unlock(self):
        backend = FakeBackend(conflicts={"Ctrl+Alt+M"})
        manager = hk.HotkeyManager(backend, hk.parse_hotkey("Ctrl+Alt+M"))
        manager.start()
        manager.on_session_lock()
        result = manager.on_session_unlock()
        self.assertFalse(result["ok"])
        self.assertTrue(result["conflict"])
        self.assertEqual(len(backend.calls), 1)       # 恢复后没有再注册一次

    def test_ensure_registered_recovers_after_disable(self):
        backend = FakeBackend()
        manager = hk.HotkeyManager(backend, hk.parse_hotkey("Ctrl+Alt+M"))
        manager.start()
        manager.registered = False
        result = manager.ensure_registered()
        self.assertTrue(result["ok"])
        self.assertTrue(result["changed"])
        self.assertEqual(len(backend.calls), 2)

    def test_press_debounce(self):
        now = [0.0]
        manager = hk.HotkeyManager(FakeBackend(), hk.parse_hotkey("Ctrl+Alt+M"),
                                   clock=lambda: now[0])
        self.assertTrue(manager.allow_press())
        now[0] = 0.1
        self.assertFalse(manager.allow_press())
        now[0] = 0.31
        self.assertTrue(manager.allow_press())


# ---------------------------------------------------------------
# 3. 注入回归（R-13-03 / D9）
# ---------------------------------------------------------------

class InjectionRegressionTests(unittest.TestCase):

    def test_unicode_inputs_never_use_vk_or_mouse(self):
        records = keyinject.build_unicode_inputs("午饭 15")
        self.assertTrue(records)
        self.assertEqual(keyinject.mouse_records(records), [])
        self.assertEqual(keyinject.illegal_vks(records), [])
        self.assertTrue(all(r["wVk"] == 0 for r in records))
        self.assertTrue(all(r["type"] == keyinject.INPUT_KEYBOARD for r in records))

    def test_hotkey_injection_uses_explicit_vk(self):
        records = keyinject.build_hotkey_inputs(hk.parse_hotkey("Ctrl+Alt+M"))
        vks = [r["wVk"] for r in records]
        self.assertEqual(vks, [0xA2, 0xA4, 0x4D, 0x4D, 0xA4, 0xA2])
        self.assertEqual(keyinject.illegal_vks(records), [])
        self.assertEqual(keyinject.mouse_records(records), [])

    def test_send_text_is_noop_off_windows(self):
        if os.name == "nt":
            self.skipTest("Windows 真机验证实际 SendInput")
        self.assertEqual(keyinject.send_text("午饭"), 0)

    def test_submit_path_does_not_inject_keys_or_mouse(self):
        with sandbox_db():
            with unittest.mock.patch.object(keyinject, "send_text") as send_text, \
                    unittest.mock.patch.object(keyinject, "send_inputs") as send_inputs:
                result = quick_entry_service.submit("午饭 15 现金")
                self.assertTrue(result["ok"])
                send_text.assert_not_called()
                send_inputs.assert_not_called()

    def test_focus_restore_sequence_has_no_cursor_operation(self):
        backend = FakeFocusBackend(foreground=123)
        keeper = focus_mod.FocusKeeper(backend)
        self.assertEqual(keeper.remember(own_hwnd=456), 123)
        keeper.present(456, activate=True)
        self.assertTrue(keeper.restore())
        self.assertEqual(backend.calls,
                         [("show_no_activate", 456), ("activate", 456),
                          ("restore", 123)])
        self.assertEqual(keeper.saved, 0)
        # 全部调用名里没有光标 / 鼠标相关操作
        self.assertFalse(any("cursor" in name.lower() or "mouse" in name.lower()
                             for name, _ in backend.calls))

    def test_focus_remember_ignores_own_window(self):
        backend = FakeFocusBackend(foreground=456)
        keeper = focus_mod.FocusKeeper(backend)
        self.assertEqual(keeper.remember(own_hwnd=456), 0)
        self.assertFalse(keeper.restore())


# ---------------------------------------------------------------
# 4. 宿主零 DB 依赖 / 参数校验 / IPC
# ---------------------------------------------------------------

class HostBoundaryTests(unittest.TestCase):

    def test_pure_host_modules_import_without_db(self):
        code = (
            "import sys\n"
            "import panels.hotkey_core, panels.keyinject, panels.focus,"
            " panels.host_args, panels.style, services.quick_entry, services.ipc\n"
            "print(','.join(sorted(k for k in ('db','settings','flet','PySide6')"
            " if k in sys.modules)))\n"
        )
        env = dict(os.environ, PYTHONPATH=ROOT)
        out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env,
                             capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.strip(), "")

    def test_panels_package_never_imports_db_or_settings(self):
        for path in glob.glob(os.path.join(ROOT, "panels", "*.py")):
            with open(path, encoding="utf-8") as handle:
                tree = ast.parse(handle.read(), filename=path)
            for node in ast.walk(tree):
                names = []
                if isinstance(node, ast.Import):
                    names = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom) and node.module:
                    names = [node.module]
                for name in names:
                    self.assertNotEqual(name, "db", path)
                    self.assertNotEqual(name, "settings", path)
                    self.assertFalse(name.startswith("services.quick_entry_service"), path)

    def test_host_args_rejects_inconsistent_db(self):
        folder = tempfile.mkdtemp(prefix="moneybook-host-")
        try:
            good = os.path.join(folder, "moneybook.db")
            self.assertIsNone(host_args.validate(folder, good, "Ctrl+Alt+M"))
            self.assertIn("不一致", host_args.validate(
                folder, os.path.join(folder, "other.db"), "Ctrl+Alt+M"))
            self.assertIn("不存在", host_args.validate(
                os.path.join(folder, "missing"), good, "Ctrl+Alt+M"))
            self.assertIn("修饰键", host_args.validate(folder, good, "M"))
        finally:
            shutil.rmtree(folder, ignore_errors=True)

    def test_ipc_request_response_roundtrip(self):
        folder = tempfile.mkdtemp(prefix="moneybook-ipc-")
        address = os.path.join(folder, "panels.sock")
        server = ipc.IpcServer(address=address)
        got = {}

        def serve():
            peer = server.accept()
            msg = peer.recv(timeout=5)
            got.update(msg)
            peer.send({"reply_to": msg["req_id"], "type": "pong", "ok": True})
            peer.close()

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        client = ipc.IpcClient(address)
        try:
            self.assertTrue(client.connect(timeout=5))
            reply = client.request("ping", timeout=5)
            self.assertTrue(reply["ok"])
            self.assertEqual(got["type"], "ping")
        finally:
            client.close()
            server.close()
            thread.join(timeout=3)
            shutil.rmtree(folder, ignore_errors=True)


# ---------------------------------------------------------------
# 5. 主程序侧解析上下文 + 落库
# ---------------------------------------------------------------

class QuickEntryServiceTests(unittest.TestCase):

    def test_submit_writes_ledger_and_remembers_last(self):
        with sandbox_db():
            result = quick_entry_service.submit("午饭 15 现金")
            self.assertTrue(result["ok"], result)
            rows = db.list_ledger()
            self.assertEqual(len(rows), 1)
            row = rows[0]
            self.assertEqual(row["amount"], 15.0)
            self.assertEqual(row["type"], "expense")
            self.assertEqual(row["note"], "午饭")
            self.assertEqual(row["account"], "现金")
            self.assertEqual(settings.quick_entry_last_account(), "现金")
            self.assertTrue(settings.quick_entry_last_category())

    def test_submit_explicit_category(self):
        with sandbox_db():
            result = quick_entry_service.submit("打车 23.5 交通 支付宝")
            self.assertTrue(result["ok"], result)
            row = db.list_ledger()[0]
            self.assertEqual(row["category"], "交通")
            self.assertEqual(row["account"], "支付宝")
            self.assertEqual(row["note"], "打车")

    def test_invalid_text_writes_nothing(self):
        with sandbox_db():
            result = quick_entry_service.submit("只有文字")
            self.assertFalse(result["ok"])
            self.assertIn("没找到金额", result["error"])
            self.assertEqual(db.list_ledger(), [])

    def test_last_account_used_when_text_has_none(self):
        with sandbox_db():
            self.assertTrue(quick_entry_service.submit("午饭 15 现金")["ok"])
            self.assertTrue(quick_entry_service.submit("晚饭 20")["ok"])
            rows = db.list_ledger()
            self.assertEqual(len(rows), 2)
            self.assertTrue(all(r["account"] == "现金" for r in rows))

    def test_context_has_categories_and_accounts(self):
        with sandbox_db():
            quick_entry_service.submit("午饭 15 现金")
            ctx = quick_entry_service.build_context()
            self.assertIn("expense", ctx["categories"])
            self.assertIn("餐饮", ctx["categories"]["expense"])
            self.assertIn("现金", ctx["accounts"])


if __name__ == "__main__":
    unittest.main()
