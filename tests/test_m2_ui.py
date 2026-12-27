"""
tests/test_m2_ui.py — M2 UI / 交互层验收用例（stdlib unittest，无需 GUI）

覆盖：
  - P-07：分类 >7 时 Top 6 + 其他；最大余数法百分比合计 100%；<1% 文案
  - P-16：三套皮肤图表色板与「其他」暖灰，金色 UI 强调色不被色板替代
  - P-02 A：分类改名只改 ledger_category，历史记录保留旧名；改名提示计数
  - P-10 A：仪表盘占比只读（组件层面不挂点击回调由页面保证，这里验证数据只读入口）
  - 皮肤/图表偏好：未知皮肤回退 cutout、非法图表值回退 pie、偏好可持久化
  - 预算 5 状态文案（未设置/正常/快用完/用完/超支）
  - 表单校验（金额/标签/账户）、凭证落盘与写库失败补偿
  - 新增查询助手：筛选统计、本月出现分类、带笔数占比
"""

import os
import json
import math
import shutil
import sys
import tempfile
import unittest
import unittest.mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import db  # noqa: E402
import settings  # noqa: E402
from services import attachments  # noqa: E402
from services import ledger as ledger_service  # noqa: E402
from ui import charts  # noqa: E402
from ui import components  # noqa: E402
from ui import skin as skin_mod  # noqa: E402


class Sandbox:
    """把 db 的三个路径全局量指向临时目录，测试之间互不影响。"""

    def __enter__(self):
        self.dir = tempfile.mkdtemp(prefix="moneybook-m2ui-")
        self.old = (db.DATA_DIR, db.DB_PATH, db.ATTACHMENTS_DIR)
        db.DATA_DIR = self.dir
        db.DB_PATH = os.path.join(self.dir, "moneybook.db")
        db.ATTACHMENTS_DIR = os.path.join(self.dir, "attachments")
        return self

    def __exit__(self, *exc):
        db.DATA_DIR, db.DB_PATH, db.ATTACHMENTS_DIR = self.old
        shutil.rmtree(self.dir, ignore_errors=True)

    def path(self, *parts):
        return os.path.join(self.dir, *parts)


class ChartLogicTests(unittest.TestCase):

    def setUp(self):
        self.skin = skin_mod.SKINS["cutout"]

    def test_largest_remainder_sums_to_100_and_is_stable(self):
        self.assertEqual(charts.largest_remainder([1, 1, 1]), [34, 33, 33])
        self.assertEqual(sum(charts.largest_remainder([1, 2, 3, 4, 5, 6, 7])), 100)
        self.assertEqual(charts.largest_remainder([]), [])
        self.assertEqual(charts.largest_remainder([0, 0]), [0, 0])

    def test_under_one_percent_is_displayed_as_lt_1(self):
        items = [{"category": "餐饮", "amount": 999, "count": 1},
                 {"category": "糖", "amount": 1, "count": 1}]
        rows = charts.prepare_rows(items, self.skin)
        tiny = rows[-1]
        self.assertEqual(tiny["pct"], 0)
        self.assertEqual(tiny["pct_text"], "<1%")
        self.assertAlmostEqual(sum(r["pct"] for r in rows), 100)

    def test_more_than_seven_categories_uses_top6_plus_other(self):
        items = [{"category": "C%d" % i, "amount": 100 - i, "count": i + 1}
                 for i in range(9)]
        rows = charts.prepare_rows(items, self.skin)
        self.assertEqual(len(rows), 7)
        self.assertEqual([r["category"] for r in rows[:6]], ["C0", "C1", "C2", "C3", "C4", "C5"])
        self.assertTrue(rows[-1]["is_other"])
        self.assertEqual(rows[-1]["category"], "其他（3 类）")
        self.assertEqual(rows[-1]["amount"], (100 - 6) + (100 - 7) + (100 - 8))
        self.assertEqual(rows[-1]["color"], self.skin.chart_other)
        self.assertEqual(rows[-1]["count"], 7 + 8 + 9)
        self.assertEqual(sum(r["pct"] for r in rows), 100)

    def test_seven_categories_keep_all_seven_colors(self):
        items = [{"category": "C%d" % i, "amount": 70 - i, "count": 1}
                 for i in range(7)]
        rows = charts.prepare_rows(items, self.skin)
        self.assertEqual(len(rows), 7)
        self.assertEqual([r["color"] for r in rows], list(self.skin.chart))
        self.assertFalse(any(r["is_other"] for r in rows))

    def test_tooltip_contains_amount_pct_and_count(self):
        rows = charts.prepare_rows(
            [{"category": "餐饮", "amount": 190, "count": 12}], self.skin)
        self.assertEqual(rows[0]["tooltip"], "餐饮 ¥190.00 · 100.0% · 12 笔")
        self.assertEqual(rows[0]["pct_text"], "100%")

    def test_chart_toggle_switches_once_per_change(self):
        seen = []
        toggle = charts.ChartToggle(self.skin, "pie", seen.append)
        toggle._pick("bar")
        self.assertEqual(toggle.mode, "bar")
        self.assertEqual(seen, ["bar"])
        toggle._pick("bar")              # 重复点同一个不触发
        self.assertEqual(seen, ["bar"])
        toggle._pick("pie")
        self.assertEqual(seen, ["bar", "pie"])


