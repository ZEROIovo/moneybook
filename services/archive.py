"""
services/archive.py — 拖入归档与撤销（需求 v1.3 §12.4 / ADR-013 §2.3）

职责：
  1. archive_files()：「先复制校验再提交」——算 SHA-256 → 复制到 `.part` →
     复核字节数与哈希 → 原子改名 → 业务记录与 archive_log **同事务**写入；
     任一步失败都删副本、源文件不动。
  2. undo_batch() / undo_archive()：按 `batch_id` 整批或按单条撤销——删业务记录、
     删归档副本、写 `undone_at`；源文件从不碰。
  3. list_records() / purge_expired() / within_retention()：归档记录列表、
     保留期清理（只删日志行）与撤销保留期判定（UI 撤销入口用）。

约定：
  - 归档文件放 `attachments/archive/bookmarks/YYYY/MM/` 与
    `attachments/archive/inventory/<item_id>/`，库内只存相对路径；
  - 校验与体积上限来自 settings 的 `archive_*`，函数参数可覆盖（供单测）；
  - 不 import Flet / PySide6，便于 unittest 直接覆盖。

返回结构（下轮 UI 直接消费）：
  archive_files → {"batch_id", "items", "skipped", "failed", "bytes"}
    items   已归档：[{target_id, log_id, kind, rel_path, original_name, size,
                     sha256, mime, duplicate}]
    skipped 校验未通过：[{path, reason}]（源文件未改动）
    failed  复制/写库失败：[{path, reason}]（副本已清理，源文件未改动）
  undo_* → {"batch_id", "undone", "already_undone", "targets_missing",
            "files_removed", "files_missing", "items"}
"""

from __future__ import annotations

import hashlib
import mimetypes
import os
import re
import shutil
import uuid
from datetime import datetime, timedelta

import db
import settings
from services import attachments, drop_rules

# 归档根目录（相对 attachments/）
ARCHIVE_ROOT = "archive"
BOOKMARKS_SUBDIR = ARCHIVE_ROOT + "/bookmarks"
INVENTORY_SUBDIR = ARCHIVE_ROOT + "/inventory"

# 内置上限（settings 里的 archive_max_file_mb / archive_max_batch_mb 可覆盖）
MAX_FILE_BYTES = 200 * 1024 * 1024
MAX_BATCH_BYTES = 1024 * 1024 * 1024

# 拒绝直接归档的类型（需求 §12.4：提示压缩为 zip 后再拖入）
# 清单由 services/drop_rules.py 统一维护，小窗的即时判定用的是同一份。
BLOCKED_EXTS = drop_rules.BLOCKED_EXTS

# 文件名清洗（Windows 非法字符 + 保留名 + 超长）
_NAME_MAX = 120
_EXT_MAX = 20
_ILLEGAL_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED_NAMES = frozenset(
    ["CON", "PRN", "AUX", "NUL"]
    + ["COM%d" % i for i in range(1, 10)]
    + ["LPT%d" % i for i in range(1, 10)]
)


class ArchiveError(db.ValidationError):
    """归档/撤销失败：消息可直接展示给用户。"""


class _Skipped(ArchiveError):
    """只跳过当前文件，其余文件继续处理。"""


# ---------------------------------------------------------------
# 文件名与哈希工具
# ---------------------------------------------------------------

def sanitize_filename(name):
    """清洗成安全的单层文件名：去非法字符、保留名加下划线、截断且保留扩展名。"""
    base = os.path.basename(str(name or "").replace("\\", "/"))
    base = _ILLEGAL_RE.sub("_", base).strip().rstrip(" .")
    stem, ext = os.path.splitext(base)
    if stem.upper() in _RESERVED_NAMES:
        stem = "_" + stem
    stem = stem[:_NAME_MAX]
    ext = ext[:_EXT_MAX]
    if not stem and not ext:
        return "file"
    return stem + ext


def unique_dest(dest_dir, filename):
    """同名自动重命名：报告.pdf → 报告(1).pdf（同时避开残留的 .part）。"""
    stem, ext = os.path.splitext(filename)
    candidate = os.path.join(dest_dir, filename)
    index = 1
    while os.path.exists(candidate) or os.path.exists(candidate + ".part"):
        candidate = os.path.join(dest_dir, "%s(%d)%s" % (stem, index, ext))
        index += 1
    return candidate


