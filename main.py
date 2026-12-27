"""
main.py — MoneyBook 主入口

职责：
  1. 初始化数据库（首次运行自动建表 + 写入学生向默认分类）
  2. 应用外壳：全屏背景 + 暗遮罩 + 底部导航 + 金色「＋ 记一笔」胶囊
  3. 页面缓存 + on_show 刷新；NAV_ITEMS 数据/顺序不变（渲染改到底栏）
  4. 按设置加载悬浮文件中转小窗

视觉规范见《M2-UI设计.md》v0.4 第 4 节；皮肤 token 见 ui/skin.py。
"""

import os

import flet as ft

import db
import settings
import trayapi
from pages import dashboard, ledger, inventory, bookmarks, secrets
from filepanel import FilePanel
from ui import components
from ui import skin as skin_mod
from utils import i18n

# ---------------------------------------------------------------
# 导航定义（数据与顺序不变，只改渲染位置）
# ---------------------------------------------------------------

NAV_ITEMS = [
    ("dashboard", "仪表盘", ft.icons.DASHBOARD_OUTLINED, dashboard),
    ("ledger", "记账", ft.icons.ACCOUNT_BALANCE_WALLET_OUTLINED, ledger),
    ("inventory", "库存", ft.icons.INVENTORY_2_OUTLINED, inventory),
    ("bookmarks", "收藏夹", ft.icons.BOOKMARKS_OUTLINED, bookmarks),
    ("secrets", "密码本", ft.icons.KEY_OUTLINED, secrets),
]


def main(page: ft.Page):
    # ---- 初始化 DB ----
    db.init_db()

    page.title = "MoneyBook"
    if page.platform == ft.PagePlatform.WINDOWS:
        page.window.width = 1080
        page.window.height = 720
        page.window.min_width = 900
        page.window.min_height = 600
    page.padding = 0
    page.spacing = 0

    skin = skin_mod.current()
    skin_mod.apply(page, skin)
    try:
        page._mb_skin = skin
    except Exception:
        pass

    # ---- 页面缓存 ----
    cache = {}
    active = {"key": None}
    panel = {"obj": None}

    content_host = ft.Container(
        expand=True, bgcolor=ft.colors.TRANSPARENT,
        padding=ft.padding.only(left=32, right=32, top=24, bottom=0),
    )
    nav_row = ft.Row(spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER)

    # ---- 悬浮小窗开关 ----
    def toggle_panel(e):
        on = not settings.panel_enabled()
        settings.set_panel_enabled(on)
        if on and panel["obj"] is None:
            panel["obj"] = FilePanel(page)
            panel["obj"].show()
        elif panel["obj"] is not None:
            panel["obj"].toggle()
        nav_row.controls = build_nav()
        page.update()

    # ---- 导航项 ----
    def nav_item(key, label):
        selected = key == active["key"]
        return ft.Container(
            padding=ft.padding.symmetric(horizontal=10, vertical=4),
            border_radius=ft.border_radius.all(8),
            bgcolor=skin.accent_tint if selected else None,
            ink=True, on_click=lambda e, k=key: switch(k),
            content=ft.Column(
                [ft.Text(label, size=14,
                         color=skin.accent if selected else skin.text2),
                 ft.Container(width=20, height=2,
                              bgcolor=skin.accent if selected else ft.colors.TRANSPARENT,
                              border_radius=ft.border_radius.all(1))],
                spacing=4, alignment=ft.MainAxisAlignment.CENTER,
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

    def build_nav():
        panel_on = settings.panel_enabled()
        return [
            ft.Container(width=52, content=ft.Text(
                i18n.t("shell.version", "v0.3"), size=22,
                weight=ft.FontWeight.W_600, color=skin.text, opacity=0.55)),
            *[nav_item(key, label) for key, label, _icon, _mod in NAV_ITEMS],
            ft.Container(expand=True),
            ft.IconButton(
                ft.icons.PICTURE_IN_PICTURE_OUTLINED, icon_size=20,
                icon_color=skin.accent if panel_on else skin.text2,
                tooltip=i18n.t("shell.panel_toggle", "悬浮文件中转小窗"),
                on_click=toggle_panel),
            components.gold_pill(
                skin, i18n.t("shell.quick_add", "＋ 记一笔"),
                lambda e: quick_add()),
        ]

    # ---- 页面切换 ----
    def switch(key, focus=False):
        mod = dict((k, m) for k, _lbl, _ic, m in NAV_ITEMS).get(key)
        if not mod or not hasattr(mod, "build"):
            content_host.content = ft.Text("模块开发中…", color=skin.text)
            page.update()
            return
        if key not in cache:
            cache[key] = mod.build(page)
        content_host.content = cache[key]
        active["key"] = key
        nav_row.controls = build_nav()
        page.update()
        if hasattr(mod, "on_show"):
            mod.on_show(page)
        if focus and hasattr(mod, "focus_amount"):
            mod.focus_amount(page)

    def quick_add():
        if active["key"] != "ledger":
            switch("ledger")
        ledger.focus_amount(page)

    nav_row.controls = build_nav()
    nav_bar = ft.Container(
        height=skin.nav_height, bgcolor=skin.nav,
        padding=ft.padding.symmetric(horizontal=24), content=nav_row)
    fade = ft.Container(
        height=16,
        gradient=ft.LinearGradient(
            begin=ft.alignment.top_center, end=ft.alignment.bottom_center,
            colors=[ft.colors.TRANSPARENT, skin.nav]))

    backdrop = ft.Container(
        expand=True,
        gradient=ft.LinearGradient(
            begin=ft.alignment.top_center, end=ft.alignment.bottom_center,
            colors=[skin.overlay_top, skin.overlay_bottom]),
    )
    background = ft.Container(
        expand=True, bgcolor=skin.bg_base,
        image_src=skin_mod.background_image(skin),
        image_fit=ft.ImageFit.COVER,
        content=ft.Stack(
            [backdrop,
             ft.Column([content_host, fade, nav_bar], spacing=0, expand=True)],
            expand=True, fit=ft.StackFit.EXPAND),
    )
    page.add(background)

    # ---- 默认页 ----
    switch("dashboard")

    # ---- 若设置里小窗已开启，加载小窗 ----
    if settings.panel_enabled():
        panel["obj"] = FilePanel(page)
        panel["obj"].show()


if __name__ == "__main__":
    assets = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets")
    if os.path.isdir(assets):
        ft.app(target=main, assets_dir=assets)
    else:
        ft.app(target=main)
