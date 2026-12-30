"""
main.py — MoneyBook 主入口

职责：
  1. 初始化数据库（首次运行自动建表 + 写入学生向默认分类）
  2. 应用外壳：M2 皮肤/背景 + 底部导航（NAV_ITEMS 注册的页面 + 工具箱面板）
     + 金色「＋ 记一笔」快捷入口
  3. 页面缓存 + on_show 刷新；NAV_ITEMS 注册契约不变
  4. 按设置经 PySide6 宿主加载悬浮文件中转小窗（panels/file_shelf.py）

底部导航实现在 ui/nav.py；皮肤 token 见 ui/skin.py。
M3：密码本自动锁（闲置 / 锁屏 / 休眠恢复）与复制后剪贴板清除在这里接线。
"""

import asyncio
import logging
import queue

import flet as ft

import db
import settings
from pages import dashboard, ledger, inventory, bookmarks, secrets
from pages import settings as settings_page
from panels.hotkey_core import CANDIDATE_HOTKEYS
from services import (clipboard_guard, panel_control, quick_entry_service,
                      shelf_service)
from services.secrets_session import AutoLockMonitor
from services.secrets_session import session as secrets_session
from ui import archive_view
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
    ("settings", "设置", ft.icons.SETTINGS_OUTLINED, settings_page),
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

    # 悬浮小窗由 PySide6 宿主承载（panels/file_shelf.py），主程序只发命令/收事件

    # ---- M3：全局热键快速记账 + 悬浮文件中转小窗（同一宿主进程，经队列回 Flet 主线程）----
    quick_entry_events = queue.Queue()
    quick_host = panel_control.PanelHostControl(
        on_event=lambda msg: quick_entry_events.put(("event", msg)),
        on_status=lambda msg: quick_entry_events.put(("status", msg)),
    )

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
        dock.refresh()                      # 重算全部 Tab 的胶囊 / 文字图标 / 黄条
        page.update()
        if hasattr(mod, "on_show"):
            mod.on_show(page)
        if quick_host.running:              # 设置页改动后回到其它页时刷新小窗配置
            page.run_task(refresh_shelf_config)
        if focus and hasattr(mod, "focus_amount"):
            mod.focus_amount(page)

    # ---- 底栏「＋ 记一笔」：切到记账页并聚焦金额 ----
    def quick_add(e=None):
        if active["key"] != "ledger":
            switch("ledger")
        if hasattr(ledger, "focus_amount"):
            ledger.focus_amount(page)

    # ---- 悬浮小窗开关（切到宿主：shelf_show / shelf_hide）----
    def toggle_panel(e=None):
        settings.set_panel_enabled(not settings.panel_enabled())
        page.run_task(apply_panel_state)
        if quick.visible:                   # 面板开着时同步行尾「开 / 关」
            quick.content = panel_body()
            page.update()

    # ---- 工具箱面板 ----
    def go(key):
        """点工具箱里的页面入口：切页并收起面板。"""
        switch(key)
        set_panel(False)

    # ---- M3：全局热键快速记账 ----
    def host_theme_mode():
        return "light" if page.theme_mode == ft.ThemeMode.LIGHT else "dark"

    def refresh_tool_panel():
        if quick.visible:
            quick.content = panel_body()
            page.update()

    async def start_quick_host():
        result = await asyncio.to_thread(quick_host.start, settings.quick_hotkey())
        if not result.get("ok"):
            settings.set_quick_entry_enabled(False)
            components.toast(
                page, "快速记账未开启：%s" % (result.get("error") or "宿主不可用"),
                kind="error")
        else:
            quick_host.send({"type": "set_theme", "mode": host_theme_mode()})
        refresh_tool_panel()

    async def stop_quick_host():
        if settings.panel_enabled():
            # 小窗还开着：只停热键，宿主进程留着
            await asyncio.to_thread(
                quick_host.send, {"type": "set_hotkey_enabled", "enabled": False})
        else:
            await asyncio.to_thread(quick_host.stop)
        refresh_tool_panel()

    def toggle_quick_entry(e=None):
        on = not settings.quick_entry_enabled()
        settings.set_quick_entry_enabled(on)
        refresh_tool_panel()
        page.run_task(start_quick_host if on else stop_quick_host)

    # ---- 悬浮小窗：位置记忆 / 配置下发 / 显隐 ----
    def panel_rect():
        pos = settings.panel_pos()
        return {"x": pos[0], "y": pos[1]} if pos else None

    def push_shelf_config():
        return quick_host.push_shelf_config(panel_rect(), host_theme_mode())

    async def refresh_shelf_config():
        if quick_host.running:
            await asyncio.to_thread(push_shelf_config)

    async def apply_panel_state():
        """按设置显示 / 隐藏小窗；需要时拉起宿主（不因此注册全局热键）。"""
        on = settings.panel_enabled()
        if not quick_host.running:
            if not on:
                refresh_tool_panel()
                return
            result = await asyncio.to_thread(
                quick_host.start,
                settings.quick_hotkey() if settings.quick_entry_enabled() else None,
                settings.quick_entry_enabled())
            if not result.get("ok"):
                settings.set_panel_enabled(False)
                components.toast(page, "小窗未开启：%s" % (result.get("error") or "宿主不可用"),
                                 kind="error")
                refresh_tool_panel()
                return
            quick_host.send({"type": "set_theme", "mode": host_theme_mode()})
        await asyncio.to_thread(push_shelf_config)
        quick_host.send({"type": "shelf_show" if on else "shelf_hide"})
        refresh_tool_panel()

    async def apply_drop(msg):
        """宿主拖入 → 归档落地 → 回执（工作线程，避免大文件复制卡住 UI）。"""
        reply = await asyncio.to_thread(shelf_service.handle_drop, msg)
        payload = {"type": "archive_result", "request_id": msg.get("request_id")}
        payload.update(reply)
        quick_host.send(payload)
        if reply.get("ok"):
            message = reply.get("message") or "已归档"
            batch_id = reply.get("batch_id")
            if batch_id:
                # 撤销入口：按设置里的保留期生效（ui/archive_view.undo_now 校验）
                components.toast(page, message, action_label="撤销",
                                 on_action=lambda: undo_archive(batch_id))
            else:
                components.toast(page, message)
            refresh_pages("bookmarks", "inventory", "dashboard")
        else:
            components.toast(page, reply.get("error") or "归档失败", kind="error")

    def refresh_pages(*keys):
        """刷新已建好的页面（撤销 / 归档后保持列表与统计一致）。"""
        changed = False
        for key in keys:
            mod = dict((k, m) for k, _, _, m in NAV_ITEMS).get(key)
            if key in cache and mod is not None and hasattr(mod, "on_show"):
                mod.on_show(page)
                changed = True
        if changed:
            page.update()

    def undo_archive(batch_id):
        """toast 上的「撤销」：整批撤销本次拖入（删副本与记录，源文件不动）。"""
        outcome = archive_view.undo_now(batch_id=batch_id)
        if outcome.get("ok"):
            components.toast(page, outcome.get("message") or "已撤销")
            refresh_pages("bookmarks", "inventory", "dashboard", "settings")
            archive_view.refresh_views()
        else:
            components.toast(page, outcome.get("error") or "撤销失败", kind="error")

    def handle_quick_event(msg):
        """宿主事件（已回到 Flet 主线程）。"""
        typ = msg.get("type")
        if typ == "quick_entry_submit":
            text = msg.get("text") or ""
            result = quick_entry_service.submit(
                text, category=msg.get("category"), account=msg.get("account"))
            quick_host.send({
                "type": "entry_result",
                "ok": bool(result.get("ok")),
                "error": result.get("error"),
                "text": text,
            })
            if result.get("ok"):
                components.toast(page, result.get("message") or "已记账")
                for key, mod in (("ledger", ledger), ("dashboard", dashboard)):
                    if key in cache and hasattr(mod, "on_show"):
                        mod.on_show(page)
                quick_host.push_context()
            else:
                components.toast(page, result.get("error") or "没记上，请重试",
                                 kind="error")
        elif typ == "hotkey_conflict":
            components.toast(
                page, "快速记账热键不可用：%s" % (msg.get("error") or "被占用"),
                kind="error")
            refresh_tool_panel()
        elif typ == "host_ready":
            if msg.get("hotkey_conflict"):
                components.toast(
                    page, "快速记账热键不可用：%s"
                    % (msg.get("hotkey_error") or "被其他程序占用"), kind="error")
            page.run_task(refresh_shelf_config)
            refresh_tool_panel()
        elif typ == "drop_received":
            page.run_task(apply_drop, msg)
        elif typ == "geometry_changed" and msg.get("window") == "file_shelf":
            try:
                settings.set_panel_pos(int(msg.get("x")), int(msg.get("y")))
            except (TypeError, ValueError):
                pass
        elif typ == "shelf_visibility":
            visible = bool(msg.get("visible"))
            if settings.panel_enabled() != visible:
                settings.set_panel_enabled(visible)
                refresh_tool_panel()

    def handle_quick_status(msg):
        typ = msg.get("type")
        if typ == "host_unavailable":
            settings.set_quick_entry_enabled(False)
            components.toast(page, msg.get("message") or "宿主不可用", kind="error")
            refresh_tool_panel()
        elif typ == "host_disconnected":
            components.toast(page, "快速记账宿主已断开，可在工具箱重新开启",
                             kind="error")

    async def quick_entry_loop():
        while True:
            kind, msg = await asyncio.to_thread(quick_entry_events.get)
            try:
                if kind == "event":
                    handle_quick_event(msg)
                else:
                    handle_quick_status(msg)
            except Exception:
                pass

    def open_hotkey_dialog(e=None):
        t = tokens(page)
        current = settings.quick_hotkey()
        options = list(CANDIDATE_HOTKEYS)
        if current not in options:
            options.insert(0, current)
        radio = ft.RadioGroup(
            value=current,
            content=ft.Column(
                [ft.Radio(value=v, label=v) for v in options], spacing=0))
        status = ft.Text("只在应用内改键；被占用只提示，不抢占其他程序。",
                         size=11, color=t["off"])

        def close_dialog():
            dlg.open = False
            page.update()

        async def test_key():
            if not quick_host.running:
                status.value = "请先开启「全局快速记账」"
                status.color = t["off"]
                page.update()
                return
            status.value = "测试中…"
            status.color = t["off"]
            page.update()
            result = await asyncio.to_thread(quick_host.test_hotkey, radio.value)
            if result.get("ok"):
                status.value = "可用：%s" % radio.value
                status.color = skin.accent
            else:
                status.value = result.get("error") or "该组合不可用"
                status.color = skin.danger
            page.update()

        async def save_key():
            if not quick_host.running:
                settings.set_quick_hotkey(radio.value)
                components.toast(page, "已保存，开启快速记账后生效")
                close_dialog()
                refresh_tool_panel()
                return
            result = await asyncio.to_thread(quick_host.set_hotkey, radio.value)
            if result.get("ok"):
                settings.set_quick_hotkey(radio.value)
                components.toast(page, "热键已改为 %s" % radio.value)
                close_dialog()
                refresh_tool_panel()
            else:
                # 宿主已回滚旧键；设置里也保持旧值
                status.value = result.get("error") or "改键失败，旧键仍生效"
                status.color = skin.danger
                page.update()

        dlg = ft.AlertDialog(
            modal=True, bgcolor=skin.dialog,
            shape=ft.RoundedRectangleBorder(radius=20),
            title=ft.Text("快速记账热键", size=16, weight=ft.FontWeight.W_600,
                          color=skin.text),
            content=ft.Container(
                width=320,
                content=ft.Column([
                    ft.Text("按 %s 弹出输入条；输入「午饭 15 现金」回车即记账。"
                            % current,
                            size=12, color=skin.text2),
                    radio, status,
                ], spacing=10, tight=True)),
            actions=[
                ft.TextButton("测试", on_click=lambda e: page.run_task(test_key)),
                ft.TextButton("取消", on_click=lambda e: close_dialog()),
                ft.TextButton("保存", on_click=lambda e: page.run_task(save_key)),
            ],
        )
        page.open(dlg)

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
            row(ft.icons.KEYBOARD_ALT_OUTLINED, "全局快速记账",
                "开" if settings.quick_entry_enabled() else "关",
                on_click=lambda e: toggle_quick_entry()),
            row(ft.icons.KEYBOARD_OUTLINED, "快速记账热键",
                settings.quick_hotkey(), on_click=lambda e: open_hotkey_dialog()),
            row(ft.icons.WB_SUNNY_OUTLINED, "主题", theme_text),
            row(ft.icons.TRANSLATE, "语言", lang_text),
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
        if quick_host.running:
            quick_host.send({"type": "set_theme", "mode": host_theme_mode()})
        page.update()

    page.on_keyboard_event = on_key
    page.on_resize = on_resize
    page.on_platform_brightness_change = on_brightness
    page.on_close = lambda e: quick_host.stop()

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

    # ---- M3：宿主事件轮询 + 按设置启动快速记账 / 悬浮小窗 ----
    page.run_task(quick_entry_loop)
    if settings.quick_entry_enabled():
        page.run_task(start_quick_host)
    if settings.panel_enabled():
        page.run_task(apply_panel_state)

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
