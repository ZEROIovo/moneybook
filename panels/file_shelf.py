"""
panels/file_shelf.py — 悬浮文件中转小窗（PySide6 宿主，多窗口协议的一员）

取代 M1–M3 期间的 Flet 浮层 `filepanel.py`（Flet 0.24.1 拿不到系统拖入事件）：
  - 无边框、置顶、可拖动、松手吸附屏幕边缘、位置经 `geometry_changed` 回主程序记忆；
  - 拖入文件 → 本地用 `services.drop_rules`（纯逻辑）即时判定 → 确认卡 → 发 `drop_received`；
  - 复制、SHA 校验、写库、整批撤销全部在主程序（`services/shelf_service` / `archive`），
    本文件**零数据库依赖**，只认主程序下发的 `shelf_config`（归档开关、体积上限、库存物品清单）。

协议（与 panels/host.py 一起构成多窗口）：
  主 → 宿主：shelf_show / shelf_hide / shelf_toggle / shelf_config / archive_result
  宿主 → 主：drop_received {request_id, paths, kind, item_id}
            geometry_changed {window:"file_shelf", x, y, w, h, edge}
            shelf_visibility {visible}

图形部分需 Windows 真机确认（Linux 容器缺 libEGL，QApplication 起不来）；
吸附几何在 `panels/shelf_geometry.py`、拖入规则在 `services/drop_rules.py`，均有单测。
"""

from __future__ import annotations

import uuid

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (QApplication, QFrame, QHBoxLayout, QLabel,
                               QPushButton, QVBoxLayout, QWidget)

from panels import shelf_geometry as geo
from panels.style import palette
from services import drop_rules

RESULT_MS = 4000            # 结果停留时间，之后回到待拖入状态
RADIUS = 14
MAX_FILE_LINES = 4
MB = 1024 * 1024


