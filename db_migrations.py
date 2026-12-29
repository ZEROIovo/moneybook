"""
db_migrations.py — SQLite schema 版本迁移（ADR-003）

职责：
  1. 以 `PRAGMA user_version` 记录 schema 版本；
  2. `ensure_columns()` 用 `PRAGMA table_info` 比对补列（修「旧库 CREATE TABLE IF NOT EXISTS 不生效」）；
  3. `run()` 按注册表顺序执行未应用的版本脚本，升级前做在线快照，失败回滚并还原快照。

约束（评审清单）：
  - 迁移里禁止 `page.update()`、禁止读 settings；
  - 统一用 `IF NOT EXISTS` / `ensure_column` / 先查再改，保证幂等可重入；
  - 禁止删列删表，弃用字段只停止写入，保留 ≥1 个版本后再清理；
  - 新增版本：迁移函数 + `SCHEMA_VERSION` 自增 + tests/ 对应用例，三者同批提交。
"""

import os
import sqlite3

# 当前程序支持的 schema 版本
#   v1 = M0 之前的骨架库，v2 = M1 基建，v3 = 分类唯一约束修正，v4 = M2 分类软删除，
#   v5 = M3 待办/归档四张新表 + 7 个索引（ADR-013 §2，只增不改既有表）
SCHEMA_VERSION = 5

# 学生向默认分类（收入/支出各有「其他」，共 14 条）
DEFAULT_EXPENSE = ("餐饮", "交通", "购物", "文具", "娱乐", "学习", "话费", "日用", "其他")
DEFAULT_INCOME = ("生活费", "兼职", "奖学金", "红包", "其他")
DEFAULT_CATEGORIES = (tuple((n, "expense") for n in DEFAULT_EXPENSE)
                      + tuple((n, "income") for n in DEFAULT_INCOME))

# 可由 ADD COLUMN 表达的新增列：表, 列, 类型/默认值
COLUMN_UPGRADES = (
    ("ledger", "updated_at", "TEXT"),
    ("secret", "enc_version", "INTEGER NOT NULL DEFAULT 1"),
    ("ledger_category", "is_active", "INTEGER NOT NULL DEFAULT 1"),
)

# v5 新表 DDL（ADR-013 §2.3）：只增表，不 ALTER 任何既有表。
# 唯一来源：新库（db._create_all）与 v4→v5 迁移（_migrate_v4_to_v5）共用本常量，
# 结构比对由 tests/test_m3_schema_v5.py 把关（ADR-013 §2.6 A4）。
V5_TABLES = (
    # 最小待办：仅供仪表盘与小部件，不扩成第五模块（无 sort / priority / item_id）
    """
    CREATE TABLE IF NOT EXISTS todo (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        text       TEXT    NOT NULL,
        due_date   TEXT,                                  -- YYYY-MM-DD；NULL = 无到期日，排序排最后
        done       INTEGER NOT NULL DEFAULT 0 CHECK (done IN (0,1)),
        created_at TEXT    NOT NULL,
        done_at    TEXT                                   -- 勾选完成时刻；取消完成时清空
    )
    """,
    # 收藏夹文件：与网页书签并列的独立记录，不带 bookmark_id 父外键
    """
    CREATE TABLE IF NOT EXISTS bookmark_file (
        id            INTEGER PRIMARY KEY AUTOINCREMENT,
        title         TEXT,                               -- 展示名，缺省取 original_name
        rel_path      TEXT    NOT NULL,                   -- 相对 attachments/ 的 POSIX 路径
        original_name TEXT    NOT NULL,
        size          INTEGER NOT NULL CHECK (size >= 0),
        sha256        TEXT    NOT NULL,
        mime          TEXT,
        tags          TEXT,                               -- 逗号分隔，与 bookmark 同约定
        created_at    TEXT    NOT NULL
    )
    """,
    # 库存附件：一物多附件；删物品级联删记录，但磁盘文件不删（ADR-013 §2.3.4）
    """
    CREATE TABLE IF NOT EXISTS inventory_attachment (
        id            INTEGER PRIMARY KEY AUTOINCREMENT,
        item_id       INTEGER NOT NULL,
        rel_path      TEXT    NOT NULL,                   -- 相对 attachments/ 的 POSIX 路径
        original_name TEXT    NOT NULL,
        size          INTEGER NOT NULL CHECK (size >= 0),
        sha256        TEXT    NOT NULL,
        mime          TEXT,
        created_at    TEXT    NOT NULL,
        FOREIGN KEY (item_id) REFERENCES inventory(id) ON DELETE CASCADE
    )
    """,
    # 归档日志：撤销与审计；是否「目标已删除」由展示时左连接判断，不设 state 列
    """
    CREATE TABLE IF NOT EXISTS archive_log (
        id            INTEGER PRIMARY KEY AUTOINCREMENT,
        kind          TEXT    NOT NULL CHECK (kind IN ('bookmark_file','inventory_attachment')),
        target_id     INTEGER,                            -- 对应 bookmark_file.id / inventory_attachment.id
        batch_id      TEXT    NOT NULL,                   -- 同一次拖入的多文件共用一个 batch，支持整批撤销
        source_path   TEXT,                               -- 仅用于展示「来源」，绝不参与还原或定位
        rel_path      TEXT    NOT NULL,
        original_name TEXT    NOT NULL,
        size          INTEGER NOT NULL CHECK (size >= 0),
        sha256        TEXT    NOT NULL,
        mode          TEXT    NOT NULL DEFAULT 'copy' CHECK (mode IN ('copy','move')),
        created_at    TEXT    NOT NULL,
        undone_at     TEXT                                -- NULL = 未撤销
    )
    """,
)

