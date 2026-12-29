"""
tests/test_m2_ledger.py — M2 记账模块数据层验收用例（stdlib unittest，无需 GUI）

覆盖：
  - schema v4：旧 v3 库升级补 `ledger_category.is_active`，数据/版本/索引齐备且幂等
  - 金额 > 0、日期格式、类型校验：非法输入被拒且库中不落脏数据
  - 标签 / 账户归一化与自动补全数据（list_accounts / list_tags）
  - 分类增删改 + 软删除：历史记录保留原分类名
  - 凭证图片：落盘 attachments/、库内相对路径、删除记录可选删文件/保留
  - 月度预算与预算状态（含超支判定）
  - 分类占比数据
  - CSV 导出：行数 = 记录数 + 1、utf-8-sig
  - 2000 条记录切换月份 < 300 ms
  - updated_at 维护
"""

import os
import shutil
import sqlite3
import sys
import tempfile
import time
import unittest
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import db  # noqa: E402
import db_migrations  # noqa: E402
from services import attachments  # noqa: E402
from utils import export  # noqa: E402

# 旧 v1.1 骨架库建表语句（M0 前 db.py 的定义，用于造 v3 旧库）
LEGACY_SCHEMA = """
CREATE TABLE ledger (
    id INTEGER PRIMARY KEY AUTOINCREMENT, date TEXT NOT NULL, amount REAL NOT NULL,
    type TEXT NOT NULL, category TEXT, account TEXT, tags TEXT, note TEXT,
    attachment TEXT, created_at TEXT NOT NULL);
CREATE TABLE ledger_category (
    id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE,
    type TEXT NOT NULL, is_default INTEGER DEFAULT 1);
CREATE TABLE ledger_budget (month TEXT PRIMARY KEY, amount REAL NOT NULL);
CREATE TABLE inventory (
    id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, quantity REAL DEFAULT 0,
    unit TEXT, location TEXT, low_stock REAL DEFAULT 0, note TEXT, created_at TEXT NOT NULL);
CREATE TABLE inventory_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT, item_id INTEGER NOT NULL, delta REAL NOT NULL,
    note TEXT, created_at TEXT NOT NULL,
    FOREIGN KEY(item_id) REFERENCES inventory(id) ON DELETE CASCADE);
CREATE TABLE loan (
    id INTEGER PRIMARY KEY AUTOINCREMENT, item_id INTEGER NOT NULL, borrower TEXT,
    loan_date TEXT, due_date TEXT, returned INTEGER DEFAULT 0, return_date TEXT, note TEXT,
    FOREIGN KEY(item_id) REFERENCES inventory(id) ON DELETE CASCADE);
CREATE TABLE bookmark (
    id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT, url TEXT NOT NULL, description TEXT,
    icon TEXT, tags TEXT, created_at TEXT NOT NULL);
CREATE TABLE secret (
    id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, username TEXT, password BLOB,
    url TEXT, note TEXT, totp BLOB, created_at TEXT NOT NULL);
CREATE TABLE setting (key TEXT PRIMARY KEY, value TEXT);
"""


class Sandbox:
    """把 db 的三个路径全局量指向临时目录，测试之间互不影响。"""

    def __enter__(self):
        self.dir = tempfile.mkdtemp(prefix="moneybook-m2-")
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


