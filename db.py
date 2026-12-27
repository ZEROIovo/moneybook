"""
db.py — MoneyBook 数据库层（SQLite）

职责：
  1. 建库 / 建表 / schema 迁移（首次运行自动创建，升级自动迁移）
  2. 提供各模块的增删改查函数（CRUD）
  3. 统一连接管理（每次调用开连接，避免跨线程共享连接）
  4. 整库 + 附件备份 / 还原

设计原则：
  - 表结构在 `create_all()`（CREATE TABLE IF NOT EXISTS）中定义；对已存在的旧库，
    新增列由 `db_migrations.ensure_columns()` 补齐，版本化变更由 `run_migrations()` 执行
  - 数据库文件放「用户可写、退出后仍存在」的目录（见 DATA_DIR）：
    开发态 = 项目目录；打包态 = 用户应用数据目录
  - 连接统一 WAL + busy_timeout；写操作一个逻辑操作 = 一个连接 = 一次提交
  - 凭证图片只存「相对路径」，图片文件放 moneybook_attachments/
"""

import logging
import os
import pathlib
import sqlite3
import sys
import time
from contextlib import contextmanager
from datetime import datetime, date

import db_migrations
from services import backup as backup_service

# 与 services.backup 共用同一把进程内锁（备份/还原/迁移互斥）
DATA_LOCK = backup_service.DATA_LOCK

# ---------------------------------------------------------------
# 路径常量
# ---------------------------------------------------------------

APP_NAME = "MoneyBook"

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def _app_data_dir():
    """用户应用数据目录（Windows: %LOCALAPPDATA%\\MoneyBook）。"""
    if os.name == "nt":
        base = (os.environ.get("LOCALAPPDATA")
                or os.environ.get("APPDATA")
                or os.path.expanduser("~"))
    else:
        base = (os.environ.get("XDG_DATA_HOME")
                or os.path.join(os.path.expanduser("~"), ".local", "share"))
    return os.path.join(base, APP_NAME)


def _resolve_data_dir():
    """决定数据目录：测试注入 > 打包态应用数据目录 > 开发态项目目录。

    PyInstaller `-F` 单文件运行时，__file__ 位于 %TEMP%\\_MEIxxxx，
    该目录在进程退出时被删除 —— 数据放那里等于丢数据，因此打包态
    固定写到用户应用数据目录；开发态（python main.py）保持项目目录，
    兼容已有的本地库。MONEYBOOK_DATA_DIR 供测试/调试指向临时目录。
    """
    override = os.environ.get("MONEYBOOK_DATA_DIR")
    if override:
        return os.path.abspath(override)
    if getattr(sys, "frozen", False):
        return _app_data_dir()
    return BASE_DIR


DATA_DIR = _resolve_data_dir()
DB_PATH = os.path.join(DATA_DIR, "moneybook.db")
ATTACHMENTS_DIR = os.path.join(DATA_DIR, "moneybook_attachments")

# 连接参数：忙等 5 秒；BEGIN IMMEDIATE 抢锁失败时再重试 3 次
CONNECT_TIMEOUT = 5.0
BUSY_TIMEOUT_MS = 5000
WRITE_RETRIES = 3

# 实际生效的日志模式（WAL 不可用时降级为 delete；见 README）
JOURNAL_MODE = "wal"
JOURNAL_FALLBACK = False

logger = logging.getLogger("moneybook.db")


# ---------------------------------------------------------------
# 连接管理
# ---------------------------------------------------------------

def _is_network_path(path):
    """共享/UNC 路径判断（这类路径通常不支持 WAL 的共享内存）。"""
    p = os.fspath(path)
    if p.startswith(("\\\\", "//")):
        return True
    return os.path.abspath(p).startswith(("\\\\", "//"))