V5_INDEXES = (
    "CREATE INDEX IF NOT EXISTS idx_todo_open ON todo(done, due_date)",
    "CREATE INDEX IF NOT EXISTS idx_bookmark_file_sha ON bookmark_file(sha256)",
    "CREATE INDEX IF NOT EXISTS idx_bookmark_file_created ON bookmark_file(created_at)",
    "CREATE INDEX IF NOT EXISTS idx_inv_att_item ON inventory_attachment(item_id)",
    "CREATE INDEX IF NOT EXISTS idx_inv_att_sha ON inventory_attachment(sha256)",
    "CREATE INDEX IF NOT EXISTS idx_archive_log_created ON archive_log(created_at)",
    "CREATE INDEX IF NOT EXISTS idx_archive_log_active ON archive_log(undone_at, created_at)",
)


def create_v5_objects(conn):
    """建 v5 的四张表与 7 个索引（IF NOT EXISTS，可重复执行）。"""
    for sql in V5_TABLES:
        conn.execute(sql)
    for sql in V5_INDEXES:
        conn.execute(sql)


def _has_table(conn, name):
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone()
    return row is not None


def _columns(conn, table):
    return {r[1] for r in conn.execute('PRAGMA table_info("%s")' % table)}


def ensure_column(conn, table, column, decl):
    """缺列则 ALTER TABLE ADD COLUMN；已存在返回 False（幂等）。"""
    if column in _columns(conn, table):
        return False
    conn.execute('ALTER TABLE "%s" ADD COLUMN "%s" %s' % (table, column, decl))
    return True


def ensure_columns(conn):
    """补齐所有登记过的列，返回本次实际新增的列名列表。"""
    changed = []
    for table, column, decl in COLUMN_UPGRADES:
        if _has_table(conn, table) and ensure_column(conn, table, column, decl):
            changed.append("%s.%s" % (table, column))
    return changed


# ---------------------------------------------------------------
# 版本脚本
# ---------------------------------------------------------------

