"""
tests/test_m3_rhythm.py — 生活费节奏条验收用例（需求 v1.3 §12.3，stdlib unittest）

覆盖：
  - 剩余天数含今天：28 / 29 / 30 / 31 天月份、月末 = 1、跨月重算
  - 口径 auto / budget / balance、未设预算或预算 = 0 时回退余额
  - 超支（只显示超支金额、日均按 0）、剩余为 0（橙色）、无预算且无收入（引导）
  - 未来日期记录计入本月支出，并标注「含未来日期记录」
  - 文案 / 色调映射、rhythm_* 设置键默认值与非法值回退、小字开关
"""

import os
import shutil
import sys
import tempfile
import unittest
from datetime import date

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import db  # noqa: E402
import settings  # noqa: E402
from ui import components  # noqa: E402
from ui import skin as skin_mod  # noqa: E402


class Sandbox:
    """把 db 的三个路径全局量指向临时目录，测试之间互不影响。"""

    def __enter__(self):
        self.dir = tempfile.mkdtemp(prefix="moneybook-m3rhythm-")
        self.old = (db.DATA_DIR, db.DB_PATH, db.ATTACHMENTS_DIR)
        db.DATA_DIR = self.dir
        db.DB_PATH = os.path.join(self.dir, "moneybook.db")
        db.ATTACHMENTS_DIR = os.path.join(self.dir, "attachments")
        return self

    def __exit__(self, *exc):
        db.DATA_DIR, db.DB_PATH, db.ATTACHMENTS_DIR = self.old
        shutil.rmtree(self.dir, ignore_errors=True)


def _texts(control):
    """收集控件树里的文本，用于断言小字 / 大数字是否渲染。"""
    if isinstance(control, str):
        return [control]
    values = []
    value = getattr(control, "value", None)
    if isinstance(value, str):
        values.append(value)
    for child in getattr(control, "controls", None) or []:
        values.extend(_texts(child))
    content = getattr(control, "content", None)
    if content is not None:
        values.extend(_texts(content))
    return values


class RhythmDaysTests(unittest.TestCase):
    """剩余天数 = 当月总天数 − 今天日 + 1（含今天）。"""

    def setUp(self):
        self._box = Sandbox().__enter__()
        db.init_db()

    def tearDown(self):
        self._box.__exit__(None, None, None)

    def test_days_include_today_for_each_month_length(self):
        cases = [
            (date(2026, 1, 1), 31),     # 大月
            (date(2026, 4, 1), 30),     # 小月
            (date(2026, 2, 1), 28),     # 平年 2 月
            (date(2024, 2, 1), 29),     # 闰年 2 月
            (date(2026, 6, 15), 16),    # 月中：含今天
            (date(2026, 1, 31), 1),     # 月末 = 1
            (date(2024, 2, 29), 1),
        ]
        for today, expected in cases:
            with self.subTest(today=today):
                self.assertEqual(db.rhythm_status(today=today)["days"], expected)

    def test_cross_month_recomputes_month_and_days(self):
        db.set_budget("2026-01", 1000)
        db.add_ledger("2026-01-20", 900, "expense")
        jan = db.rhythm_status(today=date(2026, 1, 31))
        self.assertEqual(jan["month"], "2026-01")
        self.assertEqual(jan["days"], 1)
        self.assertAlmostEqual(jan["daily"], 100.0)

        # 跨到 2 月：月份、剩余天数、剩余金额都按新月份重算
        db.set_budget("2026-02", 2000)
        db.add_ledger("2026-02-01", 500, "expense")
        feb = db.rhythm_status(today=date(2026, 2, 1))
        self.assertEqual(feb["month"], "2026-02")
        self.assertEqual(feb["days"], 28)
        self.assertAlmostEqual(feb["remaining"], 1500.0)


