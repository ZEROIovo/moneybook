"""
main.py — MoneyBook 主入口

职责：
  1. 初始化数据库（首次运行自动建表 + 写入学生向默认分类）
  2. 应用外壳：M2 皮肤/背景 + 底部导航（5 个 Tab + 工具箱面板）
     + 金色「＋ 记一笔」快捷入口
  3. 页面缓存 + on_show 刷新；NAV_ITEMS 注册契约不变
  4. 按设置加载悬浮文件中转小窗（主应用内组件）

底部导航实现在 ui/nav.py；皮肤 token 见 ui/skin.py。
M3：密码本自动锁（闲置 / 锁屏 / 休眠恢复）与复制后剪贴板清除在这里接线。
"""

import asyncio
import logging

import flet as ft

import db
import settings
from pages import dashboard, ledger, inventory, bookmarks, secrets
from filepanel import FilePanel
from services import clipboard_guard
from services.secrets_session import AutoLockMonitor
from services.secrets_session import session as secrets_session
from ui import components
from ui import skin as skin_mod
from ui.nav import DOCK_HEIGHT, Dock, tokens
from utils import i18n

logger = logging.getLogger("moneybook.main")

# 自动锁轮询间隔（ADR-013 D-4 §5.1）
AUTOLOCK_INTERVAL_SEC = 2.0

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

DOCK_H = DOCK_HEIGHT   # 底栏高度，与 ui/nav.py 保持一致
PANEL_GAP = 8          # 面板距底栏间距
PANEL_MAX_H = 460      # 工具箱面板高度上限


