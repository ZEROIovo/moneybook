"""
ui/charts.py — 分类占比：环形图 / 横向条形（P-07 / P-16）

规则（《M2-UI设计.md》v0.4 §12，2026-12-27 视觉重做）：
  - 分类 ≤7：全部展示；>7：Top 6 + 「其他（N 类）」，最多 7 项；
  - 百分比 = 金额 / 支出总额，最大余数法取整，展示合计恒为 100%；
  - 非零但 <1% 显示「<1%」；
  - 默认色按金额排名取皮肤 chart 1–7，「其他」固定暖灰；
  - 用户自定义配色存 setting.ui_chart_palette（7 个分类色 + 其他），
    记账页与仪表盘共用，恢复默认即清空该设置；
  - 环形图用 flet.canvas 自绘：环形 + 细引线 + 图外「分类名 百分比」；
    标签按左右两栏分布并做防重叠挤压，窄窗口下自动缩半径并省略长名；
  - 图下统一分类列表：色块 + 名称 + 横向条 + 金额（记账页可点击筛选）；
  - 保留饼图 / 横向条形切换，偏好存 setting.ui_breakdown_chart。
"""

from __future__ import annotations

import asyncio
import math
import time

import flet as ft
import flet.canvas as cv

import settings
from ui import skin as skin_mod
from utils import i18n

OTHER_TOP_N = 6
PIE_START = -90.0
LABEL_GAP = 24.0
LABEL_FONT_SIZE = 11
CHART_HEIGHT = 250
MAX_CHART_WIDTH = 440
MIN_CHART_WIDTH = 200
LINE_ALPHA = "77"

# 悬停 / 按下视觉参数（2026-12-27 交互补充）
HOVER_GROW = 6.0            # 悬停扇区外半径 +6px
HOVER_LIGHTEN = 0.06        # 悬停颜色提亮 6%
HOVER_OTHER_ALPHA = 0.74    # 其他扇区 alpha（柔化对比）
PRESS_SHRINK = 3.0          # 按下外半径 -3px
PRESS_DARKEN = 0.06         # 按下颜色压暗 6%
HOVER_MS = 260              # 悬停过渡 260ms EASE_IN_OUT_CUBIC
PRESS_DOWN_MS = 160         # 按下过渡 160ms EASE_IN_OUT_CUBIC
RELEASE_MS = 440            # 松手 440ms 柔和 EASE_OUT_BACK
BACK_OVERSHOOT = 1.0        # 回弹系数，越小回弹越轻
CENTER_FADE_OUT_MS = 90     # 中心标签淡出
CENTER_FADE_IN_MS = 170     # 中心标签淡入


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


def prepare_rows(items, skin, top_n: int = OTHER_TOP_N, palette=None) -> list[dict]:
    """把 [{'category','amount','count'}] 整理成图表行（含颜色/百分比/tooltip）。

    palette=(7 个分类色, 其他色) 时优先使用自定义配色；缺省跟随皮肤。
    """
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

    colors, other_color = palette if palette else (skin.chart, skin.chart_other)
    colors = tuple(colors) or tuple(skin.chart)
    total = sum(r["amount"] for r in rows)
    pcts = largest_remainder([r["amount"] for r in rows])
    other_short = i18n.t("chart.other.short", "其他")
    has_real_other = any(r["category"] == other_short for r in rows
                         if not r.get("_is_other"))
    for idx, row in enumerate(rows):
        amount = row["amount"]
        pct = pcts[idx] if idx < len(pcts) else 0
        real = (amount / total * 100.0) if total else 0.0
        is_other = bool(row.pop("_is_other", False))
        if is_other and has_real_other:
            # 默认分类里本来就有「其他」：合成项改用「其他（N 类）」避免同名标签
            short = row["category"]
        else:
            short = other_short if is_other else row["category"]
        row.update({
            "pct": pct,
            "pct_real": real,
            "pct_text": "<1%" if amount > 0 and pct == 0 else "%d%%" % pct,
            "color": other_color if is_other else colors[min(idx, len(colors) - 1)],
            "is_other": is_other,
            "short_category": short,
            "tooltip": i18n.t(
                "chart.legend.tip", "{category} {amount} · {pct}% · {count} 笔"
            ).format(category=row["category"], amount=format_money(amount),
                     pct=format(real, ".1f"), count=row["count"]),
        })
        row["label_text"] = "%s %s" % (row["short_category"], row["pct_text"])
    return rows


def pie_slices(rows) -> list[dict]:
    """按金额把行切成从 -90° 起顺时针的扇区（mid 用于引线与标签定位）。"""
    total = sum(float(r.get("amount") or 0) for r in rows)
    if total <= 0:
        return []
    slices = []
    start = PIE_START
    for idx, row in enumerate(rows):
        sweep = float(row.get("amount") or 0) / total * 360.0
        slices.append({
            "index": idx,
            "row": row,
            "start": start,
            "sweep": sweep,
            "mid": start + sweep / 2.0,
        })
        start += sweep
    return slices


