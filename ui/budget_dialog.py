"""
ui/budget_dialog.py — 月度预算设置对话框（两页共用，§11.1）

保存 / 清除后调用 on_saved()，由页面刷新余额与预算；仪表盘在 on_show 时也会重查。
"""

from __future__ import annotations

import flet as ft

import db
from services import ledger as ledger_service
from ui import components
from utils import i18n


def open_budget_dialog(page, month, skin, on_saved=None):
    current = db.get_budget(month)
    field = components.input_field(
        skin, label="预算金额", value=("%.2f" % current) if current else "",
        keyboard_type=ft.KeyboardType.NUMBER, autofocus=True, width=260)

    current_text = ft.Text(
        "当前预算：%s" % ("¥%s" % format(current, ",.2f") if current else "未设置"),
        size=12, color=skin.text2)

    def close():
        dlg.open = False
        page.update()

    def save(e):
        try:
            amount = ledger_service.validate_amount(field.value)
        except db.ValidationError as exc:
            field.error_text = str(exc)
            page.update()
            return
        db.set_budget(month, amount)
        close()
        components.toast(page, "已保存 %s 预算" % month)
        if on_saved:
            on_saved()

    def clear(e):
        db.clear_budget(month)
        close()
        components.toast(page, "已清除 %s 预算" % month, kind="info")
        if on_saved:
            on_saved()

    actions = [ft.TextButton(i18n.t("common.cancel", "取消"), on_click=lambda e: close())]
    if current:
        actions.insert(0, ft.TextButton("清除预算", on_click=clear))
    actions.append(ft.ElevatedButton(
        i18n.t("common.save", "保存"), on_click=save,
        bgcolor=skin.accent, color=skin.on_accent))

    dlg = ft.AlertDialog(
        modal=True, bgcolor=skin.dialog,
        shape=ft.RoundedRectangleBorder(radius=20),
        title=ft.Text("设置 %s 预算" % month, size=16, weight=ft.FontWeight.W_600,
                      color=skin.text),
        content=ft.Column(
            [current_text, field,
             ft.Text("只统计支出；达到 100% 时提醒超支。", size=12, color=skin.text2)],
            spacing=12, tight=True, width=300),
        actions=actions,
    )
    page.open(dlg)
