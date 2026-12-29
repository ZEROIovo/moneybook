"""panels/geometry.py — 小部件几何计算（纯函数，不依赖 Qt，可在 Linux 单测）。

为什么单独一层：原型暴露的两类坑（ADR-013 §9.2 / R-13-01、R-13-02）都与几何有关，
把它们压成无副作用的函数后，不必等 Windows 真机就能回归：

  - 吸附 gap=0：`snap_rect()` 只做「贴边 + 夹回可用区」，不再叠加需求文档里的 24px；
  - 折叠/展开：`collapsed_rect()` / `expanded_rect()` 由矩形推导，窗口尺寸由调用方改；
  - DPI：`physical_rect()` / `logical_rect()` 负责物理像素与逻辑像素互换，
    宿主落库的永远是物理像素（`force_native_rect` 用同一份数值校正原生窗口）。

约定：矩形一律 (x, y, w, h)，x+w / y+h 为**开区间**右/下边界，坐标为屏幕虚拟桌面坐标。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Optional, Sequence, Tuple

# —— 尺寸（视觉方案 §4.2）——
EXPANDED_W = 240
EXPANDED_H = 316
COLLAPSED_W = 40
COLLAPSED_H = 140
TOP_BAR_W = 168          # 贴上/下边缘时的横条变体（§4.4）
TOP_BAR_H = 44
CARD_HEIGHTS = (84, 116, 100)
CARD_GAP = 8

# —— 吸附 ——
SNAP_PX = 24             # 松手时窗口边距屏幕边 ≤ 24px 即吸附（沿用 EDGE_SNAP）
SNAP_GAP = 0             # 吸附后距边 0；不再叠加 24px（ADR-013 §9.2）

EDGE_LEFT = "left"
EDGE_RIGHT = "right"
EDGE_TOP = "top"
EDGE_BOTTOM = "bottom"
EDGE_NONE = "none"
EDGE_SIDES = (EDGE_LEFT, EDGE_RIGHT, EDGE_TOP, EDGE_BOTTOM)
EDGE_VALUES = EDGE_SIDES + (EDGE_NONE,)


def normalize_edge(value) -> str:
    """把设置里的边值收敛到合法集合；未知值按未吸附处理。"""
    return value if value in EDGE_SIDES else EDGE_NONE


def is_vertical_edge(edge) -> bool:
    """左右边缘 → 竖条 40×140；上下边缘 → 横条 168×44。"""
    return normalize_edge(edge) in (EDGE_LEFT, EDGE_RIGHT)


@dataclass(frozen=True)
class Rect:
    x: int
    y: int
    w: int
    h: int

    @property
    def right(self) -> int:
        return self.x + self.w

    @property
    def bottom(self) -> int:
        return self.y + self.h

    @property
    def center(self) -> Tuple[float, float]:
        return (self.x + self.w / 2.0, self.y + self.h / 2.0)

    def as_tuple(self) -> Tuple[int, int, int, int]:
        return (self.x, self.y, self.w, self.h)

    def as_dict(self) -> dict:
        return {"x": self.x, "y": self.y, "w": self.w, "h": self.h}

    def moved_to(self, x: int, y: int) -> "Rect":
        return Rect(int(x), int(y), self.w, self.h)

    def resized(self, w: int, h: int) -> "Rect":
        return Rect(self.x, self.y, int(w), int(h))

    def area(self) -> int:
        return max(0, self.w) * max(0, self.h)

    def intersect_area(self, other: "Rect") -> int:
        """与另一个矩形的交集面积（多屏挑选落点用）。"""
        left = max(self.x, other.x)
        top = max(self.y, other.y)
        right = min(self.right, other.right)
        bottom = min(self.bottom, other.bottom)
        if right <= left or bottom <= top:
            return 0
        return (right - left) * (bottom - top)


def clamp_rect(rect: Rect, area: Rect) -> Rect:
    """把窗口夹回可用区；可用区比窗口还小时贴左上（宁可裁掉，也不飞出屏幕）。"""
    max_x = area.right - rect.w
    max_y = area.bottom - rect.h
    x = area.x if max_x < area.x else max(area.x, min(rect.x, max_x))
    y = area.y if max_y < area.y else max(area.y, min(rect.y, max_y))
    return Rect(int(x), int(y), rect.w, rect.h)


def snap_rect(rect: Rect, area: Rect, threshold: int = SNAP_PX,
              gap: int = SNAP_GAP) -> Tuple[Rect, str]:
    """松手时的吸附：返回 (吸附后矩形, 边)。

    判定口径沿用原型：**窗口边**距屏幕边 ≤ threshold 即吸附（取最近的一条边）；
    左右优先于上下（角上同时满足时竖边更符合「贴边收纳」直觉）。
    未命中阈值时只做夹取，边记为 none。
    """
    if not is_valid_rect(rect):
        return clamp_rect(Rect(area.x, area.y, EXPANDED_W, EXPANDED_H), area), EDGE_NONE

    distances = {
        EDGE_LEFT: rect.x - area.x,
        EDGE_RIGHT: area.right - rect.right,
        EDGE_TOP: rect.y - area.y,
        EDGE_BOTTOM: area.bottom - rect.bottom,
    }
    edge = EDGE_NONE
    best = None
    for name in EDGE_SIDES:                       # 顺序即平局优先级：左 → 右 → 上 → 下
        d = distances[name]
        if d <= threshold and (best is None or d < best[1]):
            best = (name, d)
    if best is not None:
        edge = best[0]

    x, y = rect.x, rect.y
    if edge == EDGE_LEFT:
        x = area.x + gap
    elif edge == EDGE_RIGHT:
        x = area.right - rect.w - gap
    elif edge == EDGE_TOP:
        y = area.y + gap
    elif edge == EDGE_BOTTOM:
        y = area.bottom - rect.h - gap

    snapped = Rect(int(x), int(y), rect.w, rect.h)
    if edge == EDGE_NONE:
        return clamp_rect(snapped, area), EDGE_NONE
    return clamp_rect(snapped, area), edge


def collapsed_rect(expanded: Rect, edge: str) -> Rect:
    """展开矩形 → 收起矩形。

    左右边：40×140 竖条，贴边侧与展开矩形的贴边侧对齐、顶部对齐（视觉方案 §4.1）；
    上下边：168×44 横条，水平居中。
    未吸附（none）不收起，原样返回。
    """
    edge = normalize_edge(edge)
    expanded = Rect(int(expanded.x), int(expanded.y), int(expanded.w), int(expanded.h))
    if edge == EDGE_RIGHT:
        return Rect(expanded.right - COLLAPSED_W, expanded.y, COLLAPSED_W, COLLAPSED_H)
    if edge == EDGE_LEFT:
        return Rect(expanded.x, expanded.y, COLLAPSED_W, COLLAPSED_H)
    if edge == EDGE_TOP:
        x = expanded.x + (expanded.w - TOP_BAR_W) // 2
        return Rect(x, expanded.y, TOP_BAR_W, TOP_BAR_H)
    if edge == EDGE_BOTTOM:
        x = expanded.x + (expanded.w - TOP_BAR_W) // 2
        return Rect(x, expanded.bottom - TOP_BAR_H, TOP_BAR_W, TOP_BAR_H)
    return expanded


def expanded_rect(collapsed: Rect, edge: str, area: Optional[Rect] = None) -> Rect:
    """收起矩形 → 展开矩形，保持贴边侧不动（展开时向屏幕内侧长出去）。"""
    edge = normalize_edge(edge)
    if edge == EDGE_RIGHT:
        out = Rect(collapsed.right - EXPANDED_W, collapsed.y, EXPANDED_W, EXPANDED_H)
    elif edge == EDGE_LEFT:
        out = Rect(collapsed.x, collapsed.y, EXPANDED_W, EXPANDED_H)
    elif edge == EDGE_TOP:
        out = Rect(collapsed.x + (collapsed.w - EXPANDED_W) // 2, collapsed.y,
                   EXPANDED_W, EXPANDED_H)
    elif edge == EDGE_BOTTOM:
        out = Rect(collapsed.x + (collapsed.w - EXPANDED_W) // 2,
                   collapsed.bottom - EXPANDED_H, EXPANDED_W, EXPANDED_H)
    else:
        return collapsed.resized(EXPANDED_W, EXPANDED_H)
    return clamp_rect(out, area) if area is not None else out


def corner_radii(edge: str, radius: int = 18) -> Tuple[int, int, int, int]:
    """贴边侧直角、内侧圆角：返回 (左上, 右上, 右下, 左下)。

    竖条贴右边 → 右侧两角为 0；贴左边 → 左侧两角为 0；
    横条贴上边 → 上侧两角为 0；贴下边 → 下侧两角为 0；未吸附四角同值。
    """
    edge = normalize_edge(edge)
    r = int(radius)
    if edge == EDGE_RIGHT:
        return (r, 0, 0, r)
    if edge == EDGE_LEFT:
        return (0, r, r, 0)
    if edge == EDGE_TOP:
        return (0, 0, r, r)
    if edge == EDGE_BOTTOM:
        return (r, r, 0, 0)
    return (r, r, r, r)


def is_valid_rect(rect: Rect, min_size: int = 8) -> bool:
    """宽高为负或小到无法点击的矩形一律视为无效（落库脏数据兜底）。"""
    return rect.w >= min_size and rect.h >= min_size


# ---------------------------------------------------------------
# DPI / 多屏
# ---------------------------------------------------------------

def dpr_from_dpi(dpi: int = 96) -> float:
    """Windows 的 DPI → 缩放比；非法值按 1.0。"""
    try:
        dpi = int(dpi)
    except (TypeError, ValueError):
        return 1.0
    return max(1.0, round(dpi / 96.0, 3))


def scale_rect(rect: Rect, factor: float) -> Rect:
    return Rect(int(round(rect.x * factor)), int(round(rect.y * factor)),
                max(1, int(round(rect.w * factor))), max(1, int(round(rect.h * factor))))


def physical_rect(rect: Rect, dpr: float = 1.0) -> Rect:
    """逻辑像素 → 物理像素（落库 / SetWindowPos 用）。"""
    return scale_rect(rect, max(dpr, 0.1))


def logical_rect(rect: Rect, dpr: float = 1.0) -> Rect:
    """物理像素 → 逻辑像素（Qt 的 setGeometry 用）。"""
    return scale_rect(rect, 1.0 / max(dpr, 0.1))


def area_for_rect(rect: Rect, areas: Sequence[Rect]) -> Optional[Rect]:
    """多屏时挑交集面积最大的可用区；都不相交返回 None（调用方回退主屏）。"""
    best = None
    for area in areas:
        overlap = rect.intersect_area(area)
        if overlap <= 0:
            continue
        if best is None or overlap > best[1]:
            best = (area, overlap)
    return best[0] if best else None


def clamp_to_any(rect: Rect, areas: Iterable[Rect]) -> Rect:
    """拔插显示器 / 改分辨率后把窗口夹回最近的可见区（R-13-08 回退路径）。"""
    areas = list(areas)
    if not areas:
        return rect
    area = area_for_rect(rect, areas)
    if area is None:
        # 完全不在任何屏上：贴到第一块屏的右上角，保证还看得见
        area = areas[0]
        rect = Rect(area.right - rect.w, area.y + 80, rect.w, rect.h)
    return clamp_rect(rect, area)
