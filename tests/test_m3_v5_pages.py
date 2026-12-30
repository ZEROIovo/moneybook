"""
tests/test_m3_v5_pages.py — v5 三张表的界面接线验收用例（stdlib unittest，无真实窗口）

覆盖：
  - 收藏夹页「文件」区：bookmark_file 列表文案、移除记录（磁盘副本保留）、
    空态文案、on_show 刷新入口
  - 库存页附件：附件数量写进行内 tooltip、附件弹窗列出/移除记录、on_show 刷新
  - 仪表盘待办小组件：列表、回车新增、勾选完成、删除、计数标题
  - 归档记录视图已在 test_m3_archive_ui.py 覆盖，这里只验证设置页入口存在

图形观感（布局、滚动、按钮位置）仍需 Windows 真机确认。
"""

import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import flet as ft  # noqa: E402

import db  # noqa: E402
from pages import bookmarks, dashboard, inventory  # noqa: E402
from pages import settings as settings_page  # noqa: E402
from services import archive  # noqa: E402
from ui import archive_view, components  # noqa: E402


class FakePage:
    """页面构建用到的 Page 能力：update / overlay / open / run_task / 尺寸。"""

    def __init__(self):
        self.overlay = []
        self.snack_bar = None
        self.opened = []
        self.tasks = []
        self.width = 1080
        self.height = 720
        self.theme_mode = ft.ThemeMode.DARK
        self.platform_brightness = ft.Brightness.DARK

    def update(self):
        pass

    def open(self, control):
        self.opened.append(control)

    def run_task(self, handler):
        self.tasks.append(handler)


class Sandbox:
    def __enter__(self):
        self.dir = tempfile.mkdtemp(prefix="moneybook-v5-pages-")
        self.old = (db.DATA_DIR, db.DB_PATH, db.ATTACHMENTS_DIR)
        db.DATA_DIR = self.dir
        db.DB_PATH = os.path.join(self.dir, "moneybook.db")
        db.ATTACHMENTS_DIR = os.path.join(self.dir, "attachments")
        self.src = os.path.join(self.dir, "src")
        os.makedirs(self.src, exist_ok=True)
        self.old_pos = db.list_archive_log
        return self

    def __exit__(self, *exc):
        db.DATA_DIR, db.DB_PATH, db.ATTACHMENTS_DIR = self.old
        shutil.rmtree(self.dir, ignore_errors=True)

    def source(self, name, data=None):
        path = os.path.join(self.src, name)
        with open(path, "wb") as f:
            f.write(data if data is not None else name.encode("utf-8"))
        return path

    def abs_of(self, rel_path):
        return os.path.join(db.ATTACHMENTS_DIR, *str(rel_path).split("/"))


def walk(control):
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


def texts(control):
    return [c.value for c in find(control, ft.Text)]


def has_text(control, needle):
    return any(needle in (t or "") for t in texts(control))


def labelled_button(control, label):
    for button in find(control, ft.ElevatedButton):
        if button.text == label:
            return button
    return None


class BookmarksFilesTests(unittest.TestCase):

    def setUp(self):
        self.box = Sandbox().__enter__()
        db.init_db()
        self.page = FakePage()
        self.root = bookmarks.build(self.page)
        self.addCleanup(archive_view._OPEN_VIEWS.clear)

    def tearDown(self):
        self.box.__exit__()

    def test_empty_state_and_skin(self):
        self.assertTrue(has_text(self.root, "收藏夹文件"))
        self.assertTrue(has_text(self.root, "收藏夹里还没有文件"))
        self.assertTrue(getattr(self.page, "_mb_skin", None) is not None)

    def test_lists_bookmark_files_with_meta(self):
        result = archive.archive_files([self.box.source("报告.pdf", b"x" * 2048)],
                                       "bookmark_file")
        item = result["items"][0]
        bookmarks.on_show(self.page)                # 与主程序 on_show 同一入口
        self.assertTrue(has_text(self.root, "报告.pdf"))
        self.assertTrue(has_text(self.root, "2 KB"))
        self.assertTrue(os.path.exists(self.box.abs_of(item["rel_path"])))

    def test_remove_keeps_disk_copy(self):
        result = archive.archive_files([self.box.source("报告.pdf")], "bookmark_file")
        item = result["items"][0]
        bookmarks.on_show(self.page)
        deletes = [b for b in find(self.root, ft.IconButton)
                   if b.icon == ft.icons.DELETE_OUTLINE]
        deletes[-1].on_click(None)
        self.assertEqual(db.list_bookmark_files(), [])
        self.assertTrue(os.path.exists(self.box.abs_of(item["rel_path"])),
                        "移除记录不删磁盘副本")
        self.assertTrue(has_text(self.root, "收藏夹里还没有文件"))

    def test_add_button_opens_picker(self):
        picker = [c for c in self.page.overlay if isinstance(c, ft.FilePicker)]
        self.assertEqual(len(picker), 1)
        called = []
        picker[0].pick_files = lambda **kwargs: called.append(kwargs)
        labelled_button(self.root, "添加文件").on_click(None)
        self.assertTrue(called)
        self.assertTrue(called[0].get("allow_multiple"))


