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
  - 凭证图片只存「相对路径」，图片文件放数据目录 attachments/
"""

import calendar
import logging
import math
import os
import pathlib
import re
import sqlite3
import sys
import time
from collections import Counter
from contextlib import contextmanager
from datetime import date, datetime

import db_migrations
from services import attachments as attachment_service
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
# 凭证图片目录（M2 起统一为 attachments/；旧的 moneybook_attachments/ 由
# services.attachments.adopt_legacy() 在 init_db() 时迁入，读取时也会回退）
ATTACHMENTS_DIR = os.path.join(DATA_DIR, "attachments")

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

    # ---------- 2. 分类（可增删改，预设；is_active=0 为软删除） ----------
    c.execute("""
    CREATE TABLE IF NOT EXISTS ledger_category (
        id      INTEGER PRIMARY KEY AUTOINCREMENT,
        name    TEXT NOT NULL,
        type    TEXT NOT NULL,                  -- 'income' | 'expense'
        is_default INTEGER DEFAULT 1,
        is_active INTEGER NOT NULL DEFAULT 1,   -- v4：0=已删除（历史记录仍显示原分类名）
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

    # ---------- 10–13. v5 新表（todo / bookmark_file / inventory_attachment / archive_log）
    # DDL 与 _migrate_v4_to_v5 共用 db_migrations 里的同一份常量，防止新库与迁移库结构漂移
    db_migrations.create_v5_objects(c)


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
    # 旧版本附件目录 moneybook_attachments/ → attachments/（新目录已存在则不动）
    attachment_service.adopt_legacy(ATTACHMENTS_DIR)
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
# 记账：校验与归一化
# ---------------------------------------------------------------

class ValidationError(ValueError):
    """输入不合法（金额 / 日期 / 类型 / 分类名 / 月份）。消息可直接展示给用户。"""


LEDGER_TYPES = ("income", "expense")
AMOUNT_MAX = 1_000_000_000.0            # 单笔金额上限（防误输入天文数字）
CATEGORY_NAME_MAX = 32

_MONTH_RE = re.compile(r"^(\d{4})-(\d{1,2})$")
_DATE_RE = re.compile(r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})$")
_TAG_SPLIT_RE = re.compile(r"[,，;；]+")


def parse_amount(value):
    """金额校验：空 / 非数字 / NaN / <=0 / 超上限 一律拒绝，返回保留 2 位小数的 float。"""
    if value is None:
        raise ValidationError("金额不能为空")
    if isinstance(value, bool):
        raise ValidationError("金额必须是数字")
    if isinstance(value, (int, float)):
        amount = float(value)
    else:
        text = str(value).strip()
        if not text:
            raise ValidationError("金额不能为空")
        for ch in (",", "，", "¥", "￥", " "):
            text = text.replace(ch, "")
        try:
            amount = float(text)
        except ValueError:
            raise ValidationError("金额必须是数字：%s" % value)
    if math.isnan(amount) or math.isinf(amount):
        raise ValidationError("金额必须是有限数字")
    amount = round(amount, 2)
    if amount <= 0:
        raise ValidationError("金额必须大于 0")
    if amount > AMOUNT_MAX:
        raise ValidationError("金额超出上限（%.0f）" % AMOUNT_MAX)
    return amount


def parse_date(value):
    """日期校验：接受 date/datetime 与 YYYY-MM-DD（兼容 / 和 . 分隔），返回 YYYY-MM-DD。"""
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text = str(value or "").strip()
    if not text:
        raise ValidationError("日期不能为空")
    m = _DATE_RE.match(text)
    if not m:
        raise ValidationError("日期格式应为 YYYY-MM-DD：%s" % text)
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
    except ValueError:
        raise ValidationError("日期不存在：%s" % text)


def normalize_tags(value):
    """标签归一并去重：支持逗号分隔字符串或列表，输出 `a,b`（空 → None）。"""
    if value is None:
        return None
    if isinstance(value, (list, tuple, set)):
        raw = [str(v) for v in value]
    else:
        raw = _TAG_SPLIT_RE.split(str(value))
    out = []
    for tag in raw:
        tag = " ".join(tag.split())
        if tag and tag not in out:
            out.append(tag)
    return ",".join(out) or None


def normalize_account(value):
    """账户/支付方式归一：去首尾空白，空串存 None（避免脏数据）。"""
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _normalize_text(value):
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _normalize_category(value):
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if len(text) > CATEGORY_NAME_MAX:
        raise ValidationError("分类名不能超过 %d 个字符" % CATEGORY_NAME_MAX)
    return text


