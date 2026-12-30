"""
tests/test_m3_settings_ui.py — 设置页验收用例（stdlib unittest，无真实窗口）

用 FakePage 承载 pages.settings.build()，覆盖：
  - 页面结构：build(page) 返回可滚动 Column，FilePicker 挂到 overlay
  - 节奏条：rhythm_basis / rhythm_show_formula 改动立即落库
  - 密码本：查看时长、剪贴板清空时长（0 需二次确认，取消保持原值）、
    自动锁阈值范围校验与落库
  - 归档：四个开关/下拉与四个数字项的读写与夹取
  - 备份/还原：FilePicker 回调 → 后台任务 → zip 真实产出；还原确认后覆盖数据库
  - 存储：db.journal_status() 正常与降级两种文案
  - on_show 重新读取设置（备份还原后刷新用）

图形界面观感仍需 Windows 真机确认；本文件只验证接线与数据流。
"""

import asyncio
import os
import shutil
import sys
import tempfile
import unittest
import unittest.mock
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import flet as ft  # noqa: E402

import db  # noqa: E402
import settings  # noqa: E402
from pages import settings as settings_page  # noqa: E402


class FakePage:
    """只实现设置页用到的 Page 能力：update / open / overlay / run_task。"""

    def __init__(self):
        self.overlay = []
        self.snack_bar = None
        self.opened = []
        self.tasks = []
        self.theme_mode = ft.ThemeMode.DARK
        self.platform_brightness = ft.Brightness.DARK

    def update(self):
        pass

    def open(self, dlg):
        self.opened.append(dlg)

    def run_task(self, handler):
        self.tasks.append(handler)


class Sandbox:
    def __enter__(self):
        self.dir = tempfile.mkdtemp(prefix="moneybook-settings-")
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


def walk(control):
    """深度遍历控件树（Flet 控件把子控件放在 controls/content/actions 等字段）。"""
    yield control
    for attr in ("controls", "content", "actions", "title", "leading", "trailing"):
        value = getattr(control, attr, None)
        if isinstance(value, list):
            for item in value:
                yield from walk(item)
        elif isinstance(value, ft.Control):
            yield from walk(value)


def find(control, cls):
    return [c for c in walk(control) if isinstance(c, cls)]


def by_value(controls, value):
    for control in controls:
        if str(control.value) == str(value):
            return control
    raise AssertionError("找不到值为 %s 的控件" % value)


