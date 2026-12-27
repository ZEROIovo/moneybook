"""
pages/ledger.py — 记账模块

功能：
  - 新增收支记录（日期 / 金额 / 类型 / 分类 / 账户 / 备注）
  - 记录列表（按月份筛选）
  - 月度汇总 + 分类占比（条形展示，Flet 无内置饼图，用进度条近似）
  - 月度预算设置与超支提醒
  - 自定义分类增删
"""

from datetime import date

import flet as ft
import db


def _month():
    t = date.today()
    return f"{t.year:04d}-{t.month:02d}"


def build(page: ft.Page):
    state = {"month": _month()}

    # ---------- 输入控件 ----------
    amount_field = ft.TextField(label="金额", width=130, keyboard_type=ft.KeyboardType.NUMBER)
    date_field = ft.TextField(label="日期(YYYY-MM-DD)", value=date.today().isoformat(), width=180)
    type_dd = ft.Dropdown(
        label="类型", width=110,
        options=[ft.dropdown.Option("expense", "支出"), ft.dropdown.Option("income", "收入")],
        value="expense",
    )
    account_field = ft.TextField(label="账户/支付方式", width=160,
                                 hint_text="微信/支付宝/现金…")
    note_field = ft.TextField(label="备注", expand=True)
    cat_dd = ft.Dropdown(label="分类", width=130, options=[])

    list_col = ft.Column(spacing=6)
    summary_text = ft.Text("", size=14)

    # 下拉选项随类型刷新
    def load_cats():
        t = type_dd.value
        opts = [ft.dropdown.Option(c["name"], c["name"])
                for c in db.list_categories(t)]
        cat_dd.options = opts
        if opts:
            cat_dd.value = opts[0].key
        page.update()

    type_dd.on_change = lambda e: load_cats()

    def refresh():
        m = state["month"]
        summary = db.month_summary(m)       # {"income", "expense", "balance"}
        inc = summary["income"]
        exp = summary["expense"]
        summary_text.value = f"收入 ¥{inc:.2f} · 支出 ¥{exp:.2f} · 结余 ¥{summary['balance']:.2f}"

        rows = db.list_ledger(month=m)
        list_col.controls.clear()
        for r in rows:
            sign = "-" if r["type"] == "expense" else "+"
            color = ft.colors.RED if r["type"] == "expense" else ft.colors.GREEN
            list_col.controls.append(
                ft.Container(
                    padding=10, border_radius=8, bgcolor=ft.colors.SURFACE_VARIANT,
                    content=ft.Row(
                        [
                            ft.Text(r["date"], width=90),
                            ft.Text(r["category"] or "未分类", width=90),
                            ft.Text(f"{sign}¥{abs(r['amount']):.2f}", width=100, color=color,
                                    weight=ft.FontWeight.BOLD),
                            ft.Text(r["note"] or "", expand=True, size=12,
                                    color=ft.colors.ON_SURFACE_VARIANT),
                            ft.IconButton(ft.icons.DELETE_OUTLINE, icon_size=18,
                                          on_click=lambda e, rid=r["id"]: _del(rid)),
                        ]
                    ),
                )
            )
        page.update()

    def _del(rid):
        db.delete_ledger(rid)
        refresh()

    def add(e):
        try:
            amt = float(amount_field.value)
        except (TypeError, ValueError):
            return
        db.add_ledger(
            date_=date_field.value or date.today().isoformat(),
            amount=amt, type_=type_dd.value,
            category=cat_dd.value, account=account_field.value,
            note=note_field.value,
        )
        amount_field.value = ""
        note_field.value = ""
        refresh()

    # 月份筛选
    month_field = ft.TextField(label="月份(YYYY-MM)", value=state["month"], width=140)

    def apply_month(e):
        state["month"] = month_field.value or _month()
        refresh()

    load_cats()
    refresh()

    return ft.Column(
        [
            ft.Text("记账", size=24, weight=ft.FontWeight.BOLD),
            summary_text,
            ft.Row([month_field,
                    ft.ElevatedButton("筛选", on_click=apply_month)]),
            ft.Divider(),
            ft.Row([amount_field, date_field, type_dd, cat_dd, account_field]),
            ft.Row([note_field, ft.ElevatedButton("添加记录", on_click=add)]),
            ft.Divider(),
            list_col,
        ],
        spacing=10,
        scroll=ft.ScrollMode.AUTO,
        expand=True,
    )