class PaletteTests(unittest.TestCase):

    def test_p16_dark_and_light_palettes(self):
        dark = skin_mod.SKINS["cutout"]
        solid = skin_mod.SKINS["solid"]
        paper = skin_mod.SKINS["paper"]
        self.assertEqual(dark.chart[0], "#C9A227")
        self.assertEqual(dark.chart_other, "#8C877E")
        self.assertEqual(solid.chart, dark.chart)
        self.assertEqual(paper.chart[0], "#8A6A1F")
        self.assertEqual(paper.chart_other, "#6E6558")
        self.assertEqual(len(paper.chart), 7)
        self.assertEqual(paper.chart_label, "#FFFFFF")
        # 赤陶只表示错误/超支，不得进入图表色板
        for s in (dark, solid, paper):
            self.assertNotIn(s.danger, s.chart)


class PreferenceTests(unittest.TestCase):

    def setUp(self):
        self._box = Sandbox().__enter__()
        db.init_db()

    def tearDown(self):
        self._box.__exit__(None, None, None)

    def test_default_skin_and_chart_mode(self):
        self.assertEqual(skin_mod.current().key, "cutout")
        self.assertEqual(skin_mod.chart_mode(), "pie")

    def test_unknown_skin_falls_back_to_cutout(self):
        settings.set_ui_skin("neon")
        with self.assertLogs("moneybook.skin", level="WARNING"):
            self.assertEqual(skin_mod.current().key, "cutout")

    def test_invalid_chart_mode_falls_back_to_pie(self):
        settings.set_("ui_breakdown_chart", "donut")
        self.assertEqual(skin_mod.chart_mode(), "pie")

    def test_chart_mode_persists(self):
        skin_mod.set_chart_mode("bar")
        self.assertEqual(settings.get("ui_breakdown_chart"), "bar")
        self.assertEqual(skin_mod.chart_mode(), "bar")
        skin_mod.set_chart_mode("pie")
        self.assertEqual(skin_mod.chart_mode(), "pie")


class BudgetViewTests(unittest.TestCase):

    def test_unset(self):
        view = components.budget_view({"budget": None, "spent": 60})
        self.assertEqual(view["state"], "unset")

    def test_normal_near_used_up_over(self):
        normal = components.budget_view({"budget": 1000, "spent": 320})
        self.assertEqual(normal["state"], "normal")
        self.assertIn("32%", normal["hint"])
        self.assertIn("680", normal["hint"])

        near = components.budget_view({"budget": 1000, "spent": 900})
        self.assertEqual(near["state"], "near")
        self.assertIn("快用完", near["hint"])

        used = components.budget_view({"budget": 1000, "spent": 1000})
        self.assertEqual(used["state"], "used_up")

        over = components.budget_view({"budget": 1000, "spent": 1030})
        self.assertEqual(over["state"], "over")
        self.assertTrue(over["over"])
        self.assertIn("超支", over["hint"])
        self.assertIn("3%", over["hint"])