def _apply_pragmas(c):
    """统一 PRAGMA：网络路径先拒绝，再设置外键/忙等/WAL 并读回实际模式。"""
    global JOURNAL_MODE, JOURNAL_FALLBACK
    if _is_network_path(DB_PATH):
        raise RuntimeError(
            "MoneyBook 不支持在共享/UNC 路径（%s）上运行：WAL 需要本地磁盘，"
            "请把数据目录移到本机磁盘（映射网络盘无法可靠识别，请改用 UNC 检测）"
            % DB_PATH)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys = ON")
    c.execute("PRAGMA busy_timeout = %d" % BUSY_TIMEOUT_MS)
    mode = c.execute("PRAGMA journal_mode = WAL").fetchone()[0].lower()
    if mode != "wal":
        mode = c.execute("PRAGMA journal_mode = DELETE").fetchone()[0].lower()
        if mode not in ("delete", "truncate", "persist"):
            raise RuntimeError("无法启用数据库日志模式（当前为 %s）" % mode)
        JOURNAL_MODE = mode
        JOURNAL_FALLBACK = True
        logger.warning("WAL 不可用，已降级为 %s：%s", mode, DB_PATH)
    return c


def journal_status():
    """返回实际日志模式与是否降级，供 UI/日志读取。"""
    return {"mode": JOURNAL_MODE, "fallback": JOURNAL_FALLBACK}


def _open_configured(isolation_level=""):
    c = sqlite3.connect(DB_PATH, timeout=CONNECT_TIMEOUT,
                        isolation_level=isolation_level)
    try:
        _apply_pragmas(c)
    except BaseException:
        c.close()
        raise
    return c


def _safe_rollback(c):
    try:
        if c.in_transaction:
            c.rollback()
    except sqlite3.OperationalError:
        pass


@contextmanager
def conn():
    """只读连接上下文：异常路径也保证 close()。"""
    c = _open_configured()
    try:
        yield c
    finally:
        c.close()


@contextmanager
def transaction():
    """写事务上下文：BEGIN IMMEDIATE + 忙等 + 重试；异常回滚，正常提交。"""
    c = _open_configured()
    try:
        for attempt in range(WRITE_RETRIES):
            try:
                c.execute("BEGIN IMMEDIATE")
                break
            except sqlite3.OperationalError as exc:
                if attempt == WRITE_RETRIES - 1 or "locked" not in str(exc).lower():
                    raise
                time.sleep(0.1 * (attempt + 1))
        try:
            yield c
        except BaseException:
            _safe_rollback(c)
            raise
        c.commit()
    finally:
        c.close()


def get_conn():
    """获取一个已配置的连接（兼容旧调用；调用方负责 close）。"""
    return _open_configured()


def read_user_version_readonly():
    """只读打开数据库读 user_version；库不存在返回 None。零写入。"""
    if not os.path.exists(DB_PATH):
        return None
    uri = pathlib.Path(DB_PATH).absolute().as_uri() + "?mode=ro"
    try:
        c = sqlite3.connect(uri, uri=True, timeout=CONNECT_TIMEOUT)
        try:
            return c.execute("PRAGMA user_version").fetchone()[0]
        finally:
            c.close()
    except sqlite3.DatabaseError as exc:
        # 异常退出后只剩 -wal、缺 -shm 时只读打开可能失败；用 query_only 兜底，
        # 仍然只读版本号，不写业务数据。
        try:
            c = sqlite3.connect(DB_PATH, timeout=CONNECT_TIMEOUT)
            try:
                c.execute("PRAGMA query_only = ON")
                return c.execute("PRAGMA user_version").fetchone()[0]
            finally:
                c.close()
        except sqlite3.DatabaseError:
            raise RuntimeError("无法以只读方式打开数据库（可能已损坏或被占用）：%s" % exc)


# ---------------------------------------------------------------
# 初始化 / 迁移
# ---------------------------------------------------------------

