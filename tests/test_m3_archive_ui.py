"""
tests/test_m3_archive_ui.py — 归档记录视图与撤销入口验收用例
（stdlib unittest，无真实窗口）

覆盖：
  纯逻辑（ui/archive_view.py）
    - size_text / when_text 文案格式化
    - record_view 四种状态：可撤销 / 已撤销 / 超过保留期 / 目标已删除
    - group_records 按 batch_id 分组、计数、summary、「撤销整批」可用条件
  撤销（archive.undo_archive / undo_batch 的保留期与文案包装）
    - 单条撤销：删记录 + 删归档副本 + 写 undone_at，源文件不动
    - 整批撤销、重复撤销幂等、超期拒绝、记录不存在、delete_files=False
  界面接线（FakePage，仅验证控件树与回调）
    - 对话框结构、记录行文案、点「撤销」/「撤销整批」、切换「显示已撤销」
    - ui.components.toast 带动作按钮时默认停留 8 秒

图形观感（对话框尺寸/滚动/按钮位置）仍需 Windows 真机确认。
"""

import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import flet as ft  # noqa: E402

import db  # noqa: E402
import settings  # noqa: E402
from services import archive  # noqa: E402
from ui import archive_view, components  # noqa: E402


class Sandbox:
    """把 db 的三个路径全局量指向临时目录（与 test_m3_archive 同一套做法）。"""

    def __enter__(self):
        self.dir = tempfile.mkdtemp(prefix="moneybook-arch-ui-")
        self.old = (db.DATA_DIR, db.DB_PATH, db.ATTACHMENTS_DIR)
        db.DATA_DIR = self.dir
        db.DB_PATH = os.path.join(self.dir, "moneybook.db")
        db.ATTACHMENTS_DIR = os.path.join(self.dir, "attachments")
        self.src = os.path.join(self.dir, "src")
        os.makedirs(self.src, exist_ok=True)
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


class FakePage:
    """只实现对话框用到的 Page 能力：update / open / snack_bar。"""

    def __init__(self):
        self.snack_bar = None
        self.opened = []
        self.overlay = []

    def update(self):
        pass

    def open(self, control):
        self.opened.append(control)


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


def buttons(control, label):
    return [b for b in find(control, ft.TextButton) if b.text == label]


# ---------------------------------------------------------------
# 纯逻辑
# ---------------------------------------------------------------