def with_alpha(color: str, alpha: str = LINE_ALPHA) -> str:
    """把 #RRGGBB/#AARRGGBB 转成指定透明度的 Flet 色值。"""
    text = str(color or "").lstrip("#")
    if len(text) == 6:
        return "#%s%s" % (alpha, text)
    if len(text) == 8:
        return "#%s%s" % (alpha, text[2:])
    return color


def with_opacity(color, opacity: float) -> str:
    """把颜色转成带 0–1 透明度的 #AARRGGBB。"""
    rgb = _hex_rgb(color)
    if rgb is None:
        return color
    alpha = int(max(0.0, min(1.0, float(opacity))) * 255 + 0.5)
    return "#%02X%02X%02X%02X" % (alpha, rgb[0], rgb[1], rgb[2])


def _hex_rgb(color):
    text = str(color or "").lstrip("#")
    if len(text) == 8:
        text = text[2:]
    if len(text) == 3:
        text = "".join(ch * 2 for ch in text)
    if len(text) != 6:
        return None
    try:
        return tuple(int(text[i:i + 2], 16) for i in (0, 2, 4))
    except ValueError:
        return None


def _mix(color, other, ratio: float) -> str:
    """把 color 向 other 混合 ratio（0–1）。"""
    first, second = _hex_rgb(color), _hex_rgb(other)
    if first is None or second is None:
        return color
    ratio = max(0.0, min(1.0, float(ratio)))
    return "#%02X%02X%02X" % tuple(
        int(round(a + (b - a) * ratio)) for a, b in zip(first, second))


def lighten(color, ratio: float = HOVER_LIGHTEN) -> str:
    return _mix(color, "#FFFFFF", ratio)


def darken(color, ratio: float = PRESS_DARKEN) -> str:
    return _mix(color, "#000000", ratio)


def ease_out_cubic(t: float) -> float:
    return 1.0 - (1.0 - t) ** 3


def ease_in_out_cubic(t: float) -> float:
    """两端都缓，起手比 EASE_OUT 更柔。"""
    if t < 0.5:
        return 4.0 * t ** 3
    return 1.0 - (-2.0 * t + 2.0) ** 3 / 2.0


def ease_out_back(t: float, overshoot: float = BACK_OVERSHOOT) -> float:
    c1 = float(overshoot)
    c3 = c1 + 1.0
    return 1.0 + c3 * (t - 1.0) ** 3 + c1 * (t - 1.0) ** 2


def _spread(values, gap: float, low: float, high: float) -> list[float]:
    """把一列标签纵向挤开：保持顺序、间距 ≥ gap，并全部落在 [low, high]。"""
    count = len(values)
    if not count:
        return []
    available = max(0.0, high - low)
    if count > 1 and (count - 1) * gap > available:
        step = available / (count - 1)
        return [low + step * i for i in range(count)]

    ys = [min(high, max(low, float(v))) for v in values]
    for i in range(1, count):
        ys[i] = max(ys[i], ys[i - 1] + gap)
    if ys[-1] > high:
        shift = ys[-1] - high
        ys = [y - shift for y in ys]
    if ys[0] < low:
        shift = low - ys[0]
        ys = [y + shift for y in ys]
    for i in range(count - 2, -1, -1):
        ys[i] = min(ys[i], ys[i + 1] - gap)
    if ys[0] < low:                                # 极端窄高比时最终兜底
        ys = [min(high, max(low, y)) for y in ys]
    return ys


def _spread_labels(items, gap, low, high):
    """items=[(y, slice)]；返回同样顺序的标签坐标列表。"""
    items.sort(key=lambda pair: pair[0])
    ys = _spread([pair[0] for pair in items], gap, low, high)
    labels = []
    for (_, slice_), y in zip(items, ys):
        labels.append({"slice": slice_, "y": y})
    return labels