def sha256_file(path, chunk=1024 * 1024):
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(chunk), b""):
            digest.update(block)
    return digest.hexdigest()


def detect_mime(name):
    """按扩展名猜 MIME；猜不到返回 None（不阻断归档）。"""
    return mimetypes.guess_type(str(name or ""))[0]


def new_batch_id():
    """一次拖入共用一个 batch_id（时间 + 随机串，避免同一秒内碰撞）。"""
    return "%s-%s" % (datetime.now().strftime("%Y%m%d-%H%M%S"), uuid.uuid4().hex[:8])


# ---------------------------------------------------------------
# 内部工具
# ---------------------------------------------------------------

def _mb(value):
    return int(value) * 1024 * 1024


def _file_limit(max_file_bytes):
    if max_file_bytes is not None:
        return max(1, int(max_file_bytes))
    return _mb(settings.archive_max_file_mb())


def _batch_limit(max_batch_bytes):
    if max_batch_bytes is not None:
        return max(1, int(max_batch_bytes))
    return _mb(settings.archive_max_batch_mb())


def _dest_dir(kind, item_id, when):
    """返回 (相对目录, 绝对目录)：收藏夹按年月分层，库存按物品分目录。"""
    if kind == "bookmark_file":
        rel_dir = "%s/%s" % (BOOKMARKS_SUBDIR, when.strftime("%Y/%m"))
    else:
        rel_dir = "%s/%d" % (INVENTORY_SUBDIR, item_id)
    return rel_dir, os.path.join(db.ATTACHMENTS_DIR, *rel_dir.split("/"))


def _remove_quiet(path):
    try:
        if path and os.path.exists(path):
            os.remove(path)
    except OSError:
        pass


def _existing(kind, sha256):
    if kind == "bookmark_file":
        return db.find_bookmark_files_by_sha(sha256)
    return db.find_inventory_attachments_by_sha(sha256)


def _in_archive(rel_path):
    """撤销只删 attachments/archive/ 下的副本，其它路径一律不碰。"""
    normalized = attachments.normalize_rel(rel_path)
    return bool(normalized) and normalized.startswith(ARCHIVE_ROOT + "/")


def duplicates_of(paths, kind):
    """查重：返回 [{path, sha256, existing}]，供 UI 提示「已归档过，是否仍要再存一份」。"""
    _check_kind(kind)
    out = []
    for src in _as_list(paths):
        try:
            sha = sha256_file(src)
        except OSError:
            continue
        out.append({"path": src, "sha256": sha, "existing": _existing(kind, sha)})
    return out


def _as_list(paths):
    if paths is None:
        return []
    if isinstance(paths, (str, bytes, os.PathLike)):
        paths = [paths]
    out = []
    for p in paths:
        text = os.fspath(p) if isinstance(p, os.PathLike) else str(p or "")
        if text.strip():
            out.append(text)
    return out


def _check_kind(kind):
    if kind not in db.ARCHIVE_KINDS:
        raise ArchiveError("归档类型只能是 bookmark_file 或 inventory_attachment")
    return kind


# ---------------------------------------------------------------
# 归档
# ---------------------------------------------------------------