class RecordFormatTests(unittest.TestCase):

    def test_size_text(self):
        self.assertEqual(archive_view.size_text(0), "0 B")
        self.assertEqual(archive_view.size_text(999), "999 B")
        self.assertEqual(archive_view.size_text(2048), "2 KB")
        self.assertEqual(archive_view.size_text(5 * 1024 * 1024), "5.0 MB")
        self.assertEqual(archive_view.size_text(2 * 1024 ** 3), "2.00 GB")
        self.assertEqual(archive_view.size_text(None), "0 B")
        self.assertEqual(archive_view.size_text("bad"), "")

    def test_when_text(self):
        self.assertEqual(archive_view.when_text("2026-12-30T10:20:33"), "12-30 10:20")
        self.assertEqual(archive_view.when_text("2026-12-30 10:20:33"), "12-30 10:20")
        self.assertEqual(archive_view.when_text("2026-12-30T10:20:33", True),
                         "2026-12-30 10:20")
        self.assertEqual(archive_view.when_text(""), "")

    def _row(self, **kwargs):
        base = {
            "id": 1, "kind": "bookmark_file", "target_id": 2,
            "batch_id": "20261230-abcdef12", "rel_path": "archive/bookmarks/x.pdf",
            "original_name": "报告.pdf", "size": 2048,
            "created_at": "2026-12-30T10:20:33", "undone_at": None,
            "target_exists": 1,
        }
        base.update(kwargs)
        return base

    def test_record_view_state_active(self):
        now = datetime(2026, 12, 30, 12, 0, 0)
        item = archive_view.record_view(self._row(), now=now, days=30)
        self.assertEqual(item["state"], "active")
        self.assertEqual(item["state_text"], "可撤销")
        self.assertTrue(item["can_undo"])
        self.assertEqual(item["kind_text"], "收藏夹 · 文件")
        self.assertEqual(item["size_text"], "2 KB")
        self.assertEqual(item["name"], "报告.pdf")

    def test_record_view_state_undone(self):
        now = datetime(2026, 12, 30, 12, 0, 0)
        item = archive_view.record_view(
            self._row(undone_at="2026-12-30T11:00:00"), now=now, days=30)
        self.assertEqual(item["state"], "undone")
        self.assertEqual(item["state_text"], "已撤销")
        self.assertFalse(item["can_undo"])

    def test_record_view_state_expired(self):
        now = datetime(2027, 1, 2, 12, 0, 0)
        item = archive_view.record_view(self._row(), now=now, days=1)
        self.assertEqual(item["state"], "expired")
        self.assertEqual(item["state_text"], "超过保留期")
        self.assertFalse(item["can_undo"])

    def test_record_view_state_target_missing(self):
        now = datetime(2026, 12, 30, 12, 0, 0)
        item = archive_view.record_view(self._row(target_exists=0), now=now, days=30)
        self.assertEqual(item["state"], "target_missing")
        self.assertEqual(item["state_text"], "目标已删除")
        self.assertTrue(item["can_undo"], "目标已删仍允许撤销以清理日志")

    def test_group_records_by_batch(self):
        now = datetime(2026, 12, 30, 12, 0, 0)
        rows = [
            self._row(id=3, batch_id="b1", original_name="c.pdf"),
            self._row(id=2, batch_id="b1", original_name="b.pdf"),
            self._row(id=1, batch_id="b2", original_name="a.pdf",
                      kind="inventory_attachment"),
        ]
        groups = archive_view.group_records(rows, now=now, days=30)
        self.assertEqual(len(groups), 2)
        self.assertEqual(groups[0]["batch_id"], "b1")
        self.assertEqual(groups[0]["count"], 2)
        self.assertTrue(groups[0]["can_batch"])
        self.assertIn("收藏夹 · 文件", groups[0]["summary"])
        self.assertIn("2 个文件", groups[0]["summary"])
        self.assertEqual(groups[1]["kind_text"], "库存附件")
        self.assertFalse(groups[1]["can_batch"], "单条不显示撤销整批")

    def test_group_records_without_batch_not_merged(self):
        rows = [self._row(id=1, batch_id=""), self._row(id=2, batch_id="")]
        groups = archive_view.group_records(rows, days=30)
        self.assertEqual(len(groups), 2)
        self.assertFalse(groups[0]["can_batch"])

    def test_group_records_counts_undone(self):
        rows = [
            self._row(id=2, batch_id="b1"),
            self._row(id=1, batch_id="b1", undone_at="2026-12-30T11:00:00"),
        ]
        group = archive_view.group_records(rows, days=30)[0]
        self.assertEqual(group["count"], 2)
        self.assertEqual(group["active"], 1)
        self.assertEqual(group["undone"], 1)
        self.assertTrue(group["can_batch"])


class RetentionTests(unittest.TestCase):

    def setUp(self):
        self.box = Sandbox().__enter__()
        db.init_db()

    def tearDown(self):
        self.box.__exit__()

    def test_within_retention_boundaries(self):
        now = datetime(2026, 12, 30, 12, 0, 0)
        self.assertTrue(archive.within_retention("2026-12-29T12:00:00", now, 30))
        self.assertFalse(archive.within_retention("2026-11-01T12:00:00", now, 30))
        self.assertTrue(archive.within_retention("2026-11-01T12:00:00", now, 0),
                        "0 天表示不限制")
        self.assertTrue(archive.within_retention("坏时间", now, 30),
                        "解析不了不阻断撤销")
        self.assertEqual(archive.retention_days(), settings.archive_undo_days())


# ---------------------------------------------------------------
# 撤销
# ---------------------------------------------------------------