def _create_all(c):
    # ---------- 1. 记账 ----------
    c.execute("""
    CREATE TABLE IF NOT EXISTS ledger (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        date        TEXT NOT NULL,              -- YYYY-MM-DD
        amount      REAL NOT NULL,              -- 金额 (>0)
        type        TEXT NOT NULL,              -- 'income' | 'expense'
        category    TEXT,                       -- 分类
        account     TEXT,                       -- 账户 / 支付方式
        tags        TEXT,                       -- 标签（逗号分隔）
        note        TEXT,                       -- 备注
        attachment  TEXT,                       -- 凭证图片相对路径
        created_at  TEXT NOT NULL,
        updated_at  TEXT                        -- v2：最后编辑时间
    )
    """)

    # ---------- 2. 分类（可增删改，预设） ----------
    c.execute("""
    CREATE TABLE IF NOT EXISTS ledger_category (
        id      INTEGER PRIMARY KEY AUTOINCREMENT,
        name    TEXT NOT NULL,
        type    TEXT NOT NULL,                  -- 'income' | 'expense'
        is_default INTEGER DEFAULT 1,
        UNIQUE(name, type)                      -- 收入/支出各可有同名分类（如「其他」）
    )
    """)

    # ---------- 3. 预算（月度） ----------
    c.execute("""
    CREATE TABLE IF NOT EXISTS ledger_budget (
        month   TEXT PRIMARY KEY,               -- YYYY-MM
        amount  REAL NOT NULL
    )
    """)

    # ---------- 4. 库存物品 ----------
    c.execute("""
    CREATE TABLE IF NOT EXISTS inventory (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        name        TEXT NOT NULL,
        quantity    REAL DEFAULT 0,
        unit        TEXT,                       -- 单位（自定义）
        location    TEXT,                       -- 位置
        low_stock   REAL DEFAULT 0,             -- 低库存阈值（<= 此值提醒；0=不提醒）
        note        TEXT,
        created_at  TEXT NOT NULL
    )
    """)

    # ---------- 5. 出入库记录 ----------
    c.execute("""
    CREATE TABLE IF NOT EXISTS inventory_log (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        item_id     INTEGER NOT NULL,
        delta       REAL NOT NULL,              -- 正=入库 负=出库
        note        TEXT,
        created_at  TEXT NOT NULL,
        FOREIGN KEY(item_id) REFERENCES inventory(id) ON DELETE CASCADE
    )
    """)

    # ---------- 6. 借还记录 ----------
    c.execute("""
    CREATE TABLE IF NOT EXISTS loan (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        item_id     INTEGER NOT NULL,
        borrower    TEXT,                       -- 借给谁
        loan_date   TEXT,                       -- 借出日期
        due_date    TEXT,                       -- 约定归还日期（可选）
        returned    INTEGER DEFAULT 0,          -- 0=未还 1=已还
        return_date TEXT,                       -- 实际归还日期
        note        TEXT,
        FOREIGN KEY(item_id) REFERENCES inventory(id) ON DELETE CASCADE
    )
    """)

    # ---------- 7. 收藏夹 ----------
    c.execute("""
    CREATE TABLE IF NOT EXISTS bookmark (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        title       TEXT,
        url         TEXT NOT NULL,
        description TEXT,
        icon        TEXT,                       -- 图标 URL 或本地路径
        tags        TEXT,                       -- 逗号分隔
        created_at  TEXT NOT NULL
    )
    """)

    # ---------- 8. 密码本（敏感字段加密后存 BLOB/TEXT） ----------
    c.execute("""
    CREATE TABLE IF NOT EXISTS secret (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        title       TEXT NOT NULL,
        username    TEXT,
        password    BLOB,                       -- 加密后的密文（bytes）
        url         TEXT,
        note        TEXT,
        totp        BLOB,                       -- TOTP 密钥（加密后）
        created_at  TEXT NOT NULL,
        enc_version INTEGER NOT NULL DEFAULT 1  -- v2：1=逐条 salt，2=会话密钥
    )
    """)

    # ---------- 9. 通用 KV 设置 ----------
    c.execute("""
    CREATE TABLE IF NOT EXISTS setting (
        key     TEXT PRIMARY KEY,
        value   TEXT
    )
    """)


def _run_migrations():
    """版本迁移（独立连接、显式事务；补列/快照/回滚由 db_migrations 负责）。"""
    c = _open_configured(isolation_level=None)
    try:
        db_migrations.run(c, DATA_DIR)
    finally:
        c.close()


def _migrate_db_file(db_path, work_dir):
    """对指定库文件（还原临时库）执行迁移，用于切换前完成升级。"""
    c = sqlite3.connect(db_path, timeout=CONNECT_TIMEOUT, isolation_level=None)
    try:
        _apply_pragmas(c)
        db_migrations.run(c, work_dir)
    finally:
        c.close()
    backup_service.assert_no_wal(db_path)


