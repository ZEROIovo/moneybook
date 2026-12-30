"""
tests/test_m3_schema_v5.py — M3 schema v5 迁移验收用例（stdlib unittest，无需 GUI）

覆盖 ADR-013 §2.6 中属于数据层的部分：
  - A1 v4 库（含各表数据）升级到 v5：四表 + 7 索引齐备，旧表行内容逐行不变、列集合不变
  - A1 变体：v3 旧库直接升到 v5（跨两级），数据保留、快照按旧版本号命名
  - A2 已是 v5 的库重复 init_db：零写入（库文件哈希不变）、不再产生快照
  - A3 迁移失败：版本仍为 4、库可正常打开、快照存在、新建的表被事务回滚
  - A4 新库（_create_all）与迁移库结构逐表一致（列/索引/DDL 文本）
  - A8 快照命名 moneybook.db.migrate-v<旧版本>.bak 且能通过 integrity_check
  - 迁移过程不碰文件系统：不在 attachments/ 下创建 archive/ 等目录

旧版本库（v3 / v4）由生产迁移脚本自身生成，避免在测试里再抄一份 v3/v4 DDL。
"""

import hashlib
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
import unittest.mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import db  # noqa: E402
import db_migrations  # noqa: E402

# 旧 v1.1 骨架库的建表语句（M0 前 db.py 的定义，与 test_m1_data_layer 一致）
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

# v5 之前就存在的业务表（含 v2 新增的 panel_target）；升级后行内容必须逐行不变
OLD_TABLES = ("ledger", "ledger_category", "ledger_budget", "inventory",
              "inventory_log", "loan", "bookmark", "secret", "setting", "panel_target")

V5_TABLES = ("todo", "bookmark_file", "inventory_attachment", "archive_log")

V5_INDEXES = ("idx_todo_open", "idx_bookmark_file_sha", "idx_bookmark_file_created",
              "idx_inv_att_item", "idx_inv_att_sha", "idx_archive_log_created",
              "idx_archive_log_active")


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

    def path(self, *parts):
        return os.path.join(self.dir, *parts)


def make_legacy_db(path):
    """生成一个 v1.1 旧库：user_version=0，9 张表，各表都有数据。"""
    conn = sqlite3.connect(path)
    try:
        conn.executescript(LEGACY_SCHEMA)
        conn.executemany(
            "INSERT INTO ledger(date, amount, type, category, account, tags, note, attachment, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            [("2026-01-05", 12.5, "expense", "餐饮", "微信", "早餐", "包子", "att/1.png", "2026-01-05T08:00:00"),
             ("2026-02-01", 1500.0, "income", "生活费", "银行卡", None, "二月生活费", None, "2026-02-01T09:00:00"),
             ("2026-02-14", 88.0, "expense", "购物", "支付宝", "礼物", None, None, "2026-02-14T20:00:00")],
        )
        conn.executemany(
            "INSERT INTO ledger_category(name, type, is_default) VALUES (?,?,1)",
            [("餐饮", "expense"), ("交通", "expense"), ("购物", "expense"),
             ("文具", "expense"), ("娱乐", "expense"), ("学习", "expense"),
             ("话费", "expense"), ("日用", "expense"), ("其他", "expense"),
             ("生活费", "income"), ("兼职", "income"), ("奖学金", "income"), ("红包", "income")],
        )
        conn.execute("INSERT INTO ledger_budget(month, amount) VALUES ('2026-02', 800)")
        conn.executemany(
            "INSERT INTO inventory(name, quantity, unit, location, low_stock, note, created_at) "
            "VALUES (?,?,?,?,?,?,?)",
            [("A4 纸", 3, "包", "书桌", 5, None, "2026-01-01T10:00:00"),
             ("墨水", 2, "瓶", "抽屉", 0, None, "2026-01-02T10:00:00")],
        )
        conn.executemany(
            "INSERT INTO inventory_log(item_id, delta, note, created_at) VALUES (?,?,?,?)",
            [(1, 5, "初始入库", "2026-01-01T10:00:00"), (1, -2, "取用", "2026-01-03T10:00:00")],
        )
        conn.execute(
            "INSERT INTO loan(item_id, borrower, loan_date, returned, note) "
            "VALUES (1,'室友','2026-01-04',0,'')")
        conn.execute(
            "INSERT INTO bookmark(title, url, description, icon, tags, created_at) "
            "VALUES ('Python','https://python.org','官网',NULL,'学习','2026-01-06T12:00:00')")
        conn.executemany(
            "INSERT INTO secret(title, username, password, url, note, created_at) VALUES (?,?,?,?,?,?)",
            [("邮箱", "a@b.com", b"cipher-1", "https://mail.example", None, "2026-01-07T10:00:00"),
             ("校园网", "2023001", b"cipher-2", None, None, "2026-01-08T10:00:00")],
        )
        conn.executemany("INSERT INTO setting(key, value) VALUES (?,?)",
                         [("theme", "dark"), ("panel_enabled", "0")])
        conn.commit()
    finally:
        conn.close()


