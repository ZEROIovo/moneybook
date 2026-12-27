"""探针 2：PySide6 独立浮窗 7 项判据验证（对应 4.2.6 探针 2 与 ADR-011）。

判据（全部满足才进入 M6）：
  ① 无系统标题栏/边框
  ② 四角圆角抗锯齿 + 背景半透明（壁纸透出）
  ③ 始终浮于其他窗口之上
  ④ 拖动跟手
  ⑤ 拖到屏幕边缘 24 px 内吸附
  ⑥ 从资源管理器拖入文件能拿到路径
  ⑦ 任务栏无该窗口图标

用法（Windows 真机）：
    python scripts/probes/probe_pyside6_floating_card.py                 # 显示探针小窗，人工目视 ①③④⑦
    python scripts/probes/probe_pyside6_floating_card.py --screenshot out_desktop.png
    python scripts/probes/probe_pyside6_floating_card.py --selftest      # 自检 ①②⑤⑥⑦（无需人工）
    python scripts/probes/probe_pyside6_floating_card.py --selftest --screenshot out_selftest.png

自检退出码：0 = 可编程判据全部 PASS；1 = 有 FAIL；2 = 环境不支持（无法创建 QApplication）。
本文件只做选型验证，不含业务逻辑（M6 才落地 panels/host.py 与文件架业务）。
"""

from __future__ import annotations

import argparse
import os
import sys

# 圆角半径 / 吸附阈值 / 背景色（82% 白，与 4.2.3 一致）
RADIUS = 18
SNAP_PX = 24
FILL = (255, 255, 255, 209)


def _load_qt():
    """延迟导入，便于在缺依赖时给出可读提示。"""
    # QMimeData / QUrl 属于 QtCore（不是 QtGui）；QDrag*、QDropEvent、QColor、QPainter 属 QtGui
    from PySide6.QtCore import QMimeData, QPoint, QPointF, QRect, QUrl, Qt  # noqa: F401
    from PySide6.QtGui import (  # noqa: F401
        QColor,
        QDragEnterEvent,
        QDropEvent,
        QImage,
        QPainter,
        QPainterPath,
        QPen,
    )
    from PySide6.QtWidgets import QApplication, QLabel, QVBoxLayout, QWidget  # noqa: F401

    return locals()


def snap_values(x: int, y: int, w: int, h: int,
                ax: int, ay: int, aw: int, ah: int,
                threshold: int = SNAP_PX) -> tuple[int, int]:
    """贴边吸附 + 边界钳制的纯函数（不依赖 Qt，可在无 GUI 的 Linux/CI 上验证；见 R31）。

    (x, y, w, h) 为窗口矩形，(ax, ay, aw, ah) 为目标屏 availableGeometry（已排除任务栏）。
    """
    right, bottom = x + w - 1, y + h - 1
    aright, abottom = ax + aw - 1, ay + ah - 1

    if abs(x - ax) <= threshold:
        x = ax
    elif abs(right - aright) <= threshold:
        x = aright - w + 1

    if abs(y - ay) <= threshold:
        y = ay
    elif abs(bottom - abottom) <= threshold:
        y = abottom - h + 1

    # 钳制：任何情况下都留在可用区域内（换分辨率 / 改 DPI 后不越界）
    x = max(ax, min(x, aright - w + 1))
    y = max(ay, min(y, abottom - h + 1))
    return x, y


def snap_rect(geo, avail, threshold: int = SNAP_PX):
    """QRect 版本的吸附，逻辑全部在 snap_values 里。"""
    from PySide6.QtCore import QRect

    x, y = snap_values(geo.x(), geo.y(), geo.width(), geo.height(),
                       avail.x(), avail.y(), avail.width(), avail.height(), threshold)
    return QRect(x, y, geo.width(), geo.height())