def layout_pie_labels(rows, width, height: int = CHART_HEIGHT,
                      font_size: int = LABEL_FONT_SIZE,
                      max_width: int = MAX_CHART_WIDTH) -> dict:
    """计算环形图几何与左右标签位置（纯函数，测试用于验证不重叠/不出框）。"""
    width = float(width or max_width)
    draw_width = max(MIN_CHART_WIDTH, min(width, max_width))
    offset_x = (width - draw_width) / 2.0
    cx = offset_x + draw_width / 2.0
    cy = height / 2.0
    radius = min(92.0, draw_width * 0.21, height / 2.0 - 26.0)
    radius = max(34.0, radius)
    ring = max(17.0, min(25.0, radius * 0.30))

    left_end = cx - radius - 18.0
    right_end = cx + radius + 18.0
    left_x = offset_x + 4.0
    right_x = right_end + 6.0
    left_width = max(24.0, left_end - 6.0 - left_x)
    right_width = max(24.0, offset_x + draw_width - 4.0 - right_x)

    top = 12.0 + font_size * 0.7
    bottom = height - 12.0 - font_size * 0.7

    groups = {"left": [], "right": []}
    for slice_ in pie_slices(rows):
        angle = math.radians(slice_["mid"])
        side = "right" if math.cos(angle) >= 0 else "left"
        natural_y = cy + math.sin(angle) * (radius + 10.0)
        groups[side].append((min(bottom, max(top, natural_y)), slice_))

    labels = []
    for side, items in groups.items():
        for item in _spread_labels(items, LABEL_GAP, top, bottom):
            slice_ = item["slice"]
            angle = math.radians(slice_["mid"])
            y = item["y"]
            is_left = side == "left"
            labels.append({
                "index": slice_["index"],
                "row": slice_["row"],
                "side": side,
                "y": y,
                "text_x": left_x if is_left else right_x,
                "text_width": left_width if is_left else right_width,
                "text_align": (ft.TextAlign.RIGHT if is_left else ft.TextAlign.LEFT),
                "start": (cx + math.cos(angle) * radius,
                          cy + math.sin(angle) * radius),
                "elbow": (cx + math.cos(angle) * (radius + 7.0),
                          cy + math.sin(angle) * (radius + 7.0)),
                "end": (left_end if is_left else right_end, y),
            })
    labels.sort(key=lambda label: label["index"])
    return {
        "width": width,
        "draw_width": draw_width,
        "height": height,
        "center": (cx, cy),
        "radius": radius,
        "ring": ring,
        "labels": labels,
    }


def section_at_point(rows, x, y, width, height: int = CHART_HEIGHT,
                     max_width: int = MAX_CHART_WIDTH):
    """命中测试：本地坐标落在哪个扇区；圆环外/中心孔返回 None。"""
    if not rows:
        return None
    layout = layout_pie_labels(rows, width, height, max_width=max_width)
    cx, cy = layout["center"]
    radius, ring = layout["radius"], layout["ring"]
    inner = max(0.0, radius - ring)
    distance = math.hypot(float(x) - cx, float(y) - cy)
    if distance < inner - 4.0 or distance > radius + HOVER_GROW + 4.0:
        return None
    angle = (math.degrees(math.atan2(float(y) - cy, float(x) - cx))
             - PIE_START) % 360.0
    cursor = 0.0
    last = None
    for slice_ in pie_slices(rows):
        last = slice_["index"]
        cursor += max(0.0, slice_["sweep"])
        if angle < cursor:
            return slice_["index"]
    return last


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
# 环形图：canvas 自绘环形 + 细引线 + 图外标签
# ---------------------------------------------------------------

def _text_shape(x, y, text, size, color, width, align,
                weight=None, ellipsis: bool = True):
    return cv.Text(
        x=x, y=y, text=text, max_width=max(8.0, width), max_lines=1,
        ellipsis="…" if ellipsis else None, text_align=align,
        style=ft.TextStyle(size=size, color=color, weight=weight),
    )


def _sector_elements(cx, cy, outer, inner, start, sweep):
    steps = max(2, min(120, int(abs(sweep) / 2.0) + 1))
    points = []
    for i in range(steps + 1):
        angle = math.radians(start + sweep * i / steps)
        points.append((cx + math.cos(angle) * outer,
                       cy + math.sin(angle) * outer))
    for i in range(steps, -1, -1):
        angle = math.radians(start + sweep * i / steps)
        points.append((cx + math.cos(angle) * inner,
                       cy + math.sin(angle) * inner))
    elements = [cv.Path.MoveTo(*points[0])]
    elements.extend(cv.Path.LineTo(*point) for point in points[1:])
    elements.append(cv.Path.Close())
    return elements


def _sector_path(cx, cy, outer, inner, start, sweep, color):
    """用折线近似环形扇区。

    Flet 0.24.1 的 canvas.Arc 在同一 Canvas 叠加多个扇区时会串色，
    因此这里用 Path 多边形逐点绘制，颜色与角度都稳定可控。
    """
    return cv.Path(elements=_sector_elements(cx, cy, outer, inner, start, sweep),
                   paint=ft.Paint(color=color, style=ft.PaintingStyle.FILL,
                                  anti_alias=True))


def _sector_outline(cx, cy, outer, inner, start, sweep, color):
    return cv.Path(elements=_sector_elements(cx, cy, outer, inner, start, sweep),
                   paint=ft.Paint(color=color, stroke_width=1,
                                  style=ft.PaintingStyle.STROKE,
                                  anti_alias=True))