class LedgerValidationTests(unittest.TestCase):

    def test_amount_accepts_thousand_separator_and_full_width(self):
        self.assertEqual(ledger_service.validate_amount("1,200"), 1200.0)
        self.assertEqual(ledger_service.validate_amount("１２．５"), 12.5)
        self.assertEqual(ledger_service.validate_amount("¥ 25.50"), 25.5)

    def test_amount_rejects_invalid_values(self):
        cases = {
            "": "请输入金额",
            "abc": "金额只能是数字",
            "0": "金额需大于 0",
            "-3": "金额需大于 0",
            "12.345": "金额最多两位小数",
            "10000000": "金额过大",
        }
        for value, message in cases.items():
            with self.subTest(value=value):
                with self.assertRaises(db.ValidationError) as ctx:
                    ledger_service.validate_amount(value)
                self.assertIn(message, str(ctx.exception))

    def test_tags_split_dedupe_and_limits(self):
        self.assertEqual(ledger_service.parse_tags("聚餐, 同学 、聚餐 学习"),
                         ["聚餐", "同学", "学习"])
        with self.assertRaises(db.ValidationError):
            ledger_service.validate_tags("a,b,c,d,e,f")
        with self.assertRaises(db.ValidationError):
            ledger_service.validate_tags("12345678901")

    def test_account_limit(self):
        self.assertIsNone(ledger_service.validate_account("   "))
        self.assertEqual(ledger_service.validate_account(" 微信 "), "微信")
        with self.assertRaises(db.ValidationError):
            ledger_service.validate_account("x" * 21)


