"""
pages/dashboard.py — 仪表盘

包含：
  - 本月生活费余额专属卡片（收入 − 支出 = 剩余）
  - 本月支出 / 收入合计
  - 预算进度与超支提醒
  - 低库存提醒数量
"""

from datetime import date

import flet as ft
import db


def _month():
    t = date.today()
    return f"{t.year:04d}-{t.month:02d}"


def _card(title, value, sub=None, color=None):
    return ft.Container(
        width=260,
        padding=20,
        border_radius=14,
        bgcolor=ft.colors.SURFACE_VARIANT,
        content=ft.Column(
            [
                ft.Text(title, size=13, color=ft.colors.ON_SURFACE_VARIANT),
                ft.Text(value, size=26, weight=ft.FontWeight.BOLD,
                        color=color or ft.colors.ON_SURFACE),
                ft.Text(sub or "", size=12, color=ft.colors.ON_SURFACE_VARIANT),
            ],
            spacing=4,
        ),
    )


def build(page: ft.Page):
    m = _month()
    summary = db.month_summary(m)           # {"income", "expense", "balance"}
    inc = summary["income"]
    exp = summary["expense"]
    remain = summary["balance"]
    status = db.budget_status(m)            # 预算/已用/占比/是否超支统一由数据层算
    low = db.low_stock_items()

    # 生活费余额卡片
    balance_card = _card(
        "本月生活费余额", f"¥ {remain:.2f}",
        f"收入 ¥{inc:.2f} · 支出 ¥{exp:.2f}",
        color=ft.colors.GREEN if remain >= 0 else ft.colors.RED,
    )

    cards = [balance_card]

    # 预算进度
    budget = status["budget"]
    if budget and budget > 0:
        ratio = min(status["ratio"], 1.0)
        over = status["over"]
        cards.append(
            ft.Container(
                width=260, padding=20, border_radius=14,
                bgcolor=ft.colors.SURFACE_VARIANT,
                content=ft.Column(
                    [
                        ft.Text("本月预算", size=13, color=ft.colors.ON_SURFACE_VARIANT),
                        ft.Text(f"¥{exp:.2f} / ¥{budget:.2f}", size=16,
                                weight=ft.FontWeight.BOLD),
                        ft.ProgressBar(value=ratio, color=ft.colors.RED if over else ft.colors.PRIMARY),
                        ft.Text("已超支 ⚠" if over else f"还剩 ¥{status['remaining']:.2f}",
                                size=12, color=ft.colors.RED if over else ft.colors.ON_SURFACE_VARIANT),
                    ],
                    spacing=6,
                ),
            )
        )

    # 低库存提醒
    cards.append(
        _card("库存预警", f"{len(low)} 项", "需要补货",
              color=ft.colors.ORANGE if low else ft.colors.ON_SURFACE),
    )

    return ft.Column(
        [
            ft.Text("仪表盘", size=24, weight=ft.FontWeight.BOLD),
            ft.Row(cards, wrap=True, spacing=16),
            ft.Divider(height=24),
            ft.Text("提示：记账页可查看分类占比饼图；库存页查看预警明细。",
                    size=13, color=ft.colors.ON_SURFACE_VARIANT),
        ],
        spacing=16,
        scroll=ft.ScrollMode.AUTO,
        expand=True,
    )