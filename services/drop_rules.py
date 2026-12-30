"""
services/drop_rules.py — 拖入文件的内置分类规则（纯逻辑，零 DB / 零 GUI）

需求 v1.3 §12.4「拖一下就归档」：
  - 文档 / PDF / 表格 / 演示 / 文本 / 压缩包 → 收藏夹·文件；
  - 图片 → 询问（库存物品 / 收藏夹）；
  - 快捷方式 / 可执行 / 脚本（.lnk/.exe/.bat/.cmd/.ps1/.msi…）→ 拒绝，提示压缩为 zip；
  - 文件夹 → 不支持，提示压缩为 zip；
  - 其它未知类型 → 询问；
  - 单文件 200MB、单次 1GB（上限由调用方按 settings 传入）。

为什么单独一层：宿主（panels/）**不能 import db / settings**，而拖入的即时反馈
（“松手归档”“不支持直接归档”）必须在宿主本地算出来；主程序收到 drop_received 后
再用同一份规则**重新校验**，宿主说了不算。规则纯函数化后可直接单测。

本模块不 import db / settings / flet / PySide6。
"""

from __future__ import annotations

import os

# 与 services/archive.py 共用同一份「拒绝直接归档」清单（archive 从这里取）
BLOCKED_EXTS = frozenset({".lnk", ".exe", ".bat", ".cmd", ".ps1", ".msi", ".com", ".scr"})

DOC_EXTS = frozenset({
    ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".txt", ".md",
    ".csv", ".rtf", ".odt", ".ods", ".odp", ".epub", ".mobi", ".tex",
})
ARCHIVE_EXTS = frozenset({".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz", ".tgz", ".iso"})
IMAGE_EXTS = frozenset({
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".heic", ".heif",
    ".tif", ".tiff", ".svg", ".ico",
})

CATEGORY_DOCUMENT = "document"
CATEGORY_ARCHIVE = "archive"
CATEGORY_IMAGE = "image"
CATEGORY_OTHER = "other"
CATEGORY_FOLDER = "folder"
CATEGORY_BLOCKED = "blocked"

TARGET_BOOKMARK = "bookmark_file"
TARGET_INVENTORY = "inventory_attachment"
TARGET_ASK = "ask"
TARGET_NONE = "none"

REASON_FOLDER = "文件夹不支持直接归档，请压缩为 zip 后再拖入"
REASON_BLOCKED = "不支持直接归档该类型，请压缩为 zip 后再拖入"
REASON_MISSING = "文件已不在，未归档"
REASON_EMPTY = "没有收到文件"


# ---------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------

def ext_of(path) -> str:
    return os.path.splitext(os.path.basename(str(path or "")))[1].lower()


def dedupe_paths(paths) -> list:
    """去掉空值 / 重复路径，保持拖入顺序（Qt 一次拖入同一文件可能给多条 URL）。"""
    if paths is None:
        return []
    if isinstance(paths, (str, bytes, os.PathLike)):
        paths = [paths]
    seen = set()
    out = []
    for item in paths:
        text = os.fspath(item) if isinstance(item, os.PathLike) else str(item or "")
        text = text.strip()
        if not text:
            continue
        key = os.path.normcase(os.path.abspath(text))
        if key in seen:
            continue
        seen.add(key)
        out.append(text)
    return out


def format_size(num) -> str:
    """人类可读体积：`820 B` / `46 KB` / `1.3 MB` / `1.0 GB`。"""
    try:
        value = float(num or 0)
    except (TypeError, ValueError):
        value = 0.0
    if value < 0:
        value = 0.0
    if value < 1024:
        return "%d B" % int(value)
    if value < 1024 * 1024:
        return "%s KB" % _trim(value / 1024.0)
    if value < 1024 * 1024 * 1024:
        return "%s MB" % _trim(value / (1024.0 * 1024.0))
    return "%s GB" % _trim(value / (1024.0 * 1024.0 * 1024.0))


def _trim(value) -> str:
    text = "%.1f" % value
    return text[:-2] if text.endswith(".0") else text