class FileShelfWindow(QWidget):
    """悬浮文件中转小窗：宿主里的第二个窗口（第一个是快速记账输入条）。"""

    drop_received = Signal(dict)
    geometry_changed = Signal(dict)
    visibility_changed = Signal(bool)

    def __init__(self, mode="dark", parent=None):
        super().__init__(parent)
        self.colors = palette(mode)
        self._archive = {
            "enabled": False, "ask_before": True, "mode": "copy",
            "max_file_bytes": 200 * MB, "max_batch_bytes": 1024 * MB,
            "duplicate_check": True,
        }
        self._inventory = []
        self._target_kind = drop_rules.TARGET_BOOKMARK
        self._target_item = None
        self._checked = None
        self._pending = None
        self._placed = False
        self._dragging = False
        self._press_pos = None
        self._press_win = None
        self._drag_started = False

        self.setWindowFlags(
            Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAcceptDrops(True)
        self.setFixedSize(geo.PANEL_W, geo.PANEL_H)
        self.setWindowTitle("MoneyBook 文件中转")

        self._result_timer = QTimer(self)
        self._result_timer.setSingleShot(True)
        self._result_timer.timeout.connect(self._reset_state)

        self._build()
        self._apply_style()
        self._reset_state()

    # -----------------------------------------------------------
    # 构建
    # -----------------------------------------------------------
    def _build(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(8)

        header = QHBoxLayout()
        header.setSpacing(6)
        self.icon = QLabel("▤", self)
        self.title = QLabel("文件中转", self)
        self.status = QLabel("", self)
        self.close_btn = QPushButton("×", self)
        self.close_btn.setFixedSize(20, 20)
        self.close_btn.setCursor(Qt.PointingHandCursor)
        self.close_btn.clicked.connect(self.hide_shelf)
        for widget in (self.icon, self.title, self.status):
            widget.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        header.addWidget(self.icon)
        header.addWidget(self.title)
        header.addStretch(1)
        header.addWidget(self.status)
        header.addSpacing(4)
        header.addWidget(self.close_btn)
        root.addLayout(header)

        self.divider = QFrame(self)
        self.divider.setFixedHeight(1)
        root.addWidget(self.divider)

        self.zone = QWidget(self)
        zone_layout = QVBoxLayout(self.zone)
        zone_layout.setContentsMargins(12, 12, 12, 12)
        zone_layout.setSpacing(6)
        self.zone_text = QLabel("", self.zone)
        self.zone_text.setWordWrap(True)
        self.zone_text.setAlignment(Qt.AlignCenter)
        self.zone_text.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.list_label = QLabel("", self.zone)
        self.list_label.setWordWrap(True)
        self.list_label.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        self.list_label.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        zone_layout.addStretch(1)
        zone_layout.addWidget(self.zone_text)
        zone_layout.addWidget(self.list_label)
        zone_layout.addStretch(1)
        root.addWidget(self.zone, 1)

        target_row = QHBoxLayout()
        target_row.setSpacing(6)
        self.target_label = QLabel("", self)
        self.target_btn = QPushButton("改目标", self)
        self.target_btn.setCursor(Qt.PointingHandCursor)
        self.target_btn.clicked.connect(self._cycle_target)
        target_row.addWidget(self.target_label, 1)
        target_row.addWidget(self.target_btn)
        root.addLayout(target_row)

        self.hint = QLabel("", self)
        self.hint.setWordWrap(True)
        root.addWidget(self.hint)

        self.action_btn = QPushButton("归档", self)
        self.action_btn.setFixedHeight(34)
        self.action_btn.setCursor(Qt.PointingHandCursor)
        self.action_btn.clicked.connect(self._commit_pending)
        root.addWidget(self.action_btn)

    def _apply_style(self):
        c = self.colors
        self.title.setStyleSheet(
            "QLabel { color: %s; font-size: 13px; font-weight: 700; }" % c["text"])
        self.icon.setStyleSheet("QLabel { color: %s; font-size: 13px; }" % c["accent"])
        self.status.setStyleSheet("QLabel { color: %s; font-size: 10px; }" % c["text3"])
        self.close_btn.setStyleSheet(
            "QPushButton { border: none; background: transparent; color: %s;"
            " font-size: 14px; } QPushButton:hover { color: %s; }"
            % (c["text3"], c["text"]))
        self.divider.setStyleSheet("QFrame { background: %s; border: none; }" % c["line"])
        self.zone.setStyleSheet(
            "QWidget { background: %s; border: 1px solid %s; border-radius: 10px; }"
            % (c["surface2"], c["line"]))
        self.zone_text.setStyleSheet(
            "QLabel { color: %s; font-size: 12px; border: none; background: transparent; }"
            % c["text2"])
        self.list_label.setStyleSheet(
            "QLabel { color: %s; font-size: 11px; border: none; background: transparent; }"
            % c["text3"])
        self.target_label.setStyleSheet(
            "QLabel { color: %s; font-size: 11px; }" % c["text2"])
        self.target_btn.setStyleSheet(
            "QPushButton { border: 1px solid %s; border-radius: 8px; padding: 4px 8px;"
            " color: %s; font-size: 11px; background: transparent; }"
            " QPushButton:disabled { color: %s; border-color: %s; }"
            % (c["line"], c["text2"], c["text3"], c["line"]))
        self.hint.setStyleSheet("QLabel { color: %s; font-size: 10px; }" % c["text3"])
        self.action_btn.setStyleSheet(
            "QPushButton { background: %s; color: %s; border: none; border-radius: 17px;"
            " font-size: 12px; font-weight: 600; }"
            " QPushButton:disabled { background: %s; color: %s; }"
            % (c["accent"], c["on_accent"], c["surface2"], c["text3"]))
        self.update()

    def set_theme(self, mode="dark"):
        self.colors = palette(mode)
        self._apply_style()

    def paintEvent(self, _event):
        c = self.colors
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        rect = self.rect().adjusted(1, 1, -1, -1)
        path = QPainterPath()
        path.addRoundedRect(rect, RADIUS, RADIUS)
        painter.fillPath(path, QColor(c["surface"]))
        if self._dragging:
            border = c["danger_line"] if self._all_blocked() else c["accent"]
            width = 2
        else:
            border = c["line"]
            width = 1
        painter.setPen(QPen(QColor(border), width))
        painter.drawPath(path)
        painter.end()

    # -----------------------------------------------------------
    # 主程序下发的配置
    # -----------------------------------------------------------
    def apply_config(self, config):
        data = dict(config or {})
        archive_cfg = data.get("archive") or {}
        self._archive = {
            "enabled": bool(archive_cfg.get("enabled")),
            "ask_before": bool(archive_cfg.get("ask_before", True)),
            "mode": str(archive_cfg.get("mode") or "copy"),
            "max_file_bytes": max(1, int(archive_cfg.get("max_file_mb") or 200)) * MB,
            "max_batch_bytes": max(1, int(archive_cfg.get("max_batch_mb") or 1024)) * MB,
            "duplicate_check": bool(archive_cfg.get("duplicate_check", True)),
        }
        items = []
        for row in data.get("inventory_items") or []:
            try:
                items.append((int(row.get("id")), str(row.get("name") or "未命名")))
            except (TypeError, ValueError, AttributeError):
                continue
        self._inventory = items
        self._target_kind = drop_rules.TARGET_BOOKMARK
        self._target_item = None
        self.set_theme(data.get("theme") or "dark")

        rect = data.get("rect") or None
        if rect:
            try:
                saved = (int(rect["x"]), int(rect["y"]))
            except (KeyError, TypeError, ValueError):
                saved = None
            if saved is not None:
                x, y = geo.restore(saved, self.width(), self.height(), self.screen_areas())
                self.move(x, y)
                self._placed = True
        self._reset_state()

    # -----------------------------------------------------------
    # 显示 / 隐藏
    # -----------------------------------------------------------
    def show_shelf(self):
        if not self._placed:
            areas = self.screen_areas() or [self.available_area()]
            x, y = geo.default_pos(self.width(), self.height(), areas[0])
            self.move(x, y)
            self._placed = True
        self.show()
        self.raise_()
        self.visibility_changed.emit(True)

    def hide_shelf(self):
        self._result_timer.stop()
        self.hide()
        self.visibility_changed.emit(False)

    def toggle(self):
        if self.isVisible():
            self.hide_shelf()
        else:
            self.show_shelf()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self.hide_shelf()
            return
        super().keyPressEvent(event)

    # -----------------------------------------------------------
    # 屏幕几何
    # -----------------------------------------------------------
    def screen_areas(self):
        areas = []
        for screen in QGuiApplication.screens():
            box = screen.availableGeometry()
            areas.append((box.x(), box.y(), box.width(), box.height()))
        return areas

    def available_area(self):
        screen = (QGuiApplication.screenAt(self.frameGeometry().center())
                  or QGuiApplication.primaryScreen())
        box = screen.availableGeometry()
        return (box.x(), box.y(), box.width(), box.height())

    # -----------------------------------------------------------
    # 拖动与吸附（真实磁吸：松手时按最近边缘吸附）
    # -----------------------------------------------------------
    def mousePressEvent(self, event):
        if event.button() != Qt.LeftButton:
            return super().mousePressEvent(event)
        self._press_pos = event.globalPosition().toPoint()
        self._press_win = (self.x(), self.y())
        self._drag_started = False
        event.accept()

    def mouseMoveEvent(self, event):
        if self._press_pos is None:
            return super().mouseMoveEvent(event)
        point = event.globalPosition().toPoint()
        if not self._drag_started:
            if ((point - self._press_pos).manhattanLength()
                    < QApplication.startDragDistance()):
                return
            self._drag_started = True
        self.move(self._press_win[0] + point.x() - self._press_pos.x(),
                  self._press_win[1] + point.y() - self._press_pos.y())
        event.accept()

    def mouseReleaseEvent(self, event):
        if event.button() != Qt.LeftButton:
            return super().mouseReleaseEvent(event)
        dragged = self._drag_started
        self._press_pos = None
        self._press_win = None
        self._drag_started = False
        if dragged:
            self._snap_and_report()
        event.accept()

    def _snap_and_report(self):
        x, y, edge = geo.snap(self.x(), self.y(), self.width(), self.height(),
                              self.available_area())
        self.move(x, y)
        self.geometry_changed.emit({
            "x": int(x), "y": int(y),
            "w": int(self.width()), "h": int(self.height()),
            "edge": geo.normalize_edge(edge),
        })

    # -----------------------------------------------------------
    # 拖入
    # -----------------------------------------------------------
    def dragEnterEvent(self, event):
        paths = self._paths_of(event.mimeData())
        if not paths:
            event.ignore()
            return
        if not self._archive["enabled"]:
            self._dragging = False
            self.zone_text.setText("拖入归档已关闭\n设置 → 拖入归档 → 启用")
            self.list_label.setText("")
            self.hint.setText("")
            event.ignore()
            return
        self._dragging = True
        self._preview(paths)
        event.acceptProposedAction()

    def dragMoveEvent(self, event):
        if self._archive["enabled"]:
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragLeaveEvent(self, _event):
        self._dragging = False
        self._reset_state()

    def dropEvent(self, event):
        self._dragging = False
        paths = self._paths_of(event.mimeData())
        if not paths:
            self._reset_state()
            return
        event.acceptProposedAction()
        if not self._archive["enabled"]:
            self._show_error("拖入归档已关闭：设置 → 拖入归档")
            return
        checked = self._classify(paths)
        if not checked["accepted"]:
            reason = (checked["blocked"][0]["reason"] if checked["blocked"]
                      else drop_rules.REASON_EMPTY)
            self._show_error(reason)
            return
        self._checked = checked
        self._reset_target()
        if self._archive["ask_before"]:
            self._show_confirm(checked)
        else:
            self._commit([f["path"] for f in checked["accepted"]])

    def _paths_of(self, mime):
        if mime is None or not mime.hasUrls():
            return []
        raw = [url.toLocalFile() for url in mime.urls() if url.isLocalFile()]
        return drop_rules.dedupe_paths(raw)

    def _classify(self, paths):
        return drop_rules.classify_many(
            paths, self._archive["max_file_bytes"], self._archive["max_batch_bytes"])

    def _all_blocked(self):
        return bool(self._checked and not self._checked["accepted"])

    # -----------------------------------------------------------
    # 状态切换
    # -----------------------------------------------------------
    def _reset_state(self):
        self._result_timer.stop()
        self._dragging = False
        self._checked = None
        self._pending = None
        self.status.setText("")
        self.list_label.setText("")
        self.target_label.hide()
        self.target_btn.hide()
        self.action_btn.hide()
        self.hint.setText("")
        if not self._archive["enabled"]:
            self.zone_text.setText("拖入归档已关闭\n设置 → 拖入归档 → 启用")
        elif self._archive["ask_before"]:
            self.zone_text.setText("把文件拖到这里\n松手后确认归档目标")
        else:
            self.zone_text.setText("把文件拖到这里\n文档 / 压缩包自动归到收藏夹")
        self.update()

    def _preview(self, paths):
        checked = self._classify(paths)
        self._checked = checked
        self.list_label.setText(self._file_lines(checked))
        if not checked["accepted"]:
            self.zone_text.setText("不支持直接归档\n%s"
                                   % (checked["blocked"][0]["reason"]
                                      if checked["blocked"] else ""))
            self.target_label.hide()
            self.target_btn.hide()
            self.action_btn.hide()
        else:
            self.zone_text.setText("松手归档\n归到 %s" % self._target_text())
            self.target_label.setText("归到 %s" % self._target_text())
            self.target_label.show()
            self.target_btn.setEnabled(bool(self._inventory))
            self.target_btn.show()
            self.action_btn.hide()
        self.hint.setText(checked["summary"])
        self.update()

    def _show_confirm(self, checked):
        self.zone_text.setText("确认归档")
        self.list_label.setText(self._file_lines(checked))
        self.target_label.setText("归到 %s" % self._target_text())
        self.target_label.show()
        self.target_btn.setEnabled(bool(self._inventory))
        self.target_btn.show()
        self.action_btn.setText("归档 %d 个" % checked["accepted_count"])
        self.action_btn.setEnabled(True)
        self.action_btn.show()
        extra = " · %d 个将被跳过" % checked["blocked_count"] if checked["blocked_count"] else ""
        self.hint.setText("%s · 源文件保留%s" % (checked["summary"], extra))
        self.update()

    def _show_error(self, text):
        self._checked = None
        self._pending = None
        self.zone_text.setText(text)
        self.list_label.setText("")
        self.target_label.hide()
        self.target_btn.hide()
        self.action_btn.hide()
        self.hint.setText("源文件未改动")
        self.status.setText("失败")
        self._result_timer.start(RESULT_MS)
        self.update()

    def _file_lines(self, checked):
        files = checked["files"]
        lines = ["%s · %s" % (f["name"], drop_rules.format_size(f["size"]))
                 for f in files[:MAX_FILE_LINES]]
        if len(files) > MAX_FILE_LINES:
            lines.append("＋%d 个" % (len(files) - MAX_FILE_LINES))
        return "\n".join(lines)

    # -----------------------------------------------------------
    # 目标选择
    # -----------------------------------------------------------
    def _reset_target(self):
        self._target_kind = drop_rules.TARGET_BOOKMARK
        self._target_item = None

    def _cycle_target(self):
        """收藏夹 ↔ 库存物品轮换；没有库存物品时只有收藏夹一个选项。"""
        options = [(drop_rules.TARGET_BOOKMARK, None)]
        options += [(drop_rules.TARGET_INVENTORY, item_id) for item_id, _ in self._inventory]
        current = (self._target_kind, self._target_item)
        try:
            index = options.index(current)
        except ValueError:
            index = 0
        kind, item_id = options[(index + 1) % len(options)]
        self._target_kind, self._target_item = kind, item_id
        self.target_label.setText("归到 %s" % self._target_text())
        if self._checked:
            self.hint.setText("%s · 源文件保留" % self._checked["summary"])
        self.update()

    def _target_text(self):
        if self._target_kind == drop_rules.TARGET_INVENTORY:
            for item_id, name in self._inventory:
                if item_id == self._target_item:
                    return "库存 · %s" % name
            return "库存附件"
        return "收藏夹 · 文件"

    # -----------------------------------------------------------
    # 提交 / 回执
    # -----------------------------------------------------------
    def _commit_pending(self):
        if not self._checked:
            return
        paths = [f["path"] for f in self._checked["accepted"]]
        self._commit(paths)

    def _commit(self, paths):
        if not paths:
            return
        request_id = uuid.uuid4().hex
        self._pending = {"request_id": request_id, "count": len(paths)}
        self.zone_text.setText("归档中…")
        self.list_label.setText("")
        self.target_label.hide()
        self.target_btn.hide()
        self.action_btn.setEnabled(False)
        self.action_btn.hide()
        self.hint.setText("正在复制校验，源文件不改动")
        self.update()
        self.drop_received.emit({
            "request_id": request_id,
            "paths": list(paths),
            "kind": self._target_kind,
            "item_id": self._target_item,
        })

    def on_archive_result(self, message):
        """主程序回执（archive_result）：只认当前请求，过期回执不覆盖新状态。"""
        message = message if isinstance(message, dict) else {}
        pending = self._pending
        if pending and message.get("request_id") not in (None, pending["request_id"]):
            return
        self._pending = None
        self._checked = None
        self._drag_started = False
        ok = bool(message.get("ok"))
        text = str(message.get("message") or message.get("error")
                   or ("已归档" if ok else "没归档成功"))
        self.zone_text.setText(text)
        self.list_label.setText("")
        self.target_label.hide()
        self.target_btn.hide()
        self.action_btn.setEnabled(True)
        self.action_btn.hide()
        self.hint.setText("可整批撤销（归档记录）" if ok else "源文件未改动")
        self.status.setText("已完成" if ok else "失败")
        self.status.setStyleSheet(
            "QLabel { color: %s; font-size: 10px; }"
            % (self.colors["accent"] if ok else self.colors["danger"]))
        self._result_timer.start(RESULT_MS)
        self.update()