class LedgerServiceTests(unittest.TestCase):

    def setUp(self):
        self._box = Sandbox().__enter__()
        db.init_db()
        self.src = self._box.path("receipt.png")
        with open(self.src, "wb") as f:
            f.write(b"\x89PNG fake image")

    def tearDown(self):
        self._box.__exit__(None, None, None)

    def test_add_record_with_receipt_and_delete_file(self):
        result = ledger_service.add_record(
            "2026-12-27", "25.50", "expense", "餐饮", "微信",
            "聚餐,同学", "和室友聚餐", receipt_src=self.src)
        row = db.get_ledger(result["id"])
        self.assertEqual(row["amount"], 25.5)
        self.assertEqual(row["tags"], "聚餐,同学")
        self.assertTrue(result["attachment"])
        path = db.attachment_path(result["attachment"])
        self.assertTrue(os.path.isfile(path))

        ledger_service.delete_record(result["id"], delete_file=True)
        self.assertIsNone(db.get_ledger(result["id"]))
        self.assertFalse(os.path.exists(path))

    def test_add_record_rolls_back_copied_file_when_db_fails(self):
        with unittest.mock.patch.object(db, "add_ledger", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                ledger_service.add_record(
                    "2026-12-27", 25, "expense", "餐饮", receipt_src=self.src)
        # attachments/ 下不应残留刚复制的图片
        leftovers = []
        for base, _dirs, files in os.walk(db.ATTACHMENTS_DIR):
            leftovers.extend(files)
        self.assertEqual(leftovers, [])

    def test_add_record_requires_category(self):
        with self.assertRaises(db.ValidationError):
            ledger_service.add_record("2026-12-27", 25, "expense", None)


class QueryHelperTests(unittest.TestCase):

    def setUp(self):
        self._box = Sandbox().__enter__()
        db.init_db()

    def tearDown(self):
        self._box.__exit__(None, None, None)

    def test_stats_and_used_categories_follow_filters(self):
        db.add_ledger("2026-12-27", 25, "expense", category="餐饮")
        db.add_ledger("2026-12-26", 6, "expense", category="交通")
        db.add_ledger("2026-12-25", 300, "income", category="兼职")
        db.add_ledger("2026-11-01", 99, "expense", category="餐饮")

        all_stats = db.ledger_stats("2026-12")
        self.assertEqual(all_stats["count"], 3)
        self.assertEqual(all_stats["income"], 300)
        self.assertEqual(all_stats["expense"], 31)

        filtered = db.ledger_stats("2026-12", keyword="餐饮")
        self.assertEqual(filtered["count"], 1)
        self.assertEqual(filtered["expense"], 25)

        self.assertEqual(db.list_used_categories("2026-12"), ["兼职", "餐饮", "交通"])

    def test_breakdown_with_counts(self):
        db.add_ledger("2026-12-01", 10, "expense", category="餐饮")
        db.add_ledger("2026-12-02", 20, "expense", category="餐饮")
        db.add_ledger("2026-12-03", 5, "expense", category="交通")
        rows = db.category_breakdown_with_counts("2026-12")
        self.assertEqual(rows[0], {"category": "餐饮", "amount": 30.0, "count": 2})
        self.assertEqual(rows[1], {"category": "交通", "amount": 5.0, "count": 1})
        # 旧契约保持
        self.assertEqual(db.category_breakdown("2026-12"),
                         [("餐饮", 30.0), ("交通", 5.0)])


class CategoryRenameP02Tests(unittest.TestCase):
    """P-02 A：改名只影响以后的新记录，历史记录保留记账时的分类名。"""

    def setUp(self):
        self._box = Sandbox().__enter__()
        db.init_db()

    def tearDown(self):
        self._box.__exit__(None, None, None)

    def test_rename_does_not_rewrite_history(self):
        old = "餐饮"
        cat = next(c for c in db.list_categories("expense") if c["name"] == old)
        rid = db.add_ledger("2026-12-27", 25, "expense", category=old)
        self.assertEqual(db.count_ledger_by_category(old, "expense"), 1)

        db.rename_category(cat["id"], "外卖")

        self.assertEqual(db.get_ledger(rid)["category"], old)
        self.assertEqual(db.count_ledger_by_category(old, "expense"), 1)
        self.assertEqual(db.count_ledger_by_category("外卖", "expense"), 0)

        # 新记录使用新名；同月占比出现新旧两个分类（方案 A 的预期，不合并）
        db.add_ledger("2026-12-28", 30, "expense", category="外卖")
        names = [name for name, _amount in db.category_breakdown("2026-12")]
        self.assertEqual(set(names), {old, "外卖"})


class ChartPaletteLogicTests(unittest.TestCase):
    """自定义配色接入图表纯逻辑（不依赖数据库）。"""

    def setUp(self):
        self.skin = skin_mod.SKINS["cutout"]
        self.colors = ("#010101", "#020202", "#030303", "#040404",
                       "#050505", "#060606", "#070707")
        self.other = "#F0E0D0"

    def _items(self, count=8):
        return [{"category": "C%d" % i, "amount": 100 - i, "count": 1}
                for i in range(count)]

    def test_prepare_rows_uses_custom_palette(self):
        rows = charts.prepare_rows(
            self._items(8), self.skin, palette=(self.colors, self.other))
        self.assertEqual([r["color"] for r in rows[:6]], list(self.colors[:6]))
        self.assertEqual(rows[-1]["color"], self.other)
        self.assertTrue(rows[-1]["is_other"])
        self.assertEqual(len(rows), 7)

        full = charts.prepare_rows(
            self._items(7), self.skin, palette=(self.colors, self.other))
        self.assertEqual([r["color"] for r in full], list(self.colors))

    def test_prepare_rows_without_palette_keeps_skin_defaults(self):
        rows = charts.prepare_rows(self._items(7), self.skin)
        self.assertEqual([r["color"] for r in rows], list(self.skin.chart))

    def test_label_text_uses_short_other_name(self):
        rows = charts.prepare_rows(
            self._items(9), self.skin, palette=(self.colors, self.other))
        self.assertEqual(rows[-1]["short_category"], "其他")
        self.assertTrue(rows[-1]["label_text"].startswith("其他 "))

    def test_real_other_category_does_not_collide_with_grouped_other(self):
        items = [{"category": "其他", "amount": 50, "count": 1}]
        items += [{"category": "C%d" % i, "amount": 40 - i, "count": 1}
                  for i in range(7)]
        rows = charts.prepare_rows(items, self.skin)
        self.assertEqual(rows[0]["short_category"], "其他")
        self.assertTrue(rows[-1]["is_other"])
        self.assertTrue(rows[-1]["short_category"].startswith("其他（"))

    def test_slices_start_at_top_and_sum_to_360(self):
        rows = charts.prepare_rows(self._items(7), self.skin)
        slices = charts.pie_slices(rows)
        self.assertAlmostEqual(slices[0]["start"], -90)
        self.assertAlmostEqual(sum(s["sweep"] for s in slices), 360)
        self.assertAlmostEqual(slices[-1]["start"] + slices[-1]["sweep"], 270)

    def test_with_alpha_accepts_rgb_and_argb(self):
        self.assertEqual(charts.with_alpha("#C9A227"), "#77C9A227")
        self.assertEqual(charts.with_alpha("#FFC9A227"), "#77C9A227")


class ChartLabelLayoutTests(unittest.TestCase):
    """图外标签：不重叠、不出框，窄窗口仍成立（1080×720 / 更窄）。"""

    def setUp(self):
        self.skin = skin_mod.SKINS["cutout"]
        items = [{"category": "很长的分类名称%d" % i, "amount": 100 - i * 9,
                  "count": 1} for i in range(7)]
        self.rows = charts.prepare_rows(items, self.skin)

    def _assert_layout(self, width):
        layout = charts.layout_pie_labels(self.rows, width)
        self.assertEqual(len(layout["labels"]), 7)
        for side in ("left", "right"):
            labels = [l for l in layout["labels"] if l["side"] == side]
            ys = sorted(l["y"] for l in labels)
            for prev, cur in zip(ys, ys[1:]):
                self.assertGreaterEqual(cur - prev, charts.LABEL_GAP - 0.01)
            for y in ys:
                self.assertGreaterEqual(y, 0)
                self.assertLessEqual(y, charts.CHART_HEIGHT)
        for label in layout["labels"]:
            self.assertGreaterEqual(label["text_x"], 0)
            self.assertLessEqual(
                label["text_x"] + label["text_width"], width + 0.01)
            self.assertGreater(label["text_width"], 0)

    def test_layout_fits_wide_and_narrow_columns(self):
        for width in (460, 430, 360, 320, 280, 240):
            with self.subTest(width=width):
                self._assert_layout(width)

    def test_labels_keep_reading_order(self):
        layout = charts.layout_pie_labels(self.rows, 430)
        self.assertEqual([l["index"] for l in layout["labels"]], list(range(7)))
        for label in layout["labels"]:
            self.assertEqual(label["row"]["color"], self.skin.chart[label["index"]])


class ChartInteractionTests(unittest.TestCase):
    """环形图悬停/按下交互：命中、颜色、缓动与图例联动状态。"""

    def setUp(self):
        self.skin = skin_mod.SKINS["cutout"]
        self.rows = charts.prepare_rows([
            {"category": "A", "amount": 25, "count": 1},
            {"category": "B", "amount": 25, "count": 1},
            {"category": "C", "amount": 25, "count": 1},
            {"category": "D", "amount": 25, "count": 1},
        ], self.skin)

    def _point(self, angle, ratio=0.8):
        layout = charts.layout_pie_labels(self.rows, 440)
        cx, cy = layout["center"]
        radius = layout["radius"]
        ring = layout["ring"]
        distance = radius - ring * (1.0 - ratio)
        return (cx + math.cos(math.radians(angle)) * distance,
                cy + math.sin(math.radians(angle)) * distance)

    def test_interaction_parameters_match_spec(self):
        self.assertTrue(5.5 <= charts.HOVER_GROW <= 6.5)
        self.assertTrue(0.05 <= charts.HOVER_LIGHTEN <= 0.07)
        self.assertGreaterEqual(charts.HOVER_OTHER_ALPHA, 0.70)
        self.assertTrue(2.5 <= charts.PRESS_SHRINK <= 3.5)
        self.assertTrue(0.05 <= charts.PRESS_DARKEN <= 0.07)
        self.assertTrue(220 <= charts.HOVER_MS <= 300)
        self.assertTrue(130 <= charts.PRESS_DOWN_MS <= 190)
        self.assertTrue(400 <= charts.RELEASE_MS <= 500)
        self.assertTrue(70 <= charts.CENTER_FADE_OUT_MS <= 120)
        self.assertTrue(140 <= charts.CENTER_FADE_IN_MS <= 200)

    def test_section_at_point_maps_quadrants(self):
        for index, angle in ((0, -45), (1, 45), (2, 135), (3, 225)):
            x, y = self._point(angle)
            with self.subTest(index=index):
                self.assertEqual(
                    charts.section_at_point(self.rows, x, y, 440), index)

    def test_section_at_point_ignores_center_and_outside(self):
        layout = charts.layout_pie_labels(self.rows, 440)
        cx, cy = layout["center"]
        radius = layout["radius"]
        self.assertIsNone(charts.section_at_point(self.rows, cx, cy, 440))
        self.assertIsNone(
            charts.section_at_point(self.rows, cx + radius + 30, cy, 440))

    def test_color_adjust_and_opacity(self):
        self.assertEqual(charts.lighten("#000000", 0.5), "#808080")
        self.assertEqual(charts.darken("#FFFFFF", 0.5), "#808080")
        self.assertEqual(charts.with_opacity("#112233", 0.7), "#B3112233")
        self.assertEqual(charts.with_opacity("#FF112233", 1.0), "#FF112233")

    def test_easing_curves(self):
        self.assertAlmostEqual(charts.ease_out_cubic(0), 0)
        self.assertAlmostEqual(charts.ease_out_cubic(0.5), 0.875)
        self.assertAlmostEqual(charts.ease_out_cubic(1), 1)
        self.assertAlmostEqual(charts.ease_in_out_cubic(0), 0)
        self.assertAlmostEqual(charts.ease_in_out_cubic(0.5), 0.5)
        self.assertAlmostEqual(charts.ease_in_out_cubic(1), 1)
        self.assertLess(charts.ease_in_out_cubic(0.25),
                        charts.ease_out_cubic(0.25))     # 起手更缓
        self.assertAlmostEqual(charts.ease_out_back(0), 0)
        self.assertAlmostEqual(charts.ease_out_back(1), 1)
        peak = max(charts.ease_out_back(i / 100) for i in range(101))
        self.assertGreater(peak, 1.0)                     # 保留回弹
        self.assertLess(peak, 1.06)                       # 回弹幅度收敛

    def test_center_label_alpha_is_applied(self):
        shapes = charts._donut_shapes(
            self.rows, sum(r["amount"] for r in self.rows), self.skin, 440,
            label_index=0, center_alpha=0.5)
        texts = [s for s in shapes if isinstance(s, charts.cv.Text)]
        category = [s for s in texts if s.text == "A"]
        self.assertEqual(len(category), 1)
        self.assertTrue(category[0].style.color.startswith("#80"))
        default = charts._donut_shapes(
            self.rows, sum(r["amount"] for r in self.rows), self.skin, 440,
            center_alpha=0.0)
        default_texts = [s for s in default if isinstance(s, charts.cv.Text)]
        self.assertTrue(all(
            s.style.color.startswith("#00") for s in default_texts[-2:]))

    def test_row_hover_links_chart_sector(self):
        chart = charts.DonutChart(
            self.rows, sum(r["amount"] for r in self.rows), self.skin, 440)
        chart.set_row_hover(1, True)
        self.assertEqual(chart.hover_index, 1)
        self.assertEqual(chart._hover_weights, [0, 1, 0, 0])
        # 图表侧清除不会误清图例来源的悬停
        chart._clear_hover("chart")
        self.assertEqual(chart.hover_index, 1)
        chart.set_row_hover(1, False)
        self.assertIsNone(chart.hover_index)
        self.assertEqual(chart._hover_weights, [0, 0, 0, 0])

    def test_press_down_and_release(self):
        chart = charts.DonutChart(
            self.rows, sum(r["amount"] for r in self.rows), self.skin, 440)
        x, y = self._point(-45)

        class Event:
            local_x = x
            local_y = y

        chart._on_tap_down(Event())
        self.assertEqual(chart._press_index, 0)
        self.assertEqual(chart._press_weights, [1, 0, 0, 0])
        chart._on_tap_up(Event())
        self.assertIsNone(chart._press_index)
        self.assertEqual(chart._press_weights, [0, 0, 0, 0])


class ChartPaletteSettingsTests(unittest.TestCase):
    """自定义配色持久化：共享、重启保留（读库）、可恢复默认。"""

    def setUp(self):
        self._box = Sandbox().__enter__()
        db.init_db()
        self.skin = skin_mod.SKINS["cutout"]
        self.colors = ["#1A2B3C", "#2B3C4D", "#3C4D5E", "#4D5E6F",
                       "#5E6F70", "#6F7081", "#708192"]
        self.other = "#8C877E"

    def tearDown(self):
        self._box.__exit__(None, None, None)

    def test_normalize_color(self):
        self.assertEqual(settings.normalize_color("aabbcc"), "#AABBCC")
        self.assertEqual(settings.normalize_color(" #aAbBcC "), "#AABBCC")
        for value in ("", "#abc", "#GGGGGG", "red", None, 123):
            with self.subTest(value=value):
                self.assertIsNone(settings.normalize_color(value))

    def test_default_is_skin_palette(self):
        self.assertIsNone(settings.chart_palette())
        self.assertEqual(skin_mod.chart_colors(self.skin),
                         (self.skin.chart, self.skin.chart_other))

    def test_save_load_and_restore_default(self):
        settings.set_chart_palette(self.colors, self.other)
        loaded = settings.chart_palette()
        self.assertEqual(loaded, {"colors": self.colors, "other": self.other})
        self.assertEqual(skin_mod.chart_colors(self.skin),
                         (tuple(self.colors), self.other))

        # 读库（模拟重启）：新进程重新读取 setting 仍拿到同一套颜色
        self.assertEqual(settings.get("ui_chart_palette") not in (None, ""), True)

        settings.reset_chart_palette()
        self.assertIsNone(settings.chart_palette())
        self.assertEqual(skin_mod.chart_colors(self.skin),
                         (self.skin.chart, self.skin.chart_other))

    def test_invalid_values_are_rejected_and_fall_back(self):
        with self.assertRaises(ValueError):
            settings.set_chart_palette(self.colors[:-1], self.other)
        with self.assertRaises(ValueError):
            settings.set_chart_palette(self.colors, "green")

        settings.set_("ui_chart_palette", "{not-json")
        with self.assertLogs("moneybook.settings", level="WARNING"):
            self.assertIsNone(settings.chart_palette())

        settings.set_("ui_chart_palette", json.dumps(
            {"colors": self.colors[:-1], "other": self.other}))
        with self.assertLogs("moneybook.settings", level="WARNING"):
            self.assertIsNone(settings.chart_palette())

    def test_breakdown_uses_saved_palette(self):
        settings.set_chart_palette(self.colors, self.other)

        class FakePage:
            width = 1080

        items = [{"category": "C%d" % i, "amount": 100 - i, "count": 1}
                 for i in range(8)]
        breakdown = charts.CategoryBreakdown(
            FakePage(), items, self.skin, readonly=True)
        self.assertEqual([r["color"] for r in breakdown.rows[:6]],
                         self.colors[:6])
        self.assertEqual(breakdown.rows[-1]["color"], self.other)


if __name__ == "__main__":
    unittest.main()