def _donut_shapes(rows, total, skin, width, hover_weights=None,
                  press_weights=None, label_index=None,
                  center_alpha=1.0) -> list:
    layout = layout_pie_labels(rows, width)
    cx, cy = layout["center"]
    radius, ring = layout["radius"], layout["ring"]
    inner = radius - ring
    count = len(rows)
    hover_weights = list(hover_weights or [0.0] * count)
    press_weights = list(press_weights or [0.0] * count)
    hover_weights += [0.0] * (count - len(hover_weights))
    press_weights += [0.0] * (count - len(press_weights))
    focus = max(hover_weights) if hover_weights else 0.0

    slices = pie_slices(rows)
    order = sorted(range(len(slices)),
                   key=lambda idx: hover_weights[idx] if idx < len(hover_weights) else 0.0)
    shapes, outlines = [], []
    for idx in order:
        slice_ = slices[idx]
        weight = hover_weights[idx] if idx < len(hover_weights) else 0.0
        pressed = press_weights[idx] if idx < len(press_weights) else 0.0
        outer = radius + HOVER_GROW * weight - PRESS_SHRINK * pressed
        outer = max(inner + 2.0, outer)
        color = lighten(slice_["row"]["color"], HOVER_LIGHTEN * weight)
        color = darken(color, PRESS_DARKEN * pressed)
        opacity = 1.0 - (1.0 - HOVER_OTHER_ALPHA) * focus * (
            1.0 - min(1.0, max(0.0, weight)))
        shapes.append(_sector_path(
            cx, cy, outer, inner, slice_["start"], slice_["sweep"],
            with_opacity(color, opacity)))
        if weight > 0.02:
            outlines.append(_sector_outline(
                cx, cy, outer, inner, slice_["start"], slice_["sweep"],
                with_opacity("#FFFFFF", 0.55 * min(1.0, weight))))

    shapes.extend(outlines)
    for label in layout["labels"]:
        shapes.append(cv.Path(
            elements=[
                cv.Path.MoveTo(*label["start"]),
                cv.Path.LineTo(*label["elbow"]),
                cv.Path.LineTo(*label["end"]),
            ],
            paint=ft.Paint(
                color=with_alpha(label["row"]["color"]), stroke_width=1,
                style=ft.PaintingStyle.STROKE, anti_alias=True),
        ))
        shapes.append(_text_shape(
            label["text_x"], label["y"] - LABEL_FONT_SIZE * 0.62,
            label["row"]["label_text"], LABEL_FONT_SIZE, skin.text,
            label["text_width"], label["text_align"]))

    center_width = inner * 1.7
    label_alpha = max(0.0, min(1.0, float(center_alpha)))
    label_text = with_opacity(skin.text, label_alpha)
    label_text2 = with_opacity(skin.text2, label_alpha)
    hover_row = None
    if label_index is not None and 0 <= label_index < count:
        hover_row = rows[label_index]
    if hover_row is None:
        shapes.append(_text_shape(
            cx - center_width / 2, cy - 22,
            i18n.t("chart.month_expense", "本月支出"), 10, label_text2,
            center_width, ft.TextAlign.CENTER, ellipsis=False))
        shapes.append(_text_shape(
            cx - center_width / 2, cy - 4,
            format_money(total), 16, label_text, center_width,
            ft.TextAlign.CENTER, weight=ft.FontWeight.W_600))
    else:
        shapes.append(_text_shape(
            cx - center_width / 2, cy - 36,
            hover_row["category"], 10, label_text2,
            center_width, ft.TextAlign.CENTER))
        shapes.append(_text_shape(
            cx - center_width / 2, cy - 16,
            format_money(hover_row["amount"]), 15, label_text, center_width,
            ft.TextAlign.CENTER, weight=ft.FontWeight.W_600))
        shapes.append(_text_shape(
            cx - center_width / 2, cy + 10,
            i18n.t("chart.center.pct", "占比 {pct}").format(
                pct=hover_row["pct_text"]), 10, label_text2,
            center_width, ft.TextAlign.CENTER, ellipsis=False))
    return shapes


