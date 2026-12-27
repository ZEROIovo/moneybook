"""
services/backup.py — 整库 + 附件备份 / 还原（ADR-009）

设计：
  - 备份：SQLite 在线备份 API 生成一致快照（包含 WAL 中已提交内容），
    再与 moneybook_attachments/ 一起打进 zip；不再直接复制主库文件。
  - zip 结构：
        moneybook.db                     在线快照
        moneybook_attachments/<相对路径>  附件（可为空）
        manifest.json                    版本/时间/附件数
  - 还原：先校验包内库（integrity_check + user_version 不高于程序版本），
    自动在线快照当前库为 moneybook.db.bak，再用 backup API 写回，
    最后整体替换附件目录（旧目录保留为 moneybook_attachments.bak）。
  - 兼容：restore 也接受旧版裸 .db 备份（只还原库，不动附件）。

本模块只依赖标准库，不 import db，避免循环依赖。
"""

import json
import os
import shutil
import sqlite3
import tempfile
import zipfile
from datetime import datetime

DB_MEMBER = "moneybook.db"
ATTACHMENTS_MEMBER = "moneybook_attachments"
MANIFEST_MEMBER = "manifest.json"


# ---------------------------------------------------------------
# 校验
# ---------------------------------------------------------------

def check_database(path, max_version=None):
    """完整性校验 + 版本检查，返回 user_version。"""
    conn = sqlite3.connect(path)
    try:
        result = conn.execute("PRAGMA integrity_check").fetchone()[0]
        if result != "ok":
            raise RuntimeError("数据库完整性校验失败：%s" % result)
        version = conn.execute("PRAGMA user_version").fetchone()[0]
    finally:
        conn.close()
    if max_version is not None and version > max_version:
        raise RuntimeError(
            "备份版本 %d 高于程序支持的 %d，请升级 MoneyBook 后再还原"
            % (version, max_version)
        )
    return version


def _online_copy(src_path, dest_path):
    """用 backup API 把 src 复制到 dest（不复制 -wal/-shm，内容已合并）。"""
    for suffix in ("", "-wal", "-shm"):
        leftover = dest_path + suffix
        if os.path.exists(leftover):
            os.remove(leftover)
    src = sqlite3.connect(src_path)
    try:
        dst = sqlite3.connect(dest_path)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()


def _validate_member(name):
    """拒绝绝对路径 / 上跳路径，防止 zip 路径穿越。"""
    normal = os.path.normpath(name)
    if os.path.isabs(name) or normal == ".." or normal.startswith(".." + os.sep):
        raise RuntimeError("备份包包含非法路径：%s" % name)


# ---------------------------------------------------------------
# 备份
# ---------------------------------------------------------------

def create_backup(dest_path, db_path, attachments_dir, schema_version):
    """生成 zip 备份，返回 dest_path。先写临时文件再原子替换，失败不留半包。"""
    dest_path = os.path.abspath(dest_path)
    if dest_path == os.path.abspath(db_path):
        raise ValueError("备份文件不能与当前数据库同路径")

    parent = os.path.dirname(dest_path) or "."
    os.makedirs(parent, exist_ok=True)
    work = tempfile.mkdtemp(prefix="moneybook-backup-")
    tmp_zip = None
    try:
        snapshot = os.path.join(work, DB_MEMBER)
        _online_copy(db_path, snapshot)
        version = check_database(snapshot)

        attachment_count = 0
        if os.path.isdir(attachments_dir):
            for root, _dirs, files in os.walk(attachments_dir):
                attachment_count += len(files)

        manifest = {
            "app": "MoneyBook",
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

def restore_backup(src_path, db_path, attachments_dir, schema_version):
    """从 zip（或旧版裸 .db）还原到 db_path，返回 db_path。

    步骤：解包到临时目录 → 校验 → 快照当前库 → backup API 写回 →
    完整性复检 → 替换附件目录。任何校验失败都在触碰当前库之前抛出。
    """
    src_path = os.path.abspath(src_path)
    if not os.path.exists(src_path):
        raise FileNotFoundError("备份文件不存在：%s" % src_path)
    if src_path == os.path.abspath(db_path):
        raise ValueError("不能用当前数据库自身还原")

    work = tempfile.mkdtemp(prefix="moneybook-restore-")
    try:
        restored_db = src_path
        restored_attachments = None

        if zipfile.is_zipfile(src_path):
            with zipfile.ZipFile(src_path) as zf:
                names = zf.namelist()
                for name in names:
                    _validate_member(name)
                if DB_MEMBER not in names:
                    raise RuntimeError("备份包缺少 %s" % DB_MEMBER)
                zf.extract(DB_MEMBER, work)
                restored_db = os.path.join(work, DB_MEMBER)
                for name in names:
                    if name.startswith(ATTACHMENTS_MEMBER + "/") and not name.endswith("/"):
                        zf.extract(name, work)
                candidate = os.path.join(work, ATTACHMENTS_MEMBER)
                if not os.path.isdir(candidate):
                    os.makedirs(candidate)
                restored_attachments = candidate

        # 校验在动当前库之前完成
        check_database(restored_db, max_version=schema_version)

        # 1) 当前库在线快照（覆盖前留退路）
        if os.path.exists(db_path):
            _online_copy(db_path, db_path + ".bak")

        # 2) backup API 写回当前库（WAL 安全，不拷贝主库文件）
        _online_copy(restored_db, db_path)

        # 3) 复检 + 清空 WAL，避免旧 -wal 内容残留
        check_database(db_path, max_version=schema_version)
        conn = sqlite3.connect(db_path)
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            conn.close()

        # 4) 附件整体替换（旧目录留作 .bak）
        if restored_attachments is not None:
            old_dir = attachments_dir + ".bak"
            if os.path.exists(old_dir):
                shutil.rmtree(old_dir)
            if os.path.isdir(attachments_dir):
                os.replace(attachments_dir, old_dir)
            shutil.move(restored_attachments, attachments_dir)
    finally:
        shutil.rmtree(work, ignore_errors=True)

    return db_path
