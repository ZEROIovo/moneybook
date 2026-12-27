"""
db.py — MoneyBook 数据库层（SQLite）

职责：
  1. 建库 / 建表（首次运行时自动创建）
  2. 提供各模块的增删改查函数（CRUD）
  3. 统一连接管理（每次调用开连接，避免跨线程问题）

设计原则：
  - 所有表都在 `init_db()` 里用 CREATE TABLE IF NOT EXISTS 建好
  - 数据库文件放「用户可写、退出后仍存在」的目录（见 DATA_DIR）：
    开发态 = 项目目录；打包态 = 用户应用数据目录
  - 凭证图片只存「相对路径」，图片文件放 moneybook_attachments/
"""

import os
import sqlite3
import sys
from datetime import datetime, date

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
    """决定数据目录：打包态用应用数据目录，开发态沿用项目目录。

    PyInstaller `-F` 单文件运行时，__file__ 位于 %TEMP%\\_MEIxxxx，
    该目录在进程退出时被删除 —— 数据放那里等于丢数据，因此打包态
    固定写到用户应用数据目录；开发态（python main.py）保持项目目录，
    兼容已有的本地库。
    """
    if getattr(sys, "frozen", False):
        return _app_data_dir()
    return BASE_DIR


DATA_DIR = _resolve_data_dir()
DB_PATH = os.path.join(DATA_DIR, "moneybook.db")
ATTACHMENTS_DIR = os.path.join(DATA_DIR, "moneybook_attachments")


# ---------------------------------------------------------------
# 连接管理
# ---------------------------------------------------------------