class DonutChart:
    """固定宽度的环形图；支持扇区悬停/按下与图例行联动高亮。"""

    def __init__(self, rows, total, skin, width: int = MAX_CHART_WIDTH,
                 page=None):
        self.rows = rows
        self.total = total
        self.skin = skin
        self.page = page
        self.width = float(width or MAX_CHART_WIDTH)
        self._hover_index = None
        self._hover_source = None
        self._press_index = None
        self._label_index = None
        self._center_alpha = 1.0
        self._hover_weights = [0.0 for _ in rows]
        self._press_weights = [0.0 for _ in rows]
        self._hover_gen = 0
        self._press_gen = 0
        self._label_gen = 0

        self.canvas = cv.Canvas(
            shapes=_donut_shapes(rows, total, skin, self.width),
            width=self.width, height=CHART_HEIGHT,
        )
        self.gesture = ft.GestureDetector(
            content=self.canvas, mouse_cursor=ft.MouseCursor.BASIC,
            hover_interval=80,
            on_enter=self._on_enter, on_exit=self._on_exit,
            on_hover=self._on_hover,
            on_tap_down=self._on_tap_down, on_tap_up=self._on_tap_up,
        )
        self.control = ft.Row(
            [ft.Container(expand=True), self.gesture, ft.Container(expand=True)],
            spacing=0, vertical_alignment=ft.CrossAxisAlignment.CENTER)

    @property
    def hover_index(self):
        return self._hover_index

    def _redraw(self):
        self.canvas.shapes = _donut_shapes(
            self.rows, self.total, self.skin, self.width,
            self._hover_weights, self._press_weights,
            self._label_index, self._center_alpha)
        try:
            self.canvas.update()
        except Exception:                        # 未挂载/页面已关闭
            pass

    def _hit(self, e):
        x = getattr(e, "local_x", None)
        y = getattr(e, "local_y", None)
        if x is None or y is None:
            return None
        return section_at_point(self.rows, x, y, self.width)

    def _on_enter(self, e):
        # 进入图表区域后由第一帧 hover 决定扇区，避免无坐标时误判
        pass

    def _on_exit(self, e):
        self._clear_hover("chart")
        self._release_press()

    def _on_hover(self, e):
        # Flet 只有 hover 事件带本地坐标；这里仍按 section_index 变化才重绘，
        # 同一扇区内的高频 hover 直接返回。
        self._set_hover(self._hit(e), "chart")

    def _on_tap_down(self, e):
        index = self._hit(e)
        if index is None:
            return
        if index != self._hover_index:
            self._set_hover(index, "chart")
        if index == self._press_index:
            return
        self._press_index = index
        self._start_anim(
            "press", [1.0 if i == index else 0.0 for i in range(len(self.rows))],
            PRESS_DOWN_MS, ease_in_out_cubic)

    def _on_tap_up(self, e):
        self._release_press()

    def _release_press(self):
        if self._press_index is None:
            return
        self._press_index = None
        self._start_anim(
            "press", [0.0 for _ in self.rows], RELEASE_MS, ease_out_back)

    def _set_hover(self, index, source):
        if index is not None and not (0 <= index < len(self.rows)):
            index = None
        if index == self._hover_index and source == self._hover_source:
            return
        self._hover_index = index
        self._hover_source = source if index is not None else None
        targets = [1.0 if i == index else 0.0 for i in range(len(self.rows))]
        self._start_label_fade(index)
        self._start_anim("hover", targets, HOVER_MS, ease_in_out_cubic)

    def _clear_hover(self, source):
        if source is not None and self._hover_source != source:
            return
        if self._hover_index is None:
            return
        self._set_hover(None, None)

    def set_row_hover(self, index, entered: bool = True):
        """图例行悬停联动；entered=False 时只清除来自图例的悬停。"""
        if entered:
            self._set_hover(index, "row")
        else:
            self._clear_hover("row")

    def _start_anim(self, kind, targets, duration, easing):
        if kind == "hover":
            self._hover_gen += 1
            generation = self._hover_gen
            start = list(self._hover_weights)
        else:
            self._press_gen += 1
            generation = self._press_gen
            start = list(self._press_weights)

        if not self.page or not hasattr(self.page, "run_task"):
            self._set_weights(kind, targets)
            self._redraw()
            return
        try:
            self.page.run_task(
                self._anim_loop, kind, generation, start, targets,
                max(1, duration), easing)
        except Exception:                        # 页面关闭或任务不可用
            self._set_weights(kind, targets)
            self._redraw()

    def _set_weights(self, kind, values):
        if kind == "hover":
            self._hover_weights = list(values)
        else:
            self._press_weights = list(values)

    def _start_label_fade(self, index):
        if index == self._label_index and self._center_alpha >= 0.999:
            return
        self._label_gen += 1
        generation = self._label_gen
        if not self.page or not hasattr(self.page, "run_task"):
            self._label_index = index
            self._center_alpha = 1.0
            self._redraw()
            return
        try:
            self.page.run_task(
                self._label_loop, generation, index, self._center_alpha)
        except Exception:                        # 页面关闭或任务不可用
            self._label_index = index
            self._center_alpha = 1.0
            self._redraw()

    async def _label_loop(self, generation, target, start_alpha):
        """旧标签淡出 → 换文案 → 新标签淡入。"""
        if generation != self._label_gen:
            return
        alpha = max(0.0, min(1.0, start_alpha))
        if target != self._label_index and alpha > 0.01:
            begin = time.perf_counter()
            while True:
                if generation != self._label_gen:
                    return
                progress = min(
                    1.0, (time.perf_counter() - begin) * 1000.0 / CENTER_FADE_OUT_MS)
                self._center_alpha = alpha * (1.0 - ease_in_out_cubic(progress))
                self._redraw()
                if progress >= 1.0:
                    break
                await asyncio.sleep(0.016)
        if generation != self._label_gen:
            return
        self._center_alpha = 0.0
        self._label_index = target
        self._redraw()

        begin = time.perf_counter()
        while True:
            if generation != self._label_gen:
                return
            progress = min(
                1.0, (time.perf_counter() - begin) * 1000.0 / CENTER_FADE_IN_MS)
            self._center_alpha = ease_in_out_cubic(progress)
            self._redraw()
            if progress >= 1.0:
                break
            await asyncio.sleep(0.016)
        if generation == self._label_gen:
            self._center_alpha = 1.0
            self._label_index = target
            self._redraw()

    async def _anim_loop(self, kind, generation, start, targets, duration, easing):
        begin = time.perf_counter()
        while True:
            if kind == "hover" and generation != self._hover_gen:
                return
            if kind == "press" and generation != self._press_gen:
                return
            progress = min(1.0, (time.perf_counter() - begin) * 1000.0 / duration)
            eased = easing(progress)
            values = [a + (b - a) * eased for a, b in zip(start, targets)]
            self._set_weights(kind, values)
            self._redraw()
            if progress >= 1.0:
                return
            await asyncio.sleep(0.016)


