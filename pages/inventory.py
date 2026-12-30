"""
pages/inventory.py — 库存模块（三合一）

  - 囤货：数量、单位、低库存阈值 → 快没了的提醒
  - 物品清单：名称、位置、备注 → "我有什么东西"
  - 借还记录：借给谁、借出日期、是否已还
  - 附件（v5 `inventory_attachment`）：每个物品一行附件按钮，弹窗里可添加 / 打开 /
    移除；添加走 services/archive，归档后的 toast 带「撤销」
"""

from __future__ import annotations

import asyncio

import flet as ft

import db
from services import archive
from ui import archive_view, components
from ui import skin as skin_mod

_PAGE_CTX = {}


def on_show(page):
    ctx = _PAGE_CTX.get(page)
    if ctx:
        ctx["refresh"]()


def build(page: ft.Page):
    skin = skin_mod.current()
    try:
        page._mb_skin = skin
    except Exception:
        pass

    # ---------- 字段 ----------
    name_f = ft.TextField(label="名称", width=150)
    qty_f = ft.TextField(label="数量", width=90, keyboard_type=ft.KeyboardType.NUMBER, value="0")
    unit_f = ft.TextField(label="单位", width=80, hint_text="瓶/包/个")
    loc_f = ft.TextField(label="位置", width=140, hint_text="抽屉/书包")
    low_f = ft.TextField(label="低库存阈值", width=110, keyboard_type=ft.KeyboardType.NUMBER, value="1")
    note_f = ft.TextField(label="备注", expand=True)

    list_col = ft.Column(spacing=6)
    warn_text = ft.Text("", size=13, color=ft.colors.ORANGE)

    picker = ft.FilePicker(on_result=lambda e: _files_picked(e))
    page.overlay.append(picker)
    pending = {"item_id": None, "refresh": None}

    def refresh():
        low = db.low_stock_items()
        warn_text.value = f"⚠ 低库存提醒：{len(low)} 项" if low else ""
        list_col.controls.clear()
        for it in db.list_inventory():
            is_low = it["quantity"] <= (it["low_stock"] or 0)
            try:
                attachments = db.count_inventory_attachments(it["id"])
            except Exception:
                attachments = 0
            list_col.controls.append(
                ft.Container(
                    padding=10, border_radius=8, bgcolor=ft.colors.SURFACE_VARIANT,
                    content=ft.Row(
                        [
                            ft.Text(it["name"], width=150,
                                    weight=ft.FontWeight.BOLD),
                            ft.Text(f"{it['quantity']}{it['unit'] or ''}", width=90,
                                    color=ft.colors.RED if is_low else None),
                            ft.Text(it["location"] or "", width=110, size=12),
                            ft.Text(it["note"] or "", expand=True, size=12,
                                    color=ft.colors.ON_SURFACE_VARIANT),
                            ft.IconButton(ft.icons.ADD, icon_size=18,
                                          tooltip="+1",
                                          on_click=lambda e, i=it["id"]: _delta(i, 1)),
                            ft.IconButton(ft.icons.REMOVE, icon_size=18,
                                          tooltip="-1",
                                          on_click=lambda e, i=it["id"]: _delta(i, -1)),
                            ft.IconButton(
                                ft.icons.ATTACH_FILE, icon_size=18,
                                tooltip="附件（%d）" % attachments,
                                icon_color=(skin.accent if attachments
                                            else ft.colors.ON_SURFACE_VARIANT),
                                on_click=lambda e, item=dict(it): open_attachments(item)),
                            ft.IconButton(ft.icons.DELETE_OUTLINE, icon_size=18,
                                          on_click=lambda e, i=it["id"]: _del(i)),
                        ]
                    ),
                )
            )
        page.update()

    def _delta(i, d):
        db.change_inventory(i, d)
        refresh()

    def _del(i):
        db.delete_inventory(i)
        refresh()

    def add(e):
        if not name_f.value:
            return
        try:
            q = int(float(qty_f.value or 0))
            low = int(float(low_f.value or 0))
        except ValueError:
            return
        db.add_inventory(name_f.value, q, unit_f.value, loc_f.value, low, note_f.value)
        name_f.value = ""
        qty_f.value = "0"
        note_f.value = ""
        refresh()

    # ---------- 附件（v5 inventory_attachment）----------
    def _attachment_row(row, on_remove):
        path = db.attachment_path(row["rel_path"])
        meta = " · ".join(x for x in (archive_view.size_text(row["size"]),
                                      archive_view.when_text(row["created_at"])) if x)
        return ft.Container(
            padding=ft.padding.symmetric(horizontal=10, vertical=8),
            border_radius=skin.radius_row, bgcolor=skin.input_bg,
            content=ft.Row([
                ft.Icon(ft.icons.DESCRIPTION_OUTLINED, size=18, color=skin.text3),
                ft.Column([
                    ft.Text(row["original_name"], size=13, color=skin.text,
                            max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
                    ft.Text(meta, size=11, color=skin.text3),
                ], spacing=1, expand=True, tight=True),
                ft.IconButton(ft.icons.OPEN_IN_NEW, icon_size=18,
                              icon_color=skin.text2,
                              tooltip="打开附件" if path else "文件已丢失",
                              disabled=not path,
                              on_click=lambda e, p=path: components.open_path(p)),
                ft.IconButton(ft.icons.DELETE_OUTLINE, icon_size=18,
                              icon_color=skin.text2,
                              tooltip="移除附件记录（磁盘文件保留）",
                              on_click=lambda e, i=row["id"]: on_remove(i)),
            ], spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER))

    def open_attachments(item):
        item_id = item["id"]
        list_col = ft.Column(spacing=6)

        def remove_attachment(attachment_id):
            db.delete_inventory_attachment(attachment_id)
            refresh_list()

        def refresh_list(update=True):
            rows = db.list_inventory_attachments(item_id)
            list_col.controls.clear()
            if not rows:
                list_col.controls.append(ft.Text("这个物品还没有附件。", size=12,
                                                 color=skin.text3))
            for row in rows:
                list_col.controls.append(_attachment_row(row, remove_attachment))
            if update:
                page.update()

        def add_file(e=None):
            pending["item_id"] = item_id
            pending["refresh"] = refresh_list
            picker.pick_files(dialog_title="给「%s」添加附件" % item["name"],
                              allow_multiple=True)

        def close(e=None):
            dlg.open = False
            page.update()

        dlg = ft.AlertDialog(
            modal=True, bgcolor=skin.dialog,
            shape=ft.RoundedRectangleBorder(radius=20),
            title=ft.Text("附件 · %s" % item["name"], size=16,
                          weight=ft.FontWeight.W_600, color=skin.text),
            content=ft.Container(
                width=520, height=320,
                content=ft.Column([list_col], spacing=8,
                                  scroll=ft.ScrollMode.AUTO, expand=True)),
            actions=[
                ft.TextButton("添加附件", icon=ft.icons.ADD,
                              style=ft.ButtonStyle(color=skin.accent),
                              on_click=add_file),
                ft.TextButton("关闭", on_click=close),
            ],
        )
        refresh_list(update=False)
        page.open(dlg)
        return dlg

    def _undo(batch_id):
        outcome = archive_view.undo_now(batch_id=batch_id)
        if outcome.get("ok"):
            components.toast(page, outcome.get("message") or "已撤销")
        else:
            components.toast(page, outcome.get("error") or "撤销失败", kind="error")
        refresh()
        if pending["refresh"]:
            pending["refresh"]()

    def _files_picked(e):
        files = getattr(e, "files", None) or []
        paths = [f.path for f in files if getattr(f, "path", None)]
        item_id = pending["item_id"]
        if not paths or item_id is None:
            return

        async def run():
            try:
                result = await asyncio.to_thread(
                    archive.archive_files, paths, "inventory_attachment",
                    item_id=item_id)
            except Exception as exc:
                components.toast(page, "附件没存上：%s" % exc, kind="error")
                return
            archived = len(result["items"])
            if not archived:
                detail = (result["skipped"] or result["failed"] or [{}])[0]
                components.toast(page, detail.get("reason") or "没存上附件",
                                 kind="error")
                return
            refresh()
            if pending["refresh"]:
                pending["refresh"]()
            components.toast(page, "已归档 %d 个附件" % archived, action_label="撤销",
                             on_action=lambda: _undo(result["batch_id"]))

        page.run_task(run)

    refresh()

    root = ft.Column(
        [
            ft.Text("库存", size=24, weight=ft.FontWeight.BOLD),
            warn_text,
            ft.Divider(),
            ft.Row([name_f, qty_f, unit_f, loc_f, low_f]),
            ft.Row([note_f, ft.ElevatedButton("添加物品", on_click=add)]),
            ft.Text("物品行末尾的回形针按钮管理附件（说明书、保修卡等），"
                    "删物品会连带删附件记录，磁盘文件保留。",
                    size=11, color=skin.text3),
            ft.Divider(),
            list_col,
        ],
        spacing=10,
        scroll=ft.ScrollMode.AUTO,
        expand=True,
    )
    _PAGE_CTX[page] = {"refresh": refresh}
    return root
