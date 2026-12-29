"""panels — 原生宿主（PySide6 独立进程，零数据库依赖，ADR-011 / ADR-013）。

模块划分：
  geometry.py  小部件几何：吸附、收纳、展开、DPI 换算（纯函数，无 Qt）
  style.py     桌面浮层令牌 float.*（不依赖 Qt，只给色值）
  model.py     小部件三卡的视图模型（payload → 展示文本，纯函数）
  win32.py     Win32 原生能力：WorkerW 挂载、不抢焦点、物理像素矩形、DPI
  widget.py    桌面磁吸小部件（三卡 240×316 / 收起条 40×140）
  ipc.py       行分隔 JSON 的命名管道（主程序 ↔ 宿主）
  host.py      宿主入口：QApplication + 窗口注册表 + 命令分发

红线：宿主不 import db、不打开 SQLite；几何与业务数据全部由主程序经 IPC 下发。
本包在未安装 PySide6 时仍可安全 import（widget/host 内做延迟导入）。
"""

__all__ = ["geometry", "style", "model", "win32", "ipc"]

# 小部件尺寸（与《v1.3 交互视觉方案》§4.2 一致）
EXPANDED_W = 240
EXPANDED_H = 316
COLLAPSED_W = 40
COLLAPSED_H = 140
