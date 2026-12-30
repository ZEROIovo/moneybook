"""ui/nav.py — 底部导航（Windows 任务栏式通栏底栏）

职责：
  - tokens(page)：按当前主题（含 SYSTEM 跟随系统）产出配色
  - Dock：四宫格启动按钮 + NAV_ITEMS 药丸 Tab（当前 6 个）+ 右侧工具位（小窗 / 面板）

约定：
  - NAV_ITEMS 原样传入，pages/*.py 的 build(page) 契约不变
  - 选中态只改已有控件的属性（不重建控件），见 Dock.refresh()
  - 主题切换（后续做主题开关时）同样调 Dock.refresh() 重新取色
"""

import flet as ft

DOCK_HEIGHT = 64


def is_dark(page: ft.Page) -> bool:
    """SYSTEM 模式下 page.theme_mode 仍是 system，必须看平台亮度。"""
    if page.theme_mode == ft.ThemeMode.DARK:
        return True
    if page.theme_mode == ft.ThemeMode.LIGHT:
        return False
    return page.platform_brightness == ft.Brightness.DARK


def tokens(page: ft.Page) -> dict:
    """按当前主题取色。"""
    dark = is_dark(page)
    return {
        "bar": "#111216" if dark else "#FFFFFF",
        "bar_line": ft.colors.with_opacity(0.07, "white") if dark else "#E6E8EC",
        "sel": "#2C2C2C" if dark else "#E9EBF0",
        "on": "#F2F3F5" if dark else "#17181C",
        "off": "#8E949F" if dark else "#6B7078",
        "accent": "#FFC700",
        "hover": ft.colors.with_opacity(0.06, "white") if dark else ft.colors.with_opacity(0.05, "black"),
        "hover_strong": ft.colors.with_opacity(0.08, "white") if dark else ft.colors.with_opacity(0.05, "black"),
        "ink": ft.colors.with_opacity(0.12, "white") if dark else ft.colors.with_opacity(0.08, "black"),
        "panel": "#26272B" if dark else "#FFFFFF",
        "panel_line": ft.colors.with_opacity(0.10, "white") if dark else "#E3E5E9",
        "row": ft.colors.with_opacity(0.04, "white") if dark else "#F6F7F9",
        "shadow": ft.BoxShadow(blur_radius=50, spread_radius=4,
                               offset=ft.Offset(0, 4),
                               color=ft.colors.with_opacity(0.5, "black")),
    }


