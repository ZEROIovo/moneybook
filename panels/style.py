"""panels/style.py — 桌面浮层设计令牌（float.*），与 ui/skin.py 同源但独立。

为什么不能复用 `skin.panel`：应用内的面板有页面遮罩托底，桌面浮层下面可能是亮壁纸
或纯黑 IDE，6% 白的 panel 会失去边界（《v1.3 交互视觉方案》§2.1）。这里按该方案
§2.2 的取值给一套不透明浮层面，只用于宿主进程（宿主不 import ui.skin，避免拖进 Flet）。

色值一律存 (r, g, b, a) 元组：既方便 Qt 侧 QColor(*c)，也方便单测断言。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Tuple

RGBA = Tuple[int, int, int, int]


def rgba(value: str, alpha: int = None) -> RGBA:
    """'#RRGGBB' / '#AARRGGBB' → (r, g, b, a)；alpha 显式给出时覆盖。"""
    text = (value or "").strip().lstrip("#")
    if len(text) == 8:
        a = int(text[0:2], 16)
        r, g, b = int(text[2:4], 16), int(text[4:6], 16), int(text[6:8], 16)
    elif len(text) == 6:
        a = 255
        r, g, b = int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16)
    else:
        raise ValueError("颜色格式应为 #RRGGBB 或 #AARRGGBB：%r" % (value,))
    return (r, g, b, a if alpha is None else int(alpha))


@dataclass(frozen=True)
class FloatStyle:
    key: str                    # dark / light
    surface: RGBA               # 浮层主面（不透明）
    surface_2: RGBA             # chip / 槽位底
    line: RGBA                  # 1px 描边
    text: RGBA                  # 主文字
    text_2: RGBA                # 次级文字
    text_3: RGBA                # 三级文字（≥ 4.5:1）
    accent: RGBA                # 金色，与 skin.accent 一致
    on_accent: RGBA
    danger: RGBA
    danger_tint: RGBA           # 数量 chip 底
    shadow: RGBA                # 预留：宿主不开额外透明边距时用描边代替

    def as_dict(self) -> Dict[str, RGBA]:
        return {
            "surface": self.surface, "surface_2": self.surface_2,
            "line": self.line, "text": self.text, "text_2": self.text_2,
            "text_3": self.text_3, "accent": self.accent,
            "on_accent": self.on_accent, "danger": self.danger,
            "danger_tint": self.danger_tint, "shadow": self.shadow,
        }


# 深色（cutout / solid 皮肤共用）：surface 比 dialog 亮 3 级，避免在暗壁纸上糊成黑洞
_DARK = FloatStyle(
    key="dark",
    surface=rgba("#17171A"),
    surface_2=rgba("#FFFFFF", 0x1F),
    line=rgba("#FFFFFF", 0x21),
    text=rgba("#F4F1EA"),
    text_2=rgba("#B9B4A9"),
    text_3=rgba("#8A857B"),
    accent=rgba("#C9A227"),
    on_accent=rgba("#141310"),
    danger=rgba("#D96C5F"),
    danger_tint=rgba("#D96C5F", 0x21),
    shadow=rgba("#000000", 0x8C),
)

# 浅色（paper 皮肤）：直接复用 paper 的 #FFFFFF，不新增白
_LIGHT = FloatStyle(
    key="light",
    surface=rgba("#FFFFFF"),
    surface_2=rgba("#000000", 0x0E),
    line=rgba("#000000", 0x1A),
    text=rgba("#1D1B18"),
    text_2=rgba("#5E5A54"),
    text_3=rgba("#6E6A63"),
    accent=rgba("#8A6A1F"),
    on_accent=rgba("#FFFFFF"),
    danger=rgba("#B3463A"),
    danger_tint=rgba("#B3463A", 0x1F),
    shadow=rgba("#1D1B18", 0x2E),
)

STYLES = {"dark": _DARK, "light": _LIGHT}

# 设置里的皮肤名 → 明暗（跟随主应用皮肤，不跟随系统）
THEME_TO_STYLE = {
    "cutout": "dark",
    "solid": "dark",
    "paper": "light",
    "dark": "dark",
    "light": "light",
}


def theme_key(theme: str) -> str:
    return THEME_TO_STYLE.get((theme or "").strip().lower(), "dark")


def for_theme(theme: str) -> FloatStyle:
    return STYLES[theme_key(theme)]


# ---------------------------------------------------------------
# 排版与间距（视觉方案 §4.2，宿主自绘用）
# ---------------------------------------------------------------

CARD_RADIUS = 14
JOIN_RADIUS = 18             # 收起条内侧圆角
PAD_X = 13
PAD_TOP = 12
PAD_BOTTOM = 12
TITLE_SIZE = 11
META_SIZE = 10
VALUE_SIZE = 24
SUB_SIZE = 10.5
ROW_SIZE = 11.5
ROW_H = 18
CHIP_H = 17
CHIP_SIZE = 9.5
MORE_SIZE = 10
CHECK_SIZE = 11
BLOCK_SIZE = 18              # 收起条图标格
BLOCK_GAP = 10
HANDLE_W = 2
HANDLE_H = 20

FONT_FAMILIES = ("Microsoft YaHei UI", "Microsoft YaHei", "PingFang SC", "Noto Sans CJK SC")
