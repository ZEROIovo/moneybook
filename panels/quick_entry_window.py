"""
panels/quick_entry_window.py — 全局热键快速记账输入条（PySide6）

对应《v1.3 三项交互设计》§3：
  - 620 固定宽、圆角 18、高 64 / 带副行 96；
  - 不抢前台：WA_ShowWithoutActivating + WS_EX_NOACTIVATE + WS_EX_TOOLWINDOW；
  - 输入法组合中 Enter 只上屏（QInputMethodEvent.preeditString 非空即视为组合中）；
  - Enter 提交（300ms 防抖）、Esc 收起保留草稿、失焦 3 秒自动收起；
  - 提交后焦点还原到原窗口（FocusKeeper）；
  - 解析失败只改描边 + 副行文案，不抖动、不弹窗；
  - chip 可交互：Tab / Shift+Tab 在「分类 ↔ 账户」间切换，↑↓（或 ←→）改值，
    点 chip 也能选中；手动选择随提交一起上报，主程序用同样的覆盖值重新解析。
    **IME 组合期间 Tab 直接放行**（交给输入法选词），不吞键。

本文件依赖 PySide6，只由 panels/host.py 导入；业务解析复用
`services.quick_entry`（纯 Python，无 Qt/DB）。
"""

from __future__ import annotations

import ctypes
import os

from PySide6.QtCore import QEvent, QPoint, QTimer, Qt, Signal
from PySide6.QtGui import (QColor, QCursor, QFont, QGuiApplication, QPainter,
                           QPainterPath, QPalette, QPen)
from PySide6.QtWidgets import (QGraphicsDropShadowEffect, QHBoxLayout, QLabel,
                               QLineEdit, QSizePolicy, QVBoxLayout, QWidget)

from panels.style import RADIUS, WINDOW_H, WINDOW_H_HINT, WINDOW_W, palette
from services import quick_entry

AUTO_HIDE_MS = 3000
HIDE_FADE_MS = 90


def _font(px, weight=QFont.Normal, family=None) -> QFont:
    f = QFont(family or "Microsoft YaHei UI")
    f.setPixelSize(px)
    f.setWeight(weight)
    return f


class _Chip(QLabel):
    """可点击的分类 / 账户 chip（点一下即选中，Tab 也能切到）。"""

    clicked = Signal()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)