class Dock:
    """底部导航：启动按钮 + NAV_ITEMS 药丸 Tab + 右侧工具位。"""

    def __init__(self, page, items, on_select, on_toggle_panel, on_open_panel,
                 extra=None):
        self.page = page
        self.items = items                     # NAV_ITEMS 原样传入，契约不变
        self.on_select = on_select
        self.on_toggle_panel = on_toggle_panel
        self.on_open_panel = on_open_panel
        self.extra = extra                     # 右侧追加控件（如「＋ 记一笔」）
        self.selected = items[0][0]
        self._pills = {}                       # key -> (box, icon, text, indicator)
        self._panel_open = False
        self._tools = []
        self.bar = self._build()

    # ---- 单个 Tab ----
    def _pill(self, key, label, icon, t):
        on = key == self.selected
        icon_c = ft.Icon(icon, size=18, color=t["accent"] if on else t["off"])
        text_c = ft.Text(label, size=14, color=t["on"] if on else t["off"],
                         weight=ft.FontWeight.W_600 if on else ft.FontWeight.W_400)
        indicator = ft.Container(width=16, height=3, border_radius=2,
                                 bgcolor=t["accent"] if on else ft.colors.TRANSPARENT)
        body = ft.Column(
            [ft.Row([icon_c, text_c], spacing=8, tight=True,
                    alignment=ft.MainAxisAlignment.CENTER), indicator],
            spacing=0, alignment=ft.MainAxisAlignment.CENTER,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
        )
        box = ft.Container(
            height=40, border_radius=8, ink=True, ink_color=t["ink"],
            bgcolor=t["sel"] if on else ft.colors.TRANSPARENT,
            padding=ft.padding.symmetric(horizontal=14),
            on_click=lambda e, k=key: self.on_select(k),
            on_hover=lambda e, k=key: self._hover_pill(e, k),
            content=body,
        )
        self._pills[key] = (box, icon_c, text_c, indicator)
        return box

    def _hover_pill(self, e, key):
        if key == self.selected:
            return
        t = tokens(self.page)
        box = self._pills[key][0]
        box.bgcolor = t["hover"] if e.data == "true" else ft.colors.TRANSPARENT
        self.page.update()

    def _launcher(self, t):
        squares = [ft.Container(width=9, height=9, bgcolor=t["accent"], border_radius=1)
                   for _ in range(4)]
        grid = ft.Column([
            ft.Row(squares[:2], spacing=4, tight=True),
            ft.Row(squares[2:], spacing=4, tight=True),
        ], spacing=4, tight=True)
        self._launch = ft.Container(
            width=40, height=40, border_radius=10, ink=True, ink_color=t["ink"],
            alignment=ft.alignment.center, tooltip="工具箱",
            on_click=lambda e: self.on_open_panel(),
            on_hover=self._hover_launcher,
            content=grid,
        )
        return self._launch

    def _hover_launcher(self, e):
        if self._panel_open:
            return
        t = tokens(self.page)
        self._launch.bgcolor = t["hover_strong"] if e.data == "true" else ft.colors.TRANSPARENT
        self.page.update()

    def _build(self):
        t = tokens(self.page)
        self._tools = [
            ft.IconButton(ft.icons.PICTURE_IN_PICTURE_OUTLINED, icon_size=19, icon_color=t["off"],
                          tooltip="悬浮文件中转小窗", on_click=lambda e: self.on_toggle_panel()),
            ft.IconButton(ft.icons.TUNE_ROUNDED, icon_size=19, icon_color=t["off"],
                          tooltip="工具箱", on_click=lambda e: self.on_open_panel()),
        ]
        row_children = (
            [self._launcher(t)]
            + [self._pill(k, lbl, ic, t) for k, lbl, ic, _ in self.items]
            + [ft.Container(expand=True)]
            + ([self.extra] if self.extra is not None else [])
            + [ft.Row(self._tools, spacing=2, tight=True)]
        )
        return ft.Container(
            height=DOCK_HEIGHT,
            bgcolor=t["bar"],
            border=ft.border.only(top=ft.BorderSide(1, t["bar_line"])),
            padding=ft.padding.symmetric(horizontal=12),
            content=ft.Row(
                row_children,
                spacing=6,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

    def refresh(self):
        """选中项或主题变化：只改属性，不重建控件（避免控件脱离控件树）。"""
        t = tokens(self.page)
        for key, (box, icon_c, text_c, indicator) in self._pills.items():
            on = key == self.selected
            box.bgcolor = t["sel"] if on else ft.colors.TRANSPARENT
            icon_c.color = t["accent"] if on else t["off"]
            text_c.color = t["on"] if on else t["off"]
            text_c.weight = ft.FontWeight.W_600 if on else ft.FontWeight.W_400
            indicator.bgcolor = t["accent"] if on else ft.colors.TRANSPARENT
        self.bar.bgcolor = t["bar"]
        self.bar.border = ft.border.only(top=ft.BorderSide(1, t["bar_line"]))
        for btn in self._tools:
            btn.icon_color = t["off"]
        self._launch.bgcolor = t["sel"] if self._panel_open else ft.colors.TRANSPARENT

    def set_panel_open(self, on: bool):
        """面板展开时，启动按钮获得与选中 Tab 相同的胶囊底。"""
        t = tokens(self.page)
        self._panel_open = on
        self._launch.bgcolor = t["sel"] if on else ft.colors.TRANSPARENT