class InventoryAttachmentTests(unittest.TestCase):

    def setUp(self):
        self.box = Sandbox().__enter__()
        db.init_db()
        db.add_inventory("数据线", 2, "根", "抽屉", 0, None)
        self.item_id = db.list_inventory()[0]["id"]
        self.page = FakePage()
        self.root = inventory.build(self.page)

    def tearDown(self):
        self.box.__exit__()

    def attach(self, name="说明书.pdf"):
        return archive.archive_files([self.box.source(name)], "inventory_attachment",
                                     item_id=self.item_id)

    def test_tooltip_shows_attachment_count(self):
        buttons = [b for b in find(self.root, ft.IconButton)
                   if b.icon == ft.icons.ATTACH_FILE]
        self.assertEqual(len(buttons), 1)
        self.assertIn("0", buttons[0].tooltip)
        self.attach()
        inventory.on_show(self.page)
        buttons = [b for b in find(self.root, ft.IconButton)
                   if b.icon == ft.icons.ATTACH_FILE]
        self.assertIn("1", buttons[0].tooltip)

    def test_dialog_lists_and_removes_attachment(self):
        result = self.attach()
        inventory.on_show(self.page)
        button = [b for b in find(self.root, ft.IconButton)
                  if b.icon == ft.icons.ATTACH_FILE][0]
        button.on_click(None)
        dlg = self.page.opened[-1]
        self.assertIn("附件 · 数据线", texts(dlg))
        self.assertTrue(has_text(dlg, "说明书.pdf"))
        delete = [b for b in find(dlg, ft.IconButton)
                  if b.icon == ft.icons.DELETE_OUTLINE][0]
        delete.on_click(None)
        self.assertEqual(db.list_inventory_attachments(self.item_id), [])
        self.assertTrue(os.path.exists(self.box.abs_of(result["items"][0]["rel_path"])),
                        "移除附件记录不删磁盘文件")
        self.assertTrue(has_text(dlg, "这个物品还没有附件"))


class DashboardTodoTests(unittest.TestCase):

    def setUp(self):
        self.box = Sandbox().__enter__()
        db.init_db()
        self.page = FakePage()
        self.root = dashboard.build(self.page)

    def tearDown(self):
        self.box.__exit__()

    def todo_input(self):
        for field in find(self.root, ft.TextField):
            if field.hint_text and "待办" in field.hint_text:
                return field
        raise AssertionError("找不到待办输入框")

    def test_empty_state(self):
        self.assertTrue(has_text(self.root, "待办"))
        self.assertTrue(has_text(self.root, "暂无待办"))

    def test_add_via_submit(self):
        field = self.todo_input()
        field.value = "交实验报告"
        field.on_submit(None)
        self.assertEqual([t["text"] for t in db.list_todos()], ["交实验报告"])
        self.assertEqual(field.value, "", "提交后清空输入框")
        self.assertTrue(has_text(self.root, "交实验报告"))
        self.assertTrue(has_text(self.root, "0/1"))

    def test_toggle_done_updates_title(self):
        db.add_todo("买打印纸")
        dashboard.on_show(self.page)
        box = find(self.root, ft.Checkbox)[0]
        box.value = True
        box.on_change(None)
        self.assertEqual(db.todo_stats(), {"open": 0, "done": 1, "total": 1})
        self.assertTrue(has_text(self.root, "1/1"))
        self.assertTrue(has_text(self.root, "暂无待办"))

    def test_delete_removes_todo(self):
        db.add_todo("还书")
        dashboard.on_show(self.page)
        close = [b for b in find(self.root, ft.IconButton)
                 if b.icon == ft.icons.CLOSE][0]
        close.on_click(None)
        self.assertEqual(db.list_todos(), [])
        self.assertTrue(has_text(self.root, "暂无待办"))

    def test_shows_due_date(self):
        db.add_todo("期末复习", "2026-12-31")
        dashboard.on_show(self.page)
        self.assertTrue(has_text(self.root, "2026-12-31"))


class SettingsArchiveEntryTests(unittest.TestCase):

    def setUp(self):
        self.box = Sandbox().__enter__()
        db.init_db()
        self.page = FakePage()
        self.root = settings_page.build(self.page)

    def tearDown(self):
        self.box.__exit__()

    def test_entry_row_and_counts(self):
        self.assertTrue(has_text(self.root, "归档记录与撤销"))
        button = [b for b in find(self.root, ft.TextButton)
                  if b.text == "归档记录"]
        self.assertEqual(len(button), 1)
        self.assertTrue(has_text(self.root, "可撤销 0 条"))

    def test_entry_opens_dialog(self):
        button = [b for b in find(self.root, ft.TextButton)
                  if b.text == "归档记录"][0]
        button.on_click(None)
        self.assertTrue(self.page.opened)
        self.assertIn("归档记录", texts(self.page.opened[-1]))
        archive_view._OPEN_VIEWS.clear()


class OpenPathTests(unittest.TestCase):

    def test_missing_path_returns_false(self):
        self.assertFalse(components.open_path(None))
        self.assertFalse(components.open_path("/no/such/file.pdf"))


if __name__ == "__main__":
    unittest.main()