def make_v3_db(path):
    """造一个真实 v3 旧库（v1.1 骨架 + v2 增量 + v3 分类约束重建），user_version=3。"""
    conn = sqlite3.connect(path)
    try:
        conn.executescript(LEGACY_SCHEMA)
        conn.execute("ALTER TABLE ledger ADD COLUMN updated_at TEXT")
        conn.execute("ALTER TABLE secret ADD COLUMN enc_version INTEGER NOT NULL DEFAULT 1")
        conn.executescript("""
        CREATE INDEX IF NOT EXISTS idx_ledger_date ON ledger(date);
        CREATE INDEX IF NOT EXISTS idx_ledger_month_type ON ledger(date, type);
        CREATE INDEX IF NOT EXISTS idx_inventory_log_item ON inventory_log(item_id);
        CREATE INDEX IF NOT EXISTS idx_loan_item ON loan(item_id);
        CREATE INDEX IF NOT EXISTS idx_secret_title ON secret(title);
        CREATE TABLE panel_target (
            id INTEGER PRIMARY KEY AUTOINCREMENT, path TEXT NOT NULL,
            label TEXT, sort INTEGER NOT NULL DEFAULT 0);
        """)
        conn.execute(
            "INSERT INTO ledger_category(name, type, is_default) VALUES ('自定义', 'expense', 0)")
        # v3：ledger_category 唯一约束由 name 改为 (name, type)
        conn.execute("""
        CREATE TABLE ledger_category_new (
            id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, type TEXT NOT NULL,
            is_default INTEGER DEFAULT 1, UNIQUE(name, type));
        """)
        conn.execute(
            "INSERT INTO ledger_category_new(id, name, type, is_default) "
            "SELECT id, name, type, is_default FROM ledger_category")
        conn.execute("DROP TABLE ledger_category")
        conn.execute("ALTER TABLE ledger_category_new RENAME TO ledger_category")
        db_migrations.seed_default_categories(conn)
        conn.execute(
            "INSERT INTO ledger(date, amount, type, category, account, tags, note, "
            "attachment, created_at, updated_at) VALUES "
            "('2026-02-03', 42.5, 'expense', '餐饮', '微信', '早餐', '包子', NULL, "
            "'2026-02-03T08:00:00', '2026-02-03T08:00:00')")
        conn.execute("PRAGMA user_version = 3")
        conn.commit()
    finally:
        conn.close()


def user_version(path):
    conn = sqlite3.connect(path)
    try:
        return conn.execute("PRAGMA user_version").fetchone()[0]
    finally:
        conn.close()


def table_columns(path, table):
    conn = sqlite3.connect(path)
    try:
        return {r[1] for r in conn.execute('PRAGMA table_info("%s")' % table)}
    finally:
        conn.close()


def indexes(path):
    conn = sqlite3.connect(path)
    try:
        return {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index'")}
    finally:
        conn.close()


def ledger_count():
    with db.conn() as c:
        return c.execute("SELECT COUNT(*) AS n FROM ledger").fetchone()["n"]


class MigrationV4Tests(unittest.TestCase):

    def test_v3_upgrade_adds_is_active_and_keeps_data(self):
        with Sandbox():
            make_v3_db(db.DB_PATH)
            self.assertEqual(user_version(db.DB_PATH), 3)
            self.assertNotIn("is_active", table_columns(db.DB_PATH, "ledger_category"))

            db.init_db()

            self.assertEqual(user_version(db.DB_PATH), db_migrations.SCHEMA_VERSION)
            self.assertIn("is_active", table_columns(db.DB_PATH, "ledger_category"))
            self.assertIn("idx_ledger_account", indexes(db.DB_PATH))
            with db.conn() as c:
                rows = c.execute("SELECT * FROM ledger").fetchall()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["amount"], 42.5)
            # 旧分类全部视为启用；14 条默认分类一条不少
            cats = db.list_categories()
            self.assertEqual(len(cats), 15)  # 14 默认 + 1 自定义
            self.assertTrue(all(c["is_active"] == 1 for c in cats))

    def test_repeated_init_after_v4_is_idempotent(self):
        with Sandbox():
            make_v3_db(db.DB_PATH)
            db.init_db()
            with db.conn() as c:
                before = c.execute(
                    "SELECT type, name, COALESCE(sql,'') FROM sqlite_master "
                    "WHERE name NOT LIKE 'sqlite_%' ORDER BY type, name").fetchall()
            for _ in range(3):
                db.init_db()
            with db.conn() as c:
                after = c.execute(
                    "SELECT type, name, COALESCE(sql,'') FROM sqlite_master "
                    "WHERE name NOT LIKE 'sqlite_%' ORDER BY type, name").fetchall()
            self.assertEqual([tuple(r) for r in after], [tuple(r) for r in before])
            self.assertEqual(user_version(db.DB_PATH), db_migrations.SCHEMA_VERSION)

    def test_new_database_is_v4_with_active_categories(self):
        with Sandbox():
            db.init_db()
            self.assertEqual(user_version(db.DB_PATH), db_migrations.SCHEMA_VERSION)
            self.assertEqual(table_columns(db.DB_PATH, "ledger_category") >= {"is_active"}, True)
            cats = db.list_categories()
            self.assertEqual(len(cats), 14)
            self.assertEqual(len(db.list_categories("expense")), 9)
            self.assertEqual(len(db.list_categories("income")), 5)
            # 新库附件目录落在 attachments/
            self.assertTrue(os.path.isdir(db.ATTACHMENTS_DIR))
            self.assertEqual(os.path.basename(db.ATTACHMENTS_DIR), "attachments")