def build_card(qt):
    """构造探针卡片：无边框 + 半透明 + 置顶 + 不进任务栏 + 可拖入文件。"""
    QWidget = qt["QWidget"]
    QVBoxLayout = qt["QVBoxLayout"]
    QLabel = qt["QLabel"]
    Qt = qt["Qt"]
    QColor = qt["QColor"]
    QPainter = qt["QPainter"]
    QPainterPath = qt["QPainterPath"]
    QPen = qt["QPen"]

    class FloatingCard(QWidget):
        def __init__(self) -> None:
            super().__init__()
            # ① 无边框 ③ 置顶 ⑦ Qt.Tool：Windows 上不进任务栏 / Alt-Tab
            self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
            # ② 逐像素半透明（圆角外完全透明，壁纸透出）
            self.setAttribute(Qt.WA_TranslucentBackground, True)
            # ⑥ 接收资源管理器拖入
            self.setAcceptDrops(True)
            self.setWindowTitle("MoneyBook 探针 · 悬浮文件中转窗")
            self.resize(340, 220)
            self.dropped: list[str] = []
            self._drag_offset = None
            self._drag_moved = False

            layout = QVBoxLayout(self)
            layout.setContentsMargins(18, 14, 18, 14)
            self.title = QLabel("文件中转 · 把文件拖进来")
            self.title.setStyleSheet("color:#2b2b2b;font-size:13px;")
            self.hint = QLabel("拖动标题区移动，靠近屏幕边缘 24 px 会自动吸附")
            self.hint.setStyleSheet("color:#8a8a8a;font-size:11px;")
            layout.addWidget(self.title)
            layout.addWidget(self.hint)
            layout.addStretch(1)

        # —— ② 自绘圆角 + 半透明 ——
        def paintEvent(self, _event) -> None:
            p = QPainter(self)
            p.setRenderHint(QPainter.Antialiasing, True)
            path = QPainterPath()
            path.addRoundedRect(self.rect().adjusted(1, 1, -1, -1), RADIUS, RADIUS)
            p.fillPath(path, QColor(*FILL))
            p.setPen(QPen(QColor(0, 0, 0, 26), 1))
            p.drawPath(path)

        # —— ④ 原生拖动（不逐帧 move，避免卡顿）——
        def mousePressEvent(self, event) -> None:
            if event.button() != Qt.LeftButton:
                return super().mousePressEvent(event)
            handle = self.windowHandle()
            if handle is not None and handle.startSystemMove():
                self._drag_offset = None  # 交给系统拖动，Qt 不再干预
                return
            # 兜底：远程桌面等场景 startSystemMove 失败时手动拖动
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()

        def mouseMoveEvent(self, event) -> None:
            if self._drag_offset is None:
                return super().mouseMoveEvent(event)
            self._drag_moved = True
            self.move(event.globalPosition().toPoint() - self._drag_offset)

        # —— ⑤ 松手后吸附 + 记忆位置（记忆在 M6 接 settings.panel_geom.<key>）——
        def mouseReleaseEvent(self, event) -> None:
            if self._drag_offset is not None:
                self._drag_offset = None
            self.snap_to_edge()
            return super().mouseReleaseEvent(event)

        def snap_to_edge(self) -> None:
            screen = self.screen()
            if screen is None:
                return
            target = snap_rect(self.frameGeometry(), screen.availableGeometry())
            if target.topLeft() != self.frameGeometry().topLeft():
                self.move(target.topLeft())
            print(f"[snap] geometry={self.frameGeometry().getRect()} screen={screen.name()} "
                  f"available={screen.availableGeometry().getRect()}")

        # —— ⑥ 拖入文件 ——
        def dragEnterEvent(self, event) -> None:
            mime = event.mimeData()
            if mime.hasUrls() and any(u.isLocalFile() for u in mime.urls()):
                event.acceptProposedAction()
                self.title.setText(f"松手即接收：{len(mime.urls())} 个")
            else:
                event.ignore()

        def dragMoveEvent(self, event) -> None:
            if event.mimeData().hasUrls():
                event.acceptProposedAction()

        def dropEvent(self, event) -> None:
            paths = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
            self.dropped.extend(paths)
            for path in paths:
                print(f"[drop] {path}")
            self.title.setText(f"已接收 {len(paths)} 个文件（共 {len(self.dropped)}）")
            self.hint.setText(paths[0] if paths else "")
            event.acceptProposedAction()

    return FloatingCard


def _run_snap_cases(cases) -> tuple[bool, str]:
    """吸附用例：输入输出都是纯元组，因此不装 Qt 也能跑（--logic-only）。"""
    avail = (0, 0, 1920, 1040)
    ok = True
    for (x, y, w, h), expect, desc in cases:
        got = snap_values(x, y, w, h, *avail)
        if got != tuple(expect):
            ok = False
            print(f"[snap][FAIL] {desc}: 期望 {expect} 实得 {got}")
        else:
            print(f"[snap][ok]   {desc}")
    return ok, f"{len(cases)} 个用例"


