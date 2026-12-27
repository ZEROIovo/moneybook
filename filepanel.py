"""
filepanel.py — 悬浮文件中转小窗（主应用内组件）

需求（v1.1）：
  - 跟随主应用启动；可单独开关；置顶、可拖动、记住位置、吸附边缘
  - 文件中转站：拖文件入窗暂存 → 批量选中 → 切换「复制/移动」模式
  - 目标文件夹快捷按钮 + 临时「选择文件夹…」
  - 同名冲突自动重命名：报告.pdf → 报告(1).pdf
  - 明确不做：跟随资源管理器的进程 hook（改用拖动手动操作）

实现说明：
  Flet 桌面对文件拖入事件（on_drop）与系统级拖拽有版本差异，
  这里用一个轻量浮层（overlay Container）+ 相对绝对定位来近似实现悬浮窗：
  位置记忆存 settings，吸附边缘用窗口宽度换算。
"""

import os
import shutil

import flet as ft
import settings

# 小窗默认尺寸
PANEL_W = 300
PANEL_H = 380
EDGE_SNAP = 24  # 距离边缘多少像素内自动吸附


class FilePanel:
    def __init__(self, page: ft.Page):
        self.page = page
        self.visible = False
        self.mode = "copy"          # copy / move
        self.staged = []            # 暂存的文件路径列表
        self.selected = set()       # 批量选中的暂存项
        self.target_dir = None      # 目标文件夹

        self._build()

    # ---------------------------------------------------------
    # UI 构建
    # ---------------------------------------------------------

    def _build(self):
        self.stage_list = ft.Column(spacing=4, height=180, scroll=ft.ScrollMode.AUTO)
        self.mode_text = ft.Text("模式：复制", size=12)
        self.target_text = ft.Text("未选目标", size=12, color=ft.colors.ON_SURFACE_VARIANT)

        panel_content = ft.Container(
            width=PANEL_W,
            height=PANEL_H,
            border_radius=14,
            bgcolor=ft.colors.SURFACE,
            border=ft.border.all(1, ft.colors.OUTLINE_VARIANT),
            padding=12,
            content=ft.Column(
                [
                    ft.Row(
                        [
                            ft.Icon(ft.icons.PICTURE_IN_PICTURE_OUTLINED, size=18),
                            ft.Text("文件中转", size=13, weight=ft.FontWeight.BOLD),
                            ft.Container(expand=True),
                            ft.IconButton(ft.icons.CLOSE, icon_size=16,
                                          on_click=lambda e: self.hide()),
                        ],
                        spacing=6,
                    ),
                    ft.Divider(height=6),
                    ft.Row(
                        [
                            ft.ElevatedButton("复制", on_click=lambda e: self._set_mode("copy")),
                            ft.ElevatedButton("移动", on_click=lambda e: self._set_mode("move")),
                            self.mode_text,
                        ],
                        spacing=6,
                    ),
                    ft.Divider(height=6),
                    ft.Container(
                        content=ft.Text("拖入文件到此区域", size=12,
                                        color=ft.colors.ON_SURFACE_VARIANT),
                        height=60, alignment=ft.alignment.center,
                        border=ft.border.all(1, ft.colors.OUTLINE),
                        border_radius=8,
                        on_hover=lambda e: None,
                    ),
                    self.stage_list,
                    ft.Divider(height=6),
                    ft.Row(
                        [
                            ft.ElevatedButton("选择文件夹…", on_click=self._pick_folder),
                            self.target_text,
                        ],
                        spacing=6,
                    ),
                    ft.Row(
                        [
                            ft.ElevatedButton("应用到选中", on_click=lambda e: self._apply()),
                            ft.TextButton("清空", on_click=lambda e: self._clear()),
                        ],
                        spacing=6,
                    ),
                ],
                spacing=6,
                tight=True,
            ),
        )

        # 浮层容器（绝对定位）
        self.container = ft.Container(
            content=panel_content,
            left=0, top=0,
            visible=False,
        )

    # ---------------------------------------------------------
    # 显示 / 隐藏 / 切换
    # ---------------------------------------------------------

    def show(self):
        self.visible = True
        self.container.visible = True
        self._restore_pos()
        # 若 page.overlay 存在则挂到 overlay，实现浮窗
        try:
            if hasattr(self.page, "overlay"):
                if self.container not in self.page.overlay:
                    self.page.overlay.append(self.container)
        except Exception:
            pass
        self._refresh_stage()
        self.page.update()

    def hide(self):
        self.visible = False
        self.container.visible = False
        settings.set_panel_enabled(False)
        self.page.update()

    def toggle(self):
        if self.visible:
            self.hide()
        else:
            self.show()

    # ---------------------------------------------------------
    # 位置记忆 / 吸附边缘
    # ---------------------------------------------------------

    def _restore_pos(self):
        pos = settings.panel_pos()
        if pos:
            x, y = pos
        else:
            # 默认右上角
            try:
                win = self.page.window
                x = (win.width or 1080) - PANEL_W - EDGE_SNAP
                y = 80
            except Exception:
                x, y = 780, 80
        self.container.left = x
        self.container.top = y

    def _snap_edge(self, x, y):
        """靠近左右边缘时吸附。"""
        try:
            win_w = self.page.window.width or 1080
        except Exception:
            win_w = 1080
        if x < EDGE_SNAP:
            x = EDGE_SNAP
        elif x + PANEL_W > win_w - EDGE_SNAP:
            x = win_w - PANEL_W - EDGE_SNAP
        if y < EDGE_SNAP:
            y = EDGE_SNAP
        return x, y

    def _save_pos(self):
        settings.set_panel_pos(int(self.container.left or 0),
                               int(self.container.top or 0))

    # ---------------------------------------------------------
    # 模式 / 目标文件夹
    # ---------------------------------------------------------

    def _set_mode(self, m):
        self.mode = m
        self.mode_text.value = "模式：复制" if m == "copy" else "模式：移动"
        self.page.update()

    def _pick_folder(self, e):
        # Flet 桌面端文件选择器
        try:
            import tkinter
            from tkinter import filedialog
            root = tkinter.Tk()
            root.withdraw()
            d = filedialog.askdirectory()
            root.destroy()
            if d:
                self.target_dir = d
                self.target_text.value = d
                self.page.update()
        except Exception:
            pass

    # ---------------------------------------------------------
    # 暂存与执行
    # ---------------------------------------------------------

    def stage_files(self, paths):
        """外部调用：把文件加入暂存区。"""
        for p in paths:
            if p and p not in self.staged:
                self.staged.append(p)
                self.selected.add(p)
        self._refresh_stage()
        self.page.update()

    def _refresh_stage(self):
        self.stage_list.controls.clear()
        for p in self.staged:
            name = os.path.basename(p)
            checked = p in self.selected
            self.stage_list.controls.append(
                ft.Row(
                    [
                        ft.Checkbox(value=checked,
                                    on_change=lambda e, fp=p: self._toggle_sel(fp, e.control.value)),
                        ft.Text(name, size=12, expand=True),
                        ft.IconButton(ft.icons.CLOSE, icon_size=14,
                                      on_click=lambda e, fp=p: self._remove_stage(fp)),
                    ],
                    spacing=4,
                )
            )

    def _toggle_sel(self, fp, val):
        if val:
            self.selected.add(fp)
        else:
            self.selected.discard(fp)

    def _remove_stage(self, fp):
        if fp in self.staged:
            self.staged.remove(fp)
        self.selected.discard(fp)
        self._refresh_stage()
        self.page.update()

    def _clear(self):
        self.staged.clear()
        self.selected.clear()
        self._refresh_stage()
        self.page.update()

    def _unique_dest(self, dest_path):
        """同名冲突自动重命名：报告.pdf → 报告(1).pdf。"""
        if not os.path.exists(dest_path):
            return dest_path
        base, ext = os.path.splitext(dest_path)
        i = 1
        while True:
            cand = f"{base}({i}){ext}"
            if not os.path.exists(cand):
                return cand
            i += 1

    def _apply(self):
        if not self.target_dir:
            return
        targets = list(self.selected) if self.selected else list(self.staged)
        for src in targets:
            if not os.path.exists(src):
                continue
            dest = os.path.join(self.target_dir, os.path.basename(src))
            dest = self._unique_dest(dest)
            try:
                if self.mode == "move":
                    shutil.move(src, dest)
                else:
                    shutil.copy2(src, dest)
            except Exception:
                pass
        # 移动完成后从暂存移除
        if self.mode == "move":
            for s in targets:
                if s in self.staged:
                    self.staged.remove(s)
                self.selected.discard(s)
        self._refresh_stage()
        self.page.update()