def _apply_production_migrations(path, target):
    """用生产迁移脚本把旧库推到 target 版本，生成与线上同构的 v3 / v4 库。"""
    conn = sqlite3.connect(path, isolation_level=None)
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("BEGIN")
        for version, migrate in db_migrations.MIGRATIONS:
            if version > target:
                break
            migrate(conn)
            conn.execute("PRAGMA user_version = %d" % version)
        conn.execute("COMMIT")
    finally:
        conn.close()


def make_v3_db(path):
    """v4 库去掉 v4 的两项增量，得到与 M2 之前线上库同构的 v3 库。"""
    make_v4_db(path)
    conn = sqlite3.connect(path, isolation_level=None)
    try:
        conn.execute("DROP INDEX IF EXISTS idx_ledger_account")
        conn.execute("ALTER TABLE ledger_category DROP COLUMN is_active")
        conn.execute("PRAGMA user_version = 3")
    finally:
        conn.close()


def make_v4_db(path):
    make_legacy_db(path)
    _apply_production_migrations(path, 4)


# ---------------------------------------------------------------
# 读取工具
# ---------------------------------------------------------------

def user_version(path):
    conn = sqlite3.connect(path)
    try:
        return conn.execute("PRAGMA user_version").fetchone()[0]
    finally:
        conn.close()


def integrity(path):
    conn = sqlite3.connect(path)
    try:
        return conn.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        conn.close()


