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

# 当前程序支持的 schema 版本（v1 = M0 之前的骨架库，v2 = M1）
SCHEMA_VERSION = 2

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


# 有序注册表：每次升级在末尾追加 (版本号, 函数)
MIGRATIONS = (
    (2, _migrate_v1_to_v2),
)


# ---------------------------------------------------------------
# 工具
# ---------------------------------------------------------------

def current_version(conn):
    """读当前版本；从未写过版本号（user_version=0）但有业务表 → 视为 v1。"""
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version == 0 and _has_table(conn, "ledger"):
        return 1
    return version


def _snapshot(conn, data_dir, version):
    """升级前在线快照（SQLite backup API，包含 WAL 中已提交内容）。"""
    os.makedirs(data_dir, exist_ok=True)
    path = os.path.join(data_dir, "moneybook.db.migrate-v%d.bak" % version)
    dst = sqlite3.connect(path)
    try:
        conn.backup(dst)
    finally:
        dst.close()
    return path


def _restore_snapshot(conn, path):
    """用快照覆盖当前连接指向的库（回滚失败迁移）。"""
    src = sqlite3.connect(path)
    try:
        src.backup(conn)
    finally:
        src.close()


def run(conn, data_dir):
    """执行迁移。conn 必须是 isolation_level=None（显式事务）。返回最终版本。"""
    version = current_version(conn)
    if version > SCHEMA_VERSION:
        raise RuntimeError(
            "数据库版本 %d 高于程序支持的 %d，请升级 MoneyBook 后再打开"
            % (version, SCHEMA_VERSION)
        )
    if version == SCHEMA_VERSION:
        return version

    snapshot = _snapshot(conn, data_dir, version)
    for target, migrate in MIGRATIONS:
        if version >= target:
            continue
        conn.execute("BEGIN IMMEDIATE")
        try:
            migrate(conn)
            conn.execute("PRAGMA user_version = %d" % int(target))
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            _restore_snapshot(conn, snapshot)
            raise
        version = target
    return version