def _parse_type(value):
    if not isinstance(value, str) or value not in LEDGER_TYPES:
        raise ValidationError("类型只能是 income 或 expense")
    return value


def parse_month(value):
    """月份校验：`YYYY-MM`（允许 `2026-2`），返回补零后的 `YYYY-MM`。"""
    text = str(value or "").strip()
    m = _MONTH_RE.match(text)
    if not m:
        raise ValidationError("月份格式应为 YYYY-MM：%s" % text)
    year, mon = int(m.group(1)), int(m.group(2))
    if not 1 <= mon <= 12:
        raise ValidationError("月份不存在：%s" % text)
    return "%04d-%02d" % (year, mon)


def _month_bounds(month):
    """`YYYY-MM` → [当月 1 日, 次月 1 日)；用于走 idx_ledger_date 的范围查询。"""
    text = parse_month(month)
    year, mon = int(text[:4]), int(text[5:])
    start = date(year, mon, 1)
    end = date(year + 1, 1, 1) if mon == 12 else date(year, mon + 1, 1)
    return start.isoformat(), end.isoformat()


def _normalize_attachment(rel):
    """库内附件字段：只接受 attachments/ 下的相对路径。"""
    if rel is None:
        return None
    normalized = attachment_service.normalize_rel(rel)
    if normalized is None:
        raise ValidationError("凭证路径非法（必须为相对路径）：%s" % rel)
    return normalized


# ---------------------------------------------------------------
# 记账：CRUD
# ---------------------------------------------------------------

LEDGER_FIELDS = ("date", "amount", "type", "category", "account",
                 "tags", "note", "attachment")


def add_ledger(date_, amount, type_, category=None, account=None,
               tags=None, note=None, attachment=None):
    """新增记录。金额/日期/类型先校验，校验不过直接抛 ValidationError（不落库）。"""
    values = {
        "date": parse_date(date_),
        "amount": parse_amount(amount),
        "type": _parse_type(type_),
        "category": _normalize_category(category),
        "account": normalize_account(account),
        "tags": normalize_tags(tags),
        "note": _normalize_text(note),
        "attachment": _normalize_attachment(attachment),
    }
    now = datetime.now().isoformat(timespec="seconds")
    with transaction() as c:
        cur = c.execute(
            "INSERT INTO ledger(date, amount, type, category, account, tags, note, "
            "attachment, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (values["date"], values["amount"], values["type"], values["category"],
             values["account"], values["tags"], values["note"], values["attachment"],
             now, now)
        )
        return cur.lastrowid


def update_ledger(id_, **fields):
    """编辑记录：同样走校验，并刷新 updated_at（created_at 不动）。返回是否命中行。"""
    if not fields:
        return False
    unknown = sorted(set(fields) - set(LEDGER_FIELDS))
    if unknown:
        raise ValidationError("不支持的字段：%s" % "、".join(unknown))

    data = {}
    for key, value in fields.items():
        if key == "date":
            data[key] = parse_date(value)
        elif key == "amount":
            data[key] = parse_amount(value)
        elif key == "type":
            data[key] = _parse_type(value)
        elif key == "category":
            data[key] = _normalize_category(value)
        elif key == "account":
            data[key] = normalize_account(value)
        elif key == "tags":
            data[key] = normalize_tags(value)
        elif key == "note":
            data[key] = _normalize_text(value)
        elif key == "attachment":
            data[key] = _normalize_attachment(value)
    data["updated_at"] = datetime.now().isoformat(timespec="seconds")

    assignments = ", ".join("%s=?" % k for k in data)
    with transaction() as c:
        cur = c.execute("UPDATE ledger SET %s WHERE id=?" % assignments,
                        list(data.values()) + [id_])
        return cur.rowcount > 0


def get_ledger(id_):
    with conn() as c:
        row = c.execute("SELECT * FROM ledger WHERE id=?", (id_,)).fetchone()
    return dict(row) if row else None


