"""
ui/charts.py — 分类占比：饼图 / 横向条形（P-07 / P-16）

规则（《M2-UI设计.md》v0.4 §12）：
  - 分类 ≤7：全部展示；>7：Top 6 + 「其他（N 类）」，最多 7 项；
  - 百分比 = 金额 / 支出总额，最大余数法取整，展示合计恒为 100%；
  - 非零但 <1% 显示「<1%」；
  - 颜色按金额排名取皮肤 chart 1–7，「其他」固定暖灰；
  - 0.24.1 的 PieChart 无原生图例/逐扇区 tooltip → 自建图例与行 tooltip；
  - 只替换图表区，不重查数据、不重建页面（切换偏好在 CategoryBreakdown 内完成）。
"""

from __future__ import annotations

import flet as ft

from ui import skin as skin_mod
from utils import i18n

OTHER_TOP_N = 6


# ---------------------------------------------------------------
# 纯逻辑（可单测，不依赖页面）
# ---------------------------------------------------------------

def format_money(value) -> str:
    """¥1,234.50（图表/列表统一格式）。"""
    return "¥%s" % format(float(value or 0), ",.2f")


def largest_remainder(amounts) -> list[int]:
    """按金额占比取整到 100%，余数按小数部分从大到小分配（稳定：同余按原序）。"""
    values = [max(0.0, float(v or 0)) for v in amounts]
    total = sum(values)
    if total <= 0:
        return [0 for _ in values]
    raw = [v * 100.0 / total for v in values]
    floors = [int(x) for x in raw]
    remainder = 100 - sum(floors)
    order = sorted(range(len(raw)), key=lambda i: (-(raw[i] - floors[i]), i))
    for i in order[:max(0, remainder)]:
        floors[i] += 1
    return floors


def prepare_rows(items, skin, top_n: int = OTHER_TOP_N) -> list[dict]:
    """把 [{'category','amount','count'}] 整理成图表行（含颜色/百分比/tooltip）。"""
    clean = []
    for item in items or []:
        amount = float(item.get("amount") or 0)
        if amount <= 0:
            continue
        clean.append({
            "category": item.get("category") or "未分类",
            "amount": amount,
            "count": int(item.get("count") or 0),
        })
    clean.sort(key=lambda x: (-x["amount"], x["category"]))

    rows = []
    if len(clean) > top_n + 1:                     # >7 → Top 6 + 其他
        head, rest = clean[:top_n], clean[top_n:]
        rows.extend(head)
        rows.append({
            "category": i18n.t("chart.other", "其他（{n} 类）").format(n=len(rest)),
            "amount": sum(x["amount"] for x in rest),
            "count": sum(x["count"] for x in rest),
            "_is_other": True,
        })
    else:
        rows.extend(clean)

    total = sum(r["amount"] for r in rows)
    pcts = largest_remainder([r["amount"] for r in rows])
    for idx, row in enumerate(rows):
        amount = row["amount"]
        pct = pcts[idx] if idx < len(pcts) else 0
        real = (amount / total * 100.0) if total else 0.0
        is_other = bool(row.pop("_is_other", False))
        row.update({
            "pct": pct,
            "pct_real": real,
            "pct_text": "<1%" if amount > 0 and pct == 0 else "%d%%" % pct,
            "color": skin.chart_other if is_other else skin.chart[idx],
            "is_other": is_other,
            "tooltip": i18n.t(
                "chart.legend.tip", "{category} {amount} · {pct}% · {count} 笔"
            ).format(category=row["category"], amount=format_money(amount),
                     pct=format(real, ".1f"), count=row["count"]),
        })
    return rows


# ---------------------------------------------------------------
# 图表切换控件（自绘，不用 SegmentedButton —— D20）
# ---------------------------------------------------------------

class ChartToggle:
    """56×26 胶囊，两枚 26×26 图标按钮；只换图表区，不重查/不重建。"""

    def __init__(self, skin, mode: str, on_change):
        self.skin = skin
        self.mode = "bar" if mode == "bar" else "pie"
        self.on_change = on_change
        self._buttons = {}
        self.control = ft.Container(
            width=56, height=26, bgcolor=skin.input_bg,
            border_radius=ft.border_radius.all(999),
            padding=ft.padding.all(0),
            content=ft.Row(
                [self._button("pie", ft.icons.PIE_CHART_OUTLINE, i18n.t("chart.pie", "饼图")),
                 self._button("bar", ft.icons.BAR_CHART, i18n.t("chart.bar", "横向条形"))],
                spacing=0, alignment=ft.MainAxisAlignment.CENTER,
            ),
        )
        self._sync()

    def _button(self, mode, icon, tooltip):
        hit = ft.Container(
            width=26, height=26, border_radius=ft.border_radius.all(999),
            alignment=ft.alignment.center, tooltip=tooltip, ink=True,
            on_click=lambda e, m=mode: self._pick(m),
            content=ft.Icon(icon, size=16),
        )
        self._buttons[mode] = hit
        return hit

    def _pick(self, mode):
        if mode == self.mode:
            return
        self.mode = mode
        self._sync()
        if self.on_change:
            self.on_change(mode)

    def _sync(self):
        for mode, hit in self._buttons.items():
            active = mode == self.mode
            hit.bgcolor = self.skin.accent_tint if active else None
            hit.content.color = self.skin.accent if active else self.skin.text3


