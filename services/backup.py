"""
services/backup.py — 整库 + 附件备份 / 还原（ADR-009）

设计：
  - 备份：先 `wal_checkpoint(TRUNCATE)` 并确认无 `-wal` 残留，再用 SQLite 在线
    备份 API 生成一致快照，与 moneybook_attachments/ 一起打进 zip。不复制主库文件。
  - zip 结构：
        moneybook.db                     在线快照（已含全部提交）
        moneybook_attachments/<相对路径>  附件（可为空目录）
        manifest.json                    app id / 版本 / 时间 / 附件数
  - 还原（原子切换）：
      1. 包内库/附件先解到临时位置，校验 integrity / 外键 / 版本 / 路径 / 体积；
      2. 用 backup API 写成同卷 `moneybook.db.restore.tmp`，在临时库上完成迁移；
      3. 写 `.restore-in-progress` 标记，旧库 rename 为 `.bak`（不先删），
         临时库一次 `os.replace` 切换；附件同样先 rename 旧目录、再切换；
      4. 成功后删除标记；中途失败立即回滚，进程被杀则由
         `recover_pending_restore()` 在下次 `init_db()` 回滚到 `.bak`。
  - 兼容：restore 也接受旧版裸 .db（只还原库，不动附件）。

本模块只依赖标准库，不 import db，避免循环依赖。
"""

import json
import os
import re
import shutil
import sqlite3
import tempfile
import zipfile
from datetime import datetime

DB_MEMBER = "moneybook.db"
ATTACHMENTS_MEMBER = "moneybook_attachments"
MANIFEST_MEMBER = "manifest.json"
MARKER_NAME = ".restore-in-progress"
DB_TMP_SUFFIX = ".restore.tmp"

APP_ID = "com.moneybook.desktop"

# 解压防护：总量/单文件/条目数上限
MAX_UNCOMPRESSED_BYTES = 2 * 1024 ** 3
MAX_MEMBERS = 20000


class RestoreError(RuntimeError):
    """备份包不可用或还原过程被拒绝。"""


# ---------------------------------------------------------------
# 通用校验
# ---------------------------------------------------------------

def format_backup_name(now=None):
    """默认备份文件名 moneybook-backup-YYYYMMDD-HHMM.zip。"""
    now = now or datetime.now()
    return "moneybook-backup-%s.zip" % now.strftime("%Y%m%d-%H%M")


def check_database(path, max_version=None, check_foreign_keys=True):
    """完整性 / 外键 / 版本校验，返回 user_version。"""
    conn = sqlite3.connect(path)
    try:
        try:
            result = conn.execute("PRAGMA integrity_check").fetchone()[0]
            if result != "ok":
                raise RestoreError("数据库完整性校验失败：%s" % result)
            if check_foreign_keys:
                broken = conn.execute("PRAGMA foreign_key_check").fetchone()
                if broken:
                    raise RestoreError("数据库外键校验失败：%s" % (broken,))
            version = conn.execute("PRAGMA user_version").fetchone()[0]
        except sqlite3.DatabaseError as exc:
            raise RestoreError("数据库无法读取（可能已损坏）：%s" % exc)
    finally:
        conn.close()
    if max_version is not None and version > max_version:
        raise RestoreError(
            "备份版本 %d 高于程序支持的 %d，请升级 MoneyBook 后再还原"
            % (version, max_version)
        )
    return version


def checkpoint_truncate(db_path):
    """把 WAL 合并回主库并截断；返回后不得再有非空 -wal。"""
    conn = sqlite3.connect(db_path, timeout=5)
    try:
        conn.execute("PRAGMA busy_timeout = 5000")
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0].lower()
        if mode == "wal":
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        conn.close()
    wal = db_path + "-wal"
    if os.path.exists(wal) and os.path.getsize(wal) > 0:
        raise RestoreError("数据库 WAL 未能合并（-wal 仍有数据），请关闭其他 MoneyBook 实例后重试")


def assert_no_wal(path):
    wal = path + "-wal"
    if os.path.exists(wal) and os.path.getsize(wal) > 0:
        raise RestoreError("临时库仍存在未合并的 WAL：%s" % wal)


def _remove_sidecars(path):
    for suffix in ("-wal", "-shm"):
        _cleanup_path(path + suffix)


def _cleanup_path(path):
    if os.path.isdir(path) and not os.path.islink(path):
        shutil.rmtree(path, ignore_errors=True)
    elif os.path.exists(path):
        try:
            os.remove(path)
        except OSError:
            pass


def _online_copy(src_path, dest_path):
    """用 backup API 把 src 复制到 dest（内容已合并，不复制 -wal/-shm）。"""
    for suffix in ("", "-wal", "-shm"):
        _cleanup_path(dest_path + suffix)
    src = sqlite3.connect(src_path)
    try:
        dst = sqlite3.connect(dest_path)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()


