"""
tests/test_m1_data_layer.py — M1 数据层验收用例（stdlib unittest，无需 GUI）

覆盖：
  - 旧 v1.1 库（user_version=0）升级到 v2：数据保留、新列/索引/新表齐备
  - 重复 init_db 幂等（schema 与数据不变）
  - 迁移抛异常：版本号不变、快照存在、原库可打开
  - 备份/还原往返（库 + 附件）
  - WAL 下备份包含已提交内容（证明不是拷贝主库文件）
  - 新库首次启动 schema 与预设分类
  - 旧版裸 .db 备份还原后自动迁移
"""

import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import db  # noqa: E402
import db_migrations  # noqa: E402
from services import backup as backup_service  # noqa: E402

# 旧 v1.1 骨架库的建表语句（与 M0 前 db.py 一致：无 updated_at / enc_version）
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

LEGACY_TABLES = ("ledger", "ledger_category", "ledger_budget", "inventory",
                 "inventory_log", "loan", "bookmark", "secret", "setting")


class Sandbox:
    """把 db 的三个路径全局量指向临时目录，测试之间互不影响。"""

    def __enter__(self):
        self.dir = tempfile.mkdtemp(prefix="moneybook-test-")
        self.old = (db.DATA_DIR, db.DB_PATH, db.ATTACHMENTS_DIR)
        db.DATA_DIR = self.dir
        db.DB_PATH = os.path.join(self.dir, "moneybook.db")
        db.ATTACHMENTS_DIR = os.path.join(self.dir, "moneybook_attachments")
        return self

    def __exit__(self, *exc):
        db.DATA_DIR, db.DB_PATH, db.ATTACHMENTS_DIR = self.old
        shutil.rmtree(self.dir, ignore_errors=True)

    def path(self, *parts):
        return os.path.join(self.dir, *parts)


def make_legacy_db(path):
    """生成一个 v1.1 旧库：user_version=0，9 张表，含各表数据。"""
    conn = sqlite3.connect(path)
    try:
        conn.executescript(LEGACY_SCHEMA)
        conn.execute("PRAGMA foreign_keys = ON")
        conn.executemany(
            "INSERT INTO ledger(date, amount, type, category, account, tags, note, attachment, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            [("2026-01-05", 12.5, "expense", "餐饮", "微信", "早餐", "包子", "att/1.png", "2026-01-05T08:00:00"),
             ("2026-02-01", 1500.0, "income", "生活费", "银行卡", None, "二月生活费", None, "2026-02-01T09:00:00"),
             ("2026-02-14", 88.0, "expense", "购物", "支付宝", "礼物", None, None, "2026-02-14T20:00:00")],
        )
        conn.executemany(
            "INSERT INTO ledger_category(name, type, is_default) VALUES (?,?,1)",
            # v1.1 实际写入的 13 条：收入「其他」被 name 全局 UNIQUE 丢弃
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
            "INSERT INTO loan(item_id, borrower, loan_date, returned, note) VALUES (1,'室友','2026-01-04',0,'')")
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


def make_v2_db(path):
    """生成一个 M1 首版 v2 库：13 条默认分类 + 1 条自定义分类，user_version=2。"""
    make_legacy_db(path)
    conn = sqlite3.connect(path)
    try:
        conn.execute("ALTER TABLE ledger ADD COLUMN updated_at TEXT")
        conn.execute("ALTER TABLE secret ADD COLUMN enc_version INTEGER NOT NULL DEFAULT 1")
        conn.executescript("""
        CREATE INDEX IF NOT EXISTS idx_ledger_date ON ledger(date);
        CREATE INDEX IF NOT EXISTS idx_ledger_month_type ON ledger(date, type);
        CREATE INDEX IF NOT EXISTS idx_inventory_log_item ON inventory_log(item_id);
        CREATE INDEX IF NOT EXISTS idx_loan_item ON loan(item_id);
        CREATE INDEX IF NOT EXISTS idx_secret_title ON secret(title);
        CREATE TABLE IF NOT EXISTS panel_target (
            id INTEGER PRIMARY KEY AUTOINCREMENT, path TEXT NOT NULL,
            label TEXT, sort INTEGER NOT NULL DEFAULT 0);
        """)
        conn.execute(
            "INSERT OR IGNORE INTO ledger_category(name, type, is_default) "
            "VALUES ('自定义', 'expense', 0)")
        conn.execute("PRAGMA user_version = 2")
        conn.commit()
    finally:
        conn.close()


def category_rows(path):
    conn = sqlite3.connect(path)
    try:
        return [tuple(r) for r in conn.execute(
            "SELECT id, name, type, is_default FROM ledger_category ORDER BY id")]
    finally:
        conn.close()


def row_counts(path):
    conn = sqlite3.connect(path)
    try:
        return {t: conn.execute("SELECT COUNT(*) FROM %s" % t).fetchone()[0]
                for t in LEGACY_TABLES}
    finally:
        conn.close()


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


def table_columns(path, table):
    conn = sqlite3.connect(path)
    try:
        return {r[1] for r in conn.execute('PRAGMA table_info("%s")' % table)}
    finally:
        conn.close()


def schema_signature(path):
    conn = sqlite3.connect(path)
    try:
        rows = conn.execute(
            "SELECT type, name, COALESCE(sql, '') FROM sqlite_master "
            "WHERE name NOT LIKE 'sqlite_%' ORDER BY type, name").fetchall()
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        counts = {t: conn.execute("SELECT COUNT(*) FROM %s" % t).fetchone()[0]
                  for (t,) in conn.execute(
                      "SELECT name FROM sqlite_master WHERE type='table' "
                      "AND name NOT LIKE 'sqlite_%' ORDER BY name")}
    finally:
        conn.close()
    return version, rows, counts


