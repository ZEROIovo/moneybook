"""
services/shelf_service.py — 主程序侧「拖一下就归档」业务（唯一写库方）

ADR-013 §3.3 硬约束：宿主不碰数据库、不 import settings。悬浮小窗（panels/file_shelf.py）
只负责“显示了什么、用户选了什么”，真正落地在这里：
  1. build_host_config()：把归档设置、库存物品清单、小窗位置打包给宿主（shelf_config）；
  2. validate_drop()：收到 `drop_received` 后**重新校验**（宿主说了不算）——
     总开关、目标类型、库存物品是否存在、逐文件规则与体积上限；
  3. handle_drop()：调用 `services/archive.archive_files()` 复制校验 + 同事务写库，
     返回宿主可直接展示的回执（`archive_result`）与 batch_id（供整批撤销）。

宿主不 import 本模块；这里 import db / settings 是安全的。
"""

from __future__ import annotations

import db
import settings
from services import archive, drop_rules

KIND_LABELS = {
    "bookmark_file": "收藏夹 · 文件",
    "inventory_attachment": "库存附件",
}
DEFAULT_KIND = "bookmark_file"


def kind_label(kind) -> str:
    return KIND_LABELS.get(str(kind or ""), "收藏夹 · 文件")


def _limits():
    return (settings.archive_max_file_mb() * 1024 * 1024,
            settings.archive_max_batch_mb() * 1024 * 1024)


def build_host_config(rect=None, theme="dark", inventory_limit=100) -> dict:
    """下发给宿主的小窗配置；宿主不读库、不读 settings。"""
    items = []
    try:
        for row in db.list_inventory()[:max(0, int(inventory_limit))]:
            items.append({"id": int(row["id"]), "name": str(row.get("name") or "未命名")})
    except Exception:                       # 库存读取失败不能挡住小窗本身
        items = []
    return {
        "rect": {"x": int(rect["x"]), "y": int(rect["y"])} if rect else None,
        "theme": str(theme or "dark"),
        "archive": {
            "enabled": settings.archive_enabled(),
            "ask_before": settings.archive_ask_before(),
            "mode": settings.archive_mode(),
            "max_file_mb": settings.archive_max_file_mb(),
            "max_batch_mb": settings.archive_max_batch_mb(),
            "duplicate_check": settings.archive_duplicate_check(),
        },
        "inventory_items": items,
    }


def _fail(error):
    return {
        "ok": False,
        "error": str(error or "没归档成功"),
        "paths": [],
        "kind": DEFAULT_KIND,
        "item_id": None,
        "skipped": [],
    }


def validate_drop(message) -> dict:
    """校验宿主上报的拖入请求；不抛异常，失败返回 {ok: False, error}。"""
    message = message if isinstance(message, dict) else {}
    if not settings.archive_enabled():
        return _fail("拖入归档已关闭：设置 → 拖入归档")

    paths = drop_rules.dedupe_paths(message.get("paths"))
    if not paths:
        return _fail(drop_rules.REASON_EMPTY)

    kind = str(message.get("kind") or DEFAULT_KIND)
    if kind not in db.ARCHIVE_KINDS:
        return _fail("不支持的归档目标：%s" % kind)

    item_id = None
    if kind == "inventory_attachment":
        try:
            item_id = int(message.get("item_id"))
        except (TypeError, ValueError):
            return _fail("库存附件必须指定物品")
        if not db.get_inventory_item(item_id):
            return _fail("库存物品不存在，无法归档")

    max_file, max_batch = _limits()
    checked = drop_rules.classify_many(paths, max_file, max_batch)
    accepted = checked["accepted"]
    if not accepted:
        reason = (checked["blocked"][0]["reason"] if checked["blocked"]
                  else drop_rules.REASON_EMPTY)
        return _fail(reason)

    return {
        "ok": True,
        "error": "",
        "paths": [f["path"] for f in accepted],
        "kind": kind,
        "item_id": item_id,
        "skipped": checked["blocked"],
        "bytes": checked["bytes"],
    }


def describe(kind, archived, skipped, failed) -> str:
    """结果文案（设计稿 §5.3 口径，宿主与主程序共用一个说法）。"""
    if archived and not skipped and not failed:
        return "已归档 %d 个文件 · %s" % (archived, kind_label(kind))
    parts = ["已归档 %d 个" % archived]
    if skipped:
        parts.append("%d 个被跳过" % skipped)
    if failed:
        parts.append("%d 个失败" % failed)
    return " · ".join(parts)


def handle_drop(message) -> dict:
    """落库入口：返回给宿主的 `archive_result` 载荷（不含 request_id）。"""
    checked = validate_drop(message)
    if not checked["ok"]:
        reply = _fail(checked["error"])
        reply.update(batch_id=None, archived=0, skipped=0, failed=0,
                     message=checked["error"])
        return reply

    try:
        result = archive.archive_files(
            checked["paths"], checked["kind"], item_id=checked["item_id"],
            batch_id=archive.new_batch_id())
    except archive.ArchiveError as exc:
        reply = _fail(str(exc))
        reply.update(batch_id=None, archived=0, skipped=0, failed=0, message=str(exc))
        return reply
    except Exception as exc:                # 磁盘满 / 权限 / 库异常：源文件不动
        error = "归档失败：%s" % (exc or exc.__class__.__name__)
        reply = _fail(error)
        reply.update(batch_id=None, archived=0, skipped=len(checked["paths"]),
                     failed=len(checked["paths"]), message=error)
        return reply

    archived = len(result["items"])
    skipped = len(result["skipped"])
    failed = len(result["failed"])
    detail = result["failed"] or result["skipped"]
    error = detail[0]["reason"] if detail else ""
    return {
        "ok": bool(archived),
        "error": "" if archived else (error or "没归档成功"),
        "batch_id": result["batch_id"],
        "kind": checked["kind"],
        "archived": archived,
        "skipped": skipped,
        "failed": failed,
        "bytes": result["bytes"],
        "duplicate": sum(1 for item in result["items"] if item.get("duplicate")),
        "items": [{"log_id": i["log_id"], "target_id": i["target_id"],
                   "name": i["original_name"], "size": i["size"]}
                  for i in result["items"]],
        "message": describe(checked["kind"], archived, skipped, failed),
    }
