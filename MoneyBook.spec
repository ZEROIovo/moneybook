# -*- mode: python ; coding: utf-8 -*-
"""MoneyBook 双 target PyInstaller spec（M0 草案，M7 定稿）。

产物（onedir，不用 onefile——onefile 会把数据目录/解压开销带进首发体验，见 R02）：
    dist/MoneyBook/MoneyBook.exe              主程序（Flet 单窗口，console=False）
    dist/MoneyBookPanels/MoneyBookPanels.exe  小窗宿主（PySide6 一进程多窗，console=False）

Windows 构建方法（64 位，venv 已装 requirements.txt）：
    pip install pyinstaller
    pyinstaller MoneyBook.spec --noconfirm

说明：
  * M0 阶段 MoneyBookPanels 的入口暂时指向探针脚本（只验证「能打出 exe + 双击出现圆角半透明小窗」，
    不含业务）；M6 落地 panels/host.py 后把 PANELS_SCRIPT 一行改掉即可。
  * Qt 模块按 import 自动收集（PySide6 官方 PyInstaller 钩子），这里只做「排除 + 插件裁剪」，
    M7 需用体积实测复核裁剪清单（目标：主程序 ≤ 120 MB、宿主 ≤ 120 MB，合计 ≤ 240 MB）。
  * LGPLv3 合规：Qt/PySide6 动态链接、不修改 Qt 源码，随包分发 THIRD_PARTY_NOTICES 与 LICENSES/。
"""

import glob
import os

from PyInstaller.utils.hooks import collect_all

ROOT = os.path.dirname(os.path.abspath(__file__))

APP_NAME = "MoneyBook"
PANELS_NAME = "MoneyBookPanels"

# 主程序入口（Flet）
MAIN_SCRIPT = os.path.join(ROOT, "main.py")
# 小窗/热键宿主入口（PySide6，零 DB 依赖；ADR-013 §9.1）
PANELS_SCRIPT = os.path.join(ROOT, "panels", "host.py")

# —— 许可与声明（LGPLv3 / Apache-2.0 / PSF）——
LICENSE_DATAS = [(os.path.join(ROOT, "THIRD_PARTY_NOTICES"), ".")]
LICENSE_DATAS += [(p, "LICENSES") for p in glob.glob(os.path.join(ROOT, "LICENSES", "*"))]

# —— Flet 运行时：0.24.1 自带 flet/bin 下的 Flutter 客户端与 flet/web 资产 ——
FLET_DATAS, FLET_BINARIES, FLET_HIDDEN = collect_all("flet")

# —— 明确排除的重模块（第二套 GUI 栈只带 QtCore/QtGui/QtWidgets）——
COMMON_EXCLUDES = [
    "tkinter",
    "unittest",
    "pydoc",
    "pytest",
    "IPython",
]
QT_EXCLUDES = [
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineWidgets",
    "PySide6.QtWebEngineQuick",
    "PySide6.QtWebChannel",
    "PySide6.QtQml",
    "PySide6.QtQuick",
    "PySide6.QtQuickWidgets",
    "PySide6.QtQuick3D",
    "PySide6.Qt3DCore",
    "PySide6.Qt3DRender",
    "PySide6.QtMultimedia",
    "PySide6.QtMultimediaWidgets",
    "PySide6.QtCharts",
    "PySide6.QtDataVisualization",
    "PySide6.QtGraphs",
    "PySide6.QtPdf",
    "PySide6.QtPdfWidgets",
    "PySide6.QtSql",
    "PySide6.QtTest",
    "PySide6.QtDesigner",
    "PySide6.QtHelp",
    "PySide6.QtUiTools",
    "PySide6.QtBluetooth",
    "PySide6.QtNfc",
    "PySide6.QtPositioning",
    "PySide6.QtSensors",
    "PySide6.QtSerialPort",
    "PySide6.QtWebSockets",
    "PySide6.QtScxml",
    "PySide6.QtStateMachine",
    "PySide6.QtRemoteObjects",
    "PySide6.QtSpatialAudio",
    "PySide6.QtTextToSpeech",
]
# 主程序不用 Qt；宿主不用 Flet
MAIN_EXCLUDES = COMMON_EXCLUDES + QT_EXCLUDES + ["PySide6", "shiboken6"]
PANELS_EXCLUDES = COMMON_EXCLUDES + [
    "flet",
    "flet_core",
    "flet_runtime",
    "cryptography",
    "uvicorn",
    "fastapi",
    "watchdog",
]

