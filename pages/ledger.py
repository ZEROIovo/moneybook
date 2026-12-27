"""
pages/ledger.py — 记账模块

功能：
  - 新增收支记录（日期 / 金额 / 类型 / 分类 / 账户 / 备注）
  - 记录列表（按月份筛选）
  - 月度汇总 + 分类占比（条形展示，Flet 无内置饼图，用进度条近似）
  - 月度预算设置与超支提醒
  - 自定义分类增删

M2 说明：数据层已支持标签 / 凭证图片 / 分类软删除 / 分类占比 / CSV 导出
（db.add_ledger(tags=...)、db.category_share()、utils.export.export_ledger_csv()），
本页视觉布局待《M2-UI设计.md》交付后再改，这里只把校验与错误提示接上。
"""

from datetime import date

import flet as ft
import db


def _month():
    t = date.today()
    return f"{t.year:04d}-{t.month:02d}"


def build(page: ft.Page):
    state = {"month": _month()}

    def _toast(msg, error=True):
        """可见提示：校验失败等用户可见的错误统一走 SnackBar。"""
        page.snack_bar = ft.SnackBar(
            ft.Text(msg), bgcolor=ft.colors.RED_400 if error else None)
        page.snack_bar.open = True
        page.update()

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

    # 下拉选项随类型刷新（只列启用中的分类）
    def load_cats():
        t = type_dd.value
        opts = [ft.dropdown.Option(c["name"], c["name"])
                for c in db.list_categories(t)]
        cat_dd.options = opts
        cat_dd.value = opts[0].key if opts else None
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
        # 默认保留凭证图片（安全侧）；「一并删除图片」勾选框等 M2-UI 设计稿定稿后接入
        db.delete_ledger(rid)
        refresh()

    def add(e):
        # 金额 > 0、日期格式在数据层统一校验，失败给出可见提示且不落库
        try:
            db.add_ledger(
                date_=date_field.value or date.today().isoformat(),
                amount=amount_field.value, type_=type_dd.value,
                category=cat_dd.value, account=account_field.value,
                note=note_field.value,
            )
        except db.ValidationError as exc:
            _toast(str(exc))
            return
        amount_field.value = ""
        note_field.value = ""
        refresh()

    # 月份筛选
    month_field = ft.TextField(label="月份(YYYY-MM)", value=state["month"], width=140)

    def apply_month(e):
        try:
            state["month"] = db.parse_month(month_field.value or _month())
        except db.ValidationError as exc:
            _toast(str(exc))
            return
        month_field.value = state["month"]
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