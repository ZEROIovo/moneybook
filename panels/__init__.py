"""panels — MoneyBook 原生宿主（PySide6，零数据库依赖）。

宿主只负责需要 HWND / 原生消息循环的能力：全局热键、桌面小部件、系统拖入。
业务写库一律通过 IPC 回主程序完成（ADR-013 §3.3 / §9.1）。

本包顶层**不 import PySide6 / db**，因此 Linux 单测可以直接 import
`panels.hotkey_core`、`panels.keyinject`、`panels.focus`。
"""