def archive_files(paths, kind, item_id=None, mode=None, batch_id=None,
                  max_file_bytes=None, max_batch_bytes=None,
                  allow_duplicates=None):
    """把一批本地文件归档到收藏夹「文件」或库存附件。

    kind: 'bookmark_file' | 'inventory_attachment'
    mode: 'copy'（默认，源文件保留）| 'move'（复制校验成功后删源）
    batch_id: 不传则自动生成；同一次拖入的多个文件共用一个
    allow_duplicates: 默认 True（照样归档，items 里 duplicate 标记为真）；
                      传 False 时相同 SHA-256 的文件跳过，
                      UI 弹「已归档过，是否仍要再存一份」后可用 True 重试

    逐文件处理：单个文件失败不影响其它文件（返回里的 skipped / failed）。
    """
    kind = _check_kind(kind)
    mode = str(mode or settings.archive_mode() or "copy").strip().lower()
    if mode not in db.ARCHIVE_MODES:
        raise ArchiveError("归档模式只能是 copy 或 move")
    if allow_duplicates is None:
        allow_duplicates = True

    if kind == "inventory_attachment":
        if item_id in (None, ""):
            raise ArchiveError("库存附件必须指定物品")
        try:
            item_id = int(item_id)
        except (TypeError, ValueError):
            raise ArchiveError("库存物品 ID 不合法：%s" % item_id)
        if not db.get_inventory_item(item_id):
            raise ArchiveError("库存物品不存在，无法归档")

    max_file = _file_limit(max_file_bytes)
    max_batch = _batch_limit(max_batch_bytes)
    batch = str(batch_id or "").strip() or new_batch_id()
    when = datetime.now()
    rel_dir, abs_dir = _dest_dir(kind, item_id, when)

    result = {"batch_id": batch, "items": [], "skipped": [], "failed": [], "bytes": 0}
    for src in _as_list(paths):
        try:
            item = _archive_one(src, kind, item_id, mode, batch, rel_dir, abs_dir,
                                max_file, max_batch, result["bytes"], allow_duplicates)
        except _Skipped as exc:
            result["skipped"].append({"path": src, "reason": str(exc)})
        except Exception as exc:                      # 复制/写库失败：副本已清理
            result["failed"].append({"path": src, "reason": str(exc) or exc.__class__.__name__})
        else:
            result["items"].append(item)
            result["bytes"] += item["size"]
    return result