def _ledger_where(month=None, keyword=None, type_=None, category=None, tag=None):
    """记账列表/统计共用的筛选条件（月份走 date 范围，命中 idx_ledger_date）。"""
    where, args = [], []
    if month:
        start, end = _month_bounds(month)
        where.append("date >= ? AND date < ?")
        args += [start, end]
    if type_:
        where.append("type = ?")
        args.append(_parse_type(type_))
    if category:
        where.append("category = ?")
        args.append(_normalize_category(category))
    if keyword:
        like = "%%%s%%" % keyword
        where.append("(category LIKE ? OR note LIKE ? OR tags LIKE ? OR account LIKE ?)")
        args += [like, like, like, like]
    if tag:
        tag_text = normalize_tags(tag)
        if tag_text:
            # 标签以逗号分隔存储；去掉历史数据里可能存在的空格后再精确匹配
            where.append("(',' || REPLACE(tags, ' ', '') || ',') LIKE ?")
            args.append("%," + tag_text + ",%")
    return where, args


def list_ledger(month=None, keyword=None, type_=None, category=None,
                tag=None, limit=None, offset=0):
    """记录列表。

    month: 'YYYY-MM' 只取该月（走 date 范围查询，2000 条量级切换月份 < 300 ms）；
    keyword: 模糊匹配分类/备注/标签/账户；tag: 精确命中某个标签。
    limit/offset: UI 首屏 100 条 +「加载更多」分页。
    """
    where, args = _ledger_where(month, keyword, type_, category, tag)

    sql = "SELECT * FROM ledger"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY date DESC, id DESC"
    if limit:
        sql += " LIMIT ? OFFSET ?"
        args += [int(limit), max(0, int(offset or 0))]
    with conn() as c:
        rows = c.execute(sql, args).fetchall()
    return [dict(r) for r in rows]


def ledger_stats(month=None, keyword=None, category=None):
    """当前筛选下的统计：{count, income, expense}（一条 SQL，避免列表二次遍历）。"""
    where, args = _ledger_where(month, keyword, None, category, None)
    sql = (
        "SELECT COUNT(*) AS n, "
        "COALESCE(SUM(CASE WHEN type='income' THEN amount ELSE 0 END), 0) AS income, "
        "COALESCE(SUM(CASE WHEN type='expense' THEN amount ELSE 0 END), 0) AS expense "
        "FROM ledger"
    )
    if where:
        sql += " WHERE " + " AND ".join(where)
    with conn() as c:
        row = c.execute(sql, args).fetchone()
    return {"count": row["n"], "income": row["income"], "expense": row["expense"]}


def list_used_categories(month):
    """该月出现过的分类名（含已删除分类），按金额降序；供筛选下拉使用。"""
    start, end = _month_bounds(month)
    with conn() as c:
        rows = c.execute(
            "SELECT category, SUM(amount) AS s FROM ledger "
            "WHERE date >= ? AND date < ? AND category IS NOT NULL AND TRIM(category) <> '' "
            "GROUP BY category ORDER BY s DESC, category",
            (start, end)
        ).fetchall()
    return [r["category"] for r in rows]


def count_ledger_by_category(name, type_=None):
    """某分类名下的历史记录数（改名提示用；按 ledger.category 文本统计）。"""
    name = _normalize_category(name)
    if not name:
        return 0
    sql = "SELECT COUNT(*) AS n FROM ledger WHERE category=?"
    args = [name]
    if type_:
        sql += " AND type=?"
        args.append(_parse_type(type_))
    with conn() as c:
        return c.execute(sql, args).fetchone()["n"]


def delete_ledger(id_, delete_file=False):
    """删除记录，返回其附件相对路径（无则 None）。

    delete_file=True 时一并删除凭证图片；默认保留文件（安全侧，可人工找回）。
    """
    with transaction() as c:
        row = c.execute("SELECT attachment FROM ledger WHERE id=?", (id_,)).fetchone()
        c.execute("DELETE FROM ledger WHERE id=?", (id_,))
    rel = row["attachment"] if row else None
    if rel and delete_file:
        attachment_service.delete(rel, ATTACHMENTS_DIR)
    return rel


def attachment_path(rel):
    """凭证相对路径 → 绝对路径（不存在返回 None），供 UI 显示缩略图/大图。"""
    return attachment_service.resolve(rel, ATTACHMENTS_DIR)


def month_summary(month):
    """返回该月 收入/支出/结余。"""
    start, end = _month_bounds(month)
    with conn() as c:
        rows = c.execute(
            "SELECT type, SUM(amount) AS s FROM ledger "
            "WHERE date >= ? AND date < ? GROUP BY type",
            (start, end)
        ).fetchall()
    income = expense = 0.0
    for r in rows:
        if r["type"] == "income":
            income = r["s"] or 0.0
        else:
            expense = r["s"] or 0.0
    return {"income": income, "expense": expense, "balance": income - expense}