class ValidationTests(unittest.TestCase):

    def setUp(self):
        self._box = Sandbox().__enter__()
        db.init_db()

    def tearDown(self):
        self._box.__exit__(None, None, None)

    def test_amount_must_be_positive_number(self):
        for bad in (0, -1, 0.0, -0.01, "", None, "abc", " ", float("nan"),
                    float("inf"), "1e", "12元"):
            with self.subTest(bad=bad):
                with self.assertRaises(db.ValidationError):
                    db.add_ledger("2026-02-03", bad, "expense")
        self.assertEqual(ledger_count(), 0)

    def test_amount_normalized(self):
        db.add_ledger("2026-02-03", " 12.3456 ", "expense")
        db.add_ledger("2026-02-03", "1,000", "expense")
        rows = db.list_ledger("2026-02")
        amounts = sorted(r["amount"] for r in rows)
        self.assertEqual(amounts, [12.35, 1000.0])

    def test_date_format_rejected(self):
        for bad in ("", None, "abc", "2026-02-30", "2026-13-01", "20260203",
                    "2026-2", "03/02/2026"):
            with self.subTest(bad=bad):
                with self.assertRaises(db.ValidationError):
                    db.add_ledger(bad, 10, "expense")
        self.assertEqual(ledger_count(), 0)

    def test_date_normalized(self):
        from datetime import date as _date
        db.add_ledger("2026/2/3", 10, "expense")
        db.add_ledger(_date(2026, 2, 4), 10, "expense")
        dates = sorted(r["date"] for r in db.list_ledger("2026-02"))
        self.assertEqual(dates, ["2026-02-03", "2026-02-04"])

    def test_type_must_be_income_or_expense(self):
        for bad in ("", None, "expense ", "支出", "other"):
            with self.subTest(bad=bad):
                with self.assertRaises(db.ValidationError):
                    db.add_ledger("2026-02-03", 10, bad)
        self.assertEqual(ledger_count(), 0)

    def test_month_filter_rejects_bad_format(self):
        for bad in ("2026-13", "2026-", "abc"):
            with self.subTest(bad=bad):
                with self.assertRaises(db.ValidationError):
                    db.list_ledger(bad)
        for bad in ("2026-13", "2026-1-1", "abc", ""):
            with self.subTest(bad=bad):
                with self.assertRaises(db.ValidationError):
                    db.month_summary(bad)
        # 空月份 = 不加筛选（列表页可清空筛选看全部）；2026-2 归一后等价 2026-02
        self.assertEqual(db.list_ledger(""), [])
        self.assertEqual(db.list_ledger("2026-2"), db.list_ledger("2026-02"))

    def test_parse_month_normalized(self):
        self.assertEqual(db.parse_month("2026-2"), "2026-02")
        self.assertEqual(db.parse_month(" 2026-12 "), "2026-12")
        for bad in ("2026-13", "2026-00", "abc", "", None):
            with self.subTest(bad=bad):
                with self.assertRaises(db.ValidationError):
                    db.parse_month(bad)

    def test_tags_normalized_and_deduped(self):
        db.add_ledger("2026-02-03", 10, "expense", tags="早餐, 学习，早餐；")
        db.add_ledger("2026-02-03", 10, "expense", tags=["红包", "学习", " "])
        db.add_ledger("2026-02-03", 10, "expense", tags="   ")
        tags = [r["tags"] for r in db.list_ledger("2026-02")]
        self.assertIn("早餐,学习", tags)
        self.assertIn("红包,学习", tags)
        self.assertIn(None, tags)

    def test_account_blank_becomes_none(self):
        db.add_ledger("2026-02-03", 10, "expense", account="   ")
        db.add_ledger("2026-02-03", 10, "expense", account=" 微信 ")
        accounts = [r["account"] for r in db.list_ledger("2026-02")]
        self.assertIn(None, accounts)
        self.assertIn("微信", accounts)