def _migrate_v1_to_v2(conn):
    """v1 → v2：补列、4 组索引 + 1 个密码本索引、panel_target 表。"""
    for table, column, decl in COLUMN_UPGRADES:
        ensure_column(conn, table, column, decl)

    # 月度汇总走 date LIKE，分类占比按 date+type 过滤
    conn.execute("CREATE INDEX IF NOT EXISTS idx_ledger_date ON ledger(date)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_ledger_month_type ON ledger(date, type)")
    # 按物品查流水 / 借还
    conn.execute("CREATE INDEX IF NOT EXISTS idx_inventory_log_item ON inventory_log(item_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_loan_item ON loan(item_id)")
    # 密码本搜索
    conn.execute("CREATE INDEX IF NOT EXISTS idx_secret_title ON secret(title)")

    # 悬浮小窗「常用目标文件夹」快捷按钮
    conn.execute("""
    CREATE TABLE IF NOT EXISTS panel_target (
        id      INTEGER PRIMARY KEY AUTOINCREMENT,
        path    TEXT NOT NULL,
        label   TEXT,
        sort    INTEGER NOT NULL DEFAULT 0
    )
    """)


def seed_default_categories(conn):
    """补齐缺失的默认分类（按 (name, type) 判重，可重复执行）。"""
    for name, type_ in DEFAULT_CATEGORIES:
        conn.execute(
            "INSERT OR IGNORE INTO ledger_category(name, type, is_default) VALUES (?,?,1)",
            (name, type_),
        )


def _migrate_v2_to_v3(conn):
    """v2 → v3：ledger_category 唯一约束由 name 改为 (name, type)，并补齐 14 条默认分类。

    原约束导致收入「其他」与支出「其他」重名、被 INSERT OR IGNORE 静默丢弃。
    SQLite 不能直接改 UNIQUE，只能重建表；在迁移事务内复制全部行（保留 id），
    DROP 旧表后改名，再补默认分类。
    """
    conn.execute("DROP TABLE IF EXISTS ledger_category_new")
    conn.execute("""
    CREATE TABLE ledger_category_new (
        id      INTEGER PRIMARY KEY AUTOINCREMENT,
        name    TEXT NOT NULL,
        type    TEXT NOT NULL,                  -- 'income' | 'expense'
        is_default INTEGER DEFAULT 1,
        UNIQUE(name, type)
    )
    """)
    conn.execute(
        "INSERT INTO ledger_category_new(id, name, type, is_default) "
        "SELECT id, name, type, is_default FROM ledger_category"
    )
    conn.execute("DROP TABLE ledger_category")
    conn.execute("ALTER TABLE ledger_category_new RENAME TO ledger_category")
    # 旧库缺的收入「其他」在此补回；其余默认项已存在则忽略
    seed_default_categories(conn)


def _migrate_v3_to_v4(conn):
    """v3 → v4：分类软删除列 `is_active` + 账户自动补全用的索引。

    软删除而不是物理删除：`ledger.category` 存的是分类名文本，历史记录因此
    永远显示记账当时的分类名；被删分类只从下拉里消失（`is_active=0`）。
    """
    ensure_column(conn, "ledger_category", "is_active", "INTEGER NOT NULL DEFAULT 1")
    conn.execute("UPDATE ledger_category SET is_active = 1 WHERE is_active IS NULL")
    # 账户/支付方式自动补全按 account 分组统计
    conn.execute("CREATE INDEX IF NOT EXISTS idx_ledger_account ON ledger(account)")


def _migrate_v4_to_v5(conn):
    """v4 → v5：只新增 todo / bookmark_file / inventory_attachment / archive_log 四张表 + 7 个索引。

    只加不减：不 ALTER、不 DROP、不回填行，所以任何一步中断后重跑都安全；
    也不碰文件系统（不 makedirs、不搬附件），目录由服务层在首次写入时创建。
    """
    create_v5_objects(conn)


# 有序注册表：每次升级在末尾追加 (版本号, 函数)
MIGRATIONS = (
    (2, _migrate_v1_to_v2),
    (3, _migrate_v2_to_v3),
    (4, _migrate_v3_to_v4),
    (5, _migrate_v4_to_v5),
)