def category_breakdown_with_counts(month, type_="expense"):
    """该月按分类汇总（默认支出）：[{category, amount, count}]，金额降序。

    比 category_breakdown() 多返回笔数，供 M2 占比图的 tooltip 使用；
    保留旧函数返回 [(category, sum)] 的契约，避免破坏既有调用方。
    """
    start, end = _month_bounds(month)
    with conn() as c:
        rows = c.execute(
            "SELECT category, SUM(amount) AS s, COUNT(*) AS n FROM ledger "
            "WHERE date >= ? AND date < ? AND type=? "
            "GROUP BY category ORDER BY s DESC, category",
            (start, end, _parse_type(type_))
        ).fetchall()
    return [{"category": r["category"] or "未分类",
             "amount": r["s"] or 0.0,
             "count": r["n"]} for r in rows]


def category_breakdown(month, type_="expense"):
    """该月按分类汇总（默认支出）。返回 [(category, sum), ...]，金额降序。"""
    return [(r["category"], r["amount"])
            for r in category_breakdown_with_counts(month, type_)]


def category_share(month, type_="expense"):
    """分类占比数据：{"total": 合计, "items": [{category, amount, ratio}]}。

    ratio 为占该类型总额的比例（0~1，超支场景不适用）；横向条形图直接用 ratio。
    """
    rows = category_breakdown(month, type_)
    total = sum(amount for _name, amount in rows)
    items = []
    for name, amount in rows:
        items.append({
            "category": name,
            "amount": amount,
            "ratio": (amount / total) if total else 0.0,
        })
    return {"total": total, "items": items}


def list_categories(type_=None, include_inactive=False):
    """分类列表；默认只返回启用中的分类（软删除的不出现在下拉里）。"""
    where, args = [], []
    if type_:
        where.append("type = ?")
        args.append(_parse_type(type_))
    if not include_inactive:
        where.append("is_active = 1")
    sql = "SELECT * FROM ledger_category"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY type, id"
    with conn() as c:
        rows = c.execute(sql, args).fetchall()
    return [dict(r) for r in rows]


def add_category(name, type_):
    """新增分类，返回 id。已存在同名同类型启用分类 → ValidationError；
    同名分类此前被软删除 → 重新启用同一行（不产生重复）。"""
    name = _normalize_category(name)
    if not name:
        raise ValidationError("分类名不能为空")
    type_ = _parse_type(type_)
    with transaction() as c:
        row = c.execute(
            "SELECT id, is_active FROM ledger_category WHERE name=? AND type=?",
            (name, type_)).fetchone()
        if row:
            if row["is_active"]:
                raise ValidationError("分类已存在：%s" % name)
            c.execute("UPDATE ledger_category SET is_active=1 WHERE id=?", (row["id"],))
            return row["id"]
        cur = c.execute(
            "INSERT INTO ledger_category(name, type, is_default, is_active) VALUES (?,?,0,1)",
            (name, type_))
        return cur.lastrowid


def rename_category(id_, name):
    """重命名分类。历史记录保存的是分类名文本，因此旧记录仍显示原分类名。"""
    name = _normalize_category(name)
    if not name:
        raise ValidationError("分类名不能为空")
    with transaction() as c:
        row = c.execute("SELECT id, name, type FROM ledger_category WHERE id=?",
                        (id_,)).fetchone()
        if not row:
            return False
        if row["name"] == name:
            return True
        dup = c.execute(
            "SELECT id FROM ledger_category WHERE name=? AND type=? AND id<>?",
            (name, row["type"], id_)).fetchone()
        if dup:
            raise ValidationError("同类型下已有同名分类：%s" % name)
        c.execute("UPDATE ledger_category SET name=? WHERE id=?", (name, id_))
        return True


def delete_category(id_):
    """软删除分类（is_active=0）。返回是否删掉了启用中的该分类。"""
    with transaction() as c:
        cur = c.execute(
            "UPDATE ledger_category SET is_active=0 WHERE id=? AND is_active=1", (id_,))
        return cur.rowcount > 0


def list_accounts(limit=20):
    """账户/支付方式自动补全数据：按使用次数降序，最近使用优先。"""
    with conn() as c:
        rows = c.execute(
            "SELECT account, COUNT(*) AS n, MAX(date) AS last_used FROM ledger "
            "WHERE account IS NOT NULL AND TRIM(account) <> '' "
            "GROUP BY account ORDER BY n DESC, last_used DESC, account LIMIT ?",
            (max(1, int(limit)),)
        ).fetchall()
    return [r["account"] for r in rows]


