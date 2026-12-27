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

import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
import unittest.mock
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import db  # noqa: E402
import db_migrations  # noqa: E402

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

            self.assertEqual(user_version(db.DB_PATH), 3)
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
            self.assertEqual(user_version(db.DB_PATH), 3)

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
            self.assertEqual(user_version(db.DB_PATH), 3)
            self.assertEqual(row_counts(db.DB_PATH)["ledger_category"], 14)

    def test_new_database_schema_and_seed(self):
        with Sandbox() as box:
            db.init_db()
            self.assertEqual(user_version(db.DB_PATH), 3)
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
            self.assertEqual(tables, expected)
            self.assertEqual((expense, income), (9, 5))  # 收支各一个「其他」，共 14 条

    def test_v2_upgrade_fixes_category_unique(self):
        with Sandbox():
            make_v2_db(db.DB_PATH)
            self.assertEqual(user_version(db.DB_PATH), 2)
            before_ids = {r[1]: r[0] for r in category_rows(db.DB_PATH) if r[3] == 0}
            self.assertEqual(len(category_rows(db.DB_PATH)), 14)  # 13 默认 + 1 自定义

            db.init_db()

            self.assertEqual(user_version(db.DB_PATH), 3)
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
            self.assertEqual(user_version(extracted), 3)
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
            shutil.rmtree(db.ATTACHMENTS_DIR)

            db.restore_from(zip_path)

            self.assertEqual(len(db.list_ledger()), 2)
            self.assertEqual(len(db.list_secrets()), 1)
            self.assertEqual(user_version(db.DB_PATH), 3)
            self.assertEqual(len(category_rows(db.DB_PATH)), 14)
            self.assertEqual(
                sorted(r[2] for r in category_rows(db.DB_PATH) if r[1] == "其他"),
                ["expense", "income"])
            with open(os.path.join(db.ATTACHMENTS_DIR, "2026", "receipt.txt"), encoding="utf-8") as f:
                self.assertEqual(f.read(), "凭证内容")
            with open(os.path.join(db.ATTACHMENTS_DIR, "cover.bin"), "rb") as f:
                self.assertEqual(f.read(), b"\x00\x01")
            self.assertTrue(os.path.exists(db.DB_PATH + ".bak"))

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

            self.assertEqual(user_version(db.DB_PATH), 3)
            self.assertEqual(len(db.list_ledger()), 3)
            self.assertIn("enc_version", table_columns(db.DB_PATH, "secret"))
            self.assertEqual(len(category_rows(db.DB_PATH)), 14)
            self.assertEqual(integrity(db.DB_PATH), "ok")


if __name__ == "__main__":
    unittest.main(verbosity=2)