def main(page: ft.Page):
    # ---- 初始化 DB ----
    db.init_db()

    # ---- M3：剪贴板守卫（启动兜底 + 锁定/退出清空）----
    guard = clipboard_guard.get_guard()
    guard.recover_on_start()            # 上次强杀/断电遗留：只认 token，不猜内容
    secrets_session().add_pre_lock_hook(
        lambda reason: guard.check_and_clear(reason="lock", retries=1))

    page.title = "MoneyBook"
    page.padding = 0                       # 底栏要贴窗口四边，去掉 Page 默认 10px 边距
    page.spacing = 0
    page.window.width = 1080
    page.window.height = 720
    page.window.min_width = 900
    page.window.min_height = 600

    # ---- M2 皮肤：主题模式、窗口底色、Material 基色 ----
    skin = skin_mod.current()
    skin_mod.apply(page, skin)
    try:
        page._mb_skin = skin                # 供页面复用同一套 token
    except Exception:
        pass

    # ---- 内容区（页面注入点，pages/* 契约不变）----
    content = ft.Container(
        expand=True, bgcolor=ft.colors.TRANSPARENT,
        padding=ft.padding.only(left=32, right=32, top=24, bottom=0),
    )

    # 悬浮小窗实例（可空）
    panel = None

    # ---- 页面缓存：已建页面复用，切回时走 on_show 刷新 ----
    cache = {}
    active = {"key": None}

    # ---- 切换页面 ----
    def switch(key, focus=False):
        mod = dict((k, m) for k, _, _, m in NAV_ITEMS).get(key)
        if not mod or not hasattr(mod, "build"):
            content.content = ft.Text("模块开发中…", color=tokens(page)["on"])
            page.update()
            return
        if key not in cache:
            cache[key] = mod.build(page)
        content.content = cache[key]
        active["key"] = key
        dock.selected = key
        dock.refresh()                      # 重算 5 个 Tab 的胶囊 / 文字图标 / 黄条
        page.update()
        if hasattr(mod, "on_show"):
            mod.on_show(page)
        if focus and hasattr(mod, "focus_amount"):
            mod.focus_amount(page)

    # ---- 底栏「＋ 记一笔」：切到记账页并聚焦金额 ----
    def quick_add(e=None):
        if active["key"] != "ledger":
            switch("ledger")
        if hasattr(ledger, "focus_amount"):
            ledger.focus_amount(page)

    # ---- 悬浮小窗开关 ----
    def toggle_panel(e=None):
        nonlocal panel
        on = not settings.panel_enabled()
        settings.set_panel_enabled(on)
        if on and panel is None:
            panel = FilePanel(page)
            panel.show()
        elif panel is not None:
            panel.toggle()
        if quick.visible:                   # 面板开着时同步行尾「开 / 关」
            quick.content = panel_body()
            page.update()

    # ---- 工具箱面板 ----
    def go(key):
        """点工具箱里的页面入口：切页并收起面板。"""
        switch(key)
        set_panel(False)

    def panel_body():
        """每次打开重算，避免「小窗开/关」「主题」显示过期值。"""
        t = tokens(page)
        theme_text = {
            ft.ThemeMode.SYSTEM: "跟随系统",
            ft.ThemeMode.LIGHT: "浅色",
            ft.ThemeMode.DARK: "深色",
        }.get(page.theme_mode, "跟随系统")
        lang_text = {"zh": "中文", "en": "English"}.get(settings.language(), "中文")

        def row(icon, title, value, on_click=None):
            return ft.Container(
                border_radius=8, bgcolor=t["row"],
                padding=ft.padding.symmetric(horizontal=10, vertical=8),
                ink=bool(on_click), on_click=on_click,
                content=ft.Row([
                    ft.Icon(icon, size=17, color=t["off"]),
                    ft.Text(title, size=13, color=t["on"], expand=True),
                    ft.Text(value, size=12, color=t["off"]),
                ], spacing=10),
            )

        def nav_row(key, label, icon):
            on = key == dock.selected
            return ft.Container(
                border_radius=8, bgcolor=t["row"], ink=True,
                padding=ft.padding.symmetric(horizontal=10, vertical=8),
                on_click=lambda e, k=key: go(k),
                content=ft.Row([
                    ft.Icon(icon, size=17, color=t["accent"] if on else t["off"]),
                    ft.Text(label, size=13, color=t["on"], expand=True,
                            weight=ft.FontWeight.W_600 if on else ft.FontWeight.W_400),
                    ft.Icon(ft.icons.CHEVRON_RIGHT, size=16, color=t["off"]),
                ], spacing=10),
            )

        return ft.Column([
            ft.Text("工具箱", size=15, weight=ft.FontWeight.BOLD, color=t["on"]),
            ft.Text("全部分页与常用工具", size=12, color=t["off"]),
            *[nav_row(k, lbl, ic) for k, lbl, ic, _ in NAV_ITEMS],
            ft.Divider(height=9, thickness=1, color=t["panel_line"]),
            row(ft.icons.PICTURE_IN_PICTURE_OUTLINED, "悬浮文件中转小窗",
                "开" if settings.panel_enabled() else "关",
                on_click=lambda e: toggle_panel()),
            row(ft.icons.WB_SUNNY_OUTLINED, "主题", theme_text),
            row(ft.icons.TRANSLATE, "语言", lang_text),
            row(ft.icons.STORAGE_OUTLINED, "整库备份", "导出 / 还原"),
        ], spacing=6, scroll=ft.ScrollMode.AUTO, expand=True)

    def panel_height():
        """上限 460；窗口变矮时同步收敛，避免溢出。"""
        h = page.height or 720
        return max(260, min(PANEL_MAX_H, h - DOCK_H - 24))

    def set_panel(on: bool):
        t = tokens(page)
        if on:
            quick.height = panel_height()
            quick.content = panel_body()
            quick.bgcolor = t["panel"]
            quick.border = ft.border.all(1, t["panel_line"])
            quick.shadow = t["shadow"]
        quick.visible = scrim.visible = on
        dock.set_panel_open(on)
        page.update()

    quick = ft.Container(
        width=300, height=PANEL_MAX_H, left=12, bottom=PANEL_GAP, visible=False,
        bgcolor=tokens(page)["panel"],
        border=ft.border.all(1, tokens(page)["panel_line"]),
        border_radius=10, shadow=tokens(page)["shadow"],
        padding=18,
    )

    # 遮罩必须有极小 alpha，否则 Flet 里无命中区域，点空白关不掉面板
    scrim = ft.Container(
        expand=True, visible=False,
        bgcolor=ft.colors.with_opacity(0.001, "black"),
        on_click=lambda e: set_panel(False),
    )

    # ---- 底部导航（右侧追加 M2 金色「＋ 记一笔」）----
    dock = Dock(page, NAV_ITEMS, switch,
                on_toggle_panel=lambda: toggle_panel(),
                on_open_panel=lambda: set_panel(not quick.visible),
                extra=components.gold_pill(
                    skin, i18n.t("shell.quick_add", "＋ 记一笔"),
                    lambda e: quick_add()))

    # ---- Esc 关面板；窗口缩放 / 系统深浅色变化时同步 ----
    def on_key(e):
        if active["key"] == "secrets":
            secrets.touch(page)         # 键盘输入也算活动，避免误锁
        if e.key == "Escape" and quick.visible:
            set_panel(False)

    def on_resize(e):
        if quick.visible:
            quick.height = panel_height()
            page.update()

    def on_brightness(e):
        """SYSTEM 主题下系统深浅色变化：重新取色（Dock 只改属性，不重建）。"""
        t = tokens(page)
        dock.refresh()
        if quick.visible:
            quick.bgcolor = t["panel"]
            quick.border = ft.border.all(1, t["panel_line"])
            quick.content = panel_body()
        page.update()

    page.on_keyboard_event = on_key
    page.on_resize = on_resize
    page.on_platform_brightness_change = on_brightness

    # ---- M2 背景：底色 + 可选背景图 + 上下渐变遮罩 ----
    backdrop = ft.Container(
        expand=True,
        gradient=ft.LinearGradient(
            begin=ft.alignment.top_center, end=ft.alignment.bottom_center,
            colors=[skin.overlay_top, skin.overlay_bottom]))

    page.add(ft.Container(
        expand=True, bgcolor=skin.bg_base,
        image_src=skin_mod.background_image(skin), image_fit=ft.ImageFit.COVER,
        content=ft.Stack([
            backdrop,
            ft.Column([
                ft.Stack([content, scrim, quick], expand=True),
                dock.bar,
            ], spacing=0, expand=True),
        ], expand=True, fit=ft.StackFit.EXPAND),
    ))

    # ---- 默认页 ----
    switch(NAV_ITEMS[0][0])

    # ---- 若设置里小窗已开启，加载小窗（随主应用启动）----
    if settings.panel_enabled():
        panel = FilePanel(page)
        panel.show()

    # ---- M3：自动锁轮询（闲置 / 锁屏 / 休眠恢复）----
    monitor = AutoLockMonitor()

    async def autolock_loop():
        while True:
            await asyncio.sleep(AUTOLOCK_INTERVAL_SEC)
            try:
                monitor.tick()
            except Exception:               # 轮询异常不能拖垮主程序
                logger.exception("自动锁轮询异常")

    try:
        page.run_task(autolock_loop)
    except Exception:
        logger.exception("自动锁轮询启动失败")


if __name__ == "__main__":
    ft.app(target=main)