class MigrationTests(unittest.TestCase):

    def test_legacy_upgrade_preserves_data(self):
        with Sandbox() as box:
            make_legacy_db(db.DB_PATH)
            before = row_counts(db.DB_PATH)
            self.assertEqual(user_version(db.DB_PATH), 0)

            db.init_db()

            self.assertEqual(user_version(db.DB_PATH), db_migrations.SCHEMA_VERSION)
            self.assertEqual(integrity(db.DB_PATH), "ok")
            after = row_counts(db.DB_PATH)
            # 业务表行数必须完全一致；ledger_category 因修复约束会补回收入「其他」
            self.assertEqual({k: v for k, v in after.items() if k != "ledger_category"},
                             {k: v for k, v in before.items() if k != "ledger_category"})
            self.assertEqual(after["ledger_category"], 14)
            self.assertIn("updated_at", table_columns(db.DB_PATH, "ledger"))
            self.assertIn("enc_version", table_columns(db.DB_PATH, "secret"))

            conn = sqlite3.connect(db.DB_PATH)
            try:
                versions = {r[0] for r in conn.execute("SELECT enc_version FROM secret")}
                indexes = {r[0] for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='index'")}
                tables = {r[0] for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'")}
                others = conn.execute(
                    "SELECT type, COUNT(*) FROM ledger_category WHERE name='其他' GROUP BY type"
                ).fetchall()
            finally:
                conn.close()
            self.assertEqual(versions, {1})  # 旧密文标记为 v1
            for idx in ("idx_ledger_date", "idx_ledger_month_type", "idx_inventory_log_item",
                        "idx_loan_item", "idx_secret_title"):
                self.assertIn(idx, indexes)
            self.assertIn("panel_target", tables)
            self.assertEqual(dict(others), {"expense": 1, "income": 1})

    def test_repeated_init_is_idempotent(self):
        with Sandbox() as box:
            make_legacy_db(db.DB_PATH)
            db.init_db()
            baseline = schema_signature(db.DB_PATH)
            for _ in range(3):
                db.init_db()
            self.assertEqual(schema_signature(db.DB_PATH), baseline)
            self.assertEqual(user_version(db.DB_PATH), db_migrations.SCHEMA_VERSION)

    def test_failed_migration_keeps_original(self):
        with Sandbox() as box:
            make_legacy_db(db.DB_PATH)
            before = row_counts(db.DB_PATH)

            def boom(conn):
                raise RuntimeError("injected migration failure")

            with unittest.mock.patch.object(db_migrations, "MIGRATIONS", ((2, boom),)):
                with self.assertRaises(RuntimeError):
                    db.init_db()

            self.assertEqual(user_version(db.DB_PATH), 0)
            self.assertEqual(integrity(db.DB_PATH), "ok")
            self.assertEqual(row_counts(db.DB_PATH), before)
            snapshot = box.path("moneybook.db.migrate-v1.bak")
            self.assertTrue(os.path.exists(snapshot))
            self.assertEqual(integrity(snapshot), "ok")

            # 恢复注册表后可正常升级
            db.init_db()
            self.assertEqual(user_version(db.DB_PATH), db_migrations.SCHEMA_VERSION)
            self.assertEqual(row_counts(db.DB_PATH)["ledger_category"], 14)

    def test_new_database_schema_and_seed(self):
        with Sandbox() as box:
            db.init_db()
            self.assertEqual(user_version(db.DB_PATH), db_migrations.SCHEMA_VERSION)
            self.assertEqual(integrity(db.DB_PATH), "ok")

            conn = sqlite3.connect(db.DB_PATH)
            try:
                tables = {r[0] for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' "
                    "AND name NOT LIKE 'sqlite_%'")}
                expense = conn.execute(
                    "SELECT COUNT(*) FROM ledger_category WHERE type='expense'").fetchone()[0]
                income = conn.execute(
                    "SELECT COUNT(*) FROM ledger_category WHERE type='income'").fetchone()[0]
            finally:
                conn.close()
            expected = set(LEGACY_TABLES) | {"panel_target"}
            # v5（ADR-013 §2）只新增四张表，不 ALTER 既有表
            expected |= {"todo", "bookmark_file", "inventory_attachment", "archive_log"}
            self.assertEqual(tables, expected)
            self.assertEqual((expense, income), (9, 5))  # 收支各一个「其他」，共 14 条

    def test_v2_upgrade_fixes_category_unique(self):
        with Sandbox():
            make_v2_db(db.DB_PATH)
            self.assertEqual(user_version(db.DB_PATH), 2)
            before_ids = {r[1]: r[0] for r in category_rows(db.DB_PATH) if r[3] == 0}
            self.assertEqual(len(category_rows(db.DB_PATH)), 14)  # 13 默认 + 1 自定义

            db.init_db()

            self.assertEqual(user_version(db.DB_PATH), db_migrations.SCHEMA_VERSION)
            self.assertEqual(integrity(db.DB_PATH), "ok")
            rows = category_rows(db.DB_PATH)
            defaults = [r for r in rows if r[3] == 1]
            self.assertEqual(len(defaults), 14)
            self.assertEqual(len([r for r in rows if r[2] == "expense" and r[3] == 1]), 9)
            self.assertEqual(len([r for r in rows if r[2] == "income" and r[3] == 1]), 5)
            self.assertEqual(
                sorted((r[1], r[2]) for r in rows if r[1] == "其他"),
                [("其他", "expense"), ("其他", "income")])
            # 自定义分类保留且 id 不变
            for name, old_id in before_ids.items():
                self.assertEqual([r[0] for r in rows if r[1] == name], [old_id])

            # 新约束允许同名不同类型，仍拒绝完全重复
            conn = sqlite3.connect(db.DB_PATH)
            try:
                conn.execute(
                    "INSERT INTO ledger_category(name, type, is_default) VALUES ('兼职', 'expense', 0)")
                conn.commit()
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute(
                        "INSERT INTO ledger_category(name, type, is_default) VALUES ('兼职', 'expense', 0)")
            finally:
                conn.close()

            # 重复升级仍幂等
            signature = schema_signature(db.DB_PATH)
            for _ in range(3):
                db.init_db()
            self.assertEqual(schema_signature(db.DB_PATH), signature)
            self.assertEqual(sum(1 for r in category_rows(db.DB_PATH) if r[3] == 1), 14)


class ConnectionTests(unittest.TestCase):

    def test_journal_mode_is_wal(self):
        with Sandbox() as box:
            db.init_db()
            with db.conn() as c:
                self.assertEqual(c.execute("PRAGMA journal_mode").fetchone()[0].lower(), "wal")
            with db.transaction() as c:
                c.execute("INSERT INTO setting(key, value) VALUES ('k', 'v')")
            with db.conn() as c:
                self.assertEqual(c.execute("SELECT value FROM setting WHERE key='k'").fetchone()[0], "v")

    def test_connection_closed_on_error(self):
        with Sandbox() as box:
            db.init_db()
            with self.assertRaises(sqlite3.OperationalError):
                with db.conn() as c:
                    c.execute("SELECT * FROM no_such_table")
            # 能继续正常开新连接（旧连接已被 finally 关闭）
            with db.conn() as c:
                self.assertEqual(c.execute("SELECT COUNT(*) FROM setting").fetchone()[0], 0)


class BackupTests(unittest.TestCase):

    def _seed(self):
        db.add_ledger("2026-03-01", 20.0, "expense", "餐饮", note="午饭")
        db.add_ledger("2026-03-02", 5.5, "expense", "交通")
        db.add_secret("邮箱", "a@b.com", b"cipher")
        db.add_inventory("笔记本", 2, "本")
        os.makedirs(os.path.join(db.ATTACHMENTS_DIR, "2026"), exist_ok=True)
        with open(os.path.join(db.ATTACHMENTS_DIR, "2026", "receipt.txt"), "w", encoding="utf-8") as f:
            f.write("凭证内容")
        with open(os.path.join(db.ATTACHMENTS_DIR, "cover.bin"), "wb") as f:
            f.write(b"\x00\x01")

    def test_backup_restore_roundtrip_with_attachments(self):
        with Sandbox() as box:
            db.init_db()
            self._seed()
            zip_path = box.path("backup.zip")

            db.backup_to(zip_path)
            self.assertTrue(zipfile.is_zipfile(zip_path))
            with zipfile.ZipFile(zip_path) as zf:
                names = set(zf.namelist())
                self.assertIn("moneybook.db", names)
                self.assertIn("manifest.json", names)
                self.assertIn("moneybook_attachments/2026/receipt.txt", names)
                self.assertIn("moneybook_attachments/cover.bin", names)
                zf.extract("moneybook.db", box.path("check"))
            extracted = box.path("check", "moneybook.db")
            self.assertEqual(integrity(extracted), "ok")
            self.assertEqual(user_version(extracted), db_migrations.SCHEMA_VERSION)
            conn = sqlite3.connect(extracted)
            try:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM ledger").fetchone()[0], 2)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM secret").fetchone()[0], 1)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM ledger_category").fetchone()[0], 14)
            finally:
                conn.close()

            # 破坏当前数据，再还原
            for row in db.list_ledger():
                db.delete_ledger(row["id"])
            for row in db.list_secrets():
                db.delete_secret(row["id"])
            # 清空但保留附件目录，便于验证旧目录会保留为 .bak
            for name in os.listdir(db.ATTACHMENTS_DIR):
                path = os.path.join(db.ATTACHMENTS_DIR, name)
                shutil.rmtree(path) if os.path.isdir(path) else os.remove(path)

            db.restore_from(zip_path)

            self.assertEqual(len(db.list_ledger()), 2)
            self.assertEqual(len(db.list_secrets()), 1)
            self.assertEqual(user_version(db.DB_PATH), db_migrations.SCHEMA_VERSION)
            self.assertEqual(len(category_rows(db.DB_PATH)), 14)
            self.assertEqual(
                sorted(r[2] for r in category_rows(db.DB_PATH) if r[1] == "其他"),
                ["expense", "income"])
            with open(os.path.join(db.ATTACHMENTS_DIR, "2026", "receipt.txt"), encoding="utf-8") as f:
                self.assertEqual(f.read(), "凭证内容")
            with open(os.path.join(db.ATTACHMENTS_DIR, "cover.bin"), "rb") as f:
                self.assertEqual(f.read(), b"\x00\x01")
            self.assertTrue(os.path.exists(db.DB_PATH + ".bak"))
            self.assertTrue(os.path.exists(db.ATTACHMENTS_DIR + ".bak"))
            self.assertFalse(os.path.exists(backup_service.marker_path(db.DB_PATH)))
            self.assertFalse(os.path.exists(db.DB_PATH + backup_service.DB_TMP_SUFFIX))
            self.assertFalse(os.path.exists(db.ATTACHMENTS_DIR + backup_service.DB_TMP_SUFFIX))

    def test_backup_captures_uncheckpointed_wal(self):
        with Sandbox() as box:
            db.init_db()
            raw = sqlite3.connect(db.DB_PATH)
            try:
                self.assertEqual(raw.execute("PRAGMA journal_mode").fetchone()[0].lower(), "wal")
                raw.execute(
                    "INSERT INTO ledger(date, amount, type, category, created_at, updated_at) "
                    "VALUES ('2026-04-01', 9.9, 'expense', '餐饮', '2026-04-01T10:00:00', NULL)")
                raw.commit()
                self.assertTrue(os.path.exists(db.DB_PATH + "-wal"))

                zip_path = box.path("wal-backup.zip")
                db.backup_to(zip_path)  # 连接未关闭，数据仍在 -wal
                wal = db.DB_PATH + "-wal"
                self.assertFalse(os.path.exists(wal) and os.path.getsize(wal) > 0,
                                 "备份前必须 checkpoint(TRUNCATE)，zip 不夹带 -wal")
            finally:
                raw.close()

            with zipfile.ZipFile(zip_path) as zf:
                zf.extract("moneybook.db", box.path("walcheck"))
            conn = sqlite3.connect(box.path("walcheck", "moneybook.db"))
            try:
                self.assertEqual(
                    conn.execute("SELECT COUNT(*) FROM ledger WHERE note IS NULL AND amount=9.9").fetchone()[0], 1)
            finally:
                conn.close()

    def test_backup_without_attachments_clears_on_restore(self):
        with Sandbox() as box:
            db.init_db()
            db.add_ledger("2026-06-01", 3.0, "expense", "其他")
            zip_path = box.path("empty-att.zip")
            db.backup_to(zip_path)

            # 备份后新增附件，还原时应被清掉（zip 备份以包内附件为准）
            os.makedirs(db.ATTACHMENTS_DIR, exist_ok=True)
            with open(os.path.join(db.ATTACHMENTS_DIR, "stale.txt"), "w", encoding="utf-8") as f:
                f.write("stale")

            db.restore_from(zip_path)
            self.assertTrue(os.path.isdir(db.ATTACHMENTS_DIR))
            self.assertEqual(os.listdir(db.ATTACHMENTS_DIR), [])
            self.assertEqual(len(db.list_ledger()), 1)

    def test_restore_legacy_plain_db_migrates(self):
        with Sandbox() as box:
            legacy = box.path("legacy.db")
            make_legacy_db(legacy)
            db.init_db()  # 先建当前库
            db.add_ledger("2026-05-01", 1.0, "expense", "其他")
            self.assertEqual(len(db.list_ledger()), 1)

            db.restore_from(legacy)

            self.assertEqual(user_version(db.DB_PATH), db_migrations.SCHEMA_VERSION)
            self.assertEqual(len(db.list_ledger()), 3)
            self.assertIn("enc_version", table_columns(db.DB_PATH, "secret"))
            self.assertEqual(len(category_rows(db.DB_PATH)), 14)
            self.assertEqual(integrity(db.DB_PATH), "ok")