def init_db():
    """建库建表 + 迁移 —— 程序启动时调用一次即可（幂等）。"""
    with backup_service.operation_lock("初始化/迁移", blocking=True):
        _init_db_locked()


def _init_db_locked():
    # 0) 上次还原若中断，先按 marker 记录回滚（仅标记存在时才写）
    backup_service.recover_pending_restore(DB_PATH, ATTACHMENTS_DIR)

    # 1) 版本前置检查：只读连接，高于程序支持版本立即失败，零写入
    version = read_user_version_readonly()
    if version is not None and version > db_migrations.SCHEMA_VERSION:
        raise db_migrations.SchemaVersionError(
            "数据库版本 %d 高于程序支持的 %d，请升级 MoneyBook 后再打开"
            % (version, db_migrations.SCHEMA_VERSION))

    os.makedirs(DATA_DIR, exist_ok=True)
    os.makedirs(ATTACHMENTS_DIR, exist_ok=True)

    # 2) 建表：新库补齐全部表，老库缺表也能补上
    with conn() as c:
        _create_all(c)

    # 3) 预设分类（仅空表时写入）
    with transaction() as c:
        _seed_defaults(c)

    # 4) 版本迁移（锁内快照 → 事务内补列/迁移，失败按规则回滚）
    _run_migrations()


def _seed_defaults(conn):
    """若还没有分类，写入一批学生常见预设分类（14 条，收支各有「其他」）。"""
    cur = conn.execute("SELECT COUNT(*) AS n FROM ledger_category")
    if cur.fetchone()["n"] > 0:
        return
    db_migrations.seed_default_categories(conn)


# ---------------------------------------------------------------
# 通用设置 KV
# ---------------------------------------------------------------

