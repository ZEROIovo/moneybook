"""
tests/test_m3_quick_chips.py — 快速记账输入条 chip 交互验收用例
（stdlib unittest，不依赖 Qt：只测纯逻辑与主程序侧提交）

覆盖：
  - options_for / next_value：分类按当前类型取池、账户合并常见账户并去重、环绕取值
  - ChipCycle：Tab / Shift+Tab 循环分类↔账户、↑↓ 改值、点选、类型变化后失效选择被清理
  - parse 覆盖：手动分类优先但必须在该类型分类池里；手动账户是自由文本
  - quick_entry_service.submit：把手动选择透传给解析并落库（写入的正是选中的值）
  - 窗口层的 Tab 放行（IME 组合中不吞键）在 PySide6 真机验证，Linux 容器无法导入

输入条的键盘与 IME 行为需 Windows 真机确认。
"""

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
from services import quick_entry, quick_entry_service  # noqa: E402

CTX = {
    "categories": {"expense": ["餐饮", "交通", "购物", "其他"],
                   "income": ["工资", "红包", "其他"]},
    "accounts": ["现金", "支付宝"],
    "last_category": "餐饮",
    "last_account": "现金",
}


class Sandbox:
    def __enter__(self):
        self.dir = tempfile.mkdtemp(prefix="moneybook-chips-")
        self.old = (db.DATA_DIR, db.DB_PATH, db.ATTACHMENTS_DIR)
        db.DATA_DIR = self.dir
        db.DB_PATH = os.path.join(self.dir, "moneybook.db")
        db.ATTACHMENTS_DIR = os.path.join(self.dir, "attachments")
        db.init_db()
        return self

    def __exit__(self, *exc):
        db.DATA_DIR, db.DB_PATH, db.ATTACHMENTS_DIR = self.old
        shutil.rmtree(self.dir, ignore_errors=True)


class OptionsTests(unittest.TestCase):

    def test_category_options_follow_type(self):
        self.assertEqual(
            quick_entry.options_for("category", "expense",
                                    CTX["categories"], CTX["accounts"]),
            ["餐饮", "交通", "购物", "其他"])
        self.assertEqual(
            quick_entry.options_for("category", "income",
                                    CTX["categories"], CTX["accounts"]),
            ["工资", "红包", "其他"])
        self.assertEqual(quick_entry.options_for("category", None, {}, []), [])

    def test_account_options_merge_defaults_without_duplicates(self):
        options = quick_entry.options_for("account", None, {}, ["支付宝", "校园卡"])
        self.assertEqual(options[:2], ["支付宝", "校园卡"])
        self.assertEqual(len(options), len(set(options)), "常见账户不重复")
        self.assertIn("现金", options)
        self.assertEqual(options.count("支付宝"), 1)

    def test_unknown_slot_returns_empty(self):
        self.assertEqual(quick_entry.options_for("kind", None, {}, []), [])

    def test_next_value_wraps(self):
        values = ["a", "b", "c"]
        self.assertEqual(quick_entry.next_value(values, "a"), "b")
        self.assertEqual(quick_entry.next_value(values, "c"), "a")
        self.assertEqual(quick_entry.next_value(values, "a", -1), "c")
        self.assertEqual(quick_entry.next_value(values, None), "a")
        self.assertEqual(quick_entry.next_value(values, "zzz"), "a")
        self.assertIsNone(quick_entry.next_value([], "a"))