class SettingsPageTests(unittest.TestCase):

    def setUp(self):
        self.box = Sandbox().__enter__()
        db.init_db()

    def tearDown(self):
        self.box.__exit__()

    def build(self):
        page = FakePage()
        root = settings_page.build(page)
        return page, root

    # ---------- 结构 ----------

    def test_build_returns_scrollable_page_with_pickers(self):
        page, root = self.build()
        self.assertIsInstance(root, ft.Column)
        self.assertEqual(root.scroll, ft.ScrollMode.AUTO)
        self.assertEqual(len(page.overlay), 2, "备份 / 还原各一个 FilePicker")
        titles = [c.value for c in find(root, ft.Text)]
        for expected in ("设置", "仪表盘节奏条", "密码本", "拖入归档",
                         "备份与还原", "存储"):
            self.assertIn(expected, titles)

    # ---------- 节奏条 ----------

    def test_rhythm_basis_and_formula_persist(self):
        page, root = self.build()
        drops = find(root, ft.Dropdown)
        basis = [d for d in drops if any(o.key == "auto" for o in d.options)][0]
        self.assertEqual(basis.value, "auto")

        basis.value = "balance"
        basis.on_change(None)
        self.assertEqual(settings.rhythm_basis(), "balance")

        switches = find(root, ft.Switch)
        # 顺序约定：0=节奏条开关 1=公式显示 2=归档总开关 3=归档前确认 4=相同文件提示
        switches[0].value = False
        switches[0].on_change(None)
        self.assertFalse(settings.rhythm_enabled())

        switches[1].value = False
        switches[1].on_change(None)
        self.assertFalse(settings.rhythm_show_formula())

    # ---------- 密码本 ----------

    def test_reveal_seconds_persist(self):
        page, root = self.build()
        drops = find(root, ft.Dropdown)
        reveal = [d for d in drops if [o.key for o in d.options] == ["5", "10", "30"]][0]
        self.assertEqual(reveal.value, "10")
        reveal.value = "30"
        reveal.on_change(None)
        self.assertEqual(settings.secret_reveal_sec(), 30)
        self.assertEqual(reveal.value, "30")

    def test_clip_clear_zero_needs_confirmation(self):
        page, root = self.build()
        drops = find(root, ft.Dropdown)
        clip = [d for d in drops if any(o.key == "120" for o in d.options)][0]
        self.assertEqual(clip.value, "30")

        # 选「关闭」先弹确认；取消则保持原值
        clip.value = "0"
        clip.on_change(None)
        self.assertEqual(len(page.opened), 1)
        page.opened[-1].actions[0].on_click(None)
        self.assertEqual(settings.secret_clip_clear_sec(), 30)
        self.assertEqual(clip.value, "30")

        # 确认后才写入 0
        clip.value = "0"
        clip.on_change(None)
        page.opened[-1].actions[1].on_click(None)
        self.assertEqual(settings.secret_clip_clear_sec(), 0)

        # 非 0 选项直接生效，不弹窗
        clip.value = "15"
        clip.on_change(None)
        self.assertEqual(settings.secret_clip_clear_sec(), 15)
        self.assertEqual(len(page.opened), 2)

    def test_autolock_field_validates_range(self):
        page, root = self.build()
        fields = find(root, ft.TextField)
        field = by_value(fields, settings.secret_auto_lock_sec())
        self.assertEqual(field.value, "300")

        field.value = "10"                 # 小于下限：只标错、不落库
        field.on_blur(None)
        self.assertIsNotNone(field.error_text)
        self.assertEqual(settings.secret_auto_lock_sec(), 300)

        field.value = "120"
        field.on_blur(None)
        self.assertFalse(field.error_text)
        self.assertEqual(settings.secret_auto_lock_sec(), 120)

        field.value = "999999"             # 超上限：同样只标错
        field.on_submit(None)
        self.assertIsNotNone(field.error_text)
        self.assertEqual(settings.secret_auto_lock_sec(), 120)

    # ---------- 拖入归档 ----------

    def test_archive_switches_and_mode_persist(self):
        page, root = self.build()
        switches = find(root, ft.Switch)
        # 0=节奏条 1=公式显示 2=归档总开关 3=归档前确认 4=相同文件提示
        switches[2].value = True
        switches[2].on_change(None)
        switches[3].value = False
        switches[3].on_change(None)
        switches[4].value = False
        switches[4].on_change(None)
        self.assertTrue(settings.archive_enabled())
        self.assertFalse(settings.archive_ask_before())
        self.assertFalse(settings.archive_duplicate_check())

        drops = find(root, ft.Dropdown)
        mode = [d for d in drops if any(o.key == "move" for o in d.options)][0]
        self.assertEqual(mode.value, "copy")
        mode.value = "move"
        mode.on_change(None)
        self.assertEqual(settings.archive_mode(), "move")

    def test_archive_numbers_clamp(self):
        page, root = self.build()
        fields = find(root, ft.TextField)

        file_mb = by_value(fields, settings.archive_max_file_mb())
        file_mb.value = "0"                # 低于下限：标错、不写
        file_mb.on_blur(None)
        self.assertIsNotNone(file_mb.error_text)
        self.assertEqual(settings.archive_max_file_mb(), 200)

        file_mb.value = "300"
        file_mb.on_blur(None)
        self.assertEqual(settings.archive_max_file_mb(), 300)

        # 单次上限不得小于单文件上限：写入 100 会被夹回 300，并回填输入框
        batch = by_value(fields, 1024)
        batch.value = "100"
        batch.on_blur(None)
        self.assertEqual(settings.archive_max_batch_mb(), 300)
        self.assertEqual(batch.value, "300")

        days = by_value(fields, settings.archive_undo_days())
        days.value = "3650"
        days.on_blur(None)
        self.assertEqual(settings.archive_undo_days(), 3650)

        limit = by_value(fields, 50)
        limit.value = "1000"
        limit.on_blur(None)
        self.assertEqual(settings.archive_undo_limit(), 1000)

    # ---------- 备份 / 还原 ----------

    def test_backup_picker_writes_zip(self):
        page, _root = self.build()
        dest = self.box.path("backup.zip")
        page.overlay[0].on_result(SimpleNamespace(path=dest))
        self.assertEqual(len(page.tasks), 1)

        asyncio.run(page.tasks.pop()())
        self.assertTrue(os.path.isfile(dest))
        self.assertIn("已备份到", page.snack_bar.content.value)

    def test_restore_confirm_replaces_database(self):
        page, _root = self.build()
        dest = self.box.path("backup.zip")
        page.overlay[0].on_result(SimpleNamespace(path=dest))
        asyncio.run(page.tasks.pop()())

        db.add_todo("还原后应消失")
        self.assertEqual(len(db.list_todos()), 1)

        # 选中备份 → 弹确认；取消不还原
        page.overlay[1].on_result(SimpleNamespace(files=[SimpleNamespace(path=dest)]))
        self.assertEqual(len(page.opened), 1)
        page.opened[-1].actions[0].on_click(None)
        self.assertEqual(len(page.tasks), 0)
        self.assertEqual(len(db.list_todos()), 1)

        # 再选一次并确认 → 后台还原
        page.overlay[1].on_result(SimpleNamespace(files=[SimpleNamespace(path=dest)]))
        page.opened[-1].actions[1].on_click(None)
        asyncio.run(page.tasks.pop()())
        self.assertEqual(db.list_todos(), [])
        self.assertIn("已还原", page.snack_bar.content.value)

    def test_file_picker_cancel_is_noop(self):
        page, _root = self.build()
        page.overlay[0].on_result(SimpleNamespace(path=None))
        page.overlay[1].on_result(SimpleNamespace(files=None))
        self.assertEqual(page.tasks, [])
        self.assertEqual(page.opened, [])

    # ---------- 存储状态 ----------

    def test_journal_status_normal(self):
        _page, root = self.build()
        texts = [c.value for c in find(root, ft.Text)]
        self.assertIn("日志模式：WAL（正常）", texts)

    def test_journal_status_fallback_notice(self):
        with unittest.mock.patch.object(
                db, "journal_status",
                return_value={"mode": "delete", "fallback": True}):
            _page, root = self.build()
        texts = [c.value for c in find(root, ft.Text)]
        self.assertIn("日志模式已降级为 delete", texts)
        joined = " ".join(t for t in texts if isinstance(t, str))
        self.assertIn("本机磁盘", joined)

    def test_on_show_reloads_values(self):
        page, root = self.build()
        settings.set_rhythm_basis("budget")
        settings.set_secret_reveal_sec(5)
        settings.set_archive_max_file_mb(50)

        settings_page.on_show(page)

        drops = find(root, ft.Dropdown)
        basis = [d for d in drops if any(o.key == "auto" for o in d.options)][0]
        reveal = [d for d in drops if [o.key for o in d.options] == ["5", "10", "30"]][0]
        fields = find(root, ft.TextField)
        self.assertEqual(basis.value, "budget")
        self.assertEqual(reveal.value, "5")
        self.assertTrue(any(str(f.value) == "50" for f in fields))


if __name__ == "__main__":
    unittest.main(verbosity=2)