def run_selftest(qt, screenshot: str | None) -> int:
    """可编程判据自检：①②⑤⑥⑦ 用代码断言；③④ 只能目视（真机）。"""
    QApplication = qt["QApplication"]
    QImage = qt["QImage"]
    QPainter = qt["QPainter"]
    Qt = qt["Qt"]
    QPoint = qt["QPoint"]
    QMimeData = qt["QMimeData"]
    QUrl = qt["QUrl"]
    QDragEnterEvent = qt["QDragEnterEvent"]
    QDropEvent = qt["QDropEvent"]
    QPointF = qt["QPointF"]

    card = build_card(qt)()
    card.ensurePolished()
    results: list[tuple[str, str, str]] = []

    def record(cid: str, desc: str, passed: bool, detail: str) -> None:
        results.append((cid, desc, ("PASS" if passed else "FAIL") + f" · {detail}"))

    # ① 无边框
    flags = card.windowFlags()
    frameless = bool(flags & Qt.FramelessWindowHint)
    record("①", "无系统标题栏/边框", frameless, f"FramelessWindowHint={'on' if frameless else 'off'}")

    # ② 圆角 + 抗锯齿 + 半透明：离屏渲染后取像素 alpha
    img = QImage(card.size(), QImage.Format_ARGB32_Premultiplied)
    img.fill(Qt.transparent)
    painter = QPainter(img)
    card.render(painter, QPoint(0, 0))
    painter.end()
    corner = img.pixelColor(0, 0).alpha()
    outside_arc = img.pixelColor(2, 2).alpha()
    body = img.pixelColor(card.width() // 2, card.height() - 12).alpha()
    # 抗锯齿证据：圆角弧线上必须存在半透明过渡像素（纯色块填充不会出现）
    partial = any(0 < img.pixelColor(px, py).alpha() < FILL[3]
                  for px in range(0, RADIUS + 2) for py in range(0, RADIUS + 2))
    rounded_ok = corner < 8 and outside_arc < 40 and body >= 200 and partial
    translucent_ok = abs(body - FILL[3]) <= 6
    record("②", "圆角抗锯齿 + 背景半透明", rounded_ok and translucent_ok,
           f"corner_a={corner} arc_a={outside_arc} body_a={body}(期望≈{FILL[3]}) 抗锯齿过渡={partial}")

    # ③ 置顶
    on_top = bool(flags & Qt.WindowStaysOnTopHint)
    record("③", "始终置顶（标志位）", on_top, "WindowStaysOnTopHint=on，实际层级需真机目视")

    # ④ 拖动：API 存在即可编程断言，跟手体感需真机
    handle_ok = hasattr(qt["QWidget"], "windowHandle")
    sys_move = True
    try:
        from PySide6.QtGui import QWindow

        sys_move = hasattr(QWindow, "startSystemMove")
    except Exception as exc:  # pragma: no cover
        sys_move = False
        print(f"[warn] 无法核对 startSystemMove：{exc!r}")
    record("④", "拖动跟手（startSystemMove）", sys_move and handle_ok,
           "调用链存在；跟手体感需 Windows 真机目视")

    # ⑤ 吸附：纯函数用例
    cases = [
        ((5, 400, 340, 220), (0, 400), "左边缘 5px → 吸附到 0"),
        ((1575, 400, 340, 220), (1580, 400), "右边缘超出 → 吸附并钳制"),
        ((700, 3, 340, 220), (700, 0), "上边缘 3px → 吸附到 0"),
        ((700, 830, 340, 220), (700, 820), "下边缘 → 吸附到 1040-220"),
        ((700, 400, 340, 220), (700, 400), "远离边缘 → 不移动"),
    ]
    snap_ok, detail = _run_snap_cases(cases)
    record("⑤", "边缘 24px 吸附 + 边界钳制", snap_ok, detail)

    # ⑥ 拖入文件：合成 QDragEnterEvent/QDropEvent
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile("/tmp/probe_demo_1.txt"), QUrl.fromLocalFile("/tmp/probe_demo_2.pdf")])
    enter = QDragEnterEvent(QPoint(10, 10), Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier)
    card.dragEnterEvent(enter)
    drop = QDropEvent(QPointF(10, 10), Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier)
    card.dropEvent(drop)
    drop_ok = enter.isAccepted() and len(card.dropped) == 2
    record("⑥", "接收资源管理器拖入文件", drop_ok,
           f"accepted={enter.isAccepted()} 收到={card.dropped}")

    # ⑦ 任务栏无图标：Qt.Tool 是关键；真机需看任务栏
    tool = bool(flags & Qt.Tool)
    record("⑦", "任务栏无图标（Qt.Tool）", tool,
           "Qt.Tool=on；任务栏/Alt-Tab 表现需 Windows 真机目视")

    print("\n== 探针 2 自检结果 ==")
    for cid, desc, line in results:
        print(f"  {cid} {desc}: {line}")

    if screenshot:
        card.show()
        QApplication.processEvents()
        shot = card.grab()
        shot.save(screenshot)
        print(f"\n[screenshot] 已保存窗口截图：{screenshot}")
        card.hide()

    failed = [r for r in results if r[2].startswith("FAIL")]
    print(f"\n[结论] 可编程判据 {len(results) - len(failed)}/{len(results)} 通过；"
          f"③④⑦ 的实际观感仍需 Windows 真机目视确认。")
    return 0 if not failed else 1


