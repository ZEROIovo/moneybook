"""
main.py — MoneyBook 主入口

职责：
  1. 初始化数据库（首次运行自动建表 + 写入学生向默认分类）
  2. 启动 Flet 主窗口：左侧导航（仪表盘 / 记账 / 库存 / 收藏夹 / 密码本）
  3. 按设置决定是否加载悬浮文件中转小窗（主应用内组件）
"""

import flet as ft

import db
import settings
import trayapi
from pages import dashboard, ledger, inventory, bookmarks, secrets
from filepanel import FilePanel

# ---------------------------------------------------------------
# 导航定义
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
    page.window.width = 1080
    page.window.height = 720
    page.window.min_width = 900
    page.window.min_height = 600
    page.theme_mode = ft.ThemeMode.SYSTEM

    # ---- 内容区 ----
    content = ft.Container(expand=True, padding=24)

    # 悬浮小窗实例（可空）
    panel = None

    # ---- 切换页面 ----
    def switch(key):
        mod = dict((k, m) for k, _, _, m in NAV_ITEMS).get(key)
        if not mod or not hasattr(mod, "build"):
            content.content = ft.Text("模块开发中…")
            page.update()
            return
        content.content = mod.build(page)
        page.update()

    # ---- 侧边导航 ----
    def nav_btn(key, label, icon):
        return ft.Container(
            content=ft.Row([ft.Icon(icon), ft.Text(label, size=15)], spacing=12),
            padding=14,
            border_radius=10,
            on_click=lambda e: switch(key),
            ink=True,
        )

    sidebar = ft.Container(
        width=190,
        padding=16,
        content=ft.Column(
            [
                ft.Row([ft.Icon(ft.icons.ACCOUNT_BALANCE_WALLET),
                        ft.Text("MoneyBook", size=20, weight=ft.FontWeight.BOLD)]),
                ft.Divider(height=20),
                *[nav_btn(k, lbl, ic) for k, lbl, ic, _ in NAV_ITEMS],
                ft.Container(expand=True),
            ],
            spacing=6,
        ),
    )

    # ---- 悬浮小窗开关按钮 ----
    def toggle_panel(e):
        nonlocal panel
        on = not settings.panel_enabled()
        settings.set_panel_enabled(on)
        if on and panel is None:
            panel = FilePanel(page)
            panel.show()
        elif panel is not None:
            panel.toggle()

    topbar = ft.Row(
        [ft.Container(expand=True),
         ft.IconButton(ft.icons.PICTURE_IN_PICTURE_OUTLINED,
                        tooltip="悬浮文件中转小窗", on_click=toggle_panel)],
    )

    page.add(
        ft.Row(
            [
                sidebar,
                ft.VerticalDivider(width=1),
                ft.Column([topbar, content], expand=True, spacing=0),
            ],
            expand=True,
        )
    )

    # ---- 默认页 ----
    switch("dashboard")

    # ---- 若设置里小窗已开启，加载小窗（随主应用启动）----
    if settings.panel_enabled():
        panel = FilePanel(page)
        panel.show()


if __name__ == "__main__":
    ft.app(target=main)