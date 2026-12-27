"""
pages/bookmarks.py — 收藏夹模块

  - 新增 / 删除 / 搜索书签
  - 字段：标题、URL、描述、标签
  - 点击可在外部浏览器打开（用 webbrowser）
"""

import webbrowser

import flet as ft
import db


def build(page: ft.Page):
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

    refresh()

    return ft.Column(
        [
            ft.Text("收藏夹", size=24, weight=ft.FontWeight.BOLD),
            ft.Row([search_f, ft.ElevatedButton("搜索", on_click=lambda e: refresh())]),
            ft.Divider(),
            ft.Row([title_f, url_f, tags_f]),
            ft.Row([desc_f, ft.ElevatedButton("添加书签", on_click=add)]),
            ft.Divider(),
            list_col,
        ],
        spacing=10,
        scroll=ft.ScrollMode.AUTO,
        expand=True,
    )