# ---------------------------------------------------------------
# 图下分类列表：色块 + 名称 + 横向条 + 金额
# ---------------------------------------------------------------

def _row_metrics(width: float) -> dict:
    if width >= 400:
        return {"name": 92, "amount": 88, "pct": 42, "chevron": 16, "gap": 10}
    if width >= 330:
        return {"name": 72, "amount": 82, "pct": 38, "chevron": 16, "gap": 8}
    return {"name": 56, "amount": 70, "pct": 34, "chevron": 0, "gap": 6}


def _breakdown_row(row, skin, max_amount, clickable, on_pick, metrics,
                   show_pct: bool, row_index=None, on_row_hover=None):
    def on_click(e):
        if clickable and on_pick:
            on_pick(row["category"])

    def on_hover(e):
        entered = e.data == "true"
        if clickable:
            box.bgcolor = skin.panel_hover if entered else None
            box.update()
        if on_row_hover is not None and row_index is not None:
            on_row_hover(row_index, entered)

    bar_value = max(row["amount"] / max_amount, 0.02) if max_amount else 0.0
    cells = [
        ft.Container(
            width=10, height=10, border_radius=ft.border_radius.all(999),
            bgcolor=row["color"], border=ft.border.all(1, skin.hairline)),
        ft.Container(width=metrics["name"], content=ft.Text(
            row["category"], size=13, color=skin.text, max_lines=1,
            overflow=ft.TextOverflow.ELLIPSIS)),
        ft.Container(
            expand=True,
            content=ft.ProgressBar(
                value=min(bar_value, 1.0), bar_height=6, color=row["color"],
                bgcolor=skin.chart_track, border_radius=ft.border_radius.all(999),
                expand=True),
        ),
    ]
    if show_pct:
        cells.append(ft.Container(
            width=metrics["pct"], alignment=ft.alignment.center_right,
            content=ft.Text(row["pct_text"], size=12, color=skin.text2,
                            text_align=ft.TextAlign.RIGHT)))
    cells.append(ft.Container(
        width=metrics["amount"], alignment=ft.alignment.center_right,
        content=ft.Text(format_money(row["amount"]), size=13,
                        weight=ft.FontWeight.W_600, color=skin.text,
                        text_align=ft.TextAlign.RIGHT)))
    if metrics["chevron"]:
        cells.append(ft.Container(
            width=metrics["chevron"], alignment=ft.alignment.center_right,
            content=(ft.Icon(ft.icons.CHEVRON_RIGHT, size=16, color=skin.text3)
                     if clickable else None)))

    box = ft.Container(
        height=44, border_radius=ft.border_radius.all(skin.radius_row),
        padding=ft.padding.symmetric(horizontal=8), tooltip=row["tooltip"],
        on_click=on_click if clickable else None,
        on_hover=on_hover if (clickable or on_row_hover) else None,
        ink=clickable,
        content=ft.Row(cells, spacing=metrics["gap"],
                       vertical_alignment=ft.CrossAxisAlignment.CENTER),
    )
    return box


def breakdown_list(rows, skin, readonly: bool, on_pick, width: float = 440,
                   show_pct: bool = False, on_row_hover=None):
    metrics = _row_metrics(width)
    max_amount = max((r["amount"] for r in rows), default=0.0)
    controls = []
    for index, row in enumerate(rows):
        clickable = bool(not readonly and on_pick and not row["is_other"])
        controls.append(_breakdown_row(
            row, skin, max_amount, clickable, on_pick, metrics, show_pct,
            row_index=index, on_row_hover=on_row_hover))
    return ft.Column(controls, spacing=2)


