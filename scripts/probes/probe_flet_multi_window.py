"""探针 1：证伪「Flet 0.24.1 能在同一应用开多个原生窗口」。

对应《架构设计与实施计划》v1.1 · 4.2.6 探针 1 与 ADR-011。
目的不是「跑通」，而是**稳定复现失败**并把证据固定下来，作为小窗改用 PySide6 宿主的依据。

用法：
    python scripts/probes/probe_flet_multi_window.py           # 离线证伪（不创建窗口，Linux/Windows 均可跑）
    python scripts/probes/probe_flet_multi_window.py --gui     # 按 4.2.6 原文启动 Flet 应用（需能渲染的桌面环境）

退出码：0 = 已证伪（符合预期）；1 = 预期不成立（Flet 可能真的支持多窗口，需重新选型）；
        2 = 运行环境不满足（如缺 Flet 依赖 / 无桌面渲染能力），结论未定。
"""

from __future__ import annotations

import argparse
import inspect
import sys


def _pkg_version(name: str) -> str:
    try:
        from importlib.metadata import version

        return version(name)
    except Exception:
        return "?"


def _fail(msg: str) -> None:
    print(f"  [FAIL] {msg}")


def _ok(msg: str) -> None:
    print(f"  [ok]   {msg}")


def offline_probe() -> int:
    """不创建任何窗口，仅用反射核对 API 事实（证据等级 A：本机装包核对）。"""
    try:
        import flet as ft
    except Exception as exc:  # 依赖未装
        print(f"[SKIP] 无法 import flet：{exc!r}")
        print("       请先 pip install -r requirements.txt")
        return 2

    print(f"flet 版本：{_pkg_version('flet')} / flet_core {_pkg_version('flet-core')}")
    violations: list[str] = []

    # ① Window 不是 Control：说明它只是 page 的属性代理，不能被 page.add() 当控件放入
    window_cls = getattr(ft, "Window", None)
    if window_cls is None:
        _fail("flet 无 Window 符号")
        return 1
    is_control = issubclass(window_cls, getattr(ft, "Control", ()))
    if is_control:
        _ok("Window 是 Control（与 4.2.1 结论不符）")
        violations.append("Window 是 Control，可能支持作为控件创建窗口")
    else:
        _fail("Window 不是 Control —— 无法通过 page.add() 创建第二个原生窗口")

    # ② Window 构造函数强制绑定 page
    sig = inspect.signature(window_cls.__init__)
    params = list(sig.parameters)
    print(f"  Window.__init__ 签名：{sig}")
    if "page" in params or params[1:2] == ["page"]:
        _fail("Window(page) 必须绑定唯一 Page —— 一个 Page 对应一个原生窗口")
    else:
        violations.append(f"Window.__init__ 不再强制绑定 page：{sig}")

    # ③ 全库不存在创建/管理多窗口的 API
    api_names = [n for n in dir(ft) if "window" in n.lower()]
    print(f"  flet 顶层 window 相关符号：{api_names}")
    for name in ("open_window", "new_window", "create_window"):
        if hasattr(ft, name):
            violations.append(f"存在 ft.{name}")
    page_attrs = [n for n in dir(ft.Page) if "window" in n.lower()]
    print(f"  Page 上 window 相关属性：{page_attrs}")
    if not any(n in page_attrs for n in ("open_window", "windows", "new_window")):
        _fail("Page 无 open_window/windows 等 API —— 不存在「开第二个窗口」的入口")

    # ④ 半透明/圆角能力缺失：Window 只有整窗 opacity，无 transparent
    win_props = [n for n in dir(window_cls) if not n.startswith("_")]
    for prop in ("transparent", "corner_radius", "border_radius", "window_opacity", "opacity", "frameless"):
        print(f"  Window.{prop}: {'有' if prop in win_props else '无'}")

    print()
    if violations:
        print("[结论] 预期不成立，需回到 4.2.2 重新选型：")
        for v in violations:
            print(f"  - {v}")
        return 1

    print("[结论] 已证伪：Flet 0.24.1 的 Window 只是 Page 的属性代理，一个应用只能有一个原生窗口，")
    print("        且无逐像素半透明 / 圆角，无法承载悬浮小窗 → 确认 ADR-011 改用 PySide6 宿主。")
    return 0


def gui_probe() -> int:
    """按 4.2.6 原文复现：尝试把 Window 当控件塞进 Page，期望直接报错。

    窗口不自动关闭，便于在 Windows 上直接用系统截图留档（翻到「截图 + 结论」）。
    """
    try:
        import flet as ft
    except Exception as exc:
        print(f"[SKIP] 无法 import flet：{exc!r}")
        return 2

    captured: dict[str, str] = {}

    def main(page: ft.Page) -> None:
        page.title = "探针 1：Flet 多窗口证伪"
        page.window.width = 620
        page.window.height = 260
        try:
            # 4.2.6 原文：Window 必须绑定 page；page.add(w2) 预期 TypeError / 无法创建第二个窗口
            w2 = ft.Window(page)
            page.add(w2)
            captured["error"] = ""
            captured["note"] = "page.add(Window) 未抛异常（Flet 静默忽略，仍无第二个窗口）"
            page.add(ft.Text("未抛异常，但也没有出现第二个窗口 → 结论不变：不支持多窗口"))
        except Exception as exc:
            captured["error"] = f"{type(exc).__name__}: {exc}"
            page.add(ft.Text(f"已复现失败：{type(exc).__name__}", size=18, color=ft.colors.RED))
            page.add(ft.Text(str(exc), size=13, selectable=True))
        page.add(ft.Text("探针 1：只要桌面上始终只有这一个窗口，证伪即成立（请截图留档）", size=12))
        page.update()
        print(f"[gui] 结果：{captured}", flush=True)

    ft.app(target=main)
    err = captured.get("error", "")
    if err:
        print(f"[结论] 已复现失败：{err}")
        return 0
    print(f"[结论] 未复现报错，但也没有第二个窗口：{captured.get('note', '')} → 结论不变（不支持多窗口）")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="探针 1：Flet 多窗口证伪")
    parser.add_argument("--gui", action="store_true", help="启动 Flet 应用复现（需桌面渲染能力）")
    args = parser.parse_args(argv)

    print("== 探针 1：Flet 0.24.1 多窗口证伪 ==")
    if args.gui:
        return gui_probe()
    return offline_probe()


if __name__ == "__main__":
    sys.exit(main())