class ChipCycleTests(unittest.TestCase):

    def setUp(self):
        self.cycle = quick_entry.ChipCycle(CTX["categories"], CTX["accounts"])

    def test_tab_cycles_slots(self):
        self.assertIsNone(self.cycle.active)
        self.assertEqual(self.cycle.tab(), "category")
        self.assertEqual(self.cycle.tab(), "account")
        self.assertIsNone(self.cycle.tab())
        self.assertEqual(self.cycle.tab(back=True), "account")

    def test_step_requires_active_slot(self):
        self.assertIsNone(self.cycle.step(1, type_="expense"))

    def test_step_cycles_values_of_active_slot(self):
        self.cycle.tab()
        self.assertEqual(self.cycle.step(1, type_="expense"), ("category", "餐饮"))
        self.assertEqual(self.cycle.step(1, type_="expense"), ("category", "交通"))
        self.assertEqual(self.cycle.step(-1, type_="expense"), ("category", "餐饮"))
        self.cycle.tab()
        self.assertEqual(self.cycle.step(1, type_="expense"), ("account", "现金"))
        self.assertEqual(self.cycle.selection(), {"category": "餐饮", "account": "现金"})

    def test_choose_sets_value_and_activation(self):
        self.assertEqual(self.cycle.choose("category", type_="expense"), "餐饮")
        self.assertEqual(self.cycle.active, "category")
        self.assertEqual(self.cycle.choose("category", "购物"), "购物")
        self.assertEqual(self.cycle.selection(), {"category": "购物"})
        self.assertIsNone(self.cycle.choose("kind", "x"))

    def test_sync_drops_selection_when_type_changes(self):
        self.cycle.choose("category", "餐饮")
        self.cycle.choose("account", "支付宝")
        self.cycle.sync("income")
        self.assertEqual(self.cycle.selection(), {"account": "支付宝"},
                         "收入分类池里没有「餐饮」，手动分类被丢掉")
        self.cycle.sync("expense")
        self.assertEqual(self.cycle.selection(), {"account": "支付宝"})

    def test_clear_resets_all(self):
        self.cycle.choose("category", "餐饮")
        self.cycle.tab()
        self.cycle.clear()
        self.assertIsNone(self.cycle.active)
        self.assertEqual(self.cycle.selection(), {})

    def test_set_context_replaces_pools(self):
        self.cycle.choose("category", "餐饮")
        self.cycle.set_context({"expense": ["学习"]}, [])
        self.cycle.sync("expense")
        self.assertEqual(self.cycle.selection(), {})
        self.cycle.clear()
        self.cycle.tab()
        self.assertEqual(self.cycle.step(1, type_="expense"), ("category", "学习"))


class ParseOverrideTests(unittest.TestCase):

    def test_category_override_wins(self):
        parsed = quick_entry.parse("午饭 15 现金", category_override="交通", **CTX)
        self.assertTrue(parsed["ok"])
        self.assertEqual(parsed["category"], "交通")
        self.assertEqual(parsed["account"], "现金")
        self.assertEqual(parsed["note"], "午饭")

    def test_override_must_exist_in_type_pool(self):
        parsed = quick_entry.parse("收入 工资 8000", category_override="餐饮", **CTX)
        self.assertTrue(parsed["ok"])
        self.assertEqual(parsed["type"], quick_entry.INCOME)
        self.assertEqual(parsed["category"], "工资", "收入下没有「餐饮」，覆盖被忽略")

    def test_account_override_fills_empty(self):
        parsed = quick_entry.parse("午饭 15", **CTX)
        self.assertEqual(parsed["account"], "现金", "缺省回落上次账户")
        parsed = quick_entry.parse("午饭 15", account_override="饭卡", **CTX)
        self.assertEqual(parsed["account"], "饭卡")
        self.assertEqual(parsed["note"], "午饭")

    def test_override_does_not_touch_amount_or_note(self):
        base = quick_entry.parse("午饭 15", **CTX)
        over = quick_entry.parse("午饭 15", category_override="购物",
                                 account_override="支付宝", **CTX)
        self.assertEqual(base["amount"], over["amount"])
        self.assertEqual(base["note"], over["note"])
        self.assertEqual(over["category"], "购物")
        self.assertEqual(over["account"], "支付宝")

    def test_failed_parse_ignores_overrides(self):
        parsed = quick_entry.parse("没有金额", category_override="交通", **CTX)
        self.assertFalse(parsed["ok"])


class SubmitOverrideTests(unittest.TestCase):

    def test_submit_uses_chip_selection(self):
        with Sandbox():
            result = quick_entry_service.submit("午饭 15", category="购物",
                                                account="支付宝")
            self.assertTrue(result["ok"], result)
            row = db.list_ledger()[0]
            self.assertEqual(row["category"], "购物")
            self.assertEqual(row["account"], "支付宝")
            self.assertEqual(settings.quick_entry_last_category(), "购物")
            self.assertEqual(settings.quick_entry_last_account(), "支付宝")

    def test_parse_text_passes_overrides(self):
        with Sandbox():
            parsed = quick_entry_service.parse_text("午饭 15", category="交通")
            self.assertEqual(parsed["category"], "交通")

    def test_submit_without_override_keeps_auto_result(self):
        with Sandbox():
            self.assertTrue(quick_entry_service.submit("打车 23.5 交通 支付宝")["ok"])
            row = db.list_ledger()[0]
            self.assertEqual(row["category"], "交通")
            self.assertEqual(row["account"], "支付宝")


if __name__ == "__main__":
    unittest.main()
