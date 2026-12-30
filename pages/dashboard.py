"""
pages/dashboard.py — 仪表盘（《M2-UI设计.md》v0.4 第 14 节）

结构：
  月份 / 数据仅保存在本机
  → 本月生活费余额（56px）
  → 生活费节奏条「今天还能花多少」（需求 v1.3 §12.3）
  → 预算 / 库存 两行指标（无卡片）
  → 待办小组件（v5 `todo`：最近 5 条未完成，可勾选完成 / 删除 / 回车新增）
  → 本月支出构成（默认饼图，可切横向条形）

P-10 A：M2 四个区块都不做跨页跳转；图表只读，点击扇区不换页。
待办不进导航：6 个 Tab 已占满底栏，最小窗口宽（900）再加第 7 个会挤。
"""

from __future__ import annotations

from datetime import date

import flet as ft

import db
import settings
from ui import charts, components
from ui import skin as skin_mod
from ui.budget_dialog import open_budget_dialog
from utils import i18n

_PAGE_CTX = {}


def _month() -> str:
    today = date.today()
    return "%04d-%02d" % (today.year, today.month)


def _month_label(month: str) -> str:
    return "%s 年 %02d 月" % (month[:4], int(month[5:]))


def _money(value) -> str:
    return "¥%s" % format(float(value or 0), ",.2f")


def on_show(page):
    ctx = _PAGE_CTX.get(page)
    if ctx:
        ctx["refresh"]()


def build(page: ft.Page):
    skin = skin_mod.current()
    try:
        page._mb_skin = skin
    except Exception:
        pass
    month = _month()

    month_text = ft.Text(_month_label(month), size=13, color=skin.text2)
    header = ft.Row(
        [month_text, ft.Container(expand=True),
         ft.Text(i18n.t("shell.local_only", "数据仅保存在本机"), size=12,
                 color=skin.text3)],
        spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER)

    balance_value = ft.Text("¥0.00", size=56, weight=ft.FontWeight.BOLD,
                            color=skin.text)
    balance_hint = ft.Text("", size=12, color=skin.text2)
    balance_block = ft.Column([
        ft.Text(i18n.t("dashboard.balance", "本月生活费余额"), size=12,
                color=skin.text2),
        balance_value,
        balance_hint,
    ], spacing=4)

    rhythm_host = ft.Container()
    budget_host = ft.Container()
    inventory_host = ft.Container()
    todo_host = ft.Container()

    def open_budget():
        open_budget_dialog(page, month, skin, on_saved=lambda: refresh())

    # ---------- 待办小组件（v5 `todo`，不做独立页面）----------
    todo_input = components.input_field(
        skin, expand=True, hint_text="加一条待办，回车保存", text_size=13,
        on_submit=lambda e: add_todo())

    def _toggle_todo(todo_id, checkbox):
        db.set_todo_done(todo_id, bool(checkbox.value))
        refresh_todos()

    def _delete_todo(todo_id):
        db.delete_todo(todo_id)
        refresh_todos()

    def add_todo():
        text = (todo_input.value or "").strip()
        if not text:
            return
        db.add_todo(text)
        todo_input.value = ""
        refresh_todos()

    def _todo_row(todo):
        due = todo.get("due_date") or ""
        overdue = bool(due) and due < date.today().isoformat()
        box = ft.Checkbox(value=False)
        box.on_change = lambda e, i=todo["id"], b=box: _toggle_todo(i, b)
        controls = [
            box,
            ft.Text(todo["text"], size=13, color=skin.text, expand=True,
                    max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
        ]
        if due:
            controls.append(ft.Text(due, size=11,
                                    color=skin.danger if overdue else skin.text3))
        controls.append(ft.IconButton(
            ft.icons.CLOSE, icon_size=16, icon_color=skin.text3, tooltip="删除待办",
            on_click=lambda e, i=todo["id"]: _delete_todo(i)))
        return ft.Row(controls, spacing=6,
                      vertical_alignment=ft.CrossAxisAlignment.CENTER)

    def refresh_todos():
        todos = db.list_todos(limit=5)
        stats = db.todo_stats()
        rows = [_todo_row(t) for t in todos]
        if not rows:
            rows = [ft.Text("暂无待办。想到什么就先记下来。", size=12, color=skin.text3)]
        title = "待办"
        if stats["total"]:
            title += " %d/%d" % (stats["done"], stats["total"])
        todo_host.content = components.entry_panel(skin, title, ft.Column([
            ft.Row([
                todo_input,
                ft.IconButton(ft.icons.ADD, icon_size=18, icon_color=skin.accent,
                              tooltip="添加待办", on_click=lambda e: add_todo()),
            ], spacing=6, vertical_alignment=ft.CrossAxisAlignment.CENTER),
            ft.Column(rows, spacing=2),
        ], spacing=8))

    def refresh():
        summary = db.month_summary(month)
        balance = summary["balance"]
        balance_value.value = _money(balance)
        balance_value.color = skin.danger if balance < 0 else skin.accent
        balance_hint.value = "收入 +%s    支出 −%s" % (
            _money(summary["income"]), _money(summary["expense"]))

        budget_host.content = components.budget_line(
            skin, db.budget_status(month), on_set=open_budget)

        # 节奏条：按 today 现算，跨天 / 跨月下次刷新自动重算（需求 v1.3 §12.3）
        if settings.rhythm_enabled():
            rhythm_host.content = components.rhythm_bar(
                skin, db.rhythm_status(basis=settings.rhythm_basis()),
                show_formula=settings.rhythm_show_formula())
            rhythm_host.visible = True
        else:
            rhythm_host.content = None
            rhythm_host.visible = False

        low = db.low_stock_items()
        low_color = skin.accent if low else skin.text2
        inventory_host.content = ft.Column([
            ft.Text(i18n.t("dashboard.inventory", "库存预警"), size=12,
                    color=skin.text2),
            ft.Text("%d 项" % len(low), size=22, weight=ft.FontWeight.W_600,
                    color=low_color),
            ft.Text("需要补货" if low else i18n.t("dashboard.inventory_ok", "库存充足"),
                    size=12, color=skin.text2),
        ], spacing=4)

        items = db.category_breakdown_with_counts(month)
        breakdown = charts.CategoryBreakdown(
            page, items, skin, readonly=True, on_pick=None)
        chart_host.content = ft.Column([
            breakdown.control,
            ft.Text(i18n.t("chart.readonly_hint", "完整视图与筛选在「记账」页"),
                    size=11, color=skin.text3),
        ], spacing=8)
        refresh_todos()
        page.update()

    chart_host = ft.Container()

    root = ft.Column(
        [header,
         balance_block,
         rhythm_host,
         ft.ResponsiveRow([
             ft.Container(budget_host, col={"sm": 12, "md": 6}),
             ft.Container(inventory_host, col={"sm": 12, "md": 6}),
         ], spacing=24, run_spacing=16),
         todo_host,
         chart_host],
        spacing=32, scroll=ft.ScrollMode.AUTO, expand=True)

    refresh()
    _PAGE_CTX[page] = {"refresh": refresh}
    return root