def get_conn():
    """获取一个数据库连接（行结果可用列名访问）。"""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db():
    """建库建表 —— 程序启动时调用一次即可（幂等）。"""
    os.makedirs(DATA_DIR, exist_ok=True)
    os.makedirs(ATTACHMENTS_DIR, exist_ok=True)
    conn = get_conn()
    c = conn.cursor()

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
        created_at  TEXT NOT NULL
    )
    """)

    # ---------- 2. 分类（可增删改，预设） ----------
    c.execute("""
    CREATE TABLE IF NOT EXISTS ledger_category (
        id      INTEGER PRIMARY KEY AUTOINCREMENT,
        name    TEXT NOT NULL UNIQUE,
        type    TEXT NOT NULL,                  -- 'income' | 'expense'
        is_default INTEGER DEFAULT 1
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
        created_at  TEXT NOT NULL
    )
    """)

    # ---------- 9. 通用 KV 设置 ----------
    c.execute("""
    CREATE TABLE IF NOT EXISTS setting (
        key     TEXT PRIMARY KEY,
        value   TEXT
    )
    """)

    conn.commit()

    # 首次初始化时写入预设分类
    _seed_defaults(conn)
    conn.close()


def _seed_defaults(conn):
    """若还没有分类，写入一批学生常见预设分类。"""
    cur = conn.execute("SELECT COUNT(*) AS n FROM ledger_category")
    if cur.fetchone()["n"] > 0:
        return
    preset_expense = ["餐饮", "交通", "购物", "文具", "娱乐", "学习", "话费", "日用", "其他"]
    preset_income = ["生活费", "兼职", "奖学金", "红包", "其他"]
    for name in preset_expense:
        conn.execute("INSERT OR IGNORE INTO ledger_category(name, type, is_default) VALUES (?,?,1)",
                     (name, "expense"))
    for name in preset_income:
        conn.execute("INSERT OR IGNORE INTO ledger_category(name, type, is_default) VALUES (?,?,1)",
                     (name, "income"))
    conn.commit()


# ---------------------------------------------------------------
# 通用设置 KV
# ---------------------------------------------------------------

def get_setting(key, default=None):
    conn = get_conn()
    row = conn.execute("SELECT value FROM setting WHERE key=?", (key,)).fetchone()
    conn.close()
    return row["value"] if row else default


def set_setting(key, value):
    conn = get_conn()
    conn.execute("INSERT INTO setting(key, value) VALUES (?,?) "
                 "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                 (key, str(value)))
    conn.commit()
    conn.close()


# ---------------------------------------------------------------
# 记账：CRUD
# ---------------------------------------------------------------

def add_ledger(date_, amount, type_, category=None, account=None,
               tags=None, note=None, attachment=None):
    conn = get_conn()
    conn.execute(
        "INSERT INTO ledger(date, amount, type, category, account, tags, note, attachment, created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (date_, amount, type_, category, account, tags, note, attachment,
         datetime.now().isoformat(timespec="seconds"))
    )
    conn.commit()
    conn.close()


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
    conn = get_conn()
    rows = conn.execute(sql, args).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def delete_ledger(id_):
    conn = get_conn()
    row = conn.execute("SELECT attachment FROM ledger WHERE id=?", (id_,)).fetchone()
    conn.execute("DELETE FROM ledger WHERE id=?", (id_,))
    conn.commit()
    conn.close()
    return row["attachment"] if row else None


def month_summary(month):
    """返回该月 收入/支出/结余。"""
    conn = get_conn()
    rows = conn.execute(
        "SELECT type, SUM(amount) AS s FROM ledger WHERE date LIKE ? GROUP BY type",
        (month + "%",)
    ).fetchall()
    conn.close()
    income = expense = 0.0
    for r in rows:
        if r["type"] == "income":
            income = r["s"] or 0.0
        else:
            expense = r["s"] or 0.0
    return {"income": income, "expense": expense, "balance": income - expense}


def category_breakdown(month):
    """该月按分类汇总（只有支出）。返回 [(category, sum), ...]"""
    conn = get_conn()
    rows = conn.execute(
        "SELECT category, SUM(amount) AS s FROM ledger "
        "WHERE date LIKE ? AND type='expense' GROUP BY category ORDER BY s DESC",
        (month + "%",)
    ).fetchall()
    conn.close()
    return [(r["category"] or "未分类", r["s"]) for r in rows]


def list_categories(type_=None):
    conn = get_conn()
    if type_:
        rows = conn.execute("SELECT * FROM ledger_category WHERE type=? ORDER BY id", (type_,)).fetchall()
    else:
        rows = conn.execute("SELECT * FROM ledger_category ORDER BY type, id").fetchall()
    conn.close()
    return [dict(r) for r in rows]


def add_category(name, type_):
    conn = get_conn()
    conn.execute("INSERT OR IGNORE INTO ledger_category(name, type, is_default) VALUES (?,?,0)",
                 (name, type_))
    conn.commit()
    conn.close()


def delete_category(id_):
    conn = get_conn()
    conn.execute("DELETE FROM ledger_category WHERE id=?", (id_,))
    conn.commit()
    conn.close()


# ---------------------------------------------------------------
# 预算
# ---------------------------------------------------------------

def get_budget(month):
    conn = get_conn()
    row = conn.execute("SELECT amount FROM ledger_budget WHERE month=?", (month,)).fetchone()
    conn.close()
    return row["amount"] if row else None


def set_budget(month, amount):
    conn = get_conn()
    conn.execute("INSERT INTO ledger_budget(month, amount) VALUES (?,?) "
                 "ON CONFLICT(month) DO UPDATE SET amount=excluded.amount",
                 (month, amount))
    conn.commit()
    conn.close()


# ---------------------------------------------------------------
# 库存
# ---------------------------------------------------------------

def add_inventory(name, quantity=0, unit=None, location=None, low_stock=0, note=None):
    conn = get_conn()
    conn.execute(
        "INSERT INTO inventory(name, quantity, unit, location, low_stock, note, created_at) "
        "VALUES (?,?,?,?,?,?,?)",
        (name, quantity, unit, location, low_stock, note,
         datetime.now().isoformat(timespec="seconds"))
    )
    conn.commit()
    conn.close()


def list_inventory(keyword=None):
    sql = "SELECT * FROM inventory"
    args = []
    if keyword:
        like = f"%{keyword}%"
        sql += " WHERE name LIKE ? OR location LIKE ? OR note LIKE ?"
        args = [like, like, like]
    sql += " ORDER BY id DESC"
    conn = get_conn()
    rows = conn.execute(sql, args).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def low_stock_items():
    """返回 quantity <= low_stock 且 low_stock>0 的条目。"""
    conn = get_conn()
    rows = conn.execute(
        "SELECT * FROM inventory WHERE low_stock > 0 AND quantity <= low_stock ORDER BY quantity ASC"
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def change_inventory(item_id, delta, note=None):
    """出入库：改数量 + 写日志。delta 正=入库 负=出库。"""
    conn = get_conn()
    conn.execute("UPDATE inventory SET quantity = quantity + ? WHERE id=?", (delta, item_id))
    conn.execute("INSERT INTO inventory_log(item_id, delta, note, created_at) VALUES (?,?,?,?)",
                 (item_id, delta, note, datetime.now().isoformat(timespec="seconds")))
    conn.commit()
    conn.close()


def delete_inventory(id_):
    conn = get_conn()
    conn.execute("DELETE FROM inventory WHERE id=?", (id_,))
    conn.commit()
    conn.close()


def list_inventory_log(item_id=None, limit=200):
    conn = get_conn()
    if item_id:
        rows = conn.execute(
            "SELECT * FROM inventory_log WHERE item_id=? ORDER BY id DESC LIMIT ?", (item_id, limit)
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM inventory_log ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


# ---------------------------------------------------------------
# 借还记录
# ---------------------------------------------------------------

def add_loan(item_id, borrower, loan_date=None, due_date=None, note=None):
    conn = get_conn()
    conn.execute(
        "INSERT INTO loan(item_id, borrower, loan_date, due_date, returned, note) "
        "VALUES (?,?,?,?,0,?)",
        (item_id, borrower, loan_date or date.today().isoformat(), due_date, note)
    )
    conn.commit()
    conn.close()


def list_loans(only_unreturned=False):
    sql = ("SELECT l.*, i.name AS item_name FROM loan l "
           "JOIN inventory i ON i.id = l.item_id")
    if only_unreturned:
        sql += " WHERE l.returned = 0"
    sql += " ORDER BY l.id DESC"
    conn = get_conn()
    rows = conn.execute(sql).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def mark_returned(loan_id):
    conn = get_conn()
    conn.execute("UPDATE loan SET returned=1, return_date=? WHERE id=?",
                 (date.today().isoformat(), loan_id))
    conn.commit()
    conn.close()


def delete_loan(id_):
    conn = get_conn()
    conn.execute("DELETE FROM loan WHERE id=?", (id_,))
    conn.commit()
    conn.close()


# ---------------------------------------------------------------
# 收藏夹
# ---------------------------------------------------------------

def add_bookmark(title, url, description=None, icon=None, tags=None):
    conn = get_conn()
    conn.execute(
        "INSERT INTO bookmark(title, url, description, icon, tags, created_at) VALUES (?,?,?,?,?,?)",
        (title, url, description, icon, tags, datetime.now().isoformat(timespec="seconds"))
    )
    conn.commit()
    conn.close()


def list_bookmarks(keyword=None):
    sql = "SELECT * FROM bookmark"
    args = []
    if keyword:
        like = f"%{keyword}%"
        sql += " WHERE title LIKE ? OR url LIKE ? OR tags LIKE ? OR description LIKE ?"
        args = [like, like, like, like]
    sql += " ORDER BY id DESC"
    conn = get_conn()
    rows = conn.execute(sql, args).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def update_bookmark(id_, **fields):
    if not fields:
        return
    keys = ", ".join(f"{k}=?" for k in fields)
    conn = get_conn()
    conn.execute(f"UPDATE bookmark SET {keys} WHERE id=?", list(fields.values()) + [id_])
    conn.commit()
    conn.close()


def delete_bookmark(id_):
    conn = get_conn()
    conn.execute("DELETE FROM bookmark WHERE id=?", (id_,))
    conn.commit()
    conn.close()


# ---------------------------------------------------------------
# 密码本（密文以 bytes 存）
# ---------------------------------------------------------------

def add_secret(title, username=None, password_blob=None, url=None, note=None, totp_blob=None):
    conn = get_conn()
    conn.execute(
        "INSERT INTO secret(title, username, password, url, note, totp, created_at) "
        "VALUES (?,?,?,?,?,?,?)",
        (title, username, password_blob, url, note, totp_blob,
         datetime.now().isoformat(timespec="seconds"))
    )
    conn.commit()
    conn.close()


def list_secrets():
    conn = get_conn()
    rows = conn.execute("SELECT * FROM secret ORDER BY id DESC").fetchall()
    conn.close()
    return [dict(r) for r in rows]


def update_secret(id_, **fields):
    if not fields:
        return
    keys = ", ".join(f"{k}=?" for k in fields)
    conn = get_conn()
    conn.execute(f"UPDATE secret SET {keys} WHERE id=?", list(fields.values()) + [id_])
    conn.commit()
    conn.close()


def delete_secret(id_):
    conn = get_conn()
    conn.execute("DELETE FROM secret WHERE id=?", (id_,))
    conn.commit()
    conn.close()


# ---------------------------------------------------------------
# 整库备份 / 还原
# ---------------------------------------------------------------

def backup_to(dest_path):
    """把当前数据库文件复制一份到 dest_path。"""
    import shutil
    conn = get_conn()
    conn.execute("PRAGMA wal_checkpoint(FULL)") if os.path.exists(DB_PATH + "-wal") else None
    conn.commit()
    conn.close()
    shutil.copyfile(DB_PATH, dest_path)
    return dest_path


def restore_from(src_path):
    """用 src_path 覆盖当前数据库（覆盖前会自动备份原库为 .bak）。"""
    import shutil
    if os.path.exists(DB_PATH):
        shutil.copyfile(DB_PATH, DB_PATH + ".bak")
    shutil.copyfile(src_path, DB_PATH)
    return DB_PATH