def run_interactive(qt, screenshot: str | None, auto_close_ms: int) -> int:
    """真机目视模式：显示小窗，可拖动/吸附/拖入文件。"""
    QApplication = qt["QApplication"]
    card = build_card(qt)()
    card.show()
    print("[gui] 探针小窗已显示。请逐项目视：① 无边框 ② 圆角半透明 ③ 置顶 ④ 拖动跟手 ⑦ 任务栏无图标。",
          flush=True)
    print("[gui] 再从资源管理器拖 1~2 个文件进小窗，控制台应打印 [drop] 路径。", flush=True)

    if screenshot:
        def shoot() -> None:
            screen = QApplication.primaryScreen()
            pixmap = screen.grabWindow(0)  # 整屏，能看出壁纸透出
            pixmap.save(screenshot)
            print(f"[screenshot] 已保存整屏截图：{screenshot}", flush=True)

        from PySide6.QtCore import QTimer

        QTimer.singleShot(1500, shoot)
    if auto_close_ms > 0:
        from PySide6.QtCore import QTimer

        QTimer.singleShot(auto_close_ms, QApplication.quit)

    return QApplication.exec()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="探针 2：PySide6 独立浮窗 7 项判据")
    parser.add_argument("--selftest", action="store_true", help="跑可编程判据自检（不长期驻留窗口）")
    parser.add_argument("--logic-only", action="store_true", help="只跑吸附几何纯逻辑（不装 Qt 也可运行）")
    parser.add_argument("--screenshot", default=None, help="截图保存路径（PNG）")
    parser.add_argument("--auto-close", type=int, default=0, help="GUI 模式 N 毫秒后自动退出（默认不自动关）")
    args = parser.parse_args(argv)

    print("== 探针 2：PySide6 独立浮窗 ==")
    if args.logic_only:
        ok, detail = _run_snap_cases([
            ((5, 400, 340, 220), (0, 400), "左边缘 5px → 吸附到 0"),
            ((1575, 400, 340, 220), (1580, 400), "右边缘超出 → 吸附并钳制"),
            ((700, 3, 340, 220), (700, 0), "上边缘 3px → 吸附到 0"),
            ((700, 830, 340, 220), (700, 820), "下边缘 → 吸附到 1040-220"),
            ((700, 400, 340, 220), (700, 400), "远离边缘 → 不移动"),
        ])
        print(f"[logic-only] 吸附/钳制 {detail}：{'全部通过' if ok else '有失败用例'}")
        return 0 if ok else 1

    if not os.environ.get("DISPLAY") and sys.platform.startswith("linux") and not os.environ.get("QT_QPA_PLATFORM"):
        # Linux 无显示服务时用 offscreen，仅用于自检渲染，不代表真实桌面表现
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        print("[env] 未检测到 DISPLAY，已切换 QT_QPA_PLATFORM=offscreen（仅自检用）")

    try:
        qt = _load_qt()
    except Exception as exc:
        print(f"[SKIP] 无法 import PySide6：{exc!r}")
        print("       请先 pip install -r requirements.txt")
        return 2

    try:
        from PySide6 import __version__ as pyside_version
        from PySide6.QtCore import qVersion

        print(f"PySide6 版本：{pyside_version} / Qt {qVersion()}")
    except Exception:
        pass

    try:
        app = qt["QApplication"]([sys.argv[0]])
    except Exception as exc:
        print(f"[SKIP] 无法创建 QApplication：{exc!r}")
        return 2

    if args.selftest:
        return run_selftest(qt, args.screenshot)
    print(f"[env] platform={app.platformName()}")
    return run_interactive(qt, args.screenshot, args.auto_close)


if __name__ == "__main__":
    sys.exit(main())