# ---------------------------------------------------------------
# 饼图 + 自建图例
# ---------------------------------------------------------------

def _legend_row(row, skin, clickable: bool, on_pick):
    hover_bg = {"on": False}

    def on_hover(e):
        hover_bg["on"] = e.data == "true"
        box.bgcolor = skin.panel_hover if (hover_bg["on"] and clickable) else None
        box.update()

    def on_click(e):
        if clickable and on_pick:
            on_pick(row["category"])

    box = ft.Container(
        height=24, border_radius=ft.border_radius.all(8),
        padding=ft.padding.symmetric(horizontal=4),
        tooltip=row["tooltip"],
        on_click=on_click if clickable else None,
        on_hover=on_hover if clickable else None,
        ink=clickable,
        content=ft.Row(
            [
                ft.Container(width=10, height=10, border_radius=ft.border_radius.all(3),
                             bgcolor=row["color"]),
                ft.Text(row["category"], size=12, color=skin.text, max_lines=1,
                        overflow=ft.TextOverflow.ELLIPSIS, expand=True),
                ft.Container(width=44, alignment=ft.alignment.center_right,
                             content=ft.Text(row["pct_text"], size=12,
                                             color=skin.text2, text_align=ft.TextAlign.RIGHT)),
                ft.Container(width=72, alignment=ft.alignment.center_right,
                             content=ft.Text(format_money(row["amount"]), size=12,
                                             color=skin.text2, text_align=ft.TextAlign.RIGHT)),
            ],
            spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
    )
    return box


def pie_breakdown(rows, total, skin, readonly: bool, on_pick, compact: bool = False,
                  size: int = 168):
    """环形饼图 + 右侧（窄屏下方）自建图例。

    Flet 0.24.1 的 PieChart 实际按 300×300 绘制（width/height 不生效，radius 为
    百分比），因此用 300 画布 + 240 裁剪框：圆环外径 = size（默认 168），
    画布左上对齐，圆环中心落在 (150,150)。
    """
    chart_side = 300
    box_side = size + 72                     # 168 + 72 = 240，刚好容纳外环

    def on_chart_event(e):
        if readonly or not on_pick:
            return
        if getattr(getattr(e, "type", None), "name", "") != "TAP_UP":
            return
        idx = getattr(e, "section_index", -1)
        if 0 <= idx < len(rows):
            row = rows[idx]
            if not row["is_other"]:
                on_pick(row["category"])

    sections = []
    for row in rows:
        sections.append(ft.PieChartSection(
            value=row["amount"],
            radius=size / 3.0,               # 300 画布下 56 ≈ 168 外径
            color=row["color"],
            title=row["pct_text"] if row["pct_real"] >= 8 else None,
            title_style=ft.TextStyle(
                size=11, weight=ft.FontWeight.BOLD, color=skin.chart_label),
            title_position=0.78,
        ))

    chart = ft.PieChart(
        sections=sections, sections_space=2, center_space_radius=56,
        start_degree_offset=-90, width=chart_side, height=chart_side,
        on_chart_event=on_chart_event if not readonly else None,
    )
    center = ft.Container(
        width=size, height=size,
        left=chart_side / 2 - size / 2, top=chart_side / 2 - size / 2,
        alignment=ft.alignment.center,
        content=ft.Column(
            [
                ft.Text(i18n.t("chart.month_expense", "本月支出"), size=10,
                        color=skin.text2),
                ft.Text(format_money(total), size=18,
                        weight=ft.FontWeight.W_600, color=skin.text),
            ],
            spacing=2, alignment=ft.MainAxisAlignment.CENTER,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
        ),
    )
    donut = ft.Container(
        width=box_side, height=box_side,
        clip_behavior=ft.ClipBehavior.HARD_EDGE,
        content=ft.Stack(
            [ft.Container(width=chart_side, height=chart_side, content=chart), center],
            width=box_side, height=box_side, clip_behavior=ft.ClipBehavior.HARD_EDGE),
    )

    legend = ft.Column(
        [_legend_row(row, skin, not readonly and not row["is_other"], on_pick)
         for row in rows],
        spacing=0,
    )
    if compact:
        return ft.Column([ft.Row([donut], alignment=ft.MainAxisAlignment.CENTER),
                          legend], spacing=8)
    return ft.Row([donut, ft.Container(width=16), legend],
                  spacing=0, vertical_alignment=ft.CrossAxisAlignment.CENTER)


# ---------------------------------------------------------------
# 横向条形
# ---------------------------------------------------------------

def _bar_row(row, skin, max_amount, readonly: bool, on_pick, label_width: int,
             show_amount: bool):
    clickable = not readonly and not row["is_other"]
    ratio = (row["amount"] / max_amount) if max_amount else 0.0
    bar_value = max(ratio, 0.02) if row["amount"] > 0 else 0.0

    def on_click(e):
        if clickable and on_pick:
            on_pick(row["category"])

    def on_hover(e):
        box.bgcolor = skin.panel_hover if (e.data == "true" and clickable) else None
        box.update()

    cells = [
        ft.Container(width=label_width, content=ft.Text(
            row["category"], size=12, color=skin.text, max_lines=1,
            overflow=ft.TextOverflow.ELLIPSIS, tooltip=row["tooltip"])),
        ft.Container(
            expand=True,
            content=ft.ProgressBar(
                value=bar_value, bar_height=8, color=row["color"],
                bgcolor=skin.chart_track, border_radius=ft.border_radius.all(999),
                expand=True),
        ),
        ft.Container(width=44, alignment=ft.alignment.center_right, content=ft.Text(
            row["pct_text"], size=12, color=skin.text2, text_align=ft.TextAlign.RIGHT)),
    ]
    if show_amount:
        cells.append(ft.Container(
            width=72, alignment=ft.alignment.center_right,
            content=ft.Text(format_money(row["amount"]), size=12,
                            color=skin.text2, text_align=ft.TextAlign.RIGHT)))

    box = ft.Container(
        height=28, border_radius=ft.border_radius.all(8),
        padding=ft.padding.symmetric(horizontal=4), tooltip=row["tooltip"],
        on_click=on_click if clickable else None,
        on_hover=on_hover if clickable else None, ink=clickable,
        content=ft.Row(cells, spacing=8,
                       vertical_alignment=ft.CrossAxisAlignment.CENTER),
    )
    return box


def bar_breakdown(rows, skin, readonly: bool, on_pick, label_width: int = 120,
                  show_amount: bool = True):
    max_amount = max((r["amount"] for r in rows), default=0.0)
    return ft.Column(
        [_bar_row(r, skin, max_amount, readonly, on_pick, label_width, show_amount)
         for r in rows],
        spacing=0,
    )


# ---------------------------------------------------------------
# 区块容器：标题 + 切换 + 总额 + 图（两页共用）
# ---------------------------------------------------------------

class CategoryBreakdown:
    """分类占比区块。空态隐藏切换；切换只替换 body，不重查/不重建。"""

    def __init__(self, page, items, skin, readonly: bool = False, on_pick=None,
                 compact: bool = False, height: int = 240):
        self.page = page
        self.skin = skin
        self.readonly = readonly
        self.on_pick = on_pick
        self.compact = compact
        self.height = height
        self.rows = prepare_rows(items, skin)
        self.total = sum(r["amount"] for r in self.rows)
        self.mode = skin_mod.chart_mode()
        self._toggle = None
        self._body = ft.Container(height=height)

        header_controls = [
            ft.Text(i18n.t("chart.title", "本月支出构成"), size=16,
                    weight=ft.FontWeight.W_600, color=skin.text),
        ]
        if self.total > 0:
            self._toggle = ChartToggle(self.skin, self.mode, self._switch)
            header_controls.append(self._toggle.control)
        header_controls.append(ft.Container(expand=True))
        header_controls.append(ft.Text(
            i18n.t("chart.total", "共 {amount}").format(amount=format_money(self.total)),
            size=12, color=skin.text2))

        self.control = ft.Column(
            [ft.Row(header_controls, spacing=8,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER),
             self._body],
            spacing=12,
        )
        self._render_body()

    def _render_body(self):
        if self.total <= 0:
            from ui import components
            self._body.content = components.empty_state(
                self.skin, ft.icons.PIE_CHART_OUTLINE, i18n.t("chart.empty", "本月还没有支出"),
                i18n.t("chart.empty_hint", "记一笔后这里显示分类占比"))
            return
        if self.mode == "bar":
            self._body.content = bar_breakdown(
                self.rows, self.skin, self.readonly, self.on_pick,
                label_width=96 if self.compact else 120,
                show_amount=not self.compact)
        else:
            self._body.content = pie_breakdown(
                self.rows, self.total, self.skin, self.readonly, self.on_pick,
                compact=self.compact)

    def _switch(self, mode):
        self.mode = mode
        skin_mod.set_chart_mode(mode)
        self._render_body()
        self._body.update()
