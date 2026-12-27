"""
services/backup.py — 整库 + 附件备份 / 还原（ADR-009）

设计：
  - 备份：先 `wal_checkpoint(TRUNCATE)` 并确认无 `-wal` 残留，再用 SQLite 在线
    备份 API 生成一致快照，与 moneybook_attachments/ 一起打进 zip。不复制主库文件。
  - zip 结构：
        moneybook.db                     在线快照（已含全部提交）
        moneybook_attachments/<相对路径>  附件（可为空目录）
        manifest.json                    app id / 版本 / 时间 / 附件数
  - 还原（原子切换 + 可恢复）：
      1. 包内库/附件先解到临时位置，校验 integrity / 外键 / 版本 / 路径 / 体积；
      2. 用 backup API 写成同卷 `moneybook.db.restore.tmp`，在临时库上完成迁移；
      3. 写 `.restore-in-progress`（含本次 run_id、唯一 `.bak.<run_id>` 路径与
         db_renamed / att_renamed 标志）；旧库/旧附件 rename 后临时文件一次 replace；
      4. 成功后 phase=committed → 删除标记 → 唯一 `.bak.<run_id>` 提升为稳定 `.bak`；
      5. 中途失败立即回滚；进程被杀则由 `recover_pending_restore()` 在下次
         `init_db()` 按 marker 记录的本事务路径与标志回滚，绝不猜测旧 `.bak`。
  - 兼容：restore 也接受旧版裸 .db（只还原库，不动附件）。
  - 进程内并发：所有备份/还原/崩溃恢复共用 `DATA_LOCK`，第二个还原直接拒绝。

本模块只依赖标准库，不 import db，避免循环依赖。
"""

import json
import logging
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import uuid
import zipfile
from contextlib import contextmanager
from datetime import datetime

DB_MEMBER = "moneybook.db"
ATTACHMENTS_MEMBER = "moneybook_attachments"
MANIFEST_MEMBER = "manifest.json"
MARKER_NAME = ".restore-in-progress"
DB_TMP_SUFFIX = ".restore.tmp"
MARKER_VERSION = 2

APP_ID = "com.moneybook.desktop"

# 解压防护：总量/单文件/条目数上限
MAX_UNCOMPRESSED_BYTES = 2 * 1024 ** 3
MAX_MEMBERS = 20000

# 进程内互斥：备份、还原、崩溃恢复、启动迁移共用（RLock 允许同线程重入）
DATA_LOCK = threading.RLock()

_WINDOWS_RESERVED = ({"CON", "PRN", "AUX", "NUL"}
                     | {"COM%d" % i for i in range(1, 10)}
                     | {"LPT%d" % i for i in range(1, 10)})

logger = logging.getLogger("moneybook.backup")


class RestoreError(RuntimeError):
    """备份包不可用、还原被拒绝或进程内已有还原在进行。"""


@contextmanager
def operation_lock(action, blocking=False):
    """进程内互斥。blocking=False 时有其他操作则立即拒绝第二个操作。"""
    if not DATA_LOCK.acquire(blocking=blocking):
        raise RestoreError("已有还原/备份/迁移正在进行，请稍后重试（%s）" % action)
    try:
        yield
    finally:
        DATA_LOCK.release()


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
    assert_no_wal(db_path)


def assert_no_wal(path):
    wal = path + "-wal"
    if os.path.exists(wal) and os.path.getsize(wal) > 0:
        raise RestoreError("临时库仍存在未合并的 WAL：%s" % wal)


def _remove_strict(path):
    """删除文件/目录；失败或残留必须报错，不静默吞。"""
    if os.path.isdir(path) and not os.path.islink(path):
        shutil.rmtree(path)
    elif os.path.exists(path):
        os.remove(path)
    if os.path.exists(path):
        raise RestoreError("无法清理路径：%s" % path)


def _cleanup_path(path):
    """尽力清理临时文件（不用于 .bak / 标记等必须成功的路径）。"""
    try:
        if os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path, ignore_errors=True)
        elif os.path.exists(path):
            os.remove(path)
    except OSError:
        pass


def _remove_sidecars(path):
    for suffix in ("-wal", "-shm"):
        _cleanup_path(path + suffix)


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


def _safe_component(part):
    if ":" in part:
        raise RestoreError("备份包包含非法路径组件：%s" % part)
    if part != part.rstrip(" ."):
        raise RestoreError("备份包路径组件不允许尾随点/空格：%s" % part)
    if part.split(".")[0].upper() in _WINDOWS_RESERVED:
        raise RestoreError("备份包路径使用了 Windows 保留名：%s" % part)