def list_tags(limit=20):
    """标签自动补全数据：按出现次数降序。"""
    with conn() as c:
        rows = c.execute(
            "SELECT tags FROM ledger WHERE tags IS NOT NULL AND TRIM(tags) <> ''"
        ).fetchall()
    counter = Counter()
    for r in rows:
        for tag in (normalize_tags(r["tags"]) or "").split(","):
            if tag:
                counter[tag] += 1
    ordered = sorted(counter.items(), key=lambda kv: (-kv[1], kv[0]))
    return [tag for tag, _n in ordered[:max(1, int(limit))]]


# ---------------------------------------------------------------
# 预算
# ---------------------------------------------------------------

def get_budget(month):
    _month_bounds(month)
    with conn() as c:
        row = c.execute("SELECT amount FROM ledger_budget WHERE month=?", (month,)).fetchone()
    return row["amount"] if row else None


def set_budget(month, amount):
    _month_bounds(month)
    amount = parse_amount(amount)
    with transaction() as c:
        c.execute("INSERT INTO ledger_budget(month, amount) VALUES (?,?) "
                  "ON CONFLICT(month) DO UPDATE SET amount=excluded.amount",
                  (month, amount))


def clear_budget(month):
    _month_bounds(month)
    with transaction() as c:
        c.execute("DELETE FROM ledger_budget WHERE month=?", (month,))


def budget_status(month):
    """预算状态：{budget, spent, remaining, ratio, over}，未设预算时 budget/ratio 为 None。"""
    budget = get_budget(month)
    spent = month_summary(month)["expense"]
    if not budget:
        return {"month": month, "budget": None, "spent": spent,
                "remaining": None, "ratio": None, "over": False}
    return {
        "month": month,
        "budget": budget,
        "spent": spent,
        "remaining": round(budget - spent, 2),
        "ratio": spent / budget,
        "over": spent > budget,
    }


# ---------------------------------------------------------------
# 生活费节奏条（需求 v1.3 §12.3）
# ---------------------------------------------------------------

RHYTHM_BASES = ("auto", "budget", "balance")


def count_ledger_after(month, day):
    """该月中日期晚于 day 的记账笔数（供节奏条「含未来日期记录」提示）。"""
    _start, end = _month_bounds(month)
    after = day.isoformat() if hasattr(day, "isoformat") else str(day)
    with conn() as c:
        row = c.execute(
            "SELECT COUNT(*) AS n FROM ledger WHERE date > ? AND date < ?",
            (after, end)
        ).fetchone()
    return int(row["n"] or 0)


def rhythm_status(today=None, basis="auto"):
    """生活费节奏条：本月剩余 ÷ 剩余天数（含今天）。

    口径（需求 R-1 A）：
      - auto：本月预算 > 0 → 剩余 = 预算 − 本月支出；否则 → 剩余 = 本月收入 − 本月支出；
      - budget：同上；未设预算 / 预算为 0 时回退余额，返回的 basis 如实回报 balance；
      - balance：剩余 = 本月收入 − 本月支出（忽略预算）。

    支出沿用 month_summary 口径（含未来日期记录）；月份与剩余天数按 today 所在月现算，
    跨天 / 跨月由调用方重新读取，不缓存。超支时 remaining 为负、daily 按 0 计。
    文案与颜色由 ui.components.rhythm_view() 映射。
    """
    today = today or date.today()
    if basis not in RHYTHM_BASES:
        basis = "auto"
    month = "%04d-%02d" % (today.year, today.month)
    summary = month_summary(month)
    budget = get_budget(month)
    has_budget = bool(budget) and float(budget) > 0
    use_budget = has_budget and basis != "balance"
    income = float(summary["income"] or 0)
    spent = float(summary["expense"] or 0)
    remaining = round((float(budget) - spent) if use_budget else (income - spent), 2)
    days = calendar.monthrange(today.year, today.month)[1] - today.day + 1
    return {
        "month": month,
        "basis": "budget" if use_budget else "balance",
        "has_budget": has_budget,
        "budget": float(budget) if has_budget else None,
        "income": round(income, 2),
        "spent": round(spent, 2),
        "remaining": remaining,
        "days": days,
        "daily": round(max(remaining, 0.0) / days, 2),
        "over": remaining < 0,
        "future": count_ledger_after(month, today) > 0,
    }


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
