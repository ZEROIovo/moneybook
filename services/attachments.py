"""
services/attachments.py — 凭证图片文件管理（只碰文件，不碰数据库）

约定（架构文档 M2 / ADR-002）：
  - 图片复制到数据目录 `attachments/` 下按 `YYYY/MM/` 分层的子目录；
  - 数据库 `ledger.attachment` 只存**相对路径**（POSIX 分隔符，如 `2026/12/xxx.png`）；
  - 旧版本目录 `moneybook_attachments/` 在 `init_db()` 时整体迁入新目录（幂等），
    两份目录同时存在时读取会回落到旧目录，避免历史图片打不开；
  - 删除记录时是否删文件由调用方决定（安全侧默认保留）。

本模块不 import db（避免循环依赖），需要默认根目录时在函数内延迟导入。
"""

import os
import shutil
import uuid
from datetime import datetime

# 允许的凭证图片后缀（小写比较）
ALLOWED_EXTS = frozenset({".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp"})

# 单张图片体积上限 20 MB（学生随手拍/截图足够，防止误选大文件撑爆数据目录）
MAX_BYTES = 20 * 1024 * 1024

# M1 及更早版本使用的附件目录名
LEGACY_DIR_NAME = "moneybook_attachments"


class AttachmentError(ValueError):
    """凭证图片不可用：源文件缺失、后缀不支持或体积超限。"""


def _default_root():
    import db                                      # 延迟导入，避免 db ↔ services 循环
    return db.ATTACHMENTS_DIR


def _dirs(root=None):
    """返回 (新目录, 旧目录)；旧目录与新目录相同时不重复返回。"""
    root = os.path.abspath(root or _default_root())
    legacy = os.path.join(os.path.dirname(root), LEGACY_DIR_NAME)
    if os.path.abspath(legacy) == root:
        return (root,)
    return (root, legacy)


def normalize_rel(rel):
    """把库内相对路径归一化为 POSIX 形式；非法（绝对路径/上跳）返回 None。"""
    if rel is None:
        return None
    s = str(rel).replace("\\", "/").strip()
    if not s:
        return None
    if s.startswith("/") or (len(s) > 1 and s[1] == ":"):
        return None                                 # 绝对路径一律拒绝
    parts = [p for p in s.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        return None
    return "/".join(parts)


def save(src_path, root=None, when=None):
    """把 src_path 复制进 attachments/YYYY/MM/ 并返回相对路径。

    重名不覆盖（文件名含随机串）；原文件保留（复制语义）。
    """
    if not src_path or not os.path.isfile(src_path):
        raise AttachmentError("图片不存在：%s" % src_path)
    ext = os.path.splitext(src_path)[1].lower()
    if ext not in ALLOWED_EXTS:
        raise AttachmentError("不支持的图片格式：%s" % (ext or "无后缀"))
    try:
        size = os.path.getsize(src_path)
    except OSError as exc:
        raise AttachmentError("无法读取图片：%s" % exc)
    if size > MAX_BYTES:
        raise AttachmentError("图片超过 %d MB 上限" % (MAX_BYTES // (1024 * 1024)))

    when = when or datetime.now()
    subdir = when.strftime("%Y/%m")
    name = "%s-%s%s" % (when.strftime("%Y%m%d-%H%M%S"), uuid.uuid4().hex[:8], ext)
    base = _dirs(root)[0]
    dest_dir = os.path.join(base, *subdir.split("/"))
    os.makedirs(dest_dir, exist_ok=True)
    shutil.copyfile(src_path, os.path.join(dest_dir, name))
    return "%s/%s" % (subdir, name)


def resolve(rel, root=None):
    """相对路径 → 存在的绝对路径；非法或文件不存在返回 None（先新目录后旧目录）。"""
    rel = normalize_rel(rel)
    if rel is None:
        return None
    for base in _dirs(root):
        path = os.path.join(base, *rel.split("/"))
        if os.path.isfile(path):
            return path
    return None


def exists(rel, root=None):
    return resolve(rel, root) is not None


def delete(rel, root=None):
    """删除相对路径对应的文件（新旧目录都尝试）。返回是否删掉了至少一个文件。"""
    rel = normalize_rel(rel)
    if rel is None:
        return False
    removed = False
    for base in _dirs(root):
        path = os.path.join(base, *rel.split("/"))
        if os.path.isfile(path):
            try:
                os.remove(path)
            except OSError:
                continue
            removed = True
    return removed


def adopt_legacy(root=None):
    """把旧的 moneybook_attachments/ 整体迁到 attachments/。

    仅当新目录不存在时 rename（同卷原子、保留全部文件）；两份都在时不动，
    由 resolve() 的旧目录回退兜底。返回是否发生了迁移。
    """
    dirs = _dirs(root)
    if len(dirs) == 1:
        return False
    base, legacy = dirs
    if not os.path.isdir(legacy) or os.path.isdir(base):
        return False
    os.makedirs(os.path.dirname(base) or ".", exist_ok=True)
    try:
        os.replace(legacy, base)
    except OSError:
        return False                                # 跨盘/占用：保底走 resolve 回退
    return True