# —— 只保留这些 Qt 插件目录（其余在 M7 按实测再删）——
QT_PLUGIN_KEEP = ("platforms", "styles", "imageformats", "iconengines", "generic", "platformthemes")


def _prune_qt_plugins(entries):
    """过滤 PySide6 插件条目，去掉多媒体/SQL/QML 等用不到的插件（减小体积，见 R27）。

    入参可能是 (dest, src, typecode) 也可能是 (dest, src)，这里只读 dest、原样保留条目。
    """
    kept = []
    for entry in entries:
        norm = entry[0].replace("\\", "/")
        if "/plugins/" in norm:
            plugin_dir = norm.split("/plugins/", 1)[1].split("/", 1)[0]
            if plugin_dir not in QT_PLUGIN_KEEP:
                continue
        kept.append(entry)
    return kept


# ============================================================
# target 1：MoneyBook.exe（Flet 主程序）
# ============================================================
a_main = Analysis(
    [MAIN_SCRIPT],
    pathex=[ROOT],
    binaries=FLET_BINARIES,
    datas=FLET_DATAS + LICENSE_DATAS,
    hiddenimports=FLET_HIDDEN
    + [
        "pages.dashboard",
        "pages.ledger",
        "pages.inventory",
        "pages.bookmarks",
        "pages.secrets",
        "utils.export",
        "utils.i18n",
        "ui.nav",
        "services.panel_control",
        "services.quick_entry_service",
        "services.shelf_service",
        "services.archive",
        "services.drop_rules",
        "services.ipc",
        "panels.hotkey_core",
        "panels.shelf_geometry",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=MAIN_EXCLUDES,
    noarchive=False,
)
pyz_main = PYZ(a_main.pure)

exe_main = EXE(
    pyz_main,
    a_main.scripts,
    [],
    exclude_binaries=True,
    name=APP_NAME,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,  # UPX 易触发杀软误报（R27），关闭
    console=False,  # TODO(M7)：--noconsole 后异常需落日志，避免用户看不到崩溃原因
    disable_windowed_traceback=False,
    icon=None,  # TODO(M7)：assets/moneybook.ico
    version=None,  # TODO(M7)：packaging/version_info.txt
)

coll_main = COLLECT(
    exe_main,
    a_main.binaries,
    a_main.datas,
    strip=False,
    upx=False,
    name=APP_NAME,
)

# ============================================================
# target 2：MoneyBookPanels.exe（PySide6 小窗宿主）
# ============================================================
a_panels = Analysis(
    [PANELS_SCRIPT],
    pathex=[ROOT],
    binaries=[],
    datas=LICENSE_DATAS,
    hiddenimports=["PySide6.QtCore", "PySide6.QtGui", "PySide6.QtWidgets",
                   "panels.file_shelf", "panels.shelf_geometry",
                   "panels.quick_entry_window", "services.drop_rules"],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=PANELS_EXCLUDES,
    noarchive=False,
)
pyz_panels = PYZ(a_panels.pure)

exe_panels = EXE(
    pyz_panels,
    a_panels.scripts,
    [],
    exclude_binaries=True,
    name=PANELS_NAME,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,  # M0 联调想看 [drop] 输出时可临时改 True
    disable_windowed_traceback=False,
    icon=None,  # TODO(M6)
    version=None,  # TODO(M7)
)

coll_panels = COLLECT(
    exe_panels,
    _prune_qt_plugins(a_panels.binaries),
    _prune_qt_plugins(a_panels.datas),
    strip=False,
    upx=False,
    name=PANELS_NAME,
)
