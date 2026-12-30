"""panels/host_args.py — 宿主启动参数校验（纯逻辑，可单测；宿主零 DB 依赖）。

ADR-013 §3.3 硬约束 1：主程序与宿主必须指向同一个数据目录/库，
不一致时宿主**拒绝启动**，防止环境变量差异导致两个库。
"""

from __future__ import annotations

import os

from panels.hotkey_core import HotkeyError, parse_hotkey


def _norm(path):
    return os.path.normcase(os.path.abspath(str(path)))


def validate(data_dir, db_path, hotkey, isdir=os.path.isdir):
    """返回错误文案或 None。"""
    data_dir_n = _norm(data_dir)
    db_n = _norm(db_path)
    if not isdir(data_dir_n):
        return "数据目录不存在：%s" % data_dir
    expected = os.path.join(data_dir_n, "moneybook.db")
    if db_n != expected:
        return "宿主参数不一致：--db 应为 %s（实际 %s）" % (expected, db_n)
    try:
        parse_hotkey(hotkey)
    except HotkeyError as exc:
        return str(exc)
    return None