def _safe_member_name(name):
    """规范化并拒绝绝对路径 / 上跳 / 盘符 / ADS / 保留名，防 zip 路径穿越。"""
    raw = name.replace("\\", "/")
    if raw.startswith("/") or re.match(r"^[A-Za-z]:", raw):
        raise RestoreError("备份包包含非法路径：%s" % name)
    parts = [p for p in raw.split("/") if p not in ("", ".")]
    if not parts:
        raise RestoreError("备份包包含空路径：%s" % name)
    for part in parts:
        if part == "..":
            raise RestoreError("备份包包含上跳路径：%s" % name)
        _safe_component(part)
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


def _extract_to(zf, info, dest_path, root):
    root_abs = os.path.abspath(root)
    dest_abs = os.path.abspath(dest_path)
    try:
        if os.path.commonpath([root_abs, dest_abs]) != root_abs:
            raise RestoreError("解压目标越界：%s" % dest_path)
    except ValueError:
        raise RestoreError("解压目标与根目录不在同一卷：%s" % dest_path)
    os.makedirs(os.path.dirname(dest_abs) or ".", exist_ok=True)
    written = 0
    with zf.open(info) as src, open(dest_abs, "wb") as out:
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
        if not isinstance(data, dict):
            data = {}
    except (OSError, ValueError):
        data = {}
    data.update(changes)
    _write_marker(path, data)


def _trusted_path(path, data_dir):
    if not isinstance(path, str) or not path:
        return False
    try:
        return os.path.commonpath([os.path.abspath(path), data_dir]) == data_dir
    except ValueError:
        return False


def _replace_dir(src, dst, run_id):
    """恢复附件目录：优先直接 replace；目录不可覆盖时把当前目录移开保留。"""
    try:
        os.replace(src, dst)
    except OSError:
        if os.path.isdir(dst):
            aside = dst + ".restore-failed." + str(run_id or "unknown")
            os.replace(dst, aside)
        os.replace(src, dst)


def _finish_recovery(data, marker, db_path, attachments_dir, data_dir):
    """清理本事务临时文件与 marker；marker 删除失败必须报错。"""
    work = data.get("work")
    if isinstance(work, str) and work:
        try:
            temp_root = os.path.abspath(tempfile.gettempdir())
            if os.path.commonpath([os.path.abspath(work), temp_root]) == temp_root:
                _cleanup_path(work)
        except ValueError:
            pass
    for key in ("db_tmp", "att_tmp"):
        value = data.get(key)
        if _trusted_path(value, data_dir):
            _cleanup_path(value)
    _cleanup_path(db_path + DB_TMP_SUFFIX)
    _cleanup_path(attachments_dir + DB_TMP_SUFFIX)
    _remove_strict(marker)


def _recover_legacy(data, marker, db_path, attachments_dir, data_dir):
    """兼容 5ebce89 旧 marker（无 run_id / flags）：按稳定 .bak 回滚。"""
    phase = data.get("phase")
    if phase in ("switching", "attachments"):
        db_bak = data.get("db_bak")
        if not _trusted_path(db_bak, data_dir):
            db_bak = db_path + ".bak"
        if os.path.exists(db_bak):
            os.replace(db_bak, db_path)
            _remove_sidecars(db_path)
        elif not os.path.exists(db_path):
            raise RestoreError(
                "旧版还原标记中断：稳定备份不存在且主库缺失，请人工恢复（marker: %s）"
                % marker)
        else:
            logger.warning("旧版还原标记：未找到 %s，主库存在，仅清理标记", db_bak)

        att_bak = data.get("attachments_bak")
        if not _trusted_path(att_bak, data_dir):
            att_bak = attachments_dir + ".bak"
        if os.path.isdir(att_bak):
            _replace_dir(att_bak, attachments_dir, data.get("run_id"))
        elif not os.path.isdir(attachments_dir):
            raise RestoreError(
                "旧版还原标记中断：附件备份不存在且附件目录缺失，请人工恢复（marker: %s）"
                % marker)
        else:
            logger.warning("旧版还原标记：未找到 %s，附件目录存在，仅清理标记", att_bak)

    _finish_recovery(data, marker, db_path, attachments_dir, data_dir)
    return True


