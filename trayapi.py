"""
trayapi.py — MoneyBook 开机自启（Windows）

方案（B 方案，v1.1 定稿）：
  开机自启 = 拉起主应用 main.py
  悬浮小窗是主应用内组件，随主应用按开关状态出现。

实现方式：在当前用户的「启动」文件夹里放一个 .url 快捷方式
  %APPDATA%\\Microsoft\\Windows\\Start Menu\\Programs\\Startup\\MoneyBook.url
内容指向 python.exe + main.py，无需管理员权限，也不写注册表。

非 Windows 平台（开发/调试时）这些函数安全地 no-op。
"""

import os
import sys

# 启动文件夹里的快捷方式名
SHORTCUT_NAME = "MoneyBook.url"


# ---------------------------------------------------------------
# 平台判断与路径
# ---------------------------------------------------------------

def is_windows():
    return os.name == "nt"


def _startup_dir():
    """返回 Windows 启动文件夹路径。"""
    appdata = os.environ.get("APPDATA")
    if not appdata:
        return None
    return os.path.join(
        appdata,
        "Microsoft", "Windows", "Start Menu", "Programs", "Startup",
    )


def _shortcut_path():
    d = _startup_dir()
    if not d:
        return None
    return os.path.join(d, SHORTCUT_NAME)


def _main_path():
    """main.py 的绝对路径（假设它在项目根目录）。"""
    base = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(base, "main.py")


def _python_exe():
    """当前运行用的 python 解释器（打包后为 exe 路径）。"""
    return sys.executable


# ---------------------------------------------------------------
# 开关自启
# ---------------------------------------------------------------

def enable_autostart():
    """写入启动快捷方式。成功返回 True。"""
    if not is_windows():
        return False
    path = _shortcut_path()
    if not path:
        return False
    try:
        # .url 文件内容：指向 python main.py
        # 用 file:// 形式，命令行参数靠「快捷方式」不好传，
        # 因此这里改为写一个 .bat 更稳妥：
        bat = os.path.join(os.path.dirname(path), "MoneyBook.bat")
        with open(bat, "w", encoding="utf-8") as f:
            f.write('@echo off\r\n')
            f.write(f'cd /d "{os.path.dirname(_main_path())}"\r\n')
            f.write(f'start "" "{_python_exe()}" "{_main_path()}"\r\n')
        # .url 指向这个 bat
        with open(path, "w", encoding="utf-8") as f:
            f.write("[InternetShortcut]\n")
            f.write(f"URL=file:///{bat.replace(os.sep, '/')}\n")
        return True
    except Exception:
        return False


def disable_autostart():
    """删除启动快捷方式。"""
    if not is_windows():
        return False
    path = _shortcut_path()
    if not path:
        return False
    ok = True
    for p in (path, os.path.join(os.path.dirname(path), "MoneyBook.bat")):
        try:
            if os.path.exists(p):
                os.remove(p)
        except Exception:
            ok = False
    return ok


def is_autostart_enabled():
    """当前是否已开启自启。"""
    if not is_windows():
        return False
    path = _shortcut_path()
    return bool(path) and os.path.exists(path)


def apply_autostart(enabled: bool):
    """按开关状态应用自启设置。"""
    return enable_autostart() if enabled else disable_autostart()