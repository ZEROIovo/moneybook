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

# 当前程序支持的 schema 版本（v1 = M0 之前的骨架库，v2 = M1 基建，v3 = 分类唯一约束修正）
SCHEMA_VERSION = 3

# 学生向默认分类（收入/支出各有「其他」，共 14 条）
DEFAULT_EXPENSE = ("餐饮", "交通", "购物", "文具", "娱乐", "学习", "话费", "日用", "其他")
DEFAULT_INCOME = ("生活费", "兼职", "奖学金", "红包", "其他")
DEFAULT_CATEGORIES = (tuple((n, "expense") for n in DEFAULT_EXPENSE)
                      + tuple((n, "income") for n in DEFAULT_INCOME))

# 可由 ADD COLUMN 表达的新增列：表, 列, 类型/默认值
COLUMN_UPGRADES = (
    ("ledger", "updated_at", "TEXT"),
    ("secret", "enc_version", "INTEGER NOT NULL DEFAULT 1"),
)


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


# 有序注册表：每次升级在末尾追加 (版本号, 函数)
MIGRATIONS = (
    (2, _migrate_v1_to_v2),
    (3, _migrate_v2_to_v3),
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


def _snapshot(conn, data_dir, version):
    """升级前在线快照：先 checkpoint(TRUNCATE)，快照不得残留 -wal。"""
    os.makedirs(data_dir, exist_ok=True)
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    path = os.path.join(data_dir, "moneybook.db.migrate-v%d.bak" % version)
    for suffix in ("", "-wal", "-shm"):
        if os.path.exists(path + suffix):
            os.remove(path + suffix)
    dst = sqlite3.connect(path)
    try:
        conn.backup(dst)
    finally:
        dst.close()
    _assert_no_wal(path)
    return path


def _restore_snapshot(conn, path):
    """用快照覆盖当前连接指向的库（回滚失败迁移）。"""
    src = sqlite3.connect(path)
    try:
        src.backup(conn)
    finally:
        src.close()


def _safe_rollback(conn):
    try:
        if conn.in_transaction:
            conn.rollback()
    except sqlite3.OperationalError:
        pass


def _assert_supported(version):
    if version > SCHEMA_VERSION:
        raise SchemaVersionError(
            "数据库版本 %d 高于程序支持的 %d，请升级 MoneyBook 后再打开"
            % (version, SCHEMA_VERSION)
        )


def run(conn, data_dir):
    """执行迁移。conn 必须是 isolation_level=None（显式事务）。返回最终版本。

    顺序：预检版本（零写入）→ 快照 → BEGIN IMMEDIATE → 重读版本 →
    事务内 ensure_columns + 版本脚本 → 提交。失败回滚并还原快照，
    原始异常优先抛出。
    """
    version = current_version(conn)
    _assert_supported(version)
    if version == SCHEMA_VERSION:
        return version

    snapshot = _snapshot(conn, data_dir, version)
    failed = True
    try:
        conn.execute("BEGIN IMMEDIATE")
        version = current_version(conn)          # 加锁后重读，避免并发升级
        _assert_supported(version)
        if version == SCHEMA_VERSION:
            conn.execute("COMMIT")
            failed = False
            return version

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
            _safe_rollback(conn)
            try:
                _restore_snapshot(conn, snapshot)
            except Exception:
                pass  # 保留原始异常；快照文件仍在数据目录，可人工恢复