# ---------------------------------------------------------------
# 环形 / 横向条形两种呈现
# ---------------------------------------------------------------

def _centered(control, width):
    """把定宽内容居中；两侧 expand 占位同时把外层 Column 撑满整行。"""
    return ft.Row([
        ft.Container(expand=True),
        ft.Container(width=width, content=control),
        ft.Container(expand=True),
    ], spacing=0, alignment=ft.MainAxisAlignment.CENTER)


def pie_breakdown(rows, total, skin, readonly: bool, on_pick,
                  width: int = MAX_CHART_WIDTH, page=None):
    """环形图 + 图外标签 + 下方分类列表；列表悬停联动扇区。"""
    chart = DonutChart(rows, total, skin, width, page=page)

    def on_row_hover(index, entered):
        chart.set_row_hover(index, entered)

    return ft.Column([
        chart.control,
        _centered(breakdown_list(
            rows, skin, readonly, on_pick, width=width,
            on_row_hover=on_row_hover), width),
    ], spacing=4)


def bar_breakdown(rows, skin, readonly: bool, on_pick,
                  width: int = MAX_CHART_WIDTH):
    """横向条形：同一套分类行，额外显示百分比。"""
    return _centered(
        breakdown_list(rows, skin, readonly, on_pick, width=width, show_pct=True),
        width)


# ---------------------------------------------------------------
# 自定义配色对话框
# ---------------------------------------------------------------

def open_palette_dialog(page, skin, on_saved=None):
    """编辑 7 个分类色 + 「其他」；保存后写入 setting 并刷新当前图表。"""
    from ui import components

    if getattr(page, "_mb_palette_dialog", None) is not None:
        return
    colors, other = skin_mod.chart_colors(skin)
    default_colors = tuple(skin.chart)
    default_other = skin.chart_other

    fields, swatches, rows = [], [], []

    def preview(field, swatch):
        normalized = settings.normalize_color(field.value)
        swatch.bgcolor = normalized or skin.input_bg
        swatch.border = ft.border.all(
            1, skin.hairline if normalized else skin.danger)
        swatch.update()

    for idx in range(settings.CHART_SLOT_COUNT):
        value = colors[idx]
        field = ft.TextField(
            value=value, width=116, height=38, text_size=12,
            filled=True, fill_color=skin.input_bg,
            border=ft.InputBorder.NONE,
            border_radius=skin.radius_control,
            content_padding=ft.padding.symmetric(horizontal=10, vertical=8),
            color=skin.text, cursor_color=skin.accent,
        )
        swatch = ft.Container(
            width=22, height=22, border_radius=ft.border_radius.all(6),
            bgcolor=value, border=ft.border.all(1, skin.hairline))
        field.on_change = lambda e, f=field, s=swatch: preview(f, s)
        fields.append(field)
        swatches.append(swatch)
        rows.append(ft.Row([
            swatch,
            ft.Container(width=82, content=ft.Text(
                i18n.t("chart.palette.slot", "分类色 {n}").format(n=idx + 1),
                size=12, color=skin.text2)),
            field,
        ], spacing=10, vertical_alignment=ft.CrossAxisAlignment.CENTER))

    other_field = ft.TextField(
        value=other, width=116, height=38, text_size=12,
        filled=True, fill_color=skin.input_bg, border=ft.InputBorder.NONE,
        border_radius=skin.radius_control,
        content_padding=ft.padding.symmetric(horizontal=10, vertical=8),
        color=skin.text, cursor_color=skin.accent,
    )
    other_swatch = ft.Container(
        width=22, height=22, border_radius=ft.border_radius.all(6),
        bgcolor=other, border=ft.border.all(1, skin.hairline))
    other_field.on_change = lambda e: preview(other_field, other_swatch)
    fields.append(other_field)
    swatches.append(other_swatch)
    rows.append(ft.Row([
        other_swatch,
        ft.Container(width=82, content=ft.Text(
            i18n.t("chart.palette.other", "其他（汇总）"), size=12,
            color=skin.text2)),
        other_field,
    ], spacing=10, vertical_alignment=ft.CrossAxisAlignment.CENTER))

    hint = ft.Text(
        i18n.t("chart.palette.hint",
               "输入 #RRGGBB；分类色按当月金额排名依次使用。保存后记账页和仪表盘同步，重启保留。"),
        size=11, color=skin.text3, width=360)

    def _forget(e=None):
        try:
            page._mb_palette_dialog = None
        except Exception:
            pass

    def close_dialog(e=None):
        dlg.open = False
        _forget()
        page.update()

    def save(e):
        try:
            settings.set_chart_palette([f.value for f in fields[:-1]],
                                       fields[-1].value)
        except ValueError:
            components.toast(
                page, i18n.t("chart.palette.invalid", "颜色格式应为 #RRGGBB"), "error")
            return
        close_dialog()
        if on_saved:
            on_saved()
        components.toast(page, i18n.t("chart.palette.saved", "配色已保存"))

    def restore(e):
        settings.reset_chart_palette()
        for field, value in zip(fields[:-1], default_colors):
            field.value = value
        fields[-1].value = default_other
        for swatch, value in zip(swatches[:-1], default_colors):
            swatch.bgcolor = value
        swatches[-1].bgcolor = default_other
        page.update()
        if on_saved:
            on_saved()
        components.toast(page, i18n.t("chart.palette.reset_done", "已恢复皮肤默认配色"))

    dlg = ft.AlertDialog(
        modal=True, bgcolor=skin.dialog,
        shape=ft.RoundedRectangleBorder(radius=20),
        on_dismiss=_forget,
        title=ft.Row([
            ft.Text(i18n.t("chart.palette.title", "自定义图表配色"), size=16,
                    weight=ft.FontWeight.W_600, color=skin.text),
            ft.Container(expand=True),
            ft.IconButton(ft.icons.CLOSE, icon_size=18, icon_color=skin.text3,
                          on_click=close_dialog),
        ]),
        content=ft.Column([*rows, hint], spacing=8, tight=True, width=360),
        actions=[
            ft.TextButton(i18n.t("chart.palette.reset", "恢复默认"),
                          on_click=restore,
                          style=ft.ButtonStyle(color=skin.text3)),
            ft.TextButton(i18n.t("chart.palette.close", "关闭"),
                          on_click=close_dialog,
                          style=ft.ButtonStyle(color=skin.text2)),
            ft.ElevatedButton(i18n.t("common.save", "保存"), on_click=save,
                              bgcolor=skin.accent, color=skin.on_accent),
        ],
    )
    try:
        page._mb_palette_dialog = dlg
    except Exception:
        pass
    page.open(dlg)