def _recover_locked(db_path, attachments_dir):
    """按 marker 记录执行恢复；只碰本事务路径，不猜旧 .bak。"""
    marker = marker_path(db_path)
    if not os.path.exists(marker):
        return False

    try:
        with open(marker, encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict) or not data:
            raise ValueError("empty marker")
    except (OSError, ValueError):
        # 标记损坏/为空：不基于任何 .bak 猜测；主库在则只清理标记与临时文件
        if not os.path.exists(db_path):
            raise RestoreError(
                "检测到损坏的还原标记且主库缺失，请人工检查数据目录：%s"
                % os.path.dirname(os.path.abspath(db_path)))
        _cleanup_path(db_path + DB_TMP_SUFFIX)
        _cleanup_path(attachments_dir + DB_TMP_SUFFIX)
        _remove_strict(marker)
        return True

    data_dir = os.path.dirname(os.path.abspath(db_path))
    legacy = ("marker_version" not in data and "run_id" not in data
              and "db_renamed" not in data and "att_renamed" not in data)
    if legacy:
        return _recover_legacy(data, marker, db_path, attachments_dir, data_dir)

    phase = data.get("phase")
    if phase in ("switching", "attachments"):
        db_bak = data.get("db_bak")
        db_renamed = bool(data.get("db_renamed"))
        if db_renamed and not (_trusted_path(db_bak, data_dir) and os.path.exists(db_bak)):
            if not os.path.exists(db_path):
                raise RestoreError(
                    "还原中断：主库与本次唯一备份均缺失，禁止新建空库，请人工恢复（marker: %s）"
                    % marker)
            # 主库仍在：不猜测、不清理，保留唯一 bak 路径与 marker 待人工检查
            logger.warning(
                "还原恢复跳过：db_renamed=True 但唯一备份缺失（%s）；保留 marker", db_bak)
            return True

        att_bak = data.get("attachments_bak")
        att_renamed = bool(data.get("att_renamed"))
        if att_renamed and not (_trusted_path(att_bak, data_dir) and os.path.isdir(att_bak)):
            if not os.path.isdir(attachments_dir):
                raise RestoreError(
                    "还原中断：附件目录与本次唯一备份均缺失，请人工恢复（marker: %s）"
                    % marker)
            logger.warning(
                "还原恢复跳过：att_renamed=True 但唯一附件备份缺失（%s）；保留 marker", att_bak)
            return True

        if db_renamed:
            os.replace(db_bak, db_path)          # 直接覆盖，不先删当前库
            _remove_sidecars(db_path)
            data["db_renamed"] = False           # 记录进度，失败重试时不再要求已消费的 bak
            _write_marker(marker, data)
        if att_renamed:
            _replace_dir(att_bak, attachments_dir, data.get("run_id"))
            data["att_renamed"] = False
            _write_marker(marker, data)

    _finish_recovery(data, marker, db_path, attachments_dir, data_dir)
    return True


def recover_pending_restore(db_path, attachments_dir, blocking=True):
    """检测并恢复未完成的还原。返回是否处理过 marker。"""
    with operation_lock("恢复未完成还原", blocking=blocking):
        return _recover_locked(db_path, attachments_dir)


# ---------------------------------------------------------------
# 备份
# ---------------------------------------------------------------

def _check_dest_outside(dest_path, folder):
    dest = os.path.realpath(dest_path)
    root = os.path.realpath(folder)
    try:
        inside = os.path.commonpath([dest, root]) == root
    except ValueError:
        inside = False
    if inside:
        raise ValueError("备份文件不能放在数据附件目录内：%s" % dest_path)
    return dest


def create_backup(dest_path, db_path, attachments_dir, schema_version):
    """生成 zip 备份，返回 dest_path。先写临时文件再原子替换，失败不留半包。"""
    with operation_lock("备份", blocking=False):
        return _create_backup_locked(dest_path, db_path, attachments_dir, schema_version)


def _create_backup_locked(dest_path, db_path, attachments_dir, schema_version):
    dest_path = os.path.abspath(dest_path)
    if os.path.realpath(dest_path) == os.path.realpath(db_path):
        raise ValueError("备份文件不能与当前数据库同路径")
    _check_dest_outside(dest_path, attachments_dir)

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
            _cleanup_path(tmp_zip)
        shutil.rmtree(work, ignore_errors=True)


# ---------------------------------------------------------------
# 还原
# ---------------------------------------------------------------