def _archive_one(src, kind, item_id, mode, batch, rel_dir, abs_dir,
                 max_file, max_batch, used_bytes, allow_duplicates):
    if not os.path.exists(src):
        raise _Skipped("文件不存在")
    if os.path.isdir(src):
        raise _Skipped("文件夹不支持直接归档，请压缩为 zip 后再拖入")
    if not os.path.isfile(src):
        raise _Skipped("不是普通文件")
    ext = os.path.splitext(src)[1].lower()
    if ext in BLOCKED_EXTS:
        raise _Skipped("不支持直接归档该类型，请压缩为 zip 后再拖入")
    try:
        size = os.path.getsize(src)
    except OSError as exc:
        raise _Skipped("无法读取文件：%s" % exc)
    if size > max_file:
        raise _Skipped("超过单文件上限 %d MB" % (max_file // (1024 * 1024)))
    if used_bytes + size > max_batch:
        raise _Skipped("超过单次上限 %d MB" % (max_batch // (1024 * 1024)))

    original_name = os.path.basename(src)
    sha = sha256_file(src)
    duplicate = bool(_existing(kind, sha))
    if duplicate and not allow_duplicates:
        raise _Skipped("已归档过同一文件")

    os.makedirs(abs_dir, exist_ok=True)
    dest_path = unique_dest(abs_dir, sanitize_filename(original_name))
    part_path = dest_path + ".part"
    try:
        shutil.copyfile(src, part_path)
        if os.path.getsize(part_path) != size:
            raise ArchiveError("校验失败，未归档")
        if sha256_file(part_path) != sha:
            raise ArchiveError("校验失败，未归档")
        os.replace(part_path, dest_path)
    except BaseException:
        _remove_quiet(part_path)
        _remove_quiet(dest_path)
        raise

    rel_path = "%s/%s" % (rel_dir, os.path.basename(dest_path))
    mime = detect_mime(original_name)
    try:
        record = db.add_archive_record(
            kind, rel_path, original_name, size, sha, mime=mime, batch_id=batch,
            source_path=src, mode=mode, item_id=item_id)
    except BaseException:
        _remove_quiet(dest_path)                      # 写库失败不留孤儿副本
        raise

    if mode == "move":
        try:
            os.remove(src)
        except OSError:
            pass                                      # 已归档成功，源删不掉不报错

    return {
        "target_id": record["target_id"],
        "log_id": record["log_id"],
        "kind": kind,
        "rel_path": rel_path,
        "original_name": original_name,
        "size": size,
        "sha256": sha,
        "mime": mime,
        "duplicate": duplicate,
    }


# ---------------------------------------------------------------
# 撤销
# ---------------------------------------------------------------

def _undo_result(batch_id):
    return {
        "batch_id": batch_id,
        "undone": 0,
        "already_undone": False,
        "targets_missing": 0,
        "files_removed": 0,
        "files_missing": 0,
        "files_untouched": 0,
        "items": [],
    }


def _undo_rows(rows, batch_id, delete_files):
    result = _undo_result(batch_id)
    for row in rows:
        target_removed = False
        if row["target_id"]:
            if row["kind"] == "bookmark_file":
                target_removed = db.delete_bookmark_file(row["target_id"]) is not None
            else:
                target_removed = db.delete_inventory_attachment(row["target_id"]) is not None
        if not target_removed:
            result["targets_missing"] += 1        # 目标已被删（如库存物品删除级联）

        file_removed = False
        if delete_files:
            if _in_archive(row["rel_path"]):
                file_removed = attachments.delete(row["rel_path"], db.ATTACHMENTS_DIR)
                if file_removed:
                    result["files_removed"] += 1
                else:
                    result["files_missing"] += 1   # 文件已不在：只移除记录
            else:
                result["files_untouched"] += 1     # 非归档目录的路径一律不删

        db.mark_archive_undone(row["id"])
        result["undone"] += 1
        result["items"].append({
            "log_id": row["id"],
            "kind": row["kind"],
            "target_id": row["target_id"],
            "rel_path": row["rel_path"],
            "original_name": row["original_name"],
            "target_removed": target_removed,
            "file_removed": file_removed,
        })
    return result


def undo_batch(batch_id, delete_files=True):
    """整批撤销一次拖入：删业务记录 + 归档副本，写 undone_at；源文件不动。"""
    batch = str(batch_id or "").strip()
    if not batch:
        raise ArchiveError("batch_id 不能为空")
    rows = db.list_archive_batch(batch, include_undone=True)
    if not rows:
        raise ArchiveError("记录已不存在")
    pending = [r for r in rows if not r["undone_at"]]
    if not pending:
        result = _undo_result(batch)
        result["already_undone"] = True
        return result
    return _undo_rows(pending, batch, delete_files)


def undo_archive(log_id, delete_files=True):
    """撤销单条归档记录（「归档记录」列表里的撤销）。"""
    row = db.get_archive_log(log_id)
    if not row:
        raise ArchiveError("记录已不存在")
    if row["undone_at"]:
        result = _undo_result(row["batch_id"])
        result["already_undone"] = True
        return result
    return _undo_rows([row], row["batch_id"], delete_files)


# ---------------------------------------------------------------
# 记录列表与保留期清理
# ---------------------------------------------------------------

def list_records(limit=50, offset=0, include_undone=False, kind=None,
                 batch_id=None):
    """归档记录（默认只看未撤销的）；target_exists=0 表示目标记录已删除。"""
    return db.list_archive_log(include_undone=include_undone, kind=kind,
                               batch_id=batch_id, limit=limit, offset=offset)


def _parse_when(value):
    """archive_log.created_at（YYYY-MM-DDTHH:MM:SS）→ datetime；解析不了返回 None。"""
    text = str(value or "").strip().replace("T", " ")
    for fmt, size in (("%Y-%m-%d %H:%M:%S", 19), ("%Y-%m-%d %H:%M", 16),
                      ("%Y-%m-%d", 10)):
        try:
            return datetime.strptime(text[:size], fmt)
        except ValueError:
            continue
    return None


def retention_days():
    """撤销保留天数（settings.archive_undo_days；≤0 表示不限制）。"""
    try:
        return int(settings.archive_undo_days())
    except (TypeError, ValueError):
        return 30


def within_retention(created_at, now=None, days=None):
    """该归档记录是否还在撤销保留期内（时间解析不了按「在期内」处理，不阻断撤销）。"""
    if days is None:
        days = retention_days()
    days = int(days or 0)
    if days <= 0:
        return True
    when = _parse_when(created_at)
    if when is None:
        return True
    return (now or datetime.now()) - when <= timedelta(days=days)



def purge_expired(days=None, keep=None):
    """按保留期清理归档日志（默认 settings 的 30 天 / 最近 50 条）。"""
    if days is None:
        days = settings.archive_undo_days()
    if keep is None:
        keep = settings.archive_undo_limit()
    return db.purge_archive_log(days=days, keep=keep)
