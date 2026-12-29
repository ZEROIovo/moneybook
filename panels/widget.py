"""panels/widget.py — 桌面磁吸小部件（PySide6，零 DB 依赖）。

对应 ADR-013 §9.2 与《v1.3 交互视觉方案》§4：

  三卡 240×316（84 / 116 / 100 + 2×8 间距）；贴边吸附 gap=0；
  吸附后收成 40×140 一条（上/下边缘为 168×44 横条）；点击展开、hover 展开默认关；
  收起条贴边侧直角、内侧圆角 18；挂 WorkerW 子窗口，Win+D 仍可见、点击不抢焦点；
  几何以物理像素矩形回调主程序持久化，所有移动/改尺寸统一走 `force_native_rect`。

折叠/展开的关键（原型实测 R-13-01）：`QStackedLayout` 里卡片页的最小尺寸会把窗口
钳在 698×132，`resize()` 无效。所以 `_place()` 必须先把两个页都 `removeWidget` 摘出
布局、隐藏，再改窗口尺寸，最后只挂回目标页 —— 顺序写死，不做「优化」。

本模块在未安装 PySide6 时 import 安全（`DesktopWidget = None`），满足 ADR-013 D19。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from . import geometry as geo
from . import model, style as style_mod, win32

logger = logging.getLogger("moneybook.panels.widget")

try:                                                # pragma: no cover - 环境相关
    from PySide6.QtCore import QPoint, QRect, QRectF, Qt, QTimer, Signal
    from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPainterPath, QPen
    from PySide6.QtWidgets import QApplication, QSizePolicy, QStackedLayout, QWidget

    QT_AVAILABLE = True
except Exception:                                   # pragma: no cover
    QT_AVAILABLE = False
    QWidget = object


DEFAULT_THEME = "cutout"
COLLAPSE_DELAY_MS = 500          # 鼠标离开后 500ms 收起（拖动/点击中不收起）
HOVER_DELAY_MS = 60              # hover 展开触发延迟（默认关）
ATTACH_RETRY_MS = 5000           # Explorer 重启重挂检查间隔（需求：10s 内重挂）
ATTACH_MAX_FAILS = 3             # 连续 3 次失败隐藏并提示（§9.9 R-13-07）

PAGE_BY_CARD = {
    model.CARD_TODAY: "ledger",
    model.CARD_TODO: "dashboard",
    model.CARD_STOCK: "inventory",
}


@dataclass
class WidgetConfig:
    """主程序下发的配置（全部来自 setting KV，宿主自己不读库）。"""

    rect: Optional[geo.Rect] = None      # 物理像素矩形（widget_x/y/w/h）
    edge: str = geo.EDGE_NONE            # widget_edge
    collapsed: bool = False              # widget_collapsed（运行态）
    collapse_enabled: bool = True        # widget_collapse（0=常展开 / 1=贴边收起）
    expand_on_hover: bool = False        # widget_expand_on_hover，默认 0
    theme: str = DEFAULT_THEME           # ui_skin：cutout / solid / paper
    mask_todo: bool = False              # widget_mask_todo_text

    @classmethod
    def from_dict(cls, data: Optional[dict]) -> "WidgetConfig":
        data = data or {}
        rect = None
        raw = data.get("rect") or {}
        try:
            rect = geo.Rect(int(raw.get("x", 0)), int(raw.get("y", 0)),
                            int(raw.get("w", 0)), int(raw.get("h", 0)))
        except (TypeError, ValueError):
            rect = None
        return cls(
            rect=rect if rect and geo.is_valid_rect(rect) else None,
            edge=geo.normalize_edge(data.get("edge")),
            collapsed=bool(data.get("collapsed")),
            collapse_enabled=bool(data.get("collapse", True)),
            expand_on_hover=bool(data.get("expand_on_hover")),
            theme=str(data.get("theme") or DEFAULT_THEME),
            mask_todo=bool(data.get("mask_todo")),
        )

    def as_dict(self) -> dict:
        return {
            "rect": self.rect.as_dict() if self.rect else None,
            "edge": self.edge,
            "collapsed": self.collapsed,
            "collapse": self.collapse_enabled,
            "expand_on_hover": self.expand_on_hover,
            "theme": self.theme,
            "mask_todo": self.mask_todo,
        }


# ---------------------------------------------------------------
# 绘制工具
# ---------------------------------------------------------------

def _qcolor(value) -> "QColor":
    return QColor(*value)


def _font(size: float, weight=None, spacing: float = 0.0) -> "QFont":
    font = QFont()
    font.setFamilies(list(style_mod.FONT_FAMILIES))
    font.setPixelSize(max(1, int(round(size))))
    if weight is not None:
        font.setWeight(weight)
    if spacing:
        font.setLetterSpacing(QFont.AbsoluteSpacing, spacing)
    return font


def _rounded_path(rect: "QRectF", radii) -> "QPainterPath":
    """按四角半径画圆角矩形（贴边侧半径 0 = 直角）。"""
    tl, tr, br, bl = radii
    x, y, w, h = rect.x(), rect.y(), rect.width(), rect.height()
    path = QPainterPath()
    path.moveTo(x + tl, y)
    path.lineTo(x + w - tr, y)
    if tr:
        path.quadTo(x + w, y, x + w, y + tr)
    path.lineTo(x + w, y + h - br)
    if br:
        path.quadTo(x + w, y + h, x + w - br, y + h)
    path.lineTo(x + bl, y + h)
    if bl:
        path.quadTo(x, y + h, x, y + h - bl)
    path.lineTo(x, y + tl)
    if tl:
        path.quadTo(x, y, x + tl, y)
    path.closeSubpath()
    return path


def _draw_text(painter, rect: "QRectF", text: str, font: "QFont", color,
               align=None, elide: bool = False) -> None:
    if not text:
        return
    painter.setFont(font)
    painter.setPen(_qcolor(color))
    if elide:
        metrics = QFontMetricsF(font)
        text = metrics.elidedText(text, Qt.ElideRight, rect.width())
    painter.drawText(rect, int(align if align is not None else (Qt.AlignLeft | Qt.AlignVCenter)),
                     text)


class _CardPage(QWidget if QT_AVAILABLE else object):
    """展开态卡片页：固定 240×316，自绘三卡。

    注意 `setFixedSize` 会把最小尺寸带进父窗口布局 —— 折叠时必须先被摘出
    `QStackedLayout`，否则窗口缩不下去（这正是原型里 698×132 的成因）。
    """

    def __init__(self, theme: str = DEFAULT_THEME):
        super().__init__()
        self.setFixedSize(geo.EXPANDED_W, geo.EXPANDED_H)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_NoSystemBackground, True)
        self.style = style_mod.for_theme(theme)
        self.cards = model.empty()
        self._fonts: Dict[tuple, QFont] = {}

    # -- 数据/皮肤 --
    def set_theme(self, theme: str) -> None:
        self.style = style_mod.for_theme(theme)
        self.update()

    def set_cards(self, cards: model.Cards) -> None:
        self.cards = cards
        self.update()

    def _font(self, size: float, weight=None, spacing: float = 0.0) -> QFont:
        key = (size, weight, spacing)
        if key not in self._fonts:
            self._fonts[key] = _font(size, weight, spacing)
        return self._fonts[key]

    # -- 绘制 --
    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.TextAntialiasing, True)
        y = 0
        for card, height in zip(self.cards.ordered(), geo.CARD_HEIGHTS):
            self._paint_card(painter, card, QRectF(0, y, geo.EXPANDED_W, height))
            y += height + geo.CARD_GAP
        painter.end()

    def _paint_card(self, painter: QPainter, card: model.Card, rect: QRectF) -> None:
        s = self.style
        path = _rounded_path(rect.adjusted(0.5, 0.5, -0.5, -0.5),
                             (style_mod.CARD_RADIUS,) * 4)
        painter.fillPath(path, _qcolor(s.surface))
        painter.setPen(QPen(_qcolor(s.line), 1))
        painter.drawPath(path)

        left = rect.x() + style_mod.PAD_X
        right = rect.right() - style_mod.PAD_X
        width = right - left
        top = rect.y() + style_mod.PAD_TOP

        title_x = left
        if card.alert:                                   # 刷新失败：标题前置 4×4 圆点
            painter.setBrush(_qcolor(s.danger))
            painter.setPen(Qt.NoPen)
            painter.drawEllipse(QRectF(left, top + 5, 4, 4))
            title_x += 8
        _draw_text(painter, QRectF(title_x, top, width, 16), card.title,
                   self._font(style_mod.TITLE_SIZE, QFont.DemiBold, 0.7), s.text_3)
        _draw_text(painter, QRectF(left, top, width, 16), card.badge,
                   self._font(style_mod.META_SIZE), s.text_3, Qt.AlignRight | Qt.AlignVCenter)

        if card.value is not None:                       # 今日支出：大数字 + 副行
            _draw_text(painter, QRectF(left, top + 16, width, 30), card.value,
                       self._font(style_mod.VALUE_SIZE, QFont.Bold, -0.4), s.text)
            _draw_text(painter, QRectF(left, top + 46, width, 16), card.sub or "",
                       self._font(style_mod.SUB_SIZE), s.text_2, elide=True)
            return

        y = top + 16
        if card.empty:                                   # 空态：勾选圈 + 文案，不留空白
            _draw_text(painter, QRectF(left, y, width, style_mod.ROW_H), card.empty,
                       self._font(style_mod.ROW_SIZE), s.text_3)
            return

        for row in list(card.rows)[: model.MAX_ROWS]:
            self._paint_row(painter, row, QRectF(left, y, width, style_mod.ROW_H))
            y += style_mod.ROW_H
        if card.more:
            _draw_text(painter, QRectF(left, y, width, style_mod.ROW_H), card.more,
                       self._font(style_mod.MORE_SIZE), s.text_3)

    def _paint_row(self, painter: QPainter, row: model.Row, rect: QRectF) -> None:
        s = self.style
        size = style_mod.CHECK_SIZE
        top = rect.y() + (rect.height() - size) / 2
        painter.setBrush(Qt.NoBrush)
        painter.setPen(QPen(_qcolor(s.text_3), 1.5))
        painter.drawEllipse(QRectF(rect.x() + 0.75, top + 0.75, size - 1.5, size - 1.5))

        text_x = rect.x() + style_mod.CHECK_SIZE + 6
        meta_width = 0.0
        if row.meta:
            font = self._font(style_mod.CHIP_SIZE + 0.5 if row.chip else style_mod.META_SIZE)
            meta_width = QFontMetricsF(font).horizontalAdvance(row.meta) + (
                12 if row.chip else 0) + 6
        _draw_text(painter, QRectF(text_x, rect.y(), rect.width() - text_x + rect.x() - meta_width,
                                   rect.height()),
                   row.text, self._font(style_mod.ROW_SIZE), s.text, elide=True)
        if not row.meta:
            return
        if row.chip:
            chip_w = meta_width - 6
            chip = QRectF(rect.right() - chip_w, rect.y() + (rect.height() - style_mod.CHIP_H) / 2,
                          chip_w, style_mod.CHIP_H)
            painter.setPen(Qt.NoPen)
            painter.setBrush(_qcolor(s.danger_tint))
            painter.drawRoundedRect(chip, style_mod.CHIP_H / 2, style_mod.CHIP_H / 2)
            _draw_text(painter, chip, row.meta, self._font(style_mod.CHIP_SIZE), s.danger,
                       Qt.AlignCenter)
        else:
            _draw_text(painter, QRectF(rect.right() - meta_width, rect.y(), meta_width,
                                       rect.height()),
                       row.meta, self._font(style_mod.META_SIZE), s.text_3,
                       Qt.AlignRight | Qt.AlignVCenter)


class _StripPage(QWidget if QT_AVAILABLE else object):
    """收起条：左右边 40×140 竖条（贴边侧直角、内侧 r18），上下边 168×44 横条。"""

    def __init__(self, theme: str = DEFAULT_THEME, edge: str = geo.EDGE_RIGHT):
        super().__init__()
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_NoSystemBackground, True)
        self.style = style_mod.for_theme(theme)
        self.edge = geo.normalize_edge(edge)
        self._resize_for_edge()

    def set_theme(self, theme: str) -> None:
        self.style = style_mod.for_theme(theme)
        self.update()

    def set_edge(self, edge: str) -> None:
        self.edge = geo.normalize_edge(edge)
        self._resize_for_edge()
        self.update()

    def _resize_for_edge(self) -> None:
        if geo.is_vertical_edge(self.edge):
            self.setFixedSize(geo.COLLAPSED_W, geo.COLLAPSED_H)
        else:
            self.setFixedSize(geo.TOP_BAR_W, geo.TOP_BAR_H)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        rect = QRectF(0, 0, self.width(), self.height())
        radii = geo.corner_radii(self.edge, style_mod.JOIN_RADIUS)
        path = _rounded_path(rect, radii)
        painter.fillPath(path, _qcolor(self.style.surface))
        painter.setPen(QPen(_qcolor(self.style.line), 1))
        painter.drawPath(_rounded_path(rect.adjusted(0.5, 0.5, -0.5, -0.5), radii))

        colors = [self.style.accent, self.style.text_2, self.style.danger]
        block = style_mod.BLOCK_SIZE
        gap = style_mod.BLOCK_GAP
        if geo.is_vertical_edge(self.edge):
            total = block * len(colors) + gap * (len(colors) - 1)
            x = (self.width() - block) / 2 + 1
            y = (self.height() - total) / 2
            handle_x = 7 if self.edge == geo.EDGE_RIGHT else self.width() - 7 - 2
            painter.fillRect(QRectF(handle_x, (self.height() - style_mod.HANDLE_H) / 2,
                                    2, style_mod.HANDLE_H), _qcolor(self.style.accent))
            for color in colors:
                painter.setPen(Qt.NoPen)
                painter.setBrush(_qcolor(color))
                painter.drawRoundedRect(QRectF(x, y, block, block), 6, 6)
                y += block + gap
        else:
            total = block * len(colors) + gap * (len(colors) - 1)
            x = (self.width() - total) / 2
            y = (self.height() - block) / 2 + 1
            handle_y = 7 if self.edge == geo.EDGE_BOTTOM else self.height() - 7 - 2
            painter.fillRect(QRectF((self.width() - style_mod.HANDLE_H) / 2, handle_y,
                                    style_mod.HANDLE_H, 2), _qcolor(self.style.accent))
            for color in colors:
                painter.setPen(Qt.NoPen)
                painter.setBrush(_qcolor(color))
                painter.drawRoundedRect(QRectF(x, y, block, block), 6, 6)
                x += block + gap
        painter.end()


class DesktopWidget(QWidget if QT_AVAILABLE else object):
    """桌面小部件窗口。宿主只负责显示与交互，数据/几何都经信号回主程序。"""

    open_requested = Signal(str)          # 点击卡片 → 主程序切页
    geometry_changed = Signal(dict)       # 几何变化 → 主程序落 setting（物理像素）
    attach_failed = Signal(int)           # 连续重挂失败次数（3 次后隐藏）

    def __init__(self, config: Optional[WidgetConfig] = None, parent=None):
        super().__init__(parent)
        if not QT_AVAILABLE:                         # pragma: no cover
            raise RuntimeError("未安装 PySide6，桌面小部件不可用")

        # 不抢前台 / 不进任务栏 / 不进 Alt+Tab；**不设** WindowStaysOnTopHint（靠 WorkerW 贴桌面层）
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.Tool | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WA_NoSystemBackground, True)
        self.setFocusPolicy(Qt.NoFocus)
        self.setMouseTracking(True)
        self.setMinimumSize(1, 1)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)

        cfg = config or WidgetConfig()
        self._config = cfg
        self._cards = model.empty()
        self._edge = geo.EDGE_NONE
        self._collapsed = False
        self._rect = geo.Rect(0, 0, geo.EXPANDED_W, geo.EXPANDED_H)
        self._expanded = self._rect
        self._collapse_enabled = cfg.collapse_enabled
        self._expand_on_hover = cfg.expand_on_hover
        self._mask_todo = cfg.mask_todo
        self._attached = not win32.IS_WINDOWS
        self._attach_fails = 0
        self._press_pos: Optional[QPoint] = None
        self._press_rect: Optional[geo.Rect] = None
        self._drag_started = False

        self._page = _CardPage(cfg.theme)
        self._strip = _StripPage(cfg.theme, cfg.edge)
        self._cards_payload: Optional[dict] = None
        self._stack = QStackedLayout(self)
        self._stack.setContentsMargins(0, 0, 0, 0)
        self._stack.setSpacing(0)
        self._stack.addWidget(self._page)
        self._stack.setCurrentWidget(self._page)
        self.resize(geo.EXPANDED_W, geo.EXPANDED_H)

        self._collapse_timer = QTimer(self)
        self._collapse_timer.setSingleShot(True)
        self._collapse_timer.timeout.connect(self._on_collapse_timeout)
        self._hover_timer = QTimer(self)
        self._hover_timer.setSingleShot(True)
        self._hover_timer.timeout.connect(self._on_hover_timeout)
        self._attach_timer = QTimer(self)
        self._attach_timer.timeout.connect(self._watch_attach)

        if cfg.rect or cfg.edge != geo.EDGE_NONE or cfg.collapsed:
            self.apply_config(cfg)

    # -----------------------------------------------------------
    # 配置 / 数据
    # -----------------------------------------------------------

    def apply_config(self, config: WidgetConfig) -> None:
        """应用主程序下发的配置：皮肤、贴边、收起状态、几何（物理像素 → 逻辑像素）。"""
        self._config = config
        self._collapse_enabled = config.collapse_enabled
        self._expand_on_hover = config.expand_on_hover
        self._mask_todo = config.mask_todo
        self._page.set_theme(config.theme)
        self._strip.set_theme(config.theme)
        self._edge = geo.normalize_edge(config.edge)
        self._strip.set_edge(self._edge)

        area = self.available_area()
        if config.rect and geo.is_valid_rect(config.rect):
            rect = geo.clamp_to_any(geo.logical_rect(config.rect, self.dpr()), self.screen_areas())
        else:
            rect = self.default_rect(area, self._edge)
            if self._edge == geo.EDGE_NONE:
                self._edge = geo.EDGE_RIGHT
                self._strip.set_edge(self._edge)

        collapsed = bool(config.collapsed) and self._collapse_enabled \
            and self._edge != geo.EDGE_NONE
        # 落库的矩形可能是展开态也可能是收起态：按目标状态补齐另一种形态
        if collapsed:
            strip_size = ((geo.COLLAPSED_W, geo.COLLAPSED_H) if geo.is_vertical_edge(self._edge)
                          else (geo.TOP_BAR_W, geo.TOP_BAR_H))
            if (rect.w, rect.h) != strip_size:
                self._expanded = rect
                rect = geo.clamp_rect(geo.collapsed_rect(rect, self._edge), area)
            else:
                self._expanded = geo.expanded_rect(rect, self._edge, area)
        else:
            if rect.w != geo.EXPANDED_W or rect.h != geo.EXPANDED_H:
                rect = geo.expanded_rect(rect, self._edge, area)
            self._expanded = rect
        self._place(rect, collapsed=collapsed)
        self.apply_data(None)

    def apply_data(self, payload: Optional[dict]) -> None:
        """更新三卡数据（主程序 60s 推送一次）；空 payload 只影响首次占位。"""
        if payload is not None:
            self._cards_payload = payload
        self._cards = model.build(self._cards_payload, self._mask_todo)
        self._page.set_cards(self._cards)
        self.update()

    @property
    def cards(self) -> model.Cards:
        return self._cards

    def set_theme(self, theme: str) -> None:
        self._config.theme = theme
        self._page.set_theme(theme)
        self._strip.set_theme(theme)

    def set_masked(self, masked: bool) -> None:
        self._mask_todo = bool(masked)
        self.apply_data(None)

    # -----------------------------------------------------------
    # 几何
    # -----------------------------------------------------------

    def dpr(self) -> float:
        if self.isVisible():
            hwnd = win32.hwnd_of(self)
            if hwnd:
                return geo.dpr_from_dpi(win32.window_dpi(hwnd))
        try:
            return max(1.0, float(self.devicePixelRatioF()))
        except Exception:                            # pragma: no cover
            return 1.0

    def available_area(self) -> geo.Rect:
        screen = self.screen() or QApplication.primaryScreen()
        if screen is None:                           # pragma: no cover - 无显示服务
            return geo.Rect(0, 0, 1920, 1080)
        rect = screen.availableGeometry()
        return geo.Rect(rect.x(), rect.y(), rect.width(), rect.height())

    def screen_areas(self) -> List[geo.Rect]:
        areas = []
        for screen in QApplication.screens():
            rect = screen.availableGeometry()
            areas.append(geo.Rect(rect.x(), rect.y(), rect.width(), rect.height()))
        return areas or [self.available_area()]

    def default_rect(self, area: Optional[geo.Rect] = None,
                     edge: str = geo.EDGE_RIGHT) -> geo.Rect:
        """首次运行：贴指定边、距顶 96（贴边 gap=0）。"""
        area = area or self.available_area()
        edge = geo.normalize_edge(edge)
        y = area.y + 96
        if edge == geo.EDGE_LEFT:
            x = area.x
        elif edge == geo.EDGE_TOP:
            x = area.x + (area.w - geo.EXPANDED_W) // 2
            y = area.y
        elif edge == geo.EDGE_BOTTOM:
            x = area.x + (area.w - geo.EXPANDED_W) // 2
            y = area.bottom - geo.EXPANDED_H
        else:
            x = area.right - geo.EXPANDED_W
        return geo.clamp_rect(geo.Rect(x, y, geo.EXPANDED_W, geo.EXPANDED_H), area)

    def geometry_payload(self) -> dict:
        """物理像素矩形 + 边 + 收起状态（主程序原样写 setting）。"""
        physical = geo.physical_rect(self._rect, self.dpr())
        payload = physical.as_dict()
        payload.update({"edge": self._edge, "collapsed": self._collapsed})
        return payload

    def _place(self, rect: geo.Rect, collapsed: bool) -> None:
        """切换展开/收起：摘布局 → 改窗口尺寸 → 挂回目标页（R-13-01）。"""
        if collapsed:
            self._strip.set_edge(self._edge)
        target = self._strip if collapsed else self._page
        size = (geo.EXPANDED_W, geo.EXPANDED_H)
        if collapsed:
            size = ((geo.COLLAPSED_W, geo.COLLAPSED_H) if geo.is_vertical_edge(self._edge)
                    else (geo.TOP_BAR_W, geo.TOP_BAR_H))

        # ① 两页全部摘出布局并隐藏：不摘就一定会被最小尺寸钳住
        for page in (self._page, self._strip):
            if self._stack.indexOf(page) >= 0:
                self._stack.removeWidget(page)
            page.setVisible(False)
        # ② 改窗口尺寸
        self.resize(size[0], size[1])
        self._collapsed = collapsed
        # ③ 只把目标页挂回布局
        self._stack.addWidget(target)
        target.setVisible(True)
        self._stack.setCurrentWidget(target)
        # ④ 位置与原生矩形校正
        self._apply_rect(rect)

    def _apply_rect(self, rect: geo.Rect) -> None:
        self._rect = geo.Rect(int(rect.x), int(rect.y), int(rect.w), int(rect.h))
        win32.force_native_rect(self, geo.physical_rect(self._rect, self.dpr()), self.dpr())
        self.update()

    def _emit_geometry(self) -> None:
        self.geometry_changed.emit(self.geometry_payload())

    def _finish_drag(self) -> None:
        area = self.available_area()
        rect, edge = geo.snap_rect(self._rect, area)
        self._edge = edge
        self._strip.set_edge(edge)
        self._apply_rect(rect)
        self._expanded = rect
        if edge != geo.EDGE_NONE and self._collapse_enabled:
            self._collapse(silent=True)
        self._emit_geometry()

    def _collapse(self, silent: bool = False) -> None:
        if self._collapsed or self._edge == geo.EDGE_NONE:
            return
        self._expanded = self._rect
        rect = geo.clamp_rect(geo.collapsed_rect(self._expanded, self._edge), self.available_area())
        self._place(rect, collapsed=True)
        self._strip.set_edge(self._edge)
        if not silent:
            self._emit_geometry()

    def _expand(self, silent: bool = False) -> None:
        if not self._collapsed:
            return
        rect = geo.expanded_rect(self._rect, self._edge, self.available_area())
        self._place(rect, collapsed=False)
        self._expanded = rect
        if not silent:
            self._emit_geometry()

    def collapse(self) -> None:
        self._collapse()

    def expand(self) -> None:
        self._expand()

    @property
    def collapsed(self) -> bool:
        return self._collapsed

    @property
    def edge(self) -> str:
        return self._edge

    # -----------------------------------------------------------
    # 鼠标：拖动 / 点击
    # -----------------------------------------------------------

    def mousePressEvent(self, event) -> None:
        if event.button() != Qt.LeftButton:
            return super().mousePressEvent(event)
        self._collapse_timer.stop()
        self._press_pos = event.globalPosition().toPoint()
        self._press_rect = self._rect
        self._drag_started = False
        event.accept()

    def mouseMoveEvent(self, event) -> None:
        if self._press_pos is None:
            return super().mouseMoveEvent(event)
        point = event.globalPosition().toPoint()
        if not self._drag_started:
            if (point - self._press_pos).manhattanLength() < QApplication.startDragDistance():
                return
            self._drag_started = True
            self._edge = geo.EDGE_NONE            # 拖出去即脱离吸附
            self._strip.set_edge(self._edge)
            if self._collapsed:                   # 收起条太窄，拖动时先展开再跟手
                self._expand(silent=True)
            self._press_pos = point
            self._press_rect = self._rect
            return
        delta = point - self._press_pos
        self._apply_rect(self._press_rect.moved_to(self._press_rect.x + delta.x(),
                                                   self._press_rect.y + delta.y()))
        event.accept()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() != Qt.LeftButton:
            return super().mouseReleaseEvent(event)
        dragged, point = self._drag_started, event.position()
        self._press_pos = None
        self._press_rect = None
        self._drag_started = False
        if dragged:
            self._finish_drag()
        elif self._collapsed:
            self._expand()
        else:
            page = PAGE_BY_CARD.get(model.card_at(self._cards, int(point.y())), "dashboard")
            self.open_requested.emit(page)
        event.accept()

    # -----------------------------------------------------------
    # hover（默认关）
    # -----------------------------------------------------------

    def enterEvent(self, event) -> None:
        self._collapse_timer.stop()
        if self._expand_on_hover and self._collapsed:
            self._hover_timer.start(HOVER_DELAY_MS)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hover_timer.stop()
        if (self._collapse_enabled and not self._collapsed
                and self._edge != geo.EDGE_NONE and self._press_pos is None):
            self._collapse_timer.start(COLLAPSE_DELAY_MS)
        super().leaveEvent(event)

    def _on_hover_timeout(self) -> None:
        if self._expand_on_hover and self._collapsed:
            self._expand()

    def _on_collapse_timeout(self) -> None:
        if self._press_pos is None:
            self._collapse()

    # -----------------------------------------------------------
    # 桌面层挂载 / 焦点
    # -----------------------------------------------------------

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._attach()
        if win32.IS_WINDOWS:
            self._attach_timer.start(ATTACH_RETRY_MS)

    def hideEvent(self, event) -> None:
        self._attach_timer.stop()
        super().hideEvent(event)

    def _attach(self) -> None:
        hwnd = win32.hwnd_of(self)
        if not hwnd:
            return
        win32.mark_no_activate(hwnd)
        self._attached = win32.attach_to_desktop(hwnd)
        if self._attached:
            self._attach_fails = 0
            self._apply_rect(self._rect)

    def _watch_attach(self) -> None:
        """Explorer 重启后 10s 内重挂；连续 3 次失败隐藏并提示（R-13-07）。"""
        if not win32.IS_WINDOWS:
            self._attach_timer.stop()
            return
        hwnd = win32.hwnd_of(self)
        if not hwnd:
            return
        if win32.is_attached(hwnd):
            self._attach_fails = 0
            return
        self._attached = win32.attach_to_desktop(hwnd)
        if self._attached:
            self._attach_fails = 0
            self._apply_rect(self._rect)
            return
        self._attach_fails += 1
        if self._attach_fails >= ATTACH_MAX_FAILS:
            self._attach_timer.stop()
            self.hide()
            self.attach_failed.emit(self._attach_fails)

    def nativeEvent(self, event_type, message):     # pragma: no cover - 仅 Windows
        """WM_MOUSEACTIVATE → MA_NOACTIVATE：点击不激活、不抢前台。"""
        if win32.IS_WINDOWS and event_type in (b"windows_generic_MSG",
                                               b"windows_dispatcher_MSG"):
            try:
                if win32.message_id(message) == win32.WM_MOUSEACTIVATE:
                    return True, win32.MA_NOACTIVATE
            except Exception:
                pass
        return super().nativeEvent(event_type, message)

    def closeEvent(self, event) -> None:
        self._attach_timer.stop()
        self._collapse_timer.stop()
        self._hover_timer.stop()
        win32.detach_from_desktop(win32.hwnd_of(self))
        super().closeEvent(event)
