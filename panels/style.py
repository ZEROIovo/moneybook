"""
panels/style.py — 宿主浮层设计令牌（对应设计稿 §2 float.*）

宿主不读数据库 / 不 import skin.py，主题由主程序通过 IPC `set_theme` 下发；
这里只保留两组固定值，避免两套 GUI 栈互相依赖。
"""

from __future__ import annotations

FLOAT = {
    "dark": {
        "surface": "#17171A",
        "surface2": "#1FFFFFFF",
        "line": "#21FFFFFF",
        "text": "#F4F1EA",
        "text2": "#B9B4A9",
        "text3": "#8A857B",
        "accent": "#C9A227",
        "accent_tint": "#1FC9A227",
        "danger": "#D96C5F",
        "danger_line": "#80D96C5F",
        "on_accent": "#141310",
    },
    "light": {
        "surface": "#FFFFFF",
        "surface2": "#0E000000",
        "line": "#1A000000",
        "text": "#1D1B18",
        "text2": "#4A463F",
        "text3": "#6E6A63",
        "accent": "#8A6A1F",
        "accent_tint": "#148A6A1F",
        "danger": "#B3463A",
        "danger_line": "#80B3463A",
        "on_accent": "#FFFFFF",
    },
}

WINDOW_W = 620
WINDOW_H = 64
WINDOW_H_HINT = 96
RADIUS = 18


def palette(mode="dark") -> dict:
    return FLOAT["light"] if str(mode).lower() == "light" else FLOAT["dark"]