def get_setting(key, default=None):
    with conn() as c:
        row = c.execute("SELECT value FROM setting WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(key, value):
    with transaction() as c:
        c.execute("INSERT INTO setting(key, value) VALUES (?,?) "
                  "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                  (key, str(value)))


# ---------------------------------------------------------------
# 记账：CRUD
# ---------------------------------------------------------------

def add_ledger(date_, amount, type_, category=None, account=None,
               tags=None, note=None, attachment=None):
    now = datetime.now().isoformat(timespec="seconds")
    with transaction() as c:
        c.execute(
            "INSERT INTO ledger(date, amount, type, category, account, tags, note, attachment, "
            "created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (date_, amount, type_, category, account, tags, note, attachment, now, now)
        )


def list_ledger(month=None, keyword=None):
    """month: 'YYYY-MM' 只取该月；keyword 模糊匹配分类/备注/标签。"""
    sql = "SELECT * FROM ledger"
    args = []
    where = []
    if month:
        where.append("date LIKE ?")
        args.append(month + "%")
    if keyword:
        like = f"%{keyword}%"
        where.append("(category LIKE ? OR note LIKE ? OR tags LIKE ?)")
        args += [like, like, like]
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY date DESC, id DESC"
    with conn() as c:
        rows = c.execute(sql, args).fetchall()
    return [dict(r) for r in rows]


def delete_ledger(id_):
    with transaction() as c:
        row = c.execute("SELECT attachment FROM ledger WHERE id=?", (id_,)).fetchone()
        c.execute("DELETE FROM ledger WHERE id=?", (id_,))
    return row["attachment"] if row else None


def month_summary(month):
    """返回该月 收入/支出/结余。"""
    with conn() as c:
        rows = c.execute(
            "SELECT type, SUM(amount) AS s FROM ledger WHERE date LIKE ? GROUP BY type",
            (month + "%",)
        ).fetchall()
    income = expense = 0.0
    for r in rows:
        if r["type"] == "income":
            income = r["s"] or 0.0
        else:
            expense = r["s"] or 0.0
    return {"income": income, "expense": expense, "balance": income - expense}


def category_breakdown(month):
    """该月按分类汇总（只有支出）。返回 [(category, sum), ...]"""
    with conn() as c:
        rows = c.execute(
            "SELECT category, SUM(amount) AS s FROM ledger "
            "WHERE date LIKE ? AND type='expense' GROUP BY category ORDER BY s DESC",
            (month + "%",)
        ).fetchall()
    return [(r["category"] or "未分类", r["s"]) for r in rows]


def list_categories(type_=None):
    with conn() as c:
        if type_:
            rows = c.execute("SELECT * FROM ledger_category WHERE type=? ORDER BY id", (type_,)).fetchall()
        else:
            rows = c.execute("SELECT * FROM ledger_category ORDER BY type, id").fetchall()
    return [dict(r) for r in rows]


def add_category(name, type_):
    with transaction() as c:
        c.execute("INSERT OR IGNORE INTO ledger_category(name, type, is_default) VALUES (?,?,0)",
                  (name, type_))


def delete_category(id_):
    with transaction() as c:
        c.execute("DELETE FROM ledger_category WHERE id=?", (id_,))


# ---------------------------------------------------------------
# 预算
# ---------------------------------------------------------------

def get_budget(month):
    with conn() as c:
        row = c.execute("SELECT amount FROM ledger_budget WHERE month=?", (month,)).fetchone()
    return row["amount"] if row else None


def set_budget(month, amount):
    with transaction() as c:
        c.execute("INSERT INTO ledger_budget(month, amount) VALUES (?,?) "
                  "ON CONFLICT(month) DO UPDATE SET amount=excluded.amount",
                  (month, amount))


# ---------------------------------------------------------------
# 库存
# ---------------------------------------------------------------

def add_inventory(name, quantity=0, unit=None, location=None, low_stock=0, note=None):
    with transaction() as c:
        c.execute(
            "INSERT INTO inventory(name, quantity, unit, location, low_stock, note, created_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (name, quantity, unit, location, low_stock, note,
             datetime.now().isoformat(timespec="seconds"))
        )


def list_inventory(keyword=None):
    sql = "SELECT * FROM inventory"
    args = []
    if keyword:
        like = f"%{keyword}%"
        sql += " WHERE name LIKE ? OR location LIKE ? OR note LIKE ?"
        args = [like, like, like]
    sql += " ORDER BY id DESC"
    with conn() as c:
        rows = c.execute(sql, args).fetchall()
    return [dict(r) for r in rows]


def low_stock_items():
    """返回 quantity <= low_stock 且 low_stock>0 的条目。"""
    with conn() as c:
        rows = c.execute(
            "SELECT * FROM inventory WHERE low_stock > 0 AND quantity <= low_stock ORDER BY quantity ASC"
        ).fetchall()
    return [dict(r) for r in rows]


def change_inventory(item_id, delta, note=None):
    """出入库：改数量 + 写日志。delta 正=入库 负=出库。"""
    with transaction() as c:
        c.execute("UPDATE inventory SET quantity = quantity + ? WHERE id=?", (delta, item_id))
        c.execute("INSERT INTO inventory_log(item_id, delta, note, created_at) VALUES (?,?,?,?)",
                  (item_id, delta, note, datetime.now().isoformat(timespec="seconds")))


def delete_inventory(id_):
    with transaction() as c:
        c.execute("DELETE FROM inventory WHERE id=?", (id_,))


def list_inventory_log(item_id=None, limit=200):
    with conn() as c:
        if item_id:
            rows = c.execute(
                "SELECT * FROM inventory_log WHERE item_id=? ORDER BY id DESC LIMIT ?", (item_id, limit)
            ).fetchall()
        else:
            rows = c.execute(
                "SELECT * FROM inventory_log ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
    return [dict(r) for r in rows]


# ---------------------------------------------------------------
# 借还记录
# ---------------------------------------------------------------

def add_loan(item_id, borrower, loan_date=None, due_date=None, note=None):
    with transaction() as c:
        c.execute(
            "INSERT INTO loan(item_id, borrower, loan_date, due_date, returned, note) "
            "VALUES (?,?,?,?,0,?)",
            (item_id, borrower, loan_date or date.today().isoformat(), due_date, note)
        )


def list_loans(only_unreturned=False):
    sql = ("SELECT l.*, i.name AS item_name FROM loan l "
           "JOIN inventory i ON i.id = l.item_id")
    if only_unreturned:
        sql += " WHERE l.returned = 0"
    sql += " ORDER BY l.id DESC"
    with conn() as c:
        rows = c.execute(sql).fetchall()
    return [dict(r) for r in rows]


def mark_returned(loan_id):
    with transaction() as c:
        c.execute("UPDATE loan SET returned=1, return_date=? WHERE id=?",
                  (date.today().isoformat(), loan_id))


def delete_loan(id_):
    with transaction() as c:
        c.execute("DELETE FROM loan WHERE id=?", (id_,))


# ---------------------------------------------------------------
# 收藏夹
# ---------------------------------------------------------------

def add_bookmark(title, url, description=None, icon=None, tags=None):
    with transaction() as c:
        c.execute(
            "INSERT INTO bookmark(title, url, description, icon, tags, created_at) VALUES (?,?,?,?,?,?)",
            (title, url, description, icon, tags, datetime.now().isoformat(timespec="seconds"))
        )


def list_bookmarks(keyword=None):
    sql = "SELECT * FROM bookmark"
    args = []
    if keyword:
        like = f"%{keyword}%"
        sql += " WHERE title LIKE ? OR url LIKE ? OR tags LIKE ? OR description LIKE ?"
        args = [like, like, like, like]
    sql += " ORDER BY id DESC"
    with conn() as c:
        rows = c.execute(sql, args).fetchall()
    return [dict(r) for r in rows]


def update_bookmark(id_, **fields):
    if not fields:
        return
    keys = ", ".join(f"{k}=?" for k in fields)
    with transaction() as c:
        c.execute(f"UPDATE bookmark SET {keys} WHERE id=?", list(fields.values()) + [id_])


def delete_bookmark(id_):
    with transaction() as c:
        c.execute("DELETE FROM bookmark WHERE id=?", (id_,))


# ---------------------------------------------------------------
# 密码本（密文以 bytes 存）
# ---------------------------------------------------------------

def add_secret(title, username=None, password_blob=None, url=None, note=None, totp_blob=None):
    with transaction() as c:
        c.execute(
            "INSERT INTO secret(title, username, password, url, note, totp, created_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (title, username, password_blob, url, note, totp_blob,
             datetime.now().isoformat(timespec="seconds"))
        )


def list_secrets():
    with conn() as c:
        rows = c.execute("SELECT * FROM secret ORDER BY id DESC").fetchall()
    return [dict(r) for r in rows]


def update_secret(id_, **fields):
    if not fields:
        return
    keys = ", ".join(f"{k}=?" for k in fields)
    with transaction() as c:
        c.execute(f"UPDATE secret SET {keys} WHERE id=?", list(fields.values()) + [id_])


def delete_secret(id_):
    with transaction() as c:
        c.execute("DELETE FROM secret WHERE id=?", (id_,))


# ---------------------------------------------------------------
# 整库 + 附件备份 / 还原（ADR-009）
# ---------------------------------------------------------------

def backup_to(dest_path=None):
    """把数据库（在线一致快照）与 moneybook_attachments/ 打包为 zip。

    dest_path 缺省时写到数据目录 moneybook-backup-YYYYMMDD-HHMM.zip；返回该路径。
    """
    if dest_path is None:
        dest_path = os.path.join(DATA_DIR, backup_service.format_backup_name())
    return backup_service.create_backup(
        dest_path, DB_PATH, ATTACHMENTS_DIR, db_migrations.SCHEMA_VERSION
    )


def restore_from(src_path):
    """从 zip 备份（或旧版裸 .db）原子还原数据库与附件。

    包内库/附件先解到临时位置，迁移完成后再一次 rename 切换；旧库/旧附件
    保留为 .bak。还原后执行一次 init_db()（通常已是最新版本）。返回 DB_PATH。
    """
    with backup_service.operation_lock("还原", blocking=False):
        backup_service.restore_backup(
            src_path, DB_PATH, ATTACHMENTS_DIR, db_migrations.SCHEMA_VERSION,
            migrate=_migrate_db_file,
        )
        init_db()
    return DB_PATH