# ---------------------------------------------------------------
# 区块容器：标题 + 配色入口 + 切换 + 总额 + 图（两页共用）
# ---------------------------------------------------------------

def _content_width(page) -> int:
    try:
        width = float(getattr(page, "width", 0) or 0)
    except (TypeError, ValueError):
        width = 0
    if width <= 0:
        return MAX_CHART_WIDTH
    return int(max(MIN_CHART_WIDTH, min(MAX_CHART_WIDTH, width - 80)))


class CategoryBreakdown:
    """分类占比区块。空态隐藏切换；切换/换色只替换 body，不重查/不重建。"""

    def __init__(self, page, items, skin, readonly: bool = False, on_pick=None,
                 compact: bool = False, height: int = 240):
        self.page = page
        self.skin = skin
        self.readonly = readonly
        self.on_pick = on_pick
        self.compact = compact
        self.height = height
        self.items = list(items or [])
        self.palette = skin_mod.chart_colors(skin)
        self.rows = prepare_rows(self.items, skin, palette=self.palette)
        self.total = sum(r["amount"] for r in self.rows)
        self.width = _content_width(page)
        self.mode = skin_mod.chart_mode()
        self._toggle = None
        self._body = ft.Container()

        header_controls = [
            ft.Text(i18n.t("chart.title", "本月支出构成"), size=16,
                    weight=ft.FontWeight.W_600, color=skin.text),
            ft.IconButton(
                ft.icons.PALETTE_OUTLINED, icon_size=17, icon_color=skin.text3,
                tooltip=i18n.t("chart.palette", "自定义配色"),
                on_click=lambda e: self._open_palette()),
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
            self._body.content = ft.Container(
                height=self.height, alignment=ft.alignment.center,
                content=components.empty_state(
                    self.skin, ft.icons.PIE_CHART_OUTLINE,
                    i18n.t("chart.empty", "本月还没有支出"),
                    i18n.t("chart.empty_hint", "记一笔后这里显示分类占比")))
            return
        if self.mode == "bar":
            self._body.content = bar_breakdown(
                self.rows, self.skin, self.readonly, self.on_pick,
                width=self.width)
        else:
            self._body.content = pie_breakdown(
                self.rows, self.total, self.skin, self.readonly, self.on_pick,
                width=self.width, page=self.page)

    def _switch(self, mode):
        self.mode = mode
        skin_mod.set_chart_mode(mode)
        self._render_body()
        self._body.update()

    def _open_palette(self):
        open_palette_dialog(self.page, self.skin, on_saved=self._palette_saved)

    def _palette_saved(self):
        self.palette = skin_mod.chart_colors(self.skin)
        self.rows = prepare_rows(self.items, self.skin, palette=self.palette)
        self.total = sum(r["amount"] for r in self.rows)
        self._render_body()
        self._body.update()