class UpdatedAtTests(unittest.TestCase):

    def setUp(self):
        self._box = Sandbox().__enter__()
        db.init_db()

    def tearDown(self):
        self._box.__exit__(None, None, None)

    def test_add_sets_both_timestamps(self):
        rid = db.add_ledger("2026-02-03", 10, "expense")
        row = db.get_ledger(rid)
        self.assertTrue(row["created_at"])
        self.assertEqual(row["created_at"], row["updated_at"])

    def test_update_touches_updated_at_only(self):
        rid = db.add_ledger("2026-02-03", 10, "expense", note="旧")
        before = db.get_ledger(rid)
        time.sleep(1.1)  # created_at/updated_at 精度为秒
        self.assertTrue(db.update_ledger(rid, amount=20, note="新"))
        after = db.get_ledger(rid)
        self.assertEqual(after["amount"], 20.0)
        self.assertEqual(after["note"], "新")
        self.assertEqual(after["created_at"], before["created_at"])
        self.assertGreater(after["updated_at"], before["updated_at"])

    def test_update_rejects_invalid_and_keeps_row(self):
        rid = db.add_ledger("2026-02-03", 10, "expense")
        with self.assertRaises(db.ValidationError):
            db.update_ledger(rid, amount=0)
        with self.assertRaises(db.ValidationError):
            db.update_ledger(rid, date="2026-02-31")
        self.assertEqual(db.get_ledger(rid)["amount"], 10.0)

    def test_update_missing_row_returns_false(self):
        self.assertFalse(db.update_ledger(999999, note="x"))