def table_names(path):
    conn = sqlite3.connect(path)
    try:
        return {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
    finally:
        conn.close()


def index_names(path):
    conn = sqlite3.connect(path)
    try:
        return {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND name NOT LIKE 'sqlite_%'")}
    finally:
        conn.close()


def columns(path, table):
    """列定义（名/类型/NOTNULL/默认值/主键），用于「不改既有表」的逐列比对。"""
    conn = sqlite3.connect(path)
    try:
        return [tuple(r[1:6]) for r in conn.execute('PRAGMA table_info("%s")' % table)]
    finally:
        conn.close()


def dump_rows(path, table):
    conn = sqlite3.connect(path)
    try:
        return [tuple(r) for r in conn.execute('SELECT * FROM "%s" ORDER BY rowid' % table)]
    finally:
        conn.close()


def dump_old_tables(path):
    return {table: dump_rows(path, table) for table in OLD_TABLES}


def v5_structure(path):
    """四张新表的 DDL 文本 + 列定义 + 索引，用于新库与迁移库的结构比对（A4）。"""
    conn = sqlite3.connect(path)
    try:
        out = {}
        for table in V5_TABLES:
            sql = conn.execute(
                "SELECT COALESCE(sql,'') FROM sqlite_master WHERE type='table' AND name=?",
                (table,)).fetchone()
            idx = [tuple(r[1:3]) for r in conn.execute('PRAGMA index_list("%s")' % table)]
            out[table] = (sql[0] if sql else None,
                          tuple(tuple(r[1:6]) for r in conn.execute('PRAGMA table_info("%s")' % table)),
                          tuple(sorted(idx)))
        return out
    finally:
        conn.close()


def file_sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


# ---------------------------------------------------------------
# 用例
# ---------------------------------------------------------------

class SchemaV5MigrationTests(unittest.TestCase):

    def test_v4_to_v5_adds_tables_and_keeps_every_old_row(self):
        with Sandbox() as box:
            make_v4_db(db.DB_PATH)
            self.assertEqual(user_version(db.DB_PATH), 4)
            before_rows = dump_old_tables(db.DB_PATH)
            before_columns = {t: columns(db.DB_PATH, t) for t in OLD_TABLES}

            db.init_db()

            self.assertEqual(user_version(db.DB_PATH), db_migrations.SCHEMA_VERSION)
            self.assertEqual(integrity(db.DB_PATH), "ok")

            # 只加表不改表：旧表列定义、行内容（含 BLOB）逐行不变
            for table in OLD_TABLES:
                self.assertEqual(columns(db.DB_PATH, table), before_columns[table],
                                 "%s 列定义不应变化" % table)
                self.assertEqual(dump_rows(db.DB_PATH, table), before_rows[table],
                                 "%s 行内容不应变化" % table)

            tables = table_names(db.DB_PATH)
            for table in V5_TABLES:
                self.assertIn(table, tables)
                self.assertEqual(dump_rows(db.DB_PATH, table), [], "%s 升级后应为空表" % table)
            indexes = index_names(db.DB_PATH)
            for idx in V5_INDEXES:
                self.assertIn(idx, indexes)

            # 快照按旧版本号命名，且是升级前的 v4 状态
            snapshot = box.path("moneybook.db.migrate-v4.bak")
            self.assertTrue(os.path.exists(snapshot))
            self.assertFalse(os.path.exists(snapshot + "-wal"))
            self.assertEqual(integrity(snapshot), "ok")
            self.assertEqual(user_version(snapshot), 4)
            self.assertEqual(dump_rows(snapshot, "ledger"), before_rows["ledger"])

            # 迁移不碰文件系统：不在 attachments/ 下造归档目录
            self.assertTrue(os.path.isdir(db.ATTACHMENTS_DIR))
            self.assertEqual(os.listdir(db.ATTACHMENTS_DIR), [])

    def test_v3_upgrades_straight_to_v5(self):
        with Sandbox() as box:
            make_v3_db(db.DB_PATH)
            self.assertEqual(user_version(db.DB_PATH), 3)
            self.assertNotIn("is_active", {r[0] for r in columns(db.DB_PATH, "ledger_category")})
            # ledger_category 会由 v4 补一列，按业务列单独比对；其余表整行比对
            before_rows = {t: r for t, r in dump_old_tables(db.DB_PATH).items()
                           if t != "ledger_category"}
            before_categories = dump_rows(db.DB_PATH, "ledger_category")
            before_columns = {t: columns(db.DB_PATH, t) for t in OLD_TABLES}

            db.init_db()

            self.assertEqual(user_version(db.DB_PATH), db_migrations.SCHEMA_VERSION)
            self.assertEqual(integrity(db.DB_PATH), "ok")
            for table, rows in before_rows.items():
                self.assertEqual(dump_rows(db.DB_PATH, table), rows, "%s 行内容不应变化" % table)
            self.assertIn("is_active", {r[0] for r in columns(db.DB_PATH, "ledger_category")})
            conn = sqlite3.connect(db.DB_PATH)
            try:
                categories = [tuple(r) for r in conn.execute(
                    "SELECT id, name, type, is_default FROM ledger_category ORDER BY rowid")]
            finally:
                conn.close()
            self.assertEqual(categories, before_categories)
            for table in V5_TABLES:
                self.assertIn(table, table_names(db.DB_PATH))
            for idx in V5_INDEXES + ("idx_ledger_account",):
                self.assertIn(idx, index_names(db.DB_PATH))
            # 除 v4 新增的 is_active 外，既有列定义不得被改动
            self.assertEqual(
                [c for c in columns(db.DB_PATH, "ledger_category") if c[0] != "is_active"],
                [c for c in before_columns["ledger_category"] if c[0] != "is_active"])

            # 跨两级升级只取一份快照，文件名按起始版本 v3
            self.assertTrue(os.path.exists(box.path("moneybook.db.migrate-v3.bak")))
            self.assertFalse(os.path.exists(box.path("moneybook.db.migrate-v4.bak")))
            self.assertEqual(user_version(box.path("moneybook.db.migrate-v3.bak")), 3)
            self.assertEqual(integrity(box.path("moneybook.db.migrate-v3.bak")), "ok")

    def test_v5_database_reopen_is_zero_write(self):
        with Sandbox() as box:
            db.init_db()
            self.assertEqual(user_version(db.DB_PATH), db_migrations.SCHEMA_VERSION)
            baseline_hash = file_sha256(db.DB_PATH)
            baseline_columns = {t: columns(db.DB_PATH, t) for t in V5_TABLES}
            baseline_snapshots = sorted(n for n in os.listdir(box.dir) if n.endswith(".bak"))

            for _ in range(3):
                db.init_db()

            # 已是 v5：不迁移、不取新快照、库文件一个字节都不变
            self.assertEqual(file_sha256(db.DB_PATH), baseline_hash)
            self.assertEqual({t: columns(db.DB_PATH, t) for t in V5_TABLES}, baseline_columns)
            self.assertEqual(sorted(n for n in os.listdir(box.dir) if n.endswith(".bak")),
                             baseline_snapshots)
            self.assertFalse(os.path.exists(box.path("moneybook.db.migrate-v5.bak")))
            self.assertEqual(user_version(db.DB_PATH), db_migrations.SCHEMA_VERSION)

    def test_failed_v4_to_v5_rolls_back(self):
        with Sandbox() as box:
            make_v4_db(db.DB_PATH)
            before_rows = dump_old_tables(db.DB_PATH)
            before_columns = {t: columns(db.DB_PATH, t) for t in OLD_TABLES}

            def boom(conn):
                raise RuntimeError("injected v5 failure")

            patched = tuple((v, f) for v, f in db_migrations.MIGRATIONS if v != 5) + ((5, boom),)
            conn = sqlite3.connect(db.DB_PATH, isolation_level=None)
            try:
                conn.execute("PRAGMA foreign_keys = ON")
                with unittest.mock.patch.object(db_migrations, "MIGRATIONS", patched):
                    with self.assertRaises(RuntimeError):
                        db_migrations.run(conn, db.DATA_DIR)
            finally:
                conn.close()

            self.assertEqual(user_version(db.DB_PATH), 4)
            self.assertEqual(integrity(db.DB_PATH), "ok")
            self.assertEqual(dump_old_tables(db.DB_PATH), before_rows)
            for table in OLD_TABLES:
                self.assertEqual(columns(db.DB_PATH, table), before_columns[table])
            # 建表语句在事务内，回滚后不应留下半套 v5 结构
            self.assertFalse({t for t in V5_TABLES} & table_names(db.DB_PATH))
            self.assertFalse({i for i in V5_INDEXES} & index_names(db.DB_PATH))

            snapshot = box.path("moneybook.db.migrate-v4.bak")
            self.assertTrue(os.path.exists(snapshot))
            self.assertEqual(integrity(snapshot), "ok")
            self.assertEqual(user_version(snapshot), 4)

            # 去掉注入后可以正常升级
            db.init_db()
            self.assertEqual(user_version(db.DB_PATH), db_migrations.SCHEMA_VERSION)
            self.assertTrue({t for t in V5_TABLES} <= table_names(db.DB_PATH))

    def test_new_and_migrated_v5_schema_identical(self):
        fresh = Sandbox().__enter__()
        try:
            db.init_db()
            fresh_structure = v5_structure(db.DB_PATH)
            fresh_indexes = index_names(db.DB_PATH)
        finally:
            fresh.__exit__()

        migrated = Sandbox().__enter__()
        try:
            make_v4_db(db.DB_PATH)
            db.init_db()
            migrated_structure = v5_structure(db.DB_PATH)
            migrated_indexes = index_names(db.DB_PATH)
        finally:
            migrated.__exit__()

        for table in V5_TABLES:
            self.assertEqual(fresh_structure[table], migrated_structure[table],
                             "%s 的新库与迁移库结构必须完全一致" % table)
        self.assertEqual({i for i in fresh_indexes if i in V5_INDEXES},
                         {i for i in migrated_indexes if i in V5_INDEXES})
        self.assertEqual({i for i in fresh_indexes if i in V5_INDEXES}, set(V5_INDEXES))


if __name__ == "__main__":
    unittest.main(verbosity=2)