def file_sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def dump_rows(path, sql):
    conn = sqlite3.connect(path)
    try:
        return [tuple(r) for r in conn.execute(sql)]
    finally:
        conn.close()


def build_zip(path, db_bytes=None, db_source=None, extra=None):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        if db_source:
            zf.write(db_source, "moneybook.db")
        elif db_bytes is not None:
            zf.writestr("moneybook.db", db_bytes)
        for name, data in (extra or {}).items():
            zf.writestr(name, data)
    return path


class RobustnessTests(unittest.TestCase):

    def test_v3_failure_midway_keeps_v2(self):
        with Sandbox() as box:
            make_v2_db(db.DB_PATH)
            before_categories = category_rows(db.DB_PATH)
            with unittest.mock.patch.object(
                    db_migrations, "seed_default_categories",
                    side_effect=RuntimeError("inject v3 failure")):
                with self.assertRaises(RuntimeError):
                    db.init_db()

            self.assertEqual(user_version(db.DB_PATH), 2)
            self.assertEqual(integrity(db.DB_PATH), "ok")
            self.assertEqual(category_rows(db.DB_PATH), before_categories)
            # 旧约束仍在：同名不同类型不允许
            conn = sqlite3.connect(db.DB_PATH)
            try:
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute("INSERT INTO ledger_category(name, type, is_default) "
                                 "VALUES ('兼职', 'expense', 0)")
            finally:
                conn.close()
            snapshot = box.path("moneybook.db.migrate-v2.bak")
            self.assertTrue(os.path.exists(snapshot))
            self.assertEqual(integrity(snapshot), "ok")
            self.assertFalse(os.path.exists(snapshot + "-wal"))

            db.init_db()
            self.assertEqual(user_version(db.DB_PATH), db_migrations.SCHEMA_VERSION)
            self.assertEqual(len(category_rows(db.DB_PATH)), 15)  # 14 默认 + 1 自定义

    def test_higher_version_is_rejected_without_writes(self):
        with Sandbox():
            make_legacy_db(db.DB_PATH)
            conn = sqlite3.connect(db.DB_PATH)
            conn.execute("PRAGMA user_version = 99")
            conn.commit()
            conn.close()
            before = file_sha256(db.DB_PATH)

            with self.assertRaises(db_migrations.SchemaVersionError):
                db.init_db()

            self.assertEqual(file_sha256(db.DB_PATH), before)
            self.assertFalse(os.path.exists(db.ATTACHMENTS_DIR))
            self.assertFalse(os.path.exists(backup_service.marker_path(db.DB_PATH)))
            self.assertFalse([n for n in os.listdir(db.DATA_DIR) if n.endswith(".bak")])

    def test_migration_preserves_rows_blobs_and_category_ids(self):
        with Sandbox():
            make_v2_db(db.DB_PATH)
            before = {
                "ledger": dump_rows(db.DB_PATH, "SELECT * FROM ledger ORDER BY id"),
                "secret": dump_rows(db.DB_PATH, "SELECT * FROM secret ORDER BY id"),
                "bookmark": dump_rows(db.DB_PATH, "SELECT * FROM bookmark ORDER BY id"),
                "inventory": dump_rows(db.DB_PATH, "SELECT * FROM inventory ORDER BY id"),
                "inventory_log": dump_rows(db.DB_PATH, "SELECT * FROM inventory_log ORDER BY id"),
                "loan": dump_rows(db.DB_PATH, "SELECT * FROM loan ORDER BY id"),
            }
            before_categories = category_rows(db.DB_PATH)

            db.init_db()

            for table, rows in before.items():
                self.assertEqual(
                    dump_rows(db.DB_PATH, "SELECT * FROM %s ORDER BY id" % table), rows,
                    "%s 行内容/BLOB 不应变化" % table)
            after_categories = category_rows(db.DB_PATH)
            after_by_id = {r[0]: r for r in after_categories}
            for row in before_categories:
                self.assertEqual(after_by_id.get(row[0]), row, "分类 id 必须保持不变")

    def test_new_database_indexes_and_updated_at(self):
        with Sandbox():
            db.init_db()
            conn = sqlite3.connect(db.DB_PATH)
            try:
                indexes = {r[0] for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='index'")}
            finally:
                conn.close()
            for idx in ("idx_ledger_date", "idx_ledger_month_type", "idx_inventory_log_item",
                        "idx_loan_item", "idx_secret_title"):
                self.assertIn(idx, indexes)
            db.add_ledger("2026-07-01", 1.0, "expense", "餐饮")
            self.assertTrue(db.list_ledger()[0]["updated_at"])

    def test_data_dir_env_override(self):
        target = tempfile.mkdtemp(prefix="mb-env-")
        try:
            env = os.environ.copy()
            env["MONEYBOOK_DATA_DIR"] = target
            proc = subprocess.run(
                [sys.executable, "-c", "import db; print(db.DATA_DIR)"],
                cwd=ROOT, env=env, capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(os.path.realpath(proc.stdout.strip()), os.path.realpath(target))
        finally:
            shutil.rmtree(target, ignore_errors=True)

    def test_network_path_detection(self):
        self.assertTrue(db._is_network_path(r"\\server\share\moneybook.db"))
        self.assertTrue(db._is_network_path("//server/share/moneybook.db"))
        self.assertFalse(db._is_network_path(os.path.join(tempfile.gettempdir(), "x.db")))

    def test_write_waits_for_lock(self):
        with Sandbox():
            db.init_db()
            blocker = sqlite3.connect(db.DB_PATH, isolation_level=None)
            try:
                blocker.execute("PRAGMA journal_mode = WAL")
                blocker.execute("BEGIN IMMEDIATE")
                errors = []

                def writer():
                    try:
                        db.set_setting("contended", "1")
                    except Exception as exc:  # noqa: BLE001 - 测试需要捕获
                        errors.append(exc)

                thread = threading.Thread(target=writer)
                thread.start()
                time.sleep(0.3)
                blocker.execute("ROLLBACK")
            finally:
                blocker.close()
            thread.join(10)
            self.assertFalse(errors)
            self.assertEqual(db.get_setting("contended"), "1")

    def test_write_retries_after_lock_timeout(self):
        with Sandbox():
            db.init_db()
            old_busy, old_retries = db.BUSY_TIMEOUT_MS, db.WRITE_RETRIES
            db.BUSY_TIMEOUT_MS, db.WRITE_RETRIES = 100, 3
            blocker = sqlite3.connect(db.DB_PATH, isolation_level=None)
            try:
                blocker.execute("PRAGMA journal_mode = WAL")
                blocker.execute("BEGIN IMMEDIATE")
                errors = []

                def writer():
                    try:
                        db.set_setting("retried", "1")
                    except Exception as exc:  # noqa: BLE001
                        errors.append(exc)

                thread = threading.Thread(target=writer)
                thread.start()
                time.sleep(0.25)       # 让第一次 BEGIN 超时并进入重试
                blocker.execute("ROLLBACK")
            finally:
                blocker.close()
                db.BUSY_TIMEOUT_MS, db.WRITE_RETRIES = old_busy, old_retries
            thread.join(10)
            self.assertFalse(errors)
            self.assertEqual(db.get_setting("retried"), "1")

    def test_network_path_rejected_before_wal(self):
        with Sandbox():
            db.init_db()
            with unittest.mock.patch.object(db, "_is_network_path", return_value=True):
                with self.assertRaises(RuntimeError) as ctx:
                    db._open_configured()
            self.assertIn("共享/UNC", str(ctx.exception))
        self.assertEqual(set(db.journal_status()), {"mode", "fallback"})

    def test_concurrent_restore_is_rejected(self):
        with Sandbox() as box:
            db.init_db()
            db.add_ledger("2026-01-01", 1.0, "expense", "餐饮")
            zip_path = box.path("b.zip")
            db.backup_to(zip_path)
            before = file_sha256(db.DB_PATH)

            acquired, release = threading.Event(), threading.Event()

            def hold_lock():
                with backup_service.operation_lock("模拟还原", blocking=False):
                    acquired.set()
                    release.wait(5)

            thread = threading.Thread(target=hold_lock)
            thread.start()
            try:
                self.assertTrue(acquired.wait(5))
                with self.assertRaises(backup_service.RestoreError):
                    db.restore_from(zip_path)
            finally:
                release.set()
                thread.join(5)
            self.assertEqual(file_sha256(db.DB_PATH), before)

    def test_missing_db_and_unique_backup_raises_without_empty_db(self):
        with Sandbox():
            db.init_db()
            marker = backup_service.marker_path(db.DB_PATH)
            with open(marker, "w", encoding="utf-8") as f:
                json.dump({
                    "marker_version": 2, "run_id": "r1", "phase": "switching",
                    "db_renamed": True, "att_renamed": False,
                    "db_bak": db.DB_PATH + ".bak.r1",
                    "attachments_bak": db.ATTACHMENTS_DIR + ".bak.r1",
                }, f)
            os.remove(db.DB_PATH)                 # 主库缺失 + 唯一备份也不存在

            with self.assertRaises(backup_service.RestoreError):
                db.init_db()
            self.assertFalse(os.path.exists(db.DB_PATH), "不得新建空库")
            self.assertTrue(os.path.exists(marker))

    def test_missing_unique_backup_but_live_db_keeps_marker(self):
        with Sandbox():
            db.init_db()
            db.add_ledger("2026-01-01", 1.0, "expense", "餐饮", note="live")
            marker = backup_service.marker_path(db.DB_PATH)
            with open(marker, "w", encoding="utf-8") as f:
                json.dump({
                    "marker_version": 2, "run_id": "r2", "phase": "switching",
                    "db_renamed": True, "att_renamed": False,
                    "db_bak": db.DB_PATH + ".bak.r2",
                    "attachments_bak": db.ATTACHMENTS_DIR + ".bak.r2",
                }, f)

            db.init_db()                          # 主库在：warning，不清 marker

            self.assertEqual(len(db.list_ledger()), 1)
            self.assertTrue(os.path.exists(marker))

    def test_missing_attachments_and_unique_backup_raises(self):
        with Sandbox():
            db.init_db()
            marker = backup_service.marker_path(db.DB_PATH)
            with open(marker, "w", encoding="utf-8") as f:
                json.dump({
                    "marker_version": 2, "run_id": "r3", "phase": "attachments",
                    "db_renamed": False, "att_renamed": True,
                    "db_bak": db.DB_PATH + ".bak.r3",
                    "attachments_bak": db.ATTACHMENTS_DIR + ".bak.r3",
                }, f)
            shutil.rmtree(db.ATTACHMENTS_DIR)

            with self.assertRaises(backup_service.RestoreError):
                db.init_db()
            self.assertTrue(os.path.exists(marker))

    def test_legacy_marker_rolls_back_stable_bak(self):
        with Sandbox():
            db.init_db()
            db.add_ledger("2026-01-01", 1.0, "expense", "餐饮", note="旧数据")
            os.makedirs(db.ATTACHMENTS_DIR, exist_ok=True)
            with open(os.path.join(db.ATTACHMENTS_DIR, "old.txt"), "w", encoding="utf-8") as f:
                f.write("old")

            shutil.copyfile(db.DB_PATH, db.DB_PATH + ".bak")
            os.remove(db.DB_PATH)
            shutil.copytree(db.ATTACHMENTS_DIR, db.ATTACHMENTS_DIR + ".bak")
            shutil.rmtree(db.ATTACHMENTS_DIR)

            marker = backup_service.marker_path(db.DB_PATH)
            with open(marker, "w", encoding="utf-8") as f:
                json.dump({                       # 5ebce89 旧格式：无 run_id / flags
                    "phase": "switching",
                    "db_bak": db.DB_PATH + ".bak",
                    "attachments_bak": db.ATTACHMENTS_DIR + ".bak",
                }, f)

            db.init_db()

            self.assertEqual(len(db.list_ledger()), 1)
            self.assertTrue(os.path.exists(os.path.join(db.ATTACHMENTS_DIR, "old.txt")))
            self.assertFalse(os.path.exists(marker))

    def test_legacy_marker_missing_backup_and_db_raises(self):
        with Sandbox():
            db.init_db()
            marker = backup_service.marker_path(db.DB_PATH)
            with open(marker, "w", encoding="utf-8") as f:
                json.dump({
                    "phase": "switching",
                    "db_bak": db.DB_PATH + ".bak",
                    "attachments_bak": db.ATTACHMENTS_DIR + ".bak",
                }, f)
            os.remove(db.DB_PATH)

            with self.assertRaises(backup_service.RestoreError):
                db.init_db()
            self.assertFalse(os.path.exists(db.DB_PATH), "不得新建空库")
            self.assertTrue(os.path.exists(marker))

    def test_default_backup_name(self):
        with Sandbox():
            db.init_db()
            path = db.backup_to()
            self.assertEqual(os.path.dirname(path), db.DATA_DIR)
            self.assertRegex(os.path.basename(path),
                             r"^moneybook-backup-\d{8}-\d{4}\.zip$")
            self.assertTrue(zipfile.is_zipfile(path))
            with zipfile.ZipFile(path) as zf:
                manifest = json.loads(zf.read("manifest.json"))
            self.assertEqual(manifest["app_id"], backup_service.APP_ID)
            self.assertEqual(manifest["schema_version"], db_migrations.SCHEMA_VERSION)


class RestoreSafetyTests(unittest.TestCase):

    def _assert_live_untouched(self, before_hash):
        self.assertEqual(file_sha256(db.DB_PATH), before_hash)
        self.assertFalse(os.path.exists(backup_service.marker_path(db.DB_PATH)))

    def test_reject_corrupt_database(self):
        with Sandbox() as box:
            db.init_db()
            db.add_ledger("2026-01-01", 1.0, "expense", "餐饮")
            before = file_sha256(db.DB_PATH)
            bad = build_zip(box.path("bad.zip"), db_bytes=b"this is not sqlite")
            with self.assertRaises(backup_service.RestoreError):
                db.restore_from(bad)
            self._assert_live_untouched(before)

    def test_reject_high_version(self):
        with Sandbox() as box:
            db.init_db()
            before = file_sha256(db.DB_PATH)
            legacy = box.path("future.db")
            make_legacy_db(legacy)
            conn = sqlite3.connect(legacy)
            conn.execute("PRAGMA user_version = 99")
            conn.commit()
            conn.close()
            bad = build_zip(box.path("future.zip"), db_source=legacy)
            with self.assertRaises(backup_service.RestoreError):
                db.restore_from(bad)
            self._assert_live_untouched(before)

    def test_reject_missing_database_member(self):
        with Sandbox() as box:
            db.init_db()
            before = file_sha256(db.DB_PATH)
            bad = build_zip(box.path("nodbe.zip"),
                            extra={"moneybook_attachments/x.txt": "x"})
            with self.assertRaises(backup_service.RestoreError):
                db.restore_from(bad)
            self._assert_live_untouched(before)

    def test_reject_path_traversal(self):
        with Sandbox() as box:
            db.init_db()
            before = file_sha256(db.DB_PATH)
            evil = os.path.join(os.path.dirname(box.dir), "evil.txt")
            bad = build_zip(
                box.path("evil.zip"), db_source=db.DB_PATH,
                extra={"moneybook_attachments/../../evil.txt": "owned"})
            with self.assertRaises(backup_service.RestoreError):
                db.restore_from(bad)
            self._assert_live_untouched(before)
            self.assertFalse(os.path.exists(evil))

    def test_attachment_switch_failure_rolls_back(self):
        with Sandbox() as box:
            db.init_db()
            db.add_ledger("2026-01-01", 1.0, "expense", "餐饮", note="旧数据")
            os.makedirs(db.ATTACHMENTS_DIR, exist_ok=True)
            old_file = os.path.join(db.ATTACHMENTS_DIR, "old.txt")
            with open(old_file, "w", encoding="utf-8") as f:
                f.write("old")

            # 造一个含“新数据/新附件”的备份
            db.add_ledger("2026-01-02", 2.0, "expense", "餐饮", note="新数据")
            new_file = os.path.join(db.ATTACHMENTS_DIR, "new.txt")
            with open(new_file, "w", encoding="utf-8") as f:
                f.write("new")
            new_zip = box.path("new.zip")
            db.backup_to(new_zip)

            # 回到旧状态
            for row in db.list_ledger():
                db.delete_ledger(row["id"])
            db.add_ledger("2026-01-01", 1.0, "expense", "餐饮", note="旧数据")
            os.remove(new_file)

            real_replace = os.replace
            target = os.path.abspath(db.ATTACHMENTS_DIR)

            def flaky_replace(src, dst):
                if os.path.abspath(dst) == target:
                    raise OSError("inject attachment switch failure")
                return real_replace(src, dst)

            with unittest.mock.patch("services.backup.os.replace",
                                     side_effect=flaky_replace):
                with self.assertRaises(OSError):
                    db.restore_from(new_zip)

            # 注入故障仍在时回滚可能失败，标记留给 init_db() 兜底
            db.init_db()

            notes = [r["note"] for r in db.list_ledger()]
            self.assertIn("旧数据", notes)
            self.assertNotIn("新数据", notes)
            self.assertTrue(os.path.exists(old_file))
            self.assertFalse(os.path.exists(os.path.join(db.ATTACHMENTS_DIR, "new.txt")))
            self.assertFalse(os.path.exists(backup_service.marker_path(db.DB_PATH)))
            self.assertFalse(os.path.exists(db.DB_PATH + backup_service.DB_TMP_SUFFIX))
            self.assertFalse(os.path.exists(db.ATTACHMENTS_DIR + backup_service.DB_TMP_SUFFIX))
            self.assertEqual(integrity(db.DB_PATH), "ok")


class HardeningTests(unittest.TestCase):

    def test_snapshot_taken_after_lock_via_second_connection(self):
        with Sandbox():
            make_v2_db(db.DB_PATH)
            events = []
            real_snapshot = db_migrations._snapshot
            real_ensure = db_migrations.ensure_columns

            def snapshot(*args, **kwargs):
                events.append("snapshot")
                return real_snapshot(*args, **kwargs)

            def ensure(conn):
                events.append(("ensure", conn.in_transaction))
                return real_ensure(conn)

            with unittest.mock.patch.object(db_migrations, "_snapshot", side_effect=snapshot), \
                    unittest.mock.patch.object(db_migrations, "ensure_columns", side_effect=ensure):
                db.init_db()

            self.assertEqual(events[0], "snapshot")
            self.assertEqual(events[1][0], "ensure")
            self.assertTrue(events[1][1], "ensure_columns 必须在迁移事务内执行")
            self.assertEqual(user_version(db.DB_PATH), db_migrations.SCHEMA_VERSION)

    def test_locked_high_version_raises_without_snapshot_or_restore(self):
        with Sandbox():
            make_legacy_db(db.DB_PATH)
            with unittest.mock.patch.object(
                    db_migrations, "current_version", side_effect=[1, 99]), \
                    unittest.mock.patch.object(db_migrations, "_snapshot") as snap, \
                    unittest.mock.patch.object(db_migrations, "_restore_snapshot") as restore:
                with self.assertRaises(db_migrations.SchemaVersionError):
                    db.init_db()
            snap.assert_not_called()
            restore.assert_not_called()
            self.assertEqual(user_version(db.DB_PATH), 0)

    def test_locked_already_current_skips_snapshot(self):
        with Sandbox():
            make_legacy_db(db.DB_PATH)
            with unittest.mock.patch.object(
                    db_migrations, "current_version",
                    side_effect=[1, db_migrations.SCHEMA_VERSION]), \
                    unittest.mock.patch.object(db_migrations, "_snapshot") as snap:
                db.init_db()
            snap.assert_not_called()
            self.assertEqual(user_version(db.DB_PATH), 0)

    def test_begin_failure_does_not_restore_snapshot(self):
        with Sandbox():
            make_legacy_db(db.DB_PATH)
            blocker = sqlite3.connect(db.DB_PATH, isolation_level=None)
            conn = sqlite3.connect(db.DB_PATH, isolation_level=None, timeout=0.05)
            try:
                blocker.execute("BEGIN IMMEDIATE")   # 占住写锁，让 BEGIN IMMEDIATE 超时
                conn.execute("PRAGMA busy_timeout = 50")
                with unittest.mock.patch.object(db_migrations, "_restore_snapshot") as restore:
                    with self.assertRaises(sqlite3.OperationalError):
                        db_migrations.run(conn, db.DATA_DIR)
                restore.assert_not_called()
                self.assertEqual(user_version(db.DB_PATH), 0)
            finally:
                conn.close()
                blocker.rollback()
                blocker.close()

    def test_rollback_ok_does_not_restore_snapshot(self):
        with Sandbox() as box:
            make_v2_db(db.DB_PATH)
            with unittest.mock.patch.object(
                    db_migrations, "seed_default_categories",
                    side_effect=RuntimeError("inject v3 failure")), \
                    unittest.mock.patch.object(db_migrations, "_restore_snapshot") as restore:
                with self.assertRaises(RuntimeError):
                    db.init_db()
            restore.assert_not_called()
            self.assertEqual(user_version(db.DB_PATH), 2)
            self.assertEqual(integrity(db.DB_PATH), "ok")
            self.assertTrue(os.path.exists(box.path("moneybook.db.migrate-v2.bak")))

    def test_restore_temp_migration_failure_keeps_live(self):
        with Sandbox() as box:
            legacy = box.path("legacy.db")
            make_legacy_db(legacy)
            zip_path = box.path("legacy.zip")
            with zipfile.ZipFile(zip_path, "w") as zf:
                zf.write(legacy, "moneybook.db")

            db.init_db()
            db.add_ledger("2026-01-01", 1.0, "expense", "餐饮", note="live")
            before = file_sha256(db.DB_PATH)

            with unittest.mock.patch.object(
                    db, "_migrate_db_file", side_effect=RuntimeError("inject temp migrate")):
                with self.assertRaises(RuntimeError):
                    db.restore_from(zip_path)

            self.assertEqual(file_sha256(db.DB_PATH), before)
            self.assertFalse(os.path.exists(backup_service.marker_path(db.DB_PATH)))
            self.assertFalse(os.path.exists(db.DB_PATH + backup_service.DB_TMP_SUFFIX))
            self.assertFalse(os.path.exists(db.ATTACHMENTS_DIR + backup_service.DB_TMP_SUFFIX))

    def test_stale_bak_ignored_when_marker_flags_false(self):
        for phase in ("prepared", "switching"):
            with self.subTest(phase=phase), Sandbox():
                db.init_db()
                db.add_ledger("2026-01-01", 1.0, "expense", "餐饮", note="当前数据")
                os.makedirs(db.ATTACHMENTS_DIR, exist_ok=True)
                current = os.path.join(db.ATTACHMENTS_DIR, "current.txt")
                with open(current, "w", encoding="utf-8") as f:
                    f.write("current")
                # 模拟上次成功还原留下的旧 .bak（不得被本次 marker 误用）
                shutil.copyfile(db.DB_PATH, db.DB_PATH + ".bak")
                stale_att = db.ATTACHMENTS_DIR + ".bak"
                os.makedirs(stale_att, exist_ok=True)
                with open(os.path.join(stale_att, "stale.txt"), "w", encoding="utf-8") as f:
                    f.write("stale")

                marker = backup_service.marker_path(db.DB_PATH)
                with open(marker, "w", encoding="utf-8") as f:
                    json.dump({
                        "run_id": "old-run", "phase": phase,
                        "db_renamed": False, "att_renamed": False,
                        "db_bak": db.DB_PATH + ".bak.old-run",
                        "attachments_bak": db.ATTACHMENTS_DIR + ".bak.old-run",
                    }, f)

                db.init_db()

                self.assertTrue(os.path.exists(current))
                self.assertFalse(os.path.exists(os.path.join(db.ATTACHMENTS_DIR, "stale.txt")))
                self.assertEqual(len(db.list_ledger()), 1)
                self.assertFalse(os.path.exists(marker))

    def test_corrupt_or_empty_marker_is_cleaned(self):
        for content in ("", "not json", "[]"):
            with self.subTest(content=content), Sandbox():
                db.init_db()
                db.add_ledger("2026-01-01", 1.0, "expense", "餐饮", note="keep")
                marker = backup_service.marker_path(db.DB_PATH)
                with open(marker, "w", encoding="utf-8") as f:
                    f.write(content)

                db.init_db()

                self.assertEqual(len(db.list_ledger()), 1)
                self.assertFalse(os.path.exists(marker))

    def test_bak_cleanup_failure_is_reported(self):
        with Sandbox() as box:
            db.init_db()
            p1 = box.path("one.zip")
            db.backup_to(p1)
            db.restore_from(p1)                 # 产生稳定 .bak
            stable_att = db.ATTACHMENTS_DIR + ".bak"
            self.assertTrue(os.path.isdir(stable_att))

            p2 = box.path("two.zip")
            db.backup_to(p2)
            real_remove = backup_service._remove_strict

            def strict(path):
                if os.path.abspath(path) == os.path.abspath(stable_att):
                    raise backup_service.RestoreError("inject .bak cleanup failure")
                return real_remove(path)

            with unittest.mock.patch("services.backup._remove_strict", side_effect=strict):
                with self.assertRaises(backup_service.RestoreError):
                    db.restore_from(p2)

            # 数据已切换成功，但清理失败必须显式报错；marker 不应残留
            self.assertEqual(len(db.list_ledger()), 0)
            self.assertFalse(os.path.exists(backup_service.marker_path(db.DB_PATH)))

    def test_reject_ads_and_reserved_names(self):
        with Sandbox() as box:
            db.init_db()
            before = file_sha256(db.DB_PATH)
            for member in ("moneybook_attachments/C:evil",
                           "moneybook_attachments/a.txt:stream",
                           "moneybook_attachments/CON",
                           "moneybook_attachments/tail. "):
                with self.subTest(member=member):
                    bad = build_zip(box.path("bad-member.zip"), db_source=db.DB_PATH,
                                    extra={member: "x"})
                    with self.assertRaises(backup_service.RestoreError):
                        db.restore_from(bad)
                    self.assertEqual(file_sha256(db.DB_PATH), before)

    def test_backup_dest_inside_attachments_rejected(self):
        with Sandbox():
            db.init_db()
            with self.assertRaises(ValueError):
                db.backup_to(os.path.join(db.ATTACHMENTS_DIR, "x.zip"))

    def test_backup_before_init_db(self):
        with Sandbox():
            path = db.backup_to()
            self.assertTrue(zipfile.is_zipfile(path))
            with zipfile.ZipFile(path) as zf:
                manifest = json.loads(zf.read("manifest.json"))
            self.assertEqual(manifest["schema_version"], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
