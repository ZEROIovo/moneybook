"""
ui/archive_view.py — 归档记录视图与撤销入口（需求 v1.3 §12.4 / M3 交接 §4.1）

职责：
  1. record_view() / group_records()：把 archive_log 行转成可直接渲染的文案
     （文件名、类型、大小、时间、已撤销 / 超期状态），纯逻辑，可单测；
  2. undo_now()：按撤销保留期校验后再撤销单条 / 整批（archive.undo_archive /
     undo_batch），返回可直接 toast 的文案；
  3. open_archive_dialog()：设置页「归档记录」打开的对话框——单条撤销、
     按批次撤销、显示已撤销状态、切换「显示已撤销」；打开时顺带按保留期清理日志行。

约定：
  - 导航已有 6 项（900px 最小宽再塞第 7 个 Tab 会挤），归档记录做成设置页入口 +
    对话框，不新开导航项；页面 build(page) 契约不变；
  - 撤销只删业务记录与 attachments/archive/ 下的副本，源文件从不碰（同 archive.py）；
  - 保留期取 settings.archive_undo_days()，超期记录仍留在列表里但不可撤销；
  - 不 import PySide6；只依赖 flet 控件与 db / archive / settings。
"""

from __future__ import annotations

import flet as ft

import db
import settings
from services import archive
from ui import components

KIND_TEXT = {
    "bookmark_file": "收藏夹 · 文件",
    "inventory_attachment": "库存附件",
}
STATE_TEXT = {
    "active": "可撤销",
    "undone": "已撤销",
    "expired": "超过保留期",
    "target_missing": "目标已删除",
}

# 打开中的记录视图：page -> refresh()，仅供「小窗 toast 撤销」后同步刷新用
_OPEN_VIEWS = {}


# ---------------------------------------------------------------
# 纯逻辑：记录 → 文案
# ---------------------------------------------------------------

def size_text(size) -> str:
    try:
        value = int(size or 0)
    except (TypeError, ValueError):
        return ""
    if value < 1024:
        return "%d B" % value
    if value < 1024 * 1024:
        return "%.0f KB" % (value / 1024.0)
    if value < 1024 * 1024 * 1024:
        return "%.1f MB" % (value / (1024.0 * 1024))
    return "%.2f GB" % (value / (1024.0 ** 3))


def when_text(created_at, with_year=False) -> str:
    """'2026-12-30T10:20:33' → '12-30 10:20'（with_year=True 保留年份）。"""
    text = str(created_at or "").strip()
    day, _, rest = text.partition("T")
    if not rest:
        day, _, rest = text.partition(" ")
    hhmm = rest[:5]
    if with_year:
        return ("%s %s" % (day, hhmm)).strip()
    short = day[5:] if len(day) >= 10 else day
    return ("%s %s" % (short, hhmm)).strip()


def record_view(row, now=None, days=None) -> dict:
    """单条归档记录 → 渲染用文案（state: active / undone / expired / target_missing）。"""
    row = dict(row or {})
    undone = bool(row.get("undone_at"))
    target_exists = row.get("target_exists")
    created = row.get("created_at")
    if undone:
        state = "undone"
    elif target_exists in (0, False):
        state = "target_missing"          # 业务记录已被删（如库存物品级联）
    elif not archive.within_retention(created, now=now, days=days):
        state = "expired"
    else:
        state = "active"
    return {
        "log_id": row.get("id"),
        "batch_id": row.get("batch_id") or "",
        "kind": row.get("kind"),
        "kind_text": KIND_TEXT.get(row.get("kind"), "归档文件"),
        "name": row.get("original_name") or "未命名文件",
        "size": int(row.get("size") or 0),
        "size_text": size_text(row.get("size")),
        "when": when_text(created),
        "when_full": when_text(created, with_year=True),
        "undone": undone,
        "state": state,
        "state_text": STATE_TEXT[state],
        "can_undo": state in ("active", "target_missing"),
    }


