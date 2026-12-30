"""
ui/skin.py — 皮肤 / 设计 token（《M2-UI设计.md》v0.4 第 2 节）

分层：
  ① 原语（颜色/间距/字号）→ ② 语义 token（本文件的 Skin 字段）
  → ③ 皮肤（SKINS：cutout / solid / paper）→ ④ 页面（只读语义 token）

约定：
  - 页面不写死颜色，只引用 Skin 字段；换皮肤只换 token，不改布局。
  - 金色是 UI 唯一强调色；赤陶只表示错误/超支。
  - 受控例外：warning（橙色）仅用于节奏条「额度刚好用完」，不用于按钮/导航/其他状态。
  - P-16 受控例外：chart.* 仅用于分类占比图，不得用于按钮/导航/状态。
  - 皮肤名存 `setting.ui_skin`（不建表），未知值回退 cutout。
  - 设计稿颜色写成 #RRGGBBAA；Flet 0.24.1 的 Color 使用 #AARRGGBB，
    本文件所有 8 位色值都已转换为「透明度在前」的写法。
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass

import flet as ft

import settings

logger = logging.getLogger("moneybook.skin")

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ASSETS_DIR = os.path.join(BASE_DIR, "assets")

# ---- 通用 token（各皮肤共用）----
SPACE = (4, 8, 12, 16, 24, 32, 40)
TYPE = {
    "display": 56,   # 仪表盘余额
    "hero": 40,      # 记账页结余
    "h1": 22,        # 版本号
    "h2": 16,        # 区块标题
    "body": 14,
    "meta": 12,
    "micro": 11,
}
RADIUS_PILL = 999
FONT_FAMILY = None      # M2 用系统字体（中文 Microsoft YaHei UI），不引入字体文件


@dataclass(frozen=True)
class Skin:
    key: str
    label: str
    image: str | None
    bg_base: str
    overlay_top: str
    overlay_bottom: str
    panel: str
    panel_hover: str
    nav: str
    dialog: str
    input_bg: str
    text: str
    text2: str
    text3: str
    accent: str
    accent_hover: str
    accent_tint: str
    on_accent: str
    danger: str
    warning: str                # 橙色：仅用于节奏条「额度刚好用完」（需求 v1.3 R-3）
    hairline: str
    chart: tuple[str, ...]      # 7 个分类色，按金额排名取用（P-16）
    chart_other: str            # 「其他」暖灰
    chart_track: str            # 条形轨道
    chart_label: str            # 扇区内百分比文字色
    radius_panel: int
    radius_row: int
    radius_control: int
    shadow: object | None       # ft.BoxShadow / list，None=无阴影
    nav_height: int
    window_bg: str
    theme_mode: ft.ThemeMode
    font_family: str | None = FONT_FAMILY


_SHADOW_SOFT = ft.BoxShadow(
    blur_radius=24, color="#40000000", offset=ft.Offset(0, 8))
_SHADOW_LIGHT = ft.BoxShadow(
    blur_radius=18, color="#14000000", offset=ft.Offset(0, 6))

# ---- ① cutout（默认 · 深色透明极简，M2 精修）----
_CUTOUT = Skin(
    key="cutout", label="深色透明",
    image="bg/default.jpg",
    bg_base="#0B0B0C",
    overlay_top="#40000000", overlay_bottom="#D90A0A0B",
    panel="#0FFFFFFF", panel_hover="#1AFFFFFF",
    nav="#B80B0B0C", dialog="#F5141416", input_bg="#0AFFFFFF",
    text="#F4F1EA", text2="#B9B4A9", text3="#7E7A72",
    accent="#C9A227", accent_hover="#E0B83C", accent_tint="#1FC9A227",
    on_accent="#141310", danger="#D96C5F", warning="#E38B3C", hairline="#1FFFFFFF",
    chart=("#C9A227", "#7FA05C", "#5E9E96", "#7396C0",
           "#9A87C0", "#BE8AA6", "#B08968"),
    chart_other="#8C877E", chart_track="#0FFFFFFF", chart_label="#141310",
    radius_panel=18, radius_row=12, radius_control=12,
    shadow=None, nav_height=68, window_bg="#0B0B0C",
    theme_mode=ft.ThemeMode.DARK,
)

# ---- ② solid（纯色深灰；背景图缺失/低配机兜底）----
_SOLID = Skin(
    key="solid", label="纯色",
    image=None,
    bg_base="#121214",
    overlay_top="#00000000", overlay_bottom="#00000000",
    panel="#1C1C1F", panel_hover="#232327",
    nav="#F2121214", dialog="#1A1A1D", input_bg="#1F1F23",
    text="#F4F1EA", text2="#B9B4A9", text3="#7E7A72",
    accent="#C9A227", accent_hover="#E0B83C", accent_tint="#1FC9A227",
    on_accent="#141310", danger="#D96C5F", warning="#E38B3C", hairline="#1FFFFFFF",
    chart=_CUTOUT.chart,
    chart_other="#8C877E", chart_track="#0FFFFFFF", chart_label="#141310",
    radius_panel=18, radius_row=12, radius_control=12,
    shadow=_SHADOW_SOFT, nav_height=68, window_bg="#121214",
    theme_mode=ft.ThemeMode.DARK,
)

# ---- ③ paper（纯白/浅色质感）----
_PAPER = Skin(
    key="paper", label="浅色",
    image="bg/paper.jpg",
    bg_base="#F4F2EC",
    overlay_top="#66FFFFFF", overlay_bottom="#66FFFFFF",
    panel="#B3FFFFFF", panel_hover="#D9FFFFFF",
    nav="#E6FFFFFF", dialog="#F5FFFFFF", input_bg="#99FFFFFF",
    text="#1D1B18", text2="#5E5A54", text3="#8B857B",
    accent="#8A6A1F", accent_hover="#A5822A", accent_tint="#148A6A1F",
    on_accent="#FFFFFF", danger="#B3463A", warning="#A85A12", hairline="#1A000000",
    chart=("#8A6A1F", "#5F7A36", "#2F6F68", "#41628C",
           "#6A5691", "#8A5570", "#7A5433"),
    chart_other="#6E6558", chart_track="#0F000000", chart_label="#FFFFFF",
    radius_panel=18, radius_row=12, radius_control=12,
    shadow=_SHADOW_LIGHT, nav_height=68, window_bg="#F4F2EC",
    theme_mode=ft.ThemeMode.LIGHT,
)

SKINS = {s.key: s for s in (_CUTOUT, _SOLID, _PAPER)}


def current() -> Skin:
    """读取当前皮肤；未知/损坏的值回退 cutout（记 warning，不弹窗）。"""
    key = settings.get("ui_skin", "cutout")
    skin = SKINS.get(str(key))
    if skin is None:
        logger.warning("未知皮肤 %r，回退 cutout", key)
        return _CUTOUT
    return skin


def chart_mode() -> str:
    """分类占比图偏好：pie / bar；无值或非法值回退 pie。"""
    return settings.breakdown_chart()


def set_chart_mode(mode: str) -> None:
    """持久化图表偏好；写入失败只影响记忆，不影响本次切换。"""
    try:
        settings.set_breakdown_chart(mode)
    except Exception as exc:                     # 偏好不是数据，失败不弹错误
        logger.warning("保存图表偏好失败：%s", exc)


def chart_colors(skin: Skin) -> tuple[tuple[str, ...], str]:
    """当前生效的图表色板：用户自定义优先，否则跟随皮肤 P-16 默认色。"""
    custom = settings.chart_palette()
    if custom:
        return tuple(custom["colors"]), custom["other"]
    return tuple(skin.chart), skin.chart_other


def background_image(skin: Skin) -> str | None:
    """返回可用的背景资源相对路径；资源缺失返回 None（回退纯色/渐变）。"""
    if not skin.image:
        return None
    path = os.path.join(ASSETS_DIR, *skin.image.split("/"))
    return skin.image if os.path.isfile(path) else None


def apply(page: ft.Page, skin: Skin) -> None:
    """把皮肤应用到 Page：主题模式、窗口底色、Material 控件基色。"""
    page.theme_mode = skin.theme_mode
    page.bgcolor = skin.window_bg
    try:
        page.window.bgcolor = skin.window_bg
    except Exception:                            # 非桌面会话（测试）忽略窗口属性
        pass
    page.theme = ft.Theme(color_scheme=ft.ColorScheme(
        primary=skin.accent,
        on_primary=skin.on_accent,
        primary_container=skin.accent_tint,
        on_primary_container=skin.text,
        secondary_container=skin.accent_tint,
        on_secondary_container=skin.accent,
        surface=skin.dialog,
        on_surface=skin.text,
        surface_variant=skin.panel,
        on_surface_variant=skin.text2,
        error=skin.danger,
        on_error="#FFFFFF",
        outline=skin.hairline,
        background=skin.bg_base,
        on_background=skin.text,
    ))
