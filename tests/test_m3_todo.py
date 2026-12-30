"""
tests/test_m3_todo.py — schema v5 `todo` 数据层验收用例（stdlib unittest，无需 GUI）

覆盖（ADR-013 §2.3.1）：
  - 新增待办：默认未完成、done_at 为空、created_at 为秒级 ISO
  - 内容为空 / 超长、到期日非法：抛 ValidationError 且库中不落脏数据
  - 列表排序：到期日升序、无到期日排最后、已完成默认不返回
  - 勾选 / 取消勾选：done_at 写入与清空；重复勾选不改写首次完成时刻
  - update_todo 字段白名单、删除、todo_stats 计数（小部件「3/5」）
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


class Sandbox:
    """把 db 的三个路径全局量指向临时目录，测试之间互不影响。"""

    def __enter__(self):
        self.dir = tempfile.mkdtemp(prefix="moneybook-todo-")
        self.old = (db.DATA_DIR, db.DB_PATH, db.ATTACHMENTS_DIR)
        db.DATA_DIR = self.dir
        db.DB_PATH = os.path.join(self.dir, "moneybook.db")
        db.ATTACHMENTS_DIR = os.path.join(self.dir, "attachments")
        return self

    def __exit__(self, *exc):
        db.DATA_DIR, db.DB_PATH, db.ATTACHMENTS_DIR = self.old
        shutil.rmtree(self.dir, ignore_errors=True)


def all_todos():
    with db.conn() as c:
        return [dict(r) for r in c.execute("SELECT * FROM todo ORDER BY id")]


class TodoDataLayerTests(unittest.TestCase):

    def setUp(self):
        self.box = Sandbox().__enter__()
        db.init_db()

    def tearDown(self):
        self.box.__exit__()

    def test_add_todo_defaults(self):
        tid = db.add_todo("交网费")
        self.assertIsInstance(tid, int)
        row = db.get_todo(tid)
        self.assertEqual(row["text"], "交网费")
        self.assertIsNone(row["due_date"])
        self.assertEqual(row["done"], 0)
        self.assertIsNone(row["done_at"])
        self.assertRegex(row["created_at"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$")

    def test_due_date_accepts_date_object_and_separators(self):
        first = db.add_todo("交网费", date(2026, 12, 31))
        second = db.add_todo("买洗衣液", "2027/1/5")
        self.assertEqual(db.get_todo(first)["due_date"], "2026-12-31")
        self.assertEqual(db.get_todo(second)["due_date"], "2027-01-05")

    def test_text_is_trimmed(self):
        tid = db.add_todo("  还《线代》  ")
        self.assertEqual(db.get_todo(tid)["text"], "还《线代》")

    def test_rejects_empty_and_too_long_text(self):
        for bad in (None, "", "   ", "\n\t"):
            with self.assertRaises(db.ValidationError):
                db.add_todo(bad)
        with self.assertRaises(db.ValidationError):
            db.add_todo("字" * (db.TODO_TEXT_MAX + 1))
        self.assertEqual(all_todos(), [])

    def test_rejects_invalid_due_date(self):
        for bad in ("2026-13-01", "2026-02-30", "明天"):
            with self.assertRaises(db.ValidationError):
                db.add_todo("交网费", bad)
        self.assertEqual(all_todos(), [])

    def test_list_orders_by_due_date_with_null_last(self):
        later = db.add_todo("交网费", "2027-01-10")
        sooner = db.add_todo("还书", "2026-12-31")
        no_due = db.add_todo("买洗衣液")
        self.assertEqual([r["id"] for r in db.list_todos()], [sooner, later, no_due])

    def test_list_excludes_done_by_default(self):
        open_id = db.add_todo("交网费")
        done_id = db.add_todo("买洗衣液")
        db.set_todo_done(done_id, True)
        self.assertEqual([r["id"] for r in db.list_todos()], [open_id])
        rows = db.list_todos(include_done=True)
        self.assertEqual([r["id"] for r in rows], [open_id, done_id])
        self.assertEqual(rows[-1]["done"], 1)

    def test_list_limit_for_widget(self):
        for text in ("一", "二", "三", "四"):
            db.add_todo(text)
        rows = db.list_todos(limit=3)
        self.assertEqual(len(rows), 3)
        self.assertEqual([r["text"] for r in rows], ["一", "二", "三"])

    def test_set_done_writes_and_clears_done_at(self):
        tid = db.add_todo("交网费")
        self.assertTrue(db.set_todo_done(tid, True))
        row = db.get_todo(tid)
        self.assertEqual(row["done"], 1)
        self.assertIsNotNone(row["done_at"])

        self.assertTrue(db.set_todo_done(tid, False))
        row = db.get_todo(tid)
        self.assertEqual(row["done"], 0)
        self.assertIsNone(row["done_at"])

    def test_repeated_done_keeps_first_done_at(self):
        tid = db.add_todo("交网费")
        db.set_todo_done(tid, True)
        first = db.get_todo(tid)["done_at"]
        db.set_todo_done(tid, True)
        self.assertEqual(db.get_todo(tid)["done_at"], first)

    def test_set_done_missing_id_returns_false(self):
        self.assertFalse(db.set_todo_done(999, True))
        self.assertFalse(db.update_todo(999, text="不存在"))

    def test_update_fields_and_whitelist(self):
        tid = db.add_todo("交网费", "2026-12-31")
        self.assertTrue(db.update_todo(tid, text="交电费", due_date="2027-01-01"))
        row = db.get_todo(tid)
        self.assertEqual(row["text"], "交电费")
        self.assertEqual(row["due_date"], "2027-01-01")

        with self.assertRaises(db.ValidationError):
            db.update_todo(tid, priority=1)

    def test_update_can_clear_due_date(self):
        tid = db.add_todo("交网费", "2026-12-31")
        self.assertTrue(db.update_todo(tid, due_date=None))
        self.assertIsNone(db.get_todo(tid)["due_date"])

    def test_delete_todo(self):
        tid = db.add_todo("交网费")
        self.assertTrue(db.delete_todo(tid))
        self.assertIsNone(db.get_todo(tid))
        self.assertFalse(db.delete_todo(tid))

    def test_todo_stats_counts(self):
        first = db.add_todo("交网费")
        db.add_todo("买洗衣液")
        db.set_todo_done(first, True)
        self.assertEqual(db.todo_stats(), {"open": 1, "done": 1, "total": 2})


if __name__ == "__main__":
    unittest.main(verbosity=2)