class CategoryTests(unittest.TestCase):

    def setUp(self):
        self._box = Sandbox().__enter__()
        db.init_db()

    def tearDown(self):
        self._box.__exit__(None, None, None)

    def test_add_and_reject_duplicate(self):
        cid = db.add_category("奶茶", "expense")
        self.assertTrue(cid)
        names = [c["name"] for c in db.list_categories("expense")]
        self.assertIn("奶茶", names)
        with self.assertRaises(db.ValidationError):
            db.add_category("奶茶", "expense")
        with self.assertRaises(db.ValidationError):
            db.add_category("   ", "expense")
        with self.assertRaises(db.ValidationError):
            db.add_category("奶茶", "other")
        # 同名不同类型允许（收入/支出各一个）
        self.assertTrue(db.add_category("奶茶", "income"))

    def test_soft_delete_hides_but_keeps_history(self):
        cid = db.add_category("奶茶", "expense")
        rid = db.add_ledger("2026-02-03", 15, "expense", category="奶茶")

        self.assertTrue(db.delete_category(cid))

        self.assertNotIn("奶茶", [c["name"] for c in db.list_categories("expense")])
        inactive = [c for c in db.list_categories("expense", include_inactive=True)
                    if c["name"] == "奶茶"]
        self.assertEqual(len(inactive), 1)
        self.assertEqual(inactive[0]["is_active"], 0)
        # 历史记录仍是原分类名
        self.assertEqual(db.get_ledger(rid)["category"], "奶茶")

    def test_readd_deleted_name_reactivates_same_row(self):
        cid = db.add_category("奶茶", "expense")
        db.delete_category(cid)
        again = db.add_category("奶茶", "expense")
        self.assertEqual(again, cid)
        actives = [c for c in db.list_categories("expense") if c["name"] == "奶茶"]
        self.assertEqual(len(actives), 1)
        with db.conn() as c:
            n = c.execute("SELECT COUNT(*) AS n FROM ledger_category "
                          "WHERE name='奶茶'").fetchone()["n"]
        self.assertEqual(n, 1)

    def test_rename_does_not_rewrite_history(self):
        cid = db.add_category("奶茶", "expense")
        rid = db.add_ledger("2026-02-03", 15, "expense", category="奶茶")
        self.assertTrue(db.rename_category(cid, "饮品"))
        self.assertIn("饮品", [c["name"] for c in db.list_categories("expense")])
        self.assertNotIn("奶茶", [c["name"] for c in db.list_categories("expense")])
        self.assertEqual(db.get_ledger(rid)["category"], "奶茶")

    def test_rename_rejects_conflict_and_blank(self):
        db.add_category("奶茶", "expense")
        cid = db.add_category("咖啡", "expense")
        with self.assertRaises(db.ValidationError):
            db.rename_category(cid, "奶茶")
        with self.assertRaises(db.ValidationError):
            db.rename_category(cid, "  ")
        # 改成自己的名字不算冲突
        self.assertTrue(db.rename_category(cid, "咖啡"))

    def test_delete_missing_category_returns_false(self):
        self.assertFalse(db.delete_category(999999))

    def test_default_categories_cannot_be_duplicated(self):
        with self.assertRaises(db.ValidationError):
            db.add_category("餐饮", "expense")