class UndoNowTests(unittest.TestCase):

    def setUp(self):
        self.box = Sandbox().__enter__()
        db.init_db()

    def tearDown(self):
        self.box.__exit__()

    def archive_once(self, names=("报告.pdf",), kind="bookmark_file", item_id=None):
        paths = [self.box.source(name) for name in names]
        return archive.archive_files(paths, kind, item_id=item_id,
                                     batch_id=archive.new_batch_id())

    def backdate_log(self, days):
        old = (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")
        with db.transaction() as c:
            c.execute("UPDATE archive_log SET created_at=?", (old,))
        return old

    def test_undo_single_removes_record_and_copy(self):
        result = self.archive_once()
        item = result["items"][0]
        outcome = archive_view.undo_now(log_id=item["log_id"])
        self.assertTrue(outcome["ok"], outcome)
        self.assertEqual(outcome["message"], "已撤销这条归档")
        self.assertEqual(db.list_bookmark_files(), [])
        self.assertFalse(os.path.exists(self.box.abs_of(item["rel_path"])))
        self.assertTrue(db.get_archive_log(item["log_id"])["undone_at"])
        self.assertTrue(os.path.exists(os.path.join(self.box.src, "报告.pdf")),
                        "源文件不动")

    def test_undo_batch_removes_all_in_batch(self):
        result = self.archive_once(["a.txt", "b.txt"])
        outcome = archive_view.undo_now(batch_id=result["batch_id"])
        self.assertTrue(outcome["ok"], outcome)
        self.assertIn("已撤销 2 个归档文件", outcome["message"])
        self.assertEqual(db.list_bookmark_files(), [])
        self.assertEqual([r for r in db.list_archive_log(limit=None, include_undone=True)
                          if not r["undone_at"]], [])

    def test_undo_twice_is_idempotent(self):
        result = self.archive_once()
        batch = result["batch_id"]
        self.assertTrue(archive_view.undo_now(batch_id=batch)["ok"])
        again = archive_view.undo_now(batch_id=batch)
        self.assertTrue(again["ok"])
        self.assertTrue(again["already"])
        self.assertIn("已经撤销过", again["message"])

    def test_undo_refused_after_retention(self):
        result = self.archive_once()
        item = result["items"][0]
        self.backdate_log(settings.archive_undo_days() + 1)
        outcome = archive_view.undo_now(log_id=item["log_id"])
        self.assertFalse(outcome["ok"])
        self.assertTrue(outcome.get("expired"))
        self.assertIn("超过撤销保留期", outcome["error"])
        self.assertEqual(len(db.list_bookmark_files()), 1, "超期不动数据")
        self.assertTrue(os.path.exists(self.box.abs_of(item["rel_path"])))

    def test_undo_missing_record(self):
        outcome = archive_view.undo_now(log_id=999)
        self.assertFalse(outcome["ok"])
        self.assertIn("已不存在", outcome["error"])

    def test_undo_without_target(self):
        outcome = archive_view.undo_now()
        self.assertFalse(outcome["ok"])

    def test_undo_keep_files(self):
        result = self.archive_once()
        item = result["items"][0]
        outcome = archive_view.undo_now(log_id=item["log_id"], delete_files=False)
        self.assertTrue(outcome["ok"], outcome)
        self.assertEqual(db.list_bookmark_files(), [])
        self.assertTrue(os.path.exists(self.box.abs_of(item["rel_path"])),
                        "delete_files=False 时副本保留")

    def test_undo_inventory_attachment(self):
        db.add_inventory("数据线", 1)
        item_id = db.list_inventory()[0]["id"]
        result = self.archive_once(["说明书.pdf"], kind="inventory_attachment",
                                   item_id=item_id)
        entry = result["items"][0]
        self.assertEqual(len(db.list_inventory_attachments(item_id)), 1)
        outcome = archive_view.undo_now(log_id=entry["log_id"])
        self.assertTrue(outcome["ok"], outcome)
        self.assertEqual(db.list_inventory_attachments(item_id), [])
        self.assertFalse(os.path.exists(self.box.abs_of(entry["rel_path"])))


# ---------------------------------------------------------------
# 对话框接线
# ---------------------------------------------------------------

class ArchiveDialogTests(unittest.TestCase):

    def setUp(self):
        self.box = Sandbox().__enter__()
        db.init_db()
        archive_view._OPEN_VIEWS.clear()
        self.page = FakePage()
        from ui import skin as skin_mod
        self.skin = skin_mod.current()

    def tearDown(self):
        archive_view._OPEN_VIEWS.clear()
        self.box.__exit__()

    def archive_once(self, names=("报告.pdf",)):
        paths = [self.box.source(name) for name in names]
        return archive.archive_files(paths, "bookmark_file")

    def open_dialog(self, on_changed=None):
        return archive_view.open_archive_dialog(self.page, self.skin,
                                                on_changed=on_changed)

    def test_dialog_structure_and_empty_state(self):
        dlg = self.open_dialog()
        self.assertIn(dlg, self.page.opened)
        self.assertIn("归档记录", texts(dlg))
        self.assertTrue(any("还没有归档记录" in (t or "") for t in texts(dlg)))
        hint = [t for t in texts(dlg) if "撤销保留期" in (t or "")]
        self.assertEqual(len(hint), 1)
        self.assertIn(str(archive.retention_days()), hint[0])

    def test_dialog_lists_records_with_undo_buttons(self):
        self.archive_once(["a.txt", "b.txt"])
        dlg = self.open_dialog()
        self.assertIn("a.txt", texts(dlg))
        self.assertIn("b.txt", texts(dlg))
        self.assertEqual(len(buttons(dlg, "撤销")), 2)
        self.assertEqual(len(buttons(dlg, "撤销整批")), 1)
        self.assertTrue(any("收藏夹 · 文件" in (t or "") for t in texts(dlg)))

    def test_click_undo_single(self):
        result = self.archive_once()
        dlg = self.open_dialog()
        buttons(dlg, "撤销")[0].on_click(None)
        self.assertEqual(db.list_bookmark_files(), [], "点撤销后记录被删")
        self.assertTrue(db.get_archive_log(result["items"][0]["log_id"])["undone_at"])
        self.assertIsNotNone(self.page.snack_bar)
        self.assertIn("已撤销", self.page.snack_bar.content.value)

    def test_click_undo_batch(self):
        result = self.archive_once(["a.txt", "b.txt"])
        self.open_dialog()
        dlg = self.page.opened[-1]
        buttons(dlg, "撤销整批")[0].on_click(None)
        self.assertEqual(db.list_bookmark_files(), [])
        undone = [r for r in db.list_archive_batch(result["batch_id"], include_undone=True)
                  if r["undone_at"]]
        self.assertEqual(len(undone), 2)

    def test_toggle_shows_undone_records(self):
        result = self.archive_once()
        archive_view.undo_now(batch_id=result["batch_id"])
        dlg = self.open_dialog()
        self.assertNotIn("已撤销", texts(dlg))
        switch = find(dlg, ft.Switch)[0]
        switch.value = True
        switch.on_change(None)
        self.assertIn("已撤销", texts(dlg))
        self.assertEqual(buttons(dlg, "撤销"), [], "已撤销行不再提供撤销")

    def test_on_changed_called_after_undo(self):
        self.archive_once()
        calls = []
        dlg = self.open_dialog(on_changed=lambda: calls.append(1))
        buttons(dlg, "撤销")[0].on_click(None)
        self.assertEqual(calls, [1])

    def test_refresh_views_updates_open_dialog(self):
        result = self.archive_once()
        dlg = self.open_dialog()
        self.assertIn("报告.pdf", texts(dlg))
        archive_view.undo_now(batch_id=result["batch_id"])
        archive_view.refresh_views()
        self.assertNotIn("报告.pdf", texts(dlg))
        self.assertNotIn("报告.pdf", texts(self.page.opened[-1]))


# ---------------------------------------------------------------
# toast 动作
# ---------------------------------------------------------------

class ToastActionTests(unittest.TestCase):

    def setUp(self):
        self.box = Sandbox().__enter__()
        db.init_db()
        self.page = FakePage()

    def tearDown(self):
        self.box.__exit__()

    def test_default_success_toast_duration(self):
        components.toast(self.page, "已归档")
        self.assertEqual(self.page.snack_bar.duration, 3000)
        self.assertIsNone(self.page.snack_bar.action)

    def test_action_toast_keeps_eight_seconds(self):
        fired = []
        components.toast(self.page, "已归档 2 个文件", action_label="撤销",
                         on_action=lambda: fired.append(1))
        self.assertEqual(self.page.snack_bar.action, "撤销")
        self.assertEqual(self.page.snack_bar.duration, 8000)
        self.page.snack_bar.on_action(None)
        self.assertEqual(fired, [1])

    def test_error_toast_keeps_six_seconds(self):
        components.toast(self.page, "失败了", kind="error")
        self.assertEqual(self.page.snack_bar.duration, 6000)


if __name__ == "__main__":
    unittest.main()