def group_records(rows, now=None, days=None) -> list:
    """按 batch_id 分组（保持传入顺序），供「撤销整批」与分组展示。"""
    groups, order = {}, []
    for row in rows or []:
        item = record_view(row, now=now, days=days)
        key = item["batch_id"] or ("log-%s" % item["log_id"])
        group = groups.get(key)
        if group is None:
            group = {"batch_id": item["batch_id"], "when": item["when"],
                     "records": [], "kinds": []}
            groups[key] = group
            order.append(key)
        group["records"].append(item)
        if item["kind_text"] not in group["kinds"]:
            group["kinds"].append(item["kind_text"])

    out = []
    for key in order:
        group = groups[key]
        active = [r for r in group["records"] if r["can_undo"]]
        undone = [r for r in group["records"] if r["undone"]]
        out.append({
            "batch_id": group["batch_id"],
            "when": group["when"],
            "kind_text": " / ".join(group["kinds"]),
            "records": group["records"],
            "count": len(group["records"]),
            "active": len(active),
            "undone": len(undone),
            "can_batch": bool(group["batch_id"]) and bool(active) and len(group["records"]) > 1,
            "summary": "%s · %d 个文件 · %s" % (
                " / ".join(group["kinds"]), len(group["records"]), group["when"]),
        })
    return out


# ---------------------------------------------------------------
# 撤销：保留期校验 + 服务调用
# ---------------------------------------------------------------

def _undo_message(result, single) -> str:
    count = int(result.get("undone") or 0)
    missing = int(result.get("targets_missing") or 0)
    text = "已撤销 %d 个归档文件" % count if not single else "已撤销这条归档"
    if missing:
        text += "（其中 %d 条目标已不存在）" % missing
    return text


def undo_now(log_id=None, batch_id=None, delete_files=True, now=None) -> dict:
    """按撤销保留期校验后撤销单条 / 整批。

    返回 {ok, message, error, already, result}；不抛异常（文案可直接 toast）。
    """
    if not batch_id and log_id in (None, ""):
        return {"ok": False, "error": "没有指定要撤销的记录"}
    try:
        rows = (db.list_archive_batch(batch_id, include_undone=True) if batch_id
                else [db.get_archive_log(log_id)])
    except Exception as exc:
        return {"ok": False, "error": "读取归档记录失败：%s" % exc}
    rows = [r for r in rows if r]
    if not rows:
        return {"ok": False, "error": "归档记录已不存在"}

    pending = [r for r in rows if not r["undone_at"]]
    if not pending:
        return {"ok": True, "already": True, "result": None,
                "message": "这批归档已经撤销过了"}

    days = archive.retention_days()
    if any(not archive.within_retention(r["created_at"], now=now, days=days)
           for r in pending):
        return {"ok": False, "expired": True,
                "error": "已超过撤销保留期（%d 天），记录仍保留，文件未改动" % days}

    try:
        result = (archive.undo_batch(batch_id) if batch_id
                  else archive.undo_archive(log_id, delete_files=delete_files))
    except archive.ArchiveError as exc:
        return {"ok": False, "error": str(exc)}
    except Exception as exc:                # 磁盘 / 库异常：源文件不动
        return {"ok": False, "error": "撤销失败：%s" % (exc or exc.__class__.__name__)}

    if result.get("already_undone"):
        return {"ok": True, "already": True, "result": result,
                "message": "这批归档已经撤销过了"}
    return {"ok": True, "result": result,
            "message": _undo_message(result, single=not batch_id)}


# ---------------------------------------------------------------
# 对话框
# ---------------------------------------------------------------

def refresh_views():
    """刷新所有打开中的归档记录视图（小窗 toast 撤销后同步）。"""
    for refresh in list(_OPEN_VIEWS.values()):
        try:
            refresh()
        except Exception:
            pass


def _toggle_row(skin, on_change):
    switch = ft.Switch(value=False, active_color=skin.accent, on_change=on_change)
    return ft.Row([ft.Text("显示已撤销", size=11, color=skin.text3), switch],
                  spacing=6, tight=True), switch