class AttachmentTests(unittest.TestCase):

    def setUp(self):
        self._box = Sandbox().__enter__()
        db.init_db()
        self.src = os.path.join(self._box.dir, "src.png")
        with open(self.src, "wb") as f:
            f.write(b"\x89PNG fake image")

    def tearDown(self):
        self._box.__exit__(None, None, None)

    def test_save_copies_into_attachments_and_stores_relative_path(self):
        rel = attachments.save(self.src)
        self.assertTrue(rel.startswith("20"))           # YYYY/MM/...
        self.assertNotIn("\\", rel)
        self.assertFalse(os.path.isabs(rel))
        abs_path = attachments.resolve(rel)
        self.assertTrue(os.path.isfile(abs_path))
        self.assertTrue(abs_path.startswith(db.ATTACHMENTS_DIR))
        # 原文件保留（复制而非移动）
        self.assertTrue(os.path.isfile(self.src))

        rid = db.add_ledger("2026-02-03", 10, "expense", attachment=rel)
        self.assertEqual(db.get_ledger(rid)["attachment"], rel)

    def test_reject_unsupported_extension_and_missing_source(self):
        bad = os.path.join(self._box.dir, "virus.exe")
        with open(bad, "wb") as f:
            f.write(b"x")
        with self.assertRaises(attachments.AttachmentError):
            attachments.save(bad)
        with self.assertRaises(attachments.AttachmentError):
            attachments.save(os.path.join(self._box.dir, "nope.png"))

    def test_resolve_rejects_traversal_and_absolute(self):
        for bad in ("../secret.png", "2026/../../x.png", "/etc/passwd", "C:\\x.png"):
            with self.subTest(bad=bad):
                self.assertIsNone(attachments.resolve(bad))
        self.assertIsNone(attachments.resolve(None))

    def test_delete_record_with_file_removed(self):
        rel = attachments.save(self.src)
        abs_path = attachments.resolve(rel)
        rid = db.add_ledger("2026-02-03", 10, "expense", attachment=rel)

        self.assertEqual(db.delete_ledger(rid, delete_file=True), rel)
        self.assertFalse(os.path.exists(abs_path))
        self.assertIsNone(db.get_ledger(rid))

    def test_delete_record_keep_file(self):
        rel = attachments.save(self.src)
        abs_path = attachments.resolve(rel)
        rid = db.add_ledger("2026-02-03", 10, "expense", attachment=rel)

        self.assertEqual(db.delete_ledger(rid), rel)   # 默认保留文件（安全侧）
        self.assertTrue(os.path.exists(abs_path))
        self.assertIsNone(db.get_ledger(rid))

    def test_delete_file_missing_is_not_an_error(self):
        rel = attachments.save(self.src)
        os.remove(attachments.resolve(rel))
        rid = db.add_ledger("2026-02-03", 10, "expense", attachment=rel)
        self.assertEqual(db.delete_ledger(rid, delete_file=True), rel)

    def test_legacy_dir_is_adopted_on_init(self):
        legacy = os.path.join(db.DATA_DIR, "moneybook_attachments")
        os.makedirs(os.path.join(legacy, "2026"), exist_ok=True)
        with open(os.path.join(legacy, "2026", "old.png"), "wb") as f:
            f.write(b"old")
        shutil.rmtree(db.ATTACHMENTS_DIR)   # 模拟 M1 及更早版本只有旧目录

        db.init_db()

        self.assertTrue(os.path.isfile(os.path.join(db.ATTACHMENTS_DIR, "2026", "old.png")))
        self.assertFalse(os.path.isdir(legacy))
        self.assertIsNotNone(attachments.resolve("2026/old.png"))

    def test_legacy_file_still_resolvable_when_both_dirs_exist(self):
        legacy = os.path.join(db.DATA_DIR, "moneybook_attachments")
        os.makedirs(legacy, exist_ok=True)
        with open(os.path.join(legacy, "old.png"), "wb") as f:
            f.write(b"old")
        self.assertIsNotNone(attachments.resolve("old.png"))


class BudgetTests(unittest.TestCase):

    def setUp(self):
        self._box = Sandbox().__enter__()
        db.init_db()

    def tearDown(self):
        self._box.__exit__(None, None, None)

    def test_set_get_budget(self):
        self.assertIsNone(db.get_budget("2026-02"))
        db.set_budget("2026-02", 800)
        self.assertEqual(db.get_budget("2026-02"), 800.0)
        db.set_budget("2026-02", 900.5)          # 同月覆盖
        self.assertEqual(db.get_budget("2026-02"), 900.5)

    def test_budget_validation(self):
        for bad in (0, -5, "", "abc", None):
            with self.subTest(bad=bad):
                with self.assertRaises(db.ValidationError):
                    db.set_budget("2026-02", bad)
        with self.assertRaises(db.ValidationError):
            db.set_budget("2026-13", 100)

    def test_budget_status_under_and_over(self):
        db.set_budget("2026-02", 100)
        db.add_ledger("2026-02-03", 60, "expense")
        db.add_ledger("2026-02-04", 500, "income")   # 收入不计入预算消耗

        st = db.budget_status("2026-02")
        self.assertEqual(st["budget"], 100.0)
        self.assertEqual(st["spent"], 60.0)
        self.assertEqual(st["remaining"], 40.0)
        self.assertAlmostEqual(st["ratio"], 0.6)
        self.assertFalse(st["over"])

        db.add_ledger("2026-02-05", 50, "expense")
        st = db.budget_status("2026-02")
        self.assertEqual(st["spent"], 110.0)
        self.assertEqual(st["remaining"], -10.0)
        self.assertAlmostEqual(st["ratio"], 1.1)
        self.assertTrue(st["over"])

    def test_budget_status_without_budget(self):
        db.add_ledger("2026-02-03", 60, "expense")
        st = db.budget_status("2026-02")
        self.assertIsNone(st["budget"])
        self.assertIsNone(st["ratio"])
        self.assertFalse(st["over"])
        self.assertEqual(st["spent"], 60.0)

    def test_clear_budget(self):
        db.set_budget("2026-02", 100)
        db.clear_budget("2026-02")
        self.assertIsNone(db.get_budget("2026-02"))