class RhythmStatusTests(unittest.TestCase):

    TODAY = date(2026, 1, 5)        # 1 月 31 天 → 剩余 27 天

    def setUp(self):
        self._box = Sandbox().__enter__()
        db.init_db()

    def tearDown(self):
        self._box.__exit__(None, None, None)

    def test_auto_uses_budget_when_budget_is_set(self):
        db.set_budget("2026-01", 1000)
        db.add_ledger("2026-01-03", 295, "expense")
        status = db.rhythm_status(today=self.TODAY)
        self.assertEqual(status["basis"], "budget")
        self.assertTrue(status["has_budget"])
        self.assertAlmostEqual(status["remaining"], 705.0)
        self.assertEqual(status["days"], 27)
        self.assertAlmostEqual(status["daily"], round(705 / 27, 2))
        self.assertFalse(status["over"])

    def test_auto_uses_balance_without_budget(self):
        db.add_ledger("2026-01-02", 800, "income")
        db.add_ledger("2026-01-03", 300, "expense")
        status = db.rhythm_status(today=self.TODAY)
        self.assertEqual(status["basis"], "balance")
        self.assertFalse(status["has_budget"])
        self.assertIsNone(status["budget"])
        self.assertAlmostEqual(status["remaining"], 500.0)

    def test_explicit_balance_ignores_budget(self):
        db.set_budget("2026-01", 1000)
        db.add_ledger("2026-01-02", 800, "income")
        db.add_ledger("2026-01-03", 300, "expense")
        status = db.rhythm_status(today=self.TODAY, basis="balance")
        self.assertEqual(status["basis"], "balance")
        self.assertAlmostEqual(status["remaining"], 500.0)

    def test_budget_basis_without_budget_falls_back_to_balance(self):
        db.add_ledger("2026-01-02", 800, "income")
        db.add_ledger("2026-01-03", 300, "expense")
        status = db.rhythm_status(today=self.TODAY, basis="budget")
        self.assertEqual(status["basis"], "balance")
        self.assertAlmostEqual(status["remaining"], 500.0)

    def test_budget_zero_counts_as_unset(self):
        # 预算 = 0 按 budget_status 口径视为未设预算 → 走余额
        with db.transaction() as c:
            c.execute("INSERT INTO ledger_budget(month, amount) VALUES (?,?)",
                      ("2026-01", 0))
        db.add_ledger("2026-01-02", 800, "income")
        status = db.rhythm_status(today=self.TODAY)
        self.assertFalse(status["has_budget"])
        self.assertEqual(status["basis"], "balance")
        self.assertAlmostEqual(status["remaining"], 800.0)

    def test_invalid_basis_falls_back_to_auto(self):
        db.set_budget("2026-01", 1000)
        db.add_ledger("2026-01-03", 200, "expense")
        status = db.rhythm_status(today=self.TODAY, basis="weekly")
        self.assertEqual(status["basis"], "budget")

    def test_month_end_allowance_is_all_remaining(self):
        db.set_budget("2026-01", 500)
        db.add_ledger("2026-01-10", 200, "expense")
        status = db.rhythm_status(today=date(2026, 1, 31))
        self.assertEqual(status["days"], 1)
        self.assertAlmostEqual(status["daily"], 300.0)

    def test_over_budget_has_no_negative_daily(self):
        db.set_budget("2026-01", 100)
        db.add_ledger("2026-01-03", 150, "expense")
        status = db.rhythm_status(today=self.TODAY)
        self.assertTrue(status["over"])
        self.assertAlmostEqual(status["remaining"], -50.0)
        self.assertEqual(status["daily"], 0)

        view = components.rhythm_view(status)
        self.assertEqual(view["state"], "over")
        self.assertEqual(view["tone"], "danger")
        self.assertIn("已超支", view["label"])      # 不能只靠颜色区分
        self.assertEqual(view["value"], "¥50.00")
        self.assertNotIn("÷", view["formula"])      # 不显示负的日均
        self.assertNotIn("-", view["formula"])

    def test_zero_remaining_with_budget_is_warning(self):
        db.set_budget("2026-01", 500)
        db.add_ledger("2026-01-03", 500, "expense")
        status = db.rhythm_status(today=self.TODAY)
        self.assertFalse(status["over"])
        self.assertAlmostEqual(status["remaining"], 0.0)
        self.assertEqual(status["daily"], 0)

        view = components.rhythm_view(status)
        self.assertEqual(view["state"], "zero")
        self.assertEqual(view["tone"], "warning")
        self.assertEqual(view["label"], "今天额度")
        self.assertEqual(view["value"], "¥0.00")

    def test_no_budget_and_no_income_gives_guide(self):
        status = db.rhythm_status(today=self.TODAY)
        self.assertAlmostEqual(status["remaining"], 0.0)
        view = components.rhythm_view(status)
        self.assertEqual(view["state"], "empty")
        self.assertEqual(view["tone"], "muted")
        self.assertEqual(view["value"], "¥0.00")
        self.assertIn("记一笔收入或设置预算", view["hint"])

    def test_future_dated_records_count_and_are_labelled(self):
        db.set_budget("2026-01", 1000)
        db.add_ledger("2026-01-03", 295, "expense")
        db.add_ledger("2026-01-20", 100, "expense")     # 未来日期
        status = db.rhythm_status(today=self.TODAY)
        self.assertTrue(status["future"])
        self.assertAlmostEqual(status["spent"], 395.0)
        self.assertAlmostEqual(status["remaining"], 605.0)
        self.assertIn("含未来日期记录", components.rhythm_view(status)["formula"])

    def test_no_future_records_no_label(self):
        db.set_budget("2026-01", 1000)
        db.add_ledger("2026-01-03", 295, "expense")
        status = db.rhythm_status(today=self.TODAY)
        self.assertFalse(status["future"])
        self.assertNotIn("含未来日期记录", components.rhythm_view(status)["formula"])