def _safe_member_name(name):
    """规范化并拒绝绝对路径 / 上跳 / 盘符，防 zip 路径穿越。"""
    raw = name.replace("\\", "/")
    if raw.startswith("/") or re.match(r"^[A-Za-z]:", raw):
        raise RestoreError("备份包包含非法路径：%s" % name)
    parts = [p for p in raw.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        raise RestoreError("备份包包含非法路径：%s" % name)
    return "/".join(parts)


def _validated_infos(zf):
    infos = zf.infolist()
    if len(infos) > MAX_MEMBERS:
        raise RestoreError("备份包条目过多（%d），已拒绝" % len(infos))
    total = 0
    for info in infos:
        _safe_member_name(info.filename)
        total += info.file_size
        if info.file_size > MAX_UNCOMPRESSED_BYTES or total > MAX_UNCOMPRESSED_BYTES:
            raise RestoreError("备份包解压体积超过上限，已拒绝")
    return infos


def _extract_to(zf, info, dest_path):
    os.makedirs(os.path.dirname(dest_path) or ".", exist_ok=True)
    written = 0
    with zf.open(info) as src, open(dest_path, "wb") as out:
        while True:
            chunk = src.read(64 * 1024)
            if not chunk:
                break
            written += len(chunk)
            if written > info.file_size or written > MAX_UNCOMPRESSED_BYTES:
                raise RestoreError("备份包解压数据超出声明大小，已拒绝")
            out.write(chunk)


# ---------------------------------------------------------------
# 还原标记与崩溃恢复
# ---------------------------------------------------------------

def marker_path(db_path):
    return os.path.join(os.path.dirname(os.path.abspath(db_path)), MARKER_NAME)


def _write_marker(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _update_marker(path, **changes):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = {}
    data.update(changes)
    _write_marker(path, data)


def recover_pending_restore(db_path, attachments_dir):
    """检测并回滚未完成的还原。返回是否发生了回滚。

    策略：只有确认切换已开始（phase=switching/attachments）或主库缺失时才用
    .bak 回滚；仅准备好但未切换（phase=prepared）时不动现库，只清理临时文件。
    """
    marker = marker_path(db_path)
    if not os.path.exists(marker):
        return False
    try:
        with open(marker, encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            data = {}
    except (OSError, ValueError):
        data = {}

    live_exists = os.path.exists(db_path)
    phase = data.get("phase") or ("prepared" if live_exists else "switching")
    db_bak = db_path + ".bak"
    att_bak = attachments_dir + ".bak"

    if os.path.exists(db_bak) and (phase in ("switching", "attachments") or not live_exists):
        if live_exists:
            _cleanup_path(db_path)
        _remove_sidecars(db_path)
        os.replace(db_bak, db_path)

    if os.path.isdir(att_bak):
        if os.path.isdir(attachments_dir):
            shutil.rmtree(attachments_dir)
        os.replace(att_bak, attachments_dir)

    for key in ("work", "db_tmp", "att_tmp"):
        value = data.get(key)
        if isinstance(value, str) and value:
            _cleanup_path(value)
    _cleanup_path(db_path + DB_TMP_SUFFIX)
    _cleanup_path(attachments_dir + DB_TMP_SUFFIX)
    _cleanup_path(marker)
    return True


# ---------------------------------------------------------------
# 备份
# ---------------------------------------------------------------

def create_backup(dest_path, db_path, attachments_dir, schema_version):
    """生成 zip 备份，返回 dest_path。先写临时文件再原子替换，失败不留半包。"""
    dest_path = os.path.abspath(dest_path)
    if os.path.realpath(dest_path) in (os.path.realpath(db_path),
                                       os.path.realpath(attachments_dir)):
        raise ValueError("备份文件不能与数据库/附件目录同路径")

    parent = os.path.dirname(dest_path) or "."
    os.makedirs(parent, exist_ok=True)
    work = tempfile.mkdtemp(prefix="moneybook-backup-")
    tmp_zip = None
    try:
        # 1) 先合并 WAL，再取一致快照；zip 中不允许夹带 -wal
        checkpoint_truncate(db_path)
        snapshot = os.path.join(work, DB_MEMBER)
        _online_copy(db_path, snapshot)
        assert_no_wal(snapshot)
        version = check_database(snapshot)

        attachment_count = 0
        if os.path.isdir(attachments_dir):
            for _root, _dirs, files in os.walk(attachments_dir):
                attachment_count += len(files)

        manifest = {
            "app": "MoneyBook",
            "app_id": APP_ID,
            "schema_version": version,
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "db": DB_MEMBER,
            "attachments_dir": ATTACHMENTS_MEMBER,
            "attachment_count": attachment_count,
        }

        fd, tmp_zip = tempfile.mkstemp(suffix=".zip", dir=parent)
        os.close(fd)
        with zipfile.ZipFile(tmp_zip, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.write(snapshot, DB_MEMBER)
            zf.writestr(MANIFEST_MEMBER,
                        json.dumps(manifest, ensure_ascii=False, indent=2))
            if os.path.isdir(attachments_dir):
                for root, dirs, files in os.walk(attachments_dir):
                    dirs.sort()
                    for name in sorted(files):
                        full = os.path.join(root, name)
                        rel = os.path.relpath(full, attachments_dir).replace(os.sep, "/")
                        zf.write(full, "%s/%s" % (ATTACHMENTS_MEMBER, rel))
        os.replace(tmp_zip, dest_path)
        tmp_zip = None
        return dest_path
    finally:
        if tmp_zip and os.path.exists(tmp_zip):
            os.remove(tmp_zip)
        shutil.rmtree(work, ignore_errors=True)


# ---------------------------------------------------------------
# 还原
# ---------------------------------------------------------------

def _switch_prepared(tmp_db, db_path, tmp_att, attachments_dir, marker):
    """切换阶段：旧库/附件 rename 为 .bak，临时文件一次 replace 上线。"""
    db_bak = db_path + ".bak"
    att_bak = attachments_dir + ".bak"

    _cleanup_path(db_bak)
    _remove_sidecars(db_bak)
    _update_marker(marker, phase="switching")
    if os.path.exists(db_path):
        os.replace(db_path, db_bak)
    _remove_sidecars(db_path)
    os.replace(tmp_db, db_path)

    if tmp_att is not None:
        _update_marker(marker, phase="attachments")
        _cleanup_path(att_bak)
        if os.path.isdir(attachments_dir):
            os.replace(attachments_dir, att_bak)
        os.replace(tmp_att, attachments_dir)

    os.remove(marker)


def restore_backup(src_path, db_path, attachments_dir, schema_version, migrate=None):
    """从 zip（或旧版裸 .db）原子还原到 db_path，返回 db_path。

    migrate(temp_db_path, work_dir)：在切换前对临时库执行 schema 迁移。
    任何校验/迁移失败都不会触碰现库；切换阶段失败会立即回滚。
    """
    src_path = os.path.abspath(src_path)
    if not os.path.exists(src_path):
        raise FileNotFoundError("备份文件不存在：%s" % src_path)
    if os.path.realpath(src_path) == os.path.realpath(db_path):
        raise ValueError("不能用当前数据库自身还原")

    marker = marker_path(db_path)
    tmp_db = db_path + DB_TMP_SUFFIX
    tmp_att = attachments_dir + DB_TMP_SUFFIX
    work = tempfile.mkdtemp(prefix="moneybook-restore-")
    try:
        # 若上次还原中断，先清理/回滚，避免叠加两个标记
        if os.path.exists(marker):
            recover_pending_restore(db_path, attachments_dir)
        _cleanup_path(tmp_db)
        _cleanup_path(tmp_att)

        restored_db = src_path
        prepared_attachments = None

        if zipfile.is_zipfile(src_path):
            with zipfile.ZipFile(src_path) as zf:
                infos = _validated_infos(zf)
                db_info = next(
                    (i for i in infos if i.filename == DB_MEMBER and not i.is_dir()), None)
                if db_info is None:
                    raise RestoreError("备份包缺少 %s" % DB_MEMBER)
                extracted = os.path.join(work, DB_MEMBER)
                _extract_to(zf, db_info, extracted)
                restored_db = extracted

                os.makedirs(tmp_att, exist_ok=True)
                prefix = ATTACHMENTS_MEMBER + "/"
                for info in infos:
                    if info.is_dir() or not info.filename.startswith(prefix):
                        continue
                    rel = _safe_member_name(info.filename)[len(prefix):]
                    if not rel:
                        continue
                    _extract_to(zf, info, os.path.join(tmp_att, *rel.split("/")))
                prepared_attachments = tmp_att

        # 校验 + 迁移全部在临时库完成，现库保持不动
        check_database(restored_db, max_version=schema_version)
        _online_copy(restored_db, tmp_db)
        check_database(tmp_db)
        if migrate is not None:
            migrate(tmp_db, work)
        version = check_database(tmp_db)
        if version > schema_version:
            raise RestoreError("还原库版本 %d 高于程序支持的 %d" % (version, schema_version))
        if version != schema_version:
            raise RestoreError("还原库版本 %d 未迁移到当前 %d" % (version, schema_version))
        assert_no_wal(tmp_db)

        # 切换前合并现库 WAL，避免旧 -wal 与新库错配
        if os.path.exists(db_path):
            checkpoint_truncate(db_path)

        _write_marker(marker, {
            "phase": "prepared",
            "started_at": datetime.now().isoformat(timespec="seconds"),
            "db": db_path,
            "db_bak": db_path + ".bak",
            "attachments": attachments_dir,
            "attachments_bak": attachments_dir + ".bak",
            "db_tmp": tmp_db,
            "att_tmp": tmp_att,
            "work": work,
        })
        try:
            _switch_prepared(tmp_db, db_path, prepared_attachments, attachments_dir, marker)
        except BaseException:
            # 立即回滚；失败则留给下次 init_db() 的 recover_pending_restore()
            try:
                recover_pending_restore(db_path, attachments_dir)
            except Exception:
                pass
            raise
    finally:
        shutil.rmtree(work, ignore_errors=True)
        if not os.path.exists(marker):
            _cleanup_path(tmp_db)
            _cleanup_path(tmp_att)

    return db_path
