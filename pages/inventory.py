"""
pages/inventory.py — 库存模块（三合一）

  - 囤货：数量、单位、低库存阈值 → 快没了的提醒
  - 物品清单：名称、位置、备注 → "我有什么东西"
  - 借还记录：借给谁、借出日期、是否已还
"""

from datetime import date

import flet as ft
import db


def build(page: ft.Page):
    # ---------- 字段 ----------
    name_f = ft.TextField(label="名称", width=150)
    qty_f = ft.TextField(label="数量", width=90, keyboard_type=ft.KeyboardType.NUMBER, value="0")
    unit_f = ft.TextField(label="单位", width=80, hint_text="瓶/包/个")
    loc_f = ft.TextField(label="位置", width=140, hint_text="抽屉/书包")
    low_f = ft.TextField(label="低库存阈值", width=110, keyboard_type=ft.KeyboardType.NUMBER, value="1")
    note_f = ft.TextField(label="备注", expand=True)

    list_col = ft.Column(spacing=6)
    warn_text = ft.Text("", size=13, color=ft.colors.ORANGE)

    def refresh():
        low = db.low_stock_items()
        warn_text.value = f"⚠ 低库存提醒：{len(low)} 项" if low else ""
        list_col.controls.clear()
        for it in db.list_inventory():
            is_low = it["quantity"] <= (it["low_stock"] or 0)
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

    refresh()

    return ft.Column(
        [
            ft.Text("库存", size=24, weight=ft.FontWeight.BOLD),
            warn_text,
            ft.Divider(),
            ft.Row([name_f, qty_f, unit_f, loc_f, low_f]),
            ft.Row([note_f, ft.ElevatedButton("添加物品", on_click=add)]),
            ft.Divider(),
            list_col,
        ],
        spacing=10,
        scroll=ft.ScrollMode.AUTO,
        expand=True,
    )