class RhythmViewTests(unittest.TestCase):

    def setUp(self):
        self.skin = skin_mod.SKINS["cutout"]

    def test_normal_formula_mentions_basis_and_days(self):
        view = components.rhythm_view({
            "basis": "budget", "remaining": 705.0, "days": 30,
            "daily": 23.5, "over": False, "has_budget": True,
            "income": 0, "future": False,
        })
        self.assertEqual(view["state"], "normal")
        self.assertEqual(view["tone"], "accent")
        self.assertEqual(view["label"], "今天还能花")
        self.assertEqual(view["value"], "¥23.50")
        self.assertEqual(view["formula"], "按预算 · 剩余 ¥705.00 ÷ 30 天")

    def test_balance_basis_formula(self):
        view = components.rhythm_view({
            "basis": "balance", "remaining": 500.0, "days": 27,
            "daily": 18.52, "over": False, "has_budget": False,
            "income": 500, "future": False,
        })
        self.assertTrue(view["formula"].startswith("按余额 · 剩余 ¥500.00"))

    def test_bar_shows_or_hides_formula(self):
        status = {"basis": "budget", "remaining": 705.0, "days": 30,
                  "daily": 23.5, "over": False, "has_budget": True,
                  "income": 0, "future": False}
        shown = _texts(components.rhythm_bar(self.skin, status, show_formula=True))
        hidden = _texts(components.rhythm_bar(self.skin, status, show_formula=False))
        self.assertTrue(any("÷ 30 天" in t for t in shown))
        self.assertFalse(any("÷" in t for t in hidden))
        self.assertIn("¥23.50", shown)
        self.assertIn("¥23.50", hidden)

    def test_warning_token_exists_in_all_skins(self):
        for key, skin in skin_mod.SKINS.items():
            with self.subTest(skin=key):
                self.assertRegex(skin.warning, r"^#[0-9A-F]{6}$")
                self.assertNotIn(skin.warning, (skin.accent, skin.danger))


class RhythmSettingsTests(unittest.TestCase):

    def setUp(self):
        self._box = Sandbox().__enter__()
        db.init_db()

    def tearDown(self):
        self._box.__exit__(None, None, None)

    def test_defaults(self):
        self.assertTrue(settings.rhythm_enabled())
        self.assertEqual(settings.rhythm_basis(), "auto")
        self.assertTrue(settings.rhythm_show_formula())

    def test_invalid_values_fall_back(self):
        settings.set_("rhythm_basis", "weekly")
        self.assertEqual(settings.rhythm_basis(), "auto")
        settings.set_rhythm_basis("weekly")
        self.assertEqual(settings.rhythm_basis(), "auto")

    def test_set_and_read(self):
        settings.set_rhythm_basis("balance")
        settings.set_rhythm_enabled(False)
        settings.set_rhythm_show_formula(False)
        self.assertEqual(settings.rhythm_basis(), "balance")
        self.assertFalse(settings.rhythm_enabled())
        self.assertFalse(settings.rhythm_show_formula())


if __name__ == "__main__":
    unittest.main()