class ShareTests(unittest.TestCase):

    def setUp(self):
        self._box = Sandbox().__enter__()
        db.init_db()

    def tearDown(self):
        self._box.__exit__(None, None, None)

    def test_category_share_sorted_with_ratio(self):
        db.add_ledger("2026-02-03", 50, "expense", category="餐饮")
        db.add_ledger("2026-02-04", 30, "expense", category="购物")
        db.add_ledger("2026-02-05", 20, "expense", category="其他")
        db.add_ledger("2026-02-06", 999, "income", category="生活费")
        db.add_ledger("2026-03-01", 77, "expense", category="餐饮")  # 其他月份不计

        data = db.category_share("2026-02")
        self.assertEqual(data["total"], 100.0)
        self.assertEqual([i["category"] for i in data["items"]],
                         ["餐饮", "购物", "其他"])
        self.assertEqual([i["amount"] for i in data["items"]], [50.0, 30.0, 20.0])
        self.assertAlmostEqual(sum(i["ratio"] for i in data["items"]), 1.0)
        self.assertAlmostEqual(data["items"][0]["ratio"], 0.5)

        income = db.category_share("2026-02", "income")
        self.assertEqual(income["total"], 999.0)

    def test_share_empty_month(self):
        data = db.category_share("2026-05")
        self.assertEqual(data, {"total": 0.0, "items": []})

    def test_breakdown_keeps_tuple_contract(self):
        db.add_ledger("2026-02-03", 50, "expense", category="餐饮")
        rows = db.category_breakdown("2026-02")
        self.assertEqual(rows, [("餐饮", 50.0)])


class SuggestionTests(unittest.TestCase):

    def setUp(self):
        self._box = Sandbox().__enter__()
        db.init_db()

    def tearDown(self):
        self._box.__exit__(None, None, None)

    def test_accounts_ordered_by_frequency(self):
        for _ in range(3):
            db.add_ledger("2026-02-03", 10, "expense", account="微信")
        db.add_ledger("2026-02-03", 10, "expense", account="支付宝")
        db.add_ledger("2026-02-03", 10, "expense", account="   ")

        accounts = db.list_accounts()
        self.assertEqual(accounts[0], "微信")
        self.assertIn("支付宝", accounts)
        self.assertEqual(len(accounts), 2)
        self.assertEqual(db.list_accounts(limit=1), ["微信"])

    def test_tags_ordered_by_frequency(self):
        db.add_ledger("2026-02-03", 10, "expense", tags="早餐,学习")
        db.add_ledger("2026-02-04", 10, "expense", tags="学习")
        db.add_ledger("2026-02-05", 10, "expense", tags="")

        tags = db.list_tags()
        self.assertEqual(tags[0], "学习")
        self.assertEqual(sorted(tags), ["学习", "早餐"])

    def test_filter_by_tag(self):
        db.add_ledger("2026-02-03", 10, "expense", tags="早餐,学习")
        db.add_ledger("2026-02-04", 10, "expense", tags="聚餐")
        rows = db.list_ledger("2026-02", tag="早餐")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["tags"], "早餐,学习")
        # 子串不算命中（早餐券 ≠ 早餐）
        db.add_ledger("2026-02-05", 10, "expense", tags="早餐券")
        self.assertEqual(len(db.list_ledger("2026-02", tag="早餐")), 1)