# ---------------------------------------------------------------
# 工具
# ---------------------------------------------------------------

class SchemaVersionError(RuntimeError):
    """数据库版本高于程序支持版本（拒绝降级/零写入）。"""


def current_version(conn):
    """读当前版本；从未写过版本号（user_version=0）但有业务表 → 视为 v1。"""
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version == 0 and _has_table(conn, "ledger"):
        return 1
    return version


def _db_file(conn):
    for row in conn.execute("PRAGMA database_list"):
        if row[1] == "main":
            return row[2]
    return None


def _assert_no_wal(path):
    wal = path + "-wal"
    if path and os.path.exists(wal) and os.path.getsize(wal) > 0:
        raise RuntimeError("快照仍存在未合并的 WAL：%s" % wal)


def _snapshot(db_file, data_dir, version):
    """锁内用第二连接取在线快照（不能在同一连接的事务里 backup）。

    BEGIN IMMEDIATE 期间第二连接仍可读已提交状态（WAL/回滚日志均支持），
    因此快照不会包含本次未提交的迁移。
    """
    if not db_file:
        raise RuntimeError("无法定位数据库文件，不能创建迁移快照")
    os.makedirs(data_dir, exist_ok=True)
    path = os.path.join(data_dir, "moneybook.db.migrate-v%d.bak" % version)
    for suffix in ("", "-wal", "-shm"):
        if os.path.exists(path + suffix):
            os.remove(path + suffix)
    src = sqlite3.connect(db_file, timeout=5)
    try:
        dst = sqlite3.connect(path)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()
    _assert_no_wal(path)
    return path


def _restore_snapshot(conn, path):
    """用快照覆盖当前连接指向的库（仅在 rollback 失败或完整性校验失败时）。"""
    src = sqlite3.connect(path)
    try:
        src.backup(conn)
    finally:
        src.close()


def _safe_rollback(conn):
    """回滚并返回是否成功；没有事务也视为成功（无需恢复）。"""
    try:
        if conn.in_transaction:
            conn.rollback()
        return True
    except sqlite3.OperationalError:
        return False


def _assert_supported(version):
    if version > SCHEMA_VERSION:
        raise SchemaVersionError(
            "数据库版本 %d 高于程序支持的 %d，请升级 MoneyBook 后再打开"
            % (version, SCHEMA_VERSION)
        )


def _integrity_ok(conn):
    try:
        return conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    except sqlite3.DatabaseError:
        return False


def run(conn, data_dir):
    """执行迁移。conn 必须是 isolation_level=None（显式事务）。返回最终版本。

    顺序：预检版本（零写入）→ BEGIN IMMEDIATE → 锁后重读版本 →
    第二连接取快照 → 事务内 ensure_columns + 版本脚本 → 提交。
    失败只回滚；仅当 rollback 失败或 integrity_check 不通过时才用快照恢复。
    """
    version = current_version(conn)
    _assert_supported(version)
    if version == SCHEMA_VERSION:
        return version

    snapshot = None
    failed = True
    try:
        conn.execute("BEGIN IMMEDIATE")
        version = current_version(conn)          # 加锁后重读，避免并发升级
        _assert_supported(version)               # 高版本：直接抛错，绝不恢复
        if version == SCHEMA_VERSION:
            conn.execute("COMMIT")
            failed = False
            return version

        snapshot = _snapshot(_db_file(conn), data_dir, version)
        ensure_columns(conn)
        for target, migrate in MIGRATIONS:
            if version >= target:
                continue
            migrate(conn)
            conn.execute("PRAGMA user_version = %d" % int(target))
            version = target
        conn.execute("COMMIT")
        failed = False
        return version
    finally:
        if failed:
            rolled_back = _safe_rollback(conn)
            if snapshot and (not rolled_back or not _integrity_ok(conn)):
                try:
                    _restore_snapshot(conn, snapshot)
                except Exception:
                    pass  # 保留原始异常；快照文件仍在数据目录，可人工恢复
