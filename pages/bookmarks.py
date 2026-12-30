"""
pages/bookmarks.py — 收藏夹模块

  - 书签：新增 / 删除 / 搜索，点击用系统浏览器打开（原有行为不变）
  - 文件：v5 `bookmark_file` 表的列表（小窗拖入归档或本页「添加文件」进来的文件），
    显示原名/标题、大小、时间，可打开、从收藏夹移除；归档后的 toast 带「撤销」
  - on_show：切回本页时刷新书签与文件两块（小窗归档后主程序会调用）

约定：build(page) 契约不变；删除文件记录默认不删磁盘副本（与 db 默认一致，安全侧）。
"""

from __future__ import annotations

import asyncio
import webbrowser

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

    # ---------- 书签 ----------
    title_f = ft.TextField(label="标题", width=180)
    url_f = ft.TextField(label="网址 URL", expand=True)
    desc_f = ft.TextField(label="描述", expand=True)
    tags_f = ft.TextField(label="标签", width=140, hint_text="逗号分隔")
    search_f = ft.TextField(label="搜索", width=200)
    list_col = ft.Column(spacing=6)

    def refresh():
        kw = search_f.value or None
        list_col.controls.clear()
        for b in db.list_bookmarks(keyword=kw):
            list_col.controls.append(
                ft.Container(
                    padding=10, border_radius=8, bgcolor=ft.colors.SURFACE_VARIANT,
                    content=ft.Row(
                        [
                            ft.Text(b["title"] or "(无标题)", width=180,
                                    weight=ft.FontWeight.BOLD),
                            ft.Text(b["url"] or "", expand=True, size=12,
                                    color=ft.colors.ON_SURFACE_VARIANT),
                            ft.IconButton(ft.icons.OPEN_IN_NEW, icon_size=18,
                                          tooltip="打开",
                                          on_click=lambda e, u=b["url"]: _open(u)),
                            ft.IconButton(ft.icons.DELETE_OUTLINE, icon_size=18,
                                          on_click=lambda e, i=b["id"]: _del(i)),
                        ]
                    ),
                )
            )
        refresh_files(update=False)
        page.update()

    def _open(u):
        if u:
            try:
                webbrowser.open(u)
            except Exception:
                pass

    def _del(i):
        db.delete_bookmark(i)
        refresh()

    def add(e):
        if not url_f.value:
            return
        db.add_bookmark(title_f.value, url_f.value, desc_f.value, None, tags_f.value)
        title_f.value = ""
        url_f.value = ""
        desc_f.value = ""
        refresh()

    # ---------- 文件（v5 bookmark_file）----------
    files_search = ft.TextField(label="搜索文件", width=220)
    files_col = ft.Column(spacing=6)
    files_picker = ft.FilePicker(on_result=lambda e: _files_picked(e))
    page.overlay.append(files_picker)

    def _file_row(row):
        path = db.attachment_path(row["rel_path"])
        meta = " · ".join(x for x in (archive_view.size_text(row["size"]),
                                      archive_view.when_text(row["created_at"])) if x)
        return ft.Container(
            padding=ft.padding.symmetric(horizontal=10, vertical=8),
            border_radius=skin.radius_row, bgcolor=skin.input_bg,
            content=ft.Row([
                ft.Icon(ft.icons.INSERT_DRIVE_FILE_OUTLINED, size=18,
                        color=skin.text3),
                ft.Column([
                    ft.Text(row["title"] or row["original_name"], size=13,
                            color=skin.text, max_lines=1,
                            overflow=ft.TextOverflow.ELLIPSIS),
                    ft.Text(meta, size=11, color=skin.text3),
                ], spacing=1, expand=True, tight=True),
                ft.IconButton(ft.icons.OPEN_IN_NEW, icon_size=18,
                              icon_color=skin.text2,
                              tooltip="打开文件" if path else "文件已丢失",
                              disabled=not path,
                              on_click=lambda e, p=path: components.open_path(p)),
                ft.IconButton(ft.icons.DELETE_OUTLINE, icon_size=18,
                              icon_color=skin.text2,
                              tooltip="从收藏夹移除（磁盘文件保留）",
                              on_click=lambda e, i=row["id"]: _del_file(i)),
            ], spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER))

    def refresh_files(update=True):
        try:
            rows = db.list_bookmark_files(keyword=files_search.value or None)
        except Exception:
            rows = []
        files_col.controls.clear()
        if not rows:
            files_col.controls.append(ft.Text(
                "收藏夹里还没有文件。把文件拖到悬浮小窗，或点右侧「添加文件」。",
                size=12, color=skin.text3))
        for row in rows:
            files_col.controls.append(_file_row(row))
        if update:
            page.update()

    def _del_file(file_id):
        db.delete_bookmark_file(file_id)
        refresh_files()

    def _undo(batch_id):
        outcome = archive_view.undo_now(batch_id=batch_id)
        if outcome.get("ok"):
            components.toast(page, outcome.get("message") or "已撤销")
            refresh_files()
        else:
            components.toast(page, outcome.get("error") or "撤销失败", kind="error")

    def add_files(e=None):
        files_picker.pick_files(dialog_title="选择要收藏的文件", allow_multiple=True)

    def _files_picked(e):
        files = getattr(e, "files", None) or []
        paths = [f.path for f in files if getattr(f, "path", None)]
        if not paths:
            return

        async def run():
            try:
                result = await asyncio.to_thread(
                    archive.archive_files, paths, "bookmark_file")
            except Exception as exc:
                components.toast(page, "收藏失败：%s" % exc, kind="error")
                return
            archived = len(result["items"])
            if not archived:
                detail = (result["skipped"] or result["failed"] or [{}])[0]
                components.toast(page, detail.get("reason") or "没收藏成功",
                                 kind="error")
                return
            refresh_files()
            duplicates = sum(1 for i in result["items"] if i.get("duplicate"))
            text = "已收藏 %d 个文件" % archived
            if duplicates:
                text += "（%d 个与已有文件重复）" % duplicates
            components.toast(page, text, action_label="撤销",
                             on_action=lambda: _undo(result["batch_id"]))

        page.run_task(run)

    files_panel = components.entry_panel(skin, "收藏夹文件", ft.Column([
        ft.Row([
            files_search,
            ft.ElevatedButton("搜索", style=ft.ButtonStyle(color=skin.text2),
                              on_click=lambda e: refresh_files()),
            ft.Container(expand=True),
            ft.ElevatedButton("添加文件", icon=ft.icons.ADD,
                              bgcolor=skin.accent, color=skin.on_accent,
                              on_click=add_files),
        ], spacing=10, vertical_alignment=ft.CrossAxisAlignment.CENTER),
        ft.Text("删文件只移除记录，磁盘副本仍留在数据目录；撤销入口见「设置 → 归档记录」。",
                size=11, color=skin.text3),
        files_col,
    ], spacing=10))

    refresh()

    root = ft.Column(
        [
            ft.Text("收藏夹", size=24, weight=ft.FontWeight.BOLD),
            ft.Row([search_f, ft.ElevatedButton("搜索", on_click=lambda e: refresh())]),
            ft.Divider(),
            ft.Row([title_f, url_f, tags_f]),
            ft.Row([desc_f, ft.ElevatedButton("添加书签", on_click=add)]),
            ft.Divider(),
            list_col,
            files_panel,
        ],
        spacing=10,
        scroll=ft.ScrollMode.AUTO,
        expand=True,
    )
    _PAGE_CTX[page] = {"refresh": refresh}
    return root