def open_archive_dialog(page, skin, on_changed=None, limit=100):
    """打开「归档记录」对话框；返回对话框对象（便于测试）。

    on_changed: 撤销成功后的回调（设置页/收藏夹等自行刷新统计）。
    """
    limit = max(1, int(limit))
    list_col = ft.Column(spacing=12)
    hint = ft.Text("", size=11, color=skin.text3)

    try:
        archive.purge_expired()             # 保留期先到者为准：超期只清日志行
    except Exception:
        pass

    def rows(include_undone):
        return archive.list_records(limit=limit, include_undone=include_undone)

    def do_undo(log_id=None, batch_id=None):
        outcome = undo_now(log_id=log_id, batch_id=batch_id)
        if outcome.get("ok"):
            components.toast(page, outcome.get("message") or "已撤销")
            if on_changed:
                try:
                    on_changed()
                except Exception:
                    pass
            refresh_views()
        else:
            components.toast(page, outcome.get("error") or "撤销失败", kind="error")
        refresh()

    def record_row(item):
        color = skin.text if item["state"] == "active" else skin.text3
        controls = [
            ft.Column([
                ft.Text(item["name"], size=13, color=color, max_lines=1,
                        overflow=ft.TextOverflow.ELLIPSIS, width=330),
                ft.Text("%s · %s" % (item["kind_text"], item["size_text"]),
                        size=11, color=skin.text3),
            ], spacing=1, expand=True, tight=True),
            ft.Text(item["state_text"], size=11, color=color),
        ]
        if item["can_undo"]:
            controls.append(ft.TextButton(
                "撤销", on_click=lambda e, i=item["log_id"]: do_undo(log_id=i),
                style=ft.ButtonStyle(color=skin.accent)))
        return ft.Row(controls, spacing=10,
                      vertical_alignment=ft.CrossAxisAlignment.CENTER)

    def group_block(group):
        head = [ft.Text(group["summary"], size=12, color=skin.text2),
                ft.Container(expand=True)]
        if group["can_batch"] and group["active"]:
            head.append(ft.TextButton(
                "撤销整批",
                on_click=lambda e, b=group["batch_id"]: do_undo(batch_id=b),
                style=ft.ButtonStyle(color=skin.danger)))
        return ft.Container(
            bgcolor=skin.input_bg, border_radius=skin.radius_row,
            padding=ft.padding.symmetric(horizontal=12, vertical=10),
            content=ft.Column([
                ft.Row(head, spacing=8,
                       vertical_alignment=ft.CrossAxisAlignment.CENTER),
                ft.Column([record_row(r) for r in group["records"]], spacing=4),
            ], spacing=6, tight=True))

    def on_toggle(e):
        refresh()

    toggle_row, toggle_switch = _toggle_row(skin, on_toggle)

    def refresh():
        groups = group_records(rows(bool(toggle_switch.value)))
        if groups:
            list_col.controls = [group_block(g) for g in groups]
        else:
            list_col.controls = [ft.Text(
                "还没有归档记录。拖文件到悬浮小窗即可归档，撤销入口也会出现在这里。",
                size=12, color=skin.text3)]
        hint.value = ("撤销保留期 %d 天 · 最多显示 %d 条；超期只清理记录，不删文件"
                      % (archive.retention_days(), limit))
        try:
            page.update()
        except Exception:
            pass

    def close(e=None):
        _OPEN_VIEWS.pop(page, None)
        dlg.open = False
        try:
            page.update()
        except Exception:
            pass

    dlg = ft.AlertDialog(
        modal=True, bgcolor=skin.dialog,
        shape=ft.RoundedRectangleBorder(radius=20),
        title=ft.Row([
            ft.Text("归档记录", size=16, weight=ft.FontWeight.W_600, color=skin.text),
            ft.Container(expand=True),
            toggle_row,
        ], spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER),
        content=ft.Container(
            width=580, height=380,
            content=ft.Column([list_col, hint], spacing=10,
                              scroll=ft.ScrollMode.AUTO, expand=True)),
        actions=[ft.TextButton("关闭", on_click=close)],
    )

    _OPEN_VIEWS[page] = refresh
    refresh()
    try:
        page.open(dlg)
    except Exception:
        pass
    return dlg