def category_of(path) -> str:
    ext = ext_of(path)
    if ext in BLOCKED_EXTS:
        return CATEGORY_BLOCKED
    if ext in IMAGE_EXTS:
        return CATEGORY_IMAGE
    if ext in DOC_EXTS:
        return CATEGORY_DOCUMENT
    if ext in ARCHIVE_EXTS:
        return CATEGORY_ARCHIVE
    return CATEGORY_OTHER


def target_of(category) -> str:
    """内置规则给出的目标：文档/压缩包直接收藏夹，图片与未知类型询问。"""
    if category in (CATEGORY_DOCUMENT, CATEGORY_ARCHIVE):
        return TARGET_BOOKMARK
    if category in (CATEGORY_IMAGE, CATEGORY_OTHER):
        return TARGET_ASK
    return TARGET_NONE


# ---------------------------------------------------------------
# 单个文件 / 整批
# ---------------------------------------------------------------

def classify(path, size=None, is_dir=None, max_file_bytes=None):
    """返回单个文件的规则判定（不抛异常）。

    size / is_dir 可注入，便于单测不碰文件系统；不传时读一次磁盘。
    """
    text = os.fspath(path) if isinstance(path, os.PathLike) else str(path or "")
    name = os.path.basename(text) or text
    info = {
        "path": text,
        "name": name,
        "ext": ext_of(name),
        "size": 0,
        "category": CATEGORY_OTHER,
        "target": TARGET_ASK,
        "blocked": False,
        "over_limit": False,
        "reason": "",
    }

    if is_dir is None:
        try:
            is_dir = os.path.isdir(text)
        except OSError:
            is_dir = False
    if is_dir:
        info.update(category=CATEGORY_FOLDER, target=TARGET_NONE,
                    blocked=True, reason=REASON_FOLDER)
        return info

    if size is None:
        try:
            size = os.path.getsize(text)
        except OSError:
            info.update(target=TARGET_NONE, blocked=True, reason=REASON_MISSING)
            return info
    try:
        info["size"] = max(0, int(size))
    except (TypeError, ValueError):
        info["size"] = 0

    category = category_of(name)
    info["category"] = category
    info["target"] = target_of(category)
    if category == CATEGORY_BLOCKED:
        info.update(target=TARGET_NONE, blocked=True, reason=REASON_BLOCKED)
        return info

    if max_file_bytes is not None and info["size"] > int(max_file_bytes):
        info.update(target=TARGET_NONE, blocked=True, over_limit=True,
                    reason="超过单文件上限 %d MB" % (int(max_file_bytes) // (1024 * 1024)))
    return info


def classify_many(paths, max_file_bytes=None, max_batch_bytes=None):
    """整批判定：逐文件给规则结论，并累计单次体积上限。

    返回：
      {"files": [...], "accepted": [...], "blocked": [...],
       "count", "accepted_count", "blocked_count", "bytes",
       "has_ask": bool, "summary": "3 个文件 · 1.3 MB"}
    """
    files = []
    used = 0
    for path in dedupe_paths(paths):
        info = classify(path, max_file_bytes=max_file_bytes)
        if not info["blocked"] and max_batch_bytes is not None:
            if used + info["size"] > int(max_batch_bytes):
                info.update(target=TARGET_NONE, blocked=True, over_limit=True,
                            reason="超过单次上限 %d MB"
                            % (int(max_batch_bytes) // (1024 * 1024)))
        if not info["blocked"]:
            used += info["size"]
        files.append(info)

    accepted = [f for f in files if not f["blocked"]]
    blocked = [f for f in files if f["blocked"]]
    return {
        "files": files,
        "accepted": accepted,
        "blocked": blocked,
        "count": len(files),
        "accepted_count": len(accepted),
        "blocked_count": len(blocked),
        "bytes": sum(f["size"] for f in accepted),
        "has_ask": any(f["target"] == TARGET_ASK for f in accepted),
        "summary": "%d 个文件 · %s" % (len(accepted), format_size(
            sum(f["size"] for f in accepted))),
    }