def _switch_prepared(run_id, tmp_db, db_path, tmp_att, attachments_dir, marker):
    """切换阶段：旧库/附件 rename 为本次唯一 .bak.<run_id>，临时文件一次 replace 上线。"""
    db_bak = db_path + ".bak." + run_id
    att_bak = attachments_dir + ".bak." + run_id

    _update_marker(marker, phase="switching", db_renamed=False)
    if os.path.exists(db_path):
        _update_marker(marker, db_renamed=True)
        os.replace(db_path, db_bak)
    _remove_sidecars(db_path)
    os.replace(tmp_db, db_path)

    if tmp_att is not None:
        _update_marker(marker, phase="attachments", att_renamed=False)
        if os.path.isdir(attachments_dir):
            _update_marker(marker, att_renamed=True)
            os.replace(attachments_dir, att_bak)
        os.replace(tmp_att, attachments_dir)

    # 先标记已提交，再删标记；避免删除失败导致下次启动误回滚
    _update_marker(marker, phase="committed")
    _remove_strict(marker)


def _promote_backup(run_id, db_path, attachments_dir):
    """把本次唯一 .bak.<run_id> 提升为稳定 .bak；清理旧 .bak 失败必须报错。"""
    unique_db = db_path + ".bak." + run_id
    stable_db = db_path + ".bak"
    if os.path.exists(unique_db):
        _remove_strict(stable_db)
        os.replace(unique_db, stable_db)

    unique_att = attachments_dir + ".bak." + run_id
    stable_att = attachments_dir + ".bak"
    if os.path.isdir(unique_att):
        if os.path.isdir(stable_att):
            _remove_strict(stable_att)
        os.replace(unique_att, stable_att)


def restore_backup(src_path, db_path, attachments_dir, schema_version, migrate=None):
    """从 zip（或旧版裸 .db）原子还原到 db_path，返回 db_path。

    migrate(temp_db_path, work_dir)：在切换前对临时库执行 schema 迁移。
    任何校验/迁移失败都不会触碰现库；切换阶段失败会立即回滚。
    """
    with operation_lock("还原", blocking=False):
        return _restore_backup_locked(
            src_path, db_path, attachments_dir, schema_version, migrate)


def _restore_backup_locked(src_path, db_path, attachments_dir, schema_version, migrate):
    src_path = os.path.abspath(src_path)
    if not os.path.exists(src_path):
        raise FileNotFoundError("备份文件不存在：%s" % src_path)
    if os.path.realpath(src_path) == os.path.realpath(db_path):
        raise ValueError("不能用当前数据库自身还原")

    marker = marker_path(db_path)
    tmp_db = db_path + DB_TMP_SUFFIX
    tmp_att = attachments_dir + DB_TMP_SUFFIX
    work = tempfile.mkdtemp(prefix="moneybook-restore-")
    run_id = uuid.uuid4().hex
    try:
        # 若上次还原中断，先清理/回滚，避免叠加两个标记
        if os.path.exists(marker):
            _recover_locked(db_path, attachments_dir)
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
                _extract_to(zf, db_info, extracted, work)
                restored_db = extracted

                os.makedirs(tmp_att, exist_ok=True)
                prefix = ATTACHMENTS_MEMBER + "/"
                for info in infos:
                    if info.is_dir() or not info.filename.startswith(prefix):
                        continue
                    rel = _safe_member_name(info.filename)[len(prefix):]
                    if not rel:
                        continue
                    _extract_to(zf, info, os.path.join(tmp_att, *rel.split("/")), tmp_att)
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
            "marker_version": MARKER_VERSION,
            "run_id": run_id,
            "phase": "prepared",
            "db_renamed": False,
            "att_renamed": False,
            "started_at": datetime.now().isoformat(timespec="seconds"),
            "db": db_path,
            "db_bak": db_path + ".bak." + run_id,
            "attachments": attachments_dir,
            "attachments_bak": attachments_dir + ".bak." + run_id,
            "db_tmp": tmp_db,
            "att_tmp": tmp_att,
            "work": work,
        })
        try:
            _switch_prepared(run_id, tmp_db, db_path, prepared_attachments,
                             attachments_dir, marker)
        except BaseException:
            # 立即回滚；失败则留给下次 init_db() 的 recover_pending_restore()
            try:
                _recover_locked(db_path, attachments_dir)
            except Exception:
                pass
            raise
        _promote_backup(run_id, db_path, attachments_dir)
    finally:
        shutil.rmtree(work, ignore_errors=True)
        if not os.path.exists(marker):
            _cleanup_path(tmp_db)
            _cleanup_path(tmp_att)

    return db_path