class QuickEntryWindow(QWidget):
    submitted = Signal(object)
    dismissed = Signal()

    def __init__(self, context=None, mode="dark", parent=None):
        super().__init__(parent)
        self.colors = palette(mode)
        self.context = dict(context or {})
        self.draft = ""
        self._parsed = {"ok": False}
        self._ime_composing = False
        self._submitting = False
        self._external_error = ""
        self._parse_ok = False
        self._gate = quick_entry.SubmitGate()
        self._cycle = quick_entry.ChipCycle()
        self._cycle.set_context(self.context.get("categories"),
                                self.context.get("accounts"))
        self._blur_timer = QTimer(self)
        self._blur_timer.setSingleShot(True)
        self._blur_timer.timeout.connect(self._maybe_auto_hide)
        self._closing_timer = QTimer(self)
        self._closing_timer.setSingleShot(True)
        self._closing_timer.timeout.connect(self._finish_hide)

        from panels.focus import FocusKeeper
        self.focus = FocusKeeper()

        self.setWindowFlags(
            Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setFixedSize(WINDOW_W, WINDOW_H)
        self.setWindowTitle("MoneyBook 快速记账")
        self._build()
        self._apply_style()
        self._refresh_preview()

    # -----------------------------------------------------------
    # 绘制：不透明浮层面 + 1px 描边（三种边：默认 / 聚焦 / 错误）
    # -----------------------------------------------------------
    def paintEvent(self, event):
        c = self.colors
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        rect = self.rect().adjusted(1, 1, -1, -1)
        path = QPainterPath()
        path.addRoundedRect(rect, RADIUS, RADIUS)
        painter.fillPath(path, QColor(c["surface"]))
        if self.line.text().strip():
            border = c["danger_line"] if not self._parse_ok else c["accent"]
        else:
            border = c["line"]
        painter.setPen(QPen(QColor(border), 1))
        painter.drawPath(path)
        painter.end()

    # -----------------------------------------------------------
    # 构建
    # -----------------------------------------------------------
    def _build(self):
        self.setLayout(QVBoxLayout(self))
        root = self.layout()
        root.setContentsMargins(14, 12, 12, 12)
        root.setSpacing(0)

        row = QHBoxLayout()
        row.setSpacing(10)
        self.badge = QLabel("¥", self)
        self.badge.setAlignment(Qt.AlignCenter)
        self.badge.setFixedSize(26, 26)
        row.addWidget(self.badge)

        self.line = QLineEdit(self)
        self.line.setObjectName("entry")
        self.line.setPlaceholderText("午饭 15 现金")
        self.line.setFrame(False)
        self.line.setMaxLength(500)
        self.line.setCursorWidth(2)
        self.line.setFont(_font(18, QFont.Medium))
        pal = self.line.palette()
        pal.setColor(QPalette.PlaceholderText, QColor(self.colors["text3"]))
        self.line.setPalette(pal)
        self.line.textChanged.connect(self._on_text_changed)
        self.line.installEventFilter(self)
        self.line.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        row.addWidget(self.line, 1)

        self.type_chip = QLabel("支出", self)
        self.amount_label = QLabel("−¥0.00", self)
        self.amount_label.setFont(_font(17, QFont.Bold, "Consolas"))
        self.amount_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.category_chip = _Chip("", self)
        self.account_chip = _Chip("", self)
        for w in (self.type_chip, self.category_chip, self.account_chip):
            w.setFixedHeight(24)
            w.setAlignment(Qt.AlignCenter)
            row.addWidget(w)
        self.category_chip.clicked.connect(lambda: self._choose_chip("category"))
        self.account_chip.clicked.connect(lambda: self._choose_chip("account"))
        self.category_chip.setToolTip("Tab 切到账户 · ↑↓ 改分类")
        self.account_chip.setToolTip("Tab 切回分类 · ↑↓ 改账户")
        row.addWidget(self.amount_label)

        self.hint_enter = QLabel("↵", self)
        self.hint_esc = QLabel("esc", self)
        for w in (self.hint_enter, self.hint_esc):
            w.setAlignment(Qt.AlignCenter)
            w.setFixedSize(20, 20)
            row.addWidget(w)
        row.addSpacing(2)
        root.addLayout(row)

        self.secondary = QLabel("", self)
        self.secondary.setFont(_font(11))
        self.secondary.setFixedHeight(32)
        self.secondary.setContentsMargins(2, 8, 0, 0)
        self.secondary.hide()
        root.addWidget(self.secondary)

        self._shadow = QGraphicsDropShadowEffect(self)
        self._shadow.setBlurRadius(40)
        self._shadow.setOffset(0, 16)
        self._shadow.setColor(QColor(0, 0, 0, 140))
        self.setGraphicsEffect(self._shadow)

    def _chip_qss(self, bg, fg, radius=999, size=11):
        return ("QLabel { background: %s; color: %s; border-radius: %dpx;"
                " padding: 0 8px; font-size: %dpx; }" % (bg, fg, radius, size))

    def _apply_style(self):
        c = self.colors
        self.badge.setStyleSheet(
            "QLabel { background: %s; color: %s; border-radius: 8px;"
            " font-size: 12px; font-weight: 700; }" % (c["accent_tint"], c["accent"]))
        self.line.setStyleSheet(
            "QLineEdit { background: transparent; border: none; color: %s;"
            " selection-background-color: %s; selection-color: %s; }"
            % (c["text"], c["accent_tint"], c["accent"]))
        pal = self.line.palette()
        pal.setColor(QPalette.PlaceholderText, QColor(c["text3"]))
        self.line.setPalette(pal)
        self.amount_label.setStyleSheet("QLabel { color: %s; }" % c["text"])
        for w in (self.hint_enter, self.hint_esc):
            w.setStyleSheet(
                "QLabel { border: 1px solid %s; border-radius: 5px; color: %s;"
                " font-size: 9px; }" % (c["line"], c["text3"]))
        self.secondary.setStyleSheet("QLabel { color: %s; }" % c["text3"])
        self._style_chips()
        self.update()

    def _style_chips(self):
        c = self.colors
        if self._parse_ok and self._parsed.get("type") == quick_entry.INCOME:
            self.type_chip.setStyleSheet(self._chip_qss(c["accent_tint"], c["accent"]))
            self.amount_label.setStyleSheet("QLabel { color: %s; }" % c["accent"])
        else:
            self.type_chip.setStyleSheet(self._chip_qss(c["surface2"], c["text2"]))
            self.amount_label.setStyleSheet("QLabel { color: %s; }" % c["text"])
        for slot, widget in (("category", self.category_chip),
                             ("account", self.account_chip)):
            active = self._cycle.active == slot
            widget.setStyleSheet(self._chip_qss(
                c["accent_tint"] if active else c["surface2"],
                c["accent"] if active else c["text2"]))

    # -----------------------------------------------------------
    # 上下文 / 主题
    # -----------------------------------------------------------
    def set_context(self, context=None):
        self.context = dict(context or {})
        self._cycle.set_context(self.context.get("categories"),
                                self.context.get("accounts"))
        self._cycle.sync(self._parsed.get("type"))
        self._refresh_preview()

    def set_theme(self, mode="dark"):
        self.colors = palette(mode)
        self._apply_style()
        self._refresh_preview()

    # -----------------------------------------------------------
    # 位置 / 显示
    # -----------------------------------------------------------
    def _target_pos(self) -> QPoint:
        cursor = QCursor.pos()
        screen = QGuiApplication.screenAt(cursor) or QGuiApplication.primaryScreen()
        geo = screen.availableGeometry()
        w = self.width() or WINDOW_W
        h = max(self.height(), WINDOW_H)
        x = cursor.x() + 16
        y = cursor.y() + 16
        if x + w > geo.right() - 8:
            x = cursor.x() - w - 16
        if y + h > geo.bottom() - 8:
            y = cursor.y() - h - 16
        x = max(geo.left() + 8, min(x, geo.right() - w - 8))
        y = max(geo.top() + 8, min(y, geo.bottom() - h - 8))
        return QPoint(x, y)

    def show_at_cursor(self, text=None, error=""):
        if text is not None:
            self.draft = text
        else:
            self._cycle.clear()                 # 每次重新打开不带上次的手动选择
        self._external_error = error or ""
        self._submitting = False
        self._closing_timer.stop()
        self.line.setText(self.draft)
        self._refresh_preview()
        self.move(self._target_pos())
        hwnd = int(self.winId())
        self._apply_native_style(hwnd)
        self.focus.remember(hwnd)
        self.show()
        self.raise_()
        # NOACTIVATE 窗口默认不接收键盘；这里短暂激活再在收起时还原（R-1）
        self.focus.present(hwnd, activate=True)
        self.line.setFocus(Qt.OtherFocusReason)
        self.line.selectAll()
        self._blur_timer.stop()

    def _apply_native_style(self, hwnd):
        """WS_EX_TOOLWINDOW（不进 Alt+Tab）+ WS_EX_NOACTIVATE（不抢前台）。

        真机若发现 NOACTIVATE 下无法输入（R-1），可设
        MONEYBOOK_QUICK_ENTRY_NOACTIVATE=0 退回「短暂激活」策略。
        """
        if os.name != "nt":
            return
        try:
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            style = user32.GetWindowLongW(ctypes.c_void_p(hwnd), -20)
            ex = style | 0x00000080                    # WS_EX_TOOLWINDOW
            if os.environ.get("MONEYBOOK_QUICK_ENTRY_NOACTIVATE", "1") != "0":
                ex |= 0x08000000                       # WS_EX_NOACTIVATE
            user32.SetWindowLongW(ctypes.c_void_p(hwnd), -20, ex)
        except Exception:
            pass

    # -----------------------------------------------------------
    # 解析预览
    # -----------------------------------------------------------
    def _parse(self, text):
        """解析 + chip 手动覆盖：先取自动结果定类型，再按同口径套用覆盖值。"""
        base = quick_entry.parse(text, **self.context)
        self._cycle.sync(base.get("type"))
        if not base.get("ok"):
            return base
        return quick_entry.parse(
            text,
            category_override=self._cycle.selected.get("category"),
            account_override=self._cycle.selected.get("account"),
            **self.context)

    # -----------------------------------------------------------
    # chip 交互（Tab 切换 / ↑↓ 改值 / 点击选中）
    # -----------------------------------------------------------
    def _choose_chip(self, slot):
        """点 chip：先选中它；再点一次就轮下一个候选。"""
        if self._cycle.active == slot:
            self._cycle.step(1, type_=self._parsed.get("type"))
        else:
            self._cycle.active = slot
            if not self._cycle.selected.get(slot):
                self._cycle.step(1, type_=self._parsed.get("type"))
        self._refresh_preview()

    def _cycle_tab(self, back=False):
        self._cycle.tab(back)
        self._refresh_preview()
        return True

    def _cycle_step(self, direction):
        if not self._cycle.step(direction, type_=self._parsed.get("type")):
            return False
        self._refresh_preview()
        return True

    def _on_text_changed(self, text):
        self._external_error = ""
        self._refresh_preview()

    def _refresh_preview(self):
        text = self.line.text().strip()
        self._parsed = {"ok": False}
        self._parse_ok = False
        error = self._external_error

        if not text:
            self.type_chip.setText("支出")
            self.amount_label.setText("−¥0.00")
            for w in (self.type_chip, self.amount_label, self.account_chip):
                w.hide()
            last_cat = (self.context or {}).get("last_category")
            last_acct = (self.context or {}).get("last_account")
            last = " · ".join([str(v) for v in (last_cat, last_acct) if v])
            if last:
                self.category_chip.setText("上次：%s" % last)
                self.category_chip.show()
            else:
                self.category_chip.hide()
            self.secondary.hide()
            self._resize_for(False)
            self._style_chips()
            self.update()
            return

        parsed = self._parse(text)
        self._parsed = parsed
        self._parse_ok = bool(parsed.get("ok"))
        for w in (self.type_chip, self.amount_label):
            w.show()
        self.type_chip.setText(parsed.get("type_text") or "支出")
        if self._parse_ok:
            self.amount_label.setText(parsed["amount_text"])
            self.category_chip.setText(parsed.get("category") or "其他")
            self.category_chip.show()
            if parsed.get("account"):
                self.account_chip.setText(parsed["account"])
                self.account_chip.show()
            else:
                self.account_chip.hide()
            if self._ime_composing:
                error = "输入法组合中 · Enter 只上屏，不提交"
            else:
                error = ""
            if error:
                hint = error
            elif self._cycle.active:
                hint = "%s：↑↓ 改值 · Tab 切换 · Enter 记账" % (
                    quick_entry.CHIP_LABELS.get(self._cycle.active, "chip"))
            else:
                hint = "Enter 记账 · Tab 切分类/账户 · Esc 取消"
            self.secondary.setText(hint)
            self.secondary.setStyleSheet(
                "QLabel { color: %s; }" % self.colors["text3"])
            self.secondary.show()
        else:
            self.amount_label.setText("缺金额")
            self.amount_label.setStyleSheet(
                "QLabel { color: %s; }" % self.colors["danger"])
            self.category_chip.hide()
            self.account_chip.hide()
            msg = error or parsed.get("error") or "没读懂这句话"
            self.secondary.setText(msg)
            self.secondary.setStyleSheet(
                "QLabel { color: %s; }" % self.colors["danger"])
            self.secondary.show()
        self._style_chips()
        if not self._parse_ok:
            self.amount_label.setStyleSheet(
                "QLabel { color: %s; }" % self.colors["danger"])
        self._resize_for(True)
        self.update()

    def _resize_for(self, secondary):
        self.setFixedHeight(WINDOW_H_HINT if secondary else WINDOW_H)

    # -----------------------------------------------------------
    # 键盘 / 输入法
    # -----------------------------------------------------------
    def eventFilter(self, obj, event):
        if obj is self.line:
            if event.type() == QEvent.InputMethod:
                self._ime_composing = bool(event.preeditString())
                self._refresh_preview()
            elif event.type() == QEvent.KeyPress:
                key = event.key()
                if key in (Qt.Key_Return, Qt.Key_Enter):
                    if self._ime_composing:
                        return False            # 组合中 Enter 只上屏
                    self._submit()
                    return True
                if key in (Qt.Key_Tab, Qt.Key_Backtab):
                    if self._ime_composing:
                        return False            # 组合中 Tab 交给输入法选词，不吞键
                    if not self._parse_ok:
                        return False            # 还没解析出结果：Tab 不接管
                    back = (key == Qt.Key_Backtab
                            or bool(event.modifiers() & Qt.ShiftModifier))
                    return self._cycle_tab(back)
                if self._cycle.active and key in (Qt.Key_Up, Qt.Key_Down,
                                                  Qt.Key_Left, Qt.Key_Right):
                    direction = -1 if key in (Qt.Key_Up, Qt.Key_Left) else 1
                    if self._cycle_step(direction):
                        return True
                if key == Qt.Key_Escape:
                    self.dismiss()
                    return True
        return super().eventFilter(obj, event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self.dismiss()
            return
        if event.key() in (Qt.Key_Return, Qt.Key_Enter):
            if not self._ime_composing:
                self._submit()
                return
        super().keyPressEvent(event)

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        if self.isVisible():
            self._blur_timer.start(AUTO_HIDE_MS)

    def _maybe_auto_hide(self):
        # NOACTIVATE 下 isActiveWindow 可能为 False，但输入框仍有焦点；
        # 有焦点就说明用户还在输入，不能 3 秒误收。
        if (self.isVisible() and not self._submitting
                and not self.line.hasFocus() and not self.isActiveWindow()):
            self.dismiss()

    # -----------------------------------------------------------
    # 提交 / 收起
    # -----------------------------------------------------------
    def _submit(self):
        if self._submitting or not self._gate.allow():
            return
        text = self.line.text().strip()
        if not text:
            return
        if not self._parse(text).get("ok"):
            self._refresh_preview()
            return
        self._submitting = True
        self.draft = text
        payload = {"text": text}
        payload.update(self._cycle.selection())   # 手动选择随提交上报（主程序同口径重算）
        self.submitted.emit(payload)
        self._closing_timer.start(HIDE_FADE_MS)

    def _finish_hide(self):
        if not self.isVisible() and not self._submitting:
            return
        self.hide()
        self._submitting = False
        self.focus.restore()
        self.dismissed.emit()

    def dismiss(self):
        if self._submitting:
            return
        self.draft = self.line.text()          # Esc / 失焦：保留本次输入
        self._blur_timer.stop()
        self._closing_timer.stop()
        self.hide()
        self.focus.restore()
        self.dismissed.emit()

    def show_error(self, message, text=None):
        """主程序落库失败：重新显示并进入失败态（不丢已输入文本）。"""
        self._submitting = False
        self._closing_timer.stop()
        self.show_at_cursor(text if text is not None else self.draft, error=message)