class CsvTests(unittest.TestCase):

    def setUp(self):
        self._box = Sandbox().__enter__()
        db.init_db()

    def tearDown(self):
        self._box.__exit__(None, None, None)

    def test_rows_equal_records_plus_header_and_bom(self):
        db.add_ledger("2026-02-03", 12.5, "expense", category="餐饮",
                      account="微信", tags="早餐", note="包子")
        db.add_ledger("2026-02-04", 30, "expense", category="交通", note='带"引号"')
        db.add_ledger("2026-03-01", 1500, "income", category="生活费")

        dest = self._box.path("ledger.csv")
        export.export_ledger_csv(dest)

        with open(dest, "rb") as f:
            raw = f.read()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))

        import csv
        with open(dest, newline="", encoding="utf-8-sig") as f:
            rows = list(csv.reader(f))
        self.assertEqual(len(rows), 3 + 1)
        header = rows[0]
        for col in ("日期", "金额", "类型", "分类", "账户", "标签", "备注"):
            self.assertIn(col, header)
        self.assertEqual(len({len(r) for r in rows}), 1)     # 列数一致

    def test_month_filter(self):
        db.add_ledger("2026-02-03", 12.5, "expense")
        db.add_ledger("2026-02-04", 30, "expense")
        db.add_ledger("2026-03-01", 1500, "income")

        dest = self._box.path("ledger-2026-02.csv")
        export.export_ledger_csv(dest, month="2026-02")
        import csv
        with open(dest, newline="", encoding="utf-8-sig") as f:
            rows = list(csv.reader(f))
        self.assertEqual(len(rows), 2 + 1)

    def test_csv_and_backup_not_confused(self):
        """导出目录里不应额外生成数据库/附件（回归：导出只写一个文件）。"""
        db.add_ledger("2026-02-03", 12.5, "expense")
        dest = self._box.path("out", "ledger.csv")
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        export.export_ledger_csv(dest)
        self.assertEqual(os.listdir(os.path.dirname(dest)), ["ledger.csv"])


class PerformanceTests(unittest.TestCase):

    def setUp(self):
        self._box = Sandbox().__enter__()
        db.init_db()

    def tearDown(self):
        self._box.__exit__(None, None, None)

    def _bulk(self, n=2000, months=24):
        rows = []
        base_year, base_month = 2025, 1
        for i in range(n):
            offset = i % months
            y = base_year + (base_month - 1 + offset) // 12
            m = (base_month - 1 + offset) % 12 + 1
            rows.append(("%04d-%02d-%02d" % (y, m, i % 28 + 1), 10.0 + i % 90,
                         "expense" if i % 5 else "income",
                         "餐饮" if i % 2 else "购物", "微信", "标签%d" % (i % 7),
                         "备注%d" % i, None,
                         "2026-01-01T00:00:00", "2026-01-01T00:00:00"))
        with db.transaction() as c:
            c.executemany(
                "INSERT INTO ledger(date, amount, type, category, account, tags, note, "
                "attachment, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)", rows)

    def test_month_switch_under_300ms_at_2000_rows(self):
        self._bulk()
        self.assertEqual(ledger_count(), 2000)

        # 预热（首次调用包含连接/解析开销）
        db.list_ledger("2026-01")
        db.month_summary("2026-01")
        db.category_share("2026-01")

        worst = 0.0
        for month in ("2026-01", "2026-06", "2026-12", "2025-03"):
            start = time.perf_counter()
            rows = db.list_ledger(month)
            summary = db.month_summary(month)
            share = db.category_share(month)
            elapsed = time.perf_counter() - start
            worst = max(worst, elapsed)
            self.assertIsInstance(rows, list)
            self.assertIn("balance", summary)
            self.assertIn("items", share)
        self.assertLess(worst, 0.3,
                        "切换月份耗时 %.0f ms 超过 300 ms" % (worst * 1000))


if __name__ == "__main__":
    unittest.main(verbosity=2)
