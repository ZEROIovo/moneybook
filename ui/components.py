"""
ui/components.py — M2 通用视觉组件（只读 token 与事件转发，不读写数据库）

组件清单对应设计稿 §16 的子集：
  gold_pill / GoldPill、entry_panel / EntryPanel、budget_line、balance_hero、
  empty_state、toast、suggest_chips、receipt_thumb、input_field、dropdown。
"""

from __future__ import annotations

import base64
import os

import flet as ft

import db
from utils import i18n


# ---------------------------------------------------------------
# 输入控件样式（统一 token，不写死颜色）
# ---------------------------------------------------------------

def input_field(skin, **kwargs):
    style = dict(
        filled=True, fill_color=skin.input_bg,
        border=ft.InputBorder.NONE, border_radius=skin.radius_control,
        color=skin.text, text_size=14,
        hint_style=ft.TextStyle(color=skin.text3, size=13),
        label_style=ft.TextStyle(color=skin.text2, size=12),
        content_padding=ft.padding.symmetric(horizontal=12, vertical=12),
        cursor_color=skin.accent,
    )
    style.update(kwargs)
    return ft.TextField(**style)


def dropdown(skin, **kwargs):
    style = dict(
        filled=True, fill_color=skin.input_bg,
        border_color=ft.colors.TRANSPARENT, border_width=0,
        border_radius=skin.radius_control, text_size=14, color=skin.text,
        label_style=ft.TextStyle(color=skin.text2, size=12),
        content_padding=ft.padding.symmetric(horizontal=12, vertical=8),
    )
    style.update(kwargs)
    return ft.Dropdown(**style)


# ---------------------------------------------------------------
# 金色胶囊按钮
# ---------------------------------------------------------------

class GoldPill:
    def __init__(self, skin, label, on_click, icon=None, busy_text=None, width=None):
        self.skin = skin
        self.label = label
        self.on_click = on_click
        self.busy_text = busy_text or label
        self._text = ft.Text(label, size=14, weight=ft.FontWeight.W_600,
                             color=skin.on_accent)
        controls = []
        if icon:
            controls.append(ft.Icon(icon, size=18, color=skin.on_accent))
        controls.append(self._text)
        self.control = ft.Container(
            height=40, width=width, bgcolor=skin.accent,
            border_radius=ft.border_radius.all(999),
            padding=ft.padding.symmetric(horizontal=18),
            alignment=ft.alignment.center, ink=True,
            on_click=self._click,
            content=ft.Row(controls, spacing=6, alignment=ft.MainAxisAlignment.CENTER),
        )
        self._busy = False

    def _click(self, e):
        if not self._busy and self.on_click:
            self.on_click(e)

    def set_busy(self, busy: bool, text: str | None = None):
        self._busy = busy
        self._text.value = (text or self.busy_text) if busy else self.label
        self.control.opacity = 0.6 if busy else 1.0

    def set_label(self, text: str):
        self.label = text
        self._text.value = text


def gold_pill(skin, label, on_click, icon=None, width=None):
    return GoldPill(skin, label, on_click, icon=icon, width=width).control


# ---------------------------------------------------------------
# 大号数字
# ---------------------------------------------------------------

def balance_hero(skin, label, value, hint=None, size=56, negative=False):
    color = skin.danger if negative else skin.accent
    controls = [
        ft.Text(label, size=12, color=skin.text2),
        ft.Text(value, size=size, weight=ft.FontWeight.BOLD, color=color),
    ]
    if hint is not None:
        controls.append(hint if isinstance(hint, ft.Control)
                        else ft.Text(hint, size=12, color=skin.text2))
    return ft.Column(controls, spacing=4)


# ---------------------------------------------------------------
# 预算进度（5 状态）
# ---------------------------------------------------------------

def budget_view(status) -> dict:
    """把 db.budget_status() 映射成文案/色调（纯逻辑，便于单测）。"""
    budget = status.get("budget")
    spent = float(status.get("spent") or 0)
    if not budget or float(budget) <= 0:
        return {
            "state": "unset", "ratio": 0.0, "over": False, "tone": "muted",
            "main": i18n.t("ledger.budget.not_set", "未设置本月预算"),
            "hint": i18n.t("ledger.budget.set_hint", "设置后显示进度"),
        }
    budget = float(budget)
    ratio = spent / budget
    pct = int(round(ratio * 100))
    main = i18n.t("ledger.budget.spent", "{spent} / {budget}").format(
        spent="¥%s" % format(spent, ",.2f"), budget="¥%s" % format(budget, ",.2f"))
    if spent > budget:
        return {
            "state": "over", "ratio": ratio, "over": True, "tone": "danger",
            "main": main,
            "hint": i18n.t("ledger.budget.over", "已超支 {amount}（超 {pct}%）").format(
                amount="¥%s" % format(spent - budget, ",.2f"),
                pct=int(round((spent - budget) / budget * 100))),
        }
    if spent == budget:
        return {
            "state": "used_up", "ratio": ratio, "over": False, "tone": "accent",
            "main": main,
            "hint": i18n.t("ledger.budget.used_up", "预算已用完"),
        }
    if ratio >= 0.8:
        return {
            "state": "near", "ratio": ratio, "over": False, "tone": "accent",
            "main": main,
            "hint": i18n.t("ledger.budget.near", "预算快用完了，还剩 {amount}").format(
                amount="¥%s" % format(budget - spent, ",.2f")),
        }
    return {
        "state": "normal", "ratio": ratio, "over": False, "tone": "accent",
        "main": main,
        "hint": i18n.t("ledger.budget.inline", "预算 {pct}% 还剩 {amount}").format(
            pct=pct, amount="¥%s" % format(budget - spent, ",.2f")),
    }


# ---------------------------------------------------------------
# 生活费节奏条（需求 v1.3 §12.3）
# ---------------------------------------------------------------

def _money(value) -> str:
    return "¥%s" % format(float(value or 0), ",.2f")


def rhythm_view(status) -> dict:
    """把 db.rhythm_status() 映射成文案/色调（纯逻辑，便于单测）。

    状态：
      normal 剩余 > 0，金色「今天还能花」；
      zero   剩余 = 0 且本月有预算，橙色「今天额度 ¥0.00」；
      empty  无预算且本月无收入，给「记一笔收入或设置预算」引导；
      over   已超支，红色只显示超支金额，不显示负的日均额度。
    """
    remaining = float(status.get("remaining") or 0)
    days = int(status.get("days") or 1)
    basis = status.get("basis") or "balance"
    basis_label = i18n.t("dashboard.rhythm.basis.%s" % basis,
                         "预算" if basis == "budget" else "余额")
    formula = i18n.t("dashboard.rhythm.formula",
                     "按{basis} · 剩余 {remaining} ÷ {days} 天").format(
        basis=basis_label, remaining=_money(max(remaining, 0.0)), days=days)

    if status.get("over"):
        view = {
            "state": "over", "tone": "danger",
            "label": i18n.t("dashboard.rhythm.over_label", "本月已超支"),
            "value": _money(-remaining),
            "hint": i18n.t("dashboard.rhythm.over_hint", "今日额度按 ¥0.00 计"),
            "formula": i18n.t("dashboard.rhythm.over_formula",
                              "按{basis} · 本月已超支").format(basis=basis_label),
        }
    elif remaining > 0:
        view = {
            "state": "normal", "tone": "accent",
            "label": i18n.t("dashboard.rhythm.label", "今天还能花"),
            "value": _money(float(status.get("daily") or 0)),
            "hint": "",
            "formula": formula,
        }
    elif not status.get("has_budget") and float(status.get("income") or 0) <= 0:
        view = {
            "state": "empty", "tone": "muted",
            "label": i18n.t("dashboard.rhythm.label", "今天还能花"),
            "value": _money(0),
            "hint": i18n.t("dashboard.rhythm.guide", "记一笔收入或设置预算"),
            "formula": formula,
        }
    else:
        view = {
            "state": "zero", "tone": "warning",
            "label": i18n.t("dashboard.rhythm.zero_label", "今天额度"),
            "value": _money(0),
            "hint": i18n.t("dashboard.rhythm.used_up", "本月额度已用完"),
            "formula": formula,
        }

    if status.get("future"):
        view["formula"] = "%s · %s" % (
            view["formula"], i18n.t("dashboard.rhythm.future", "含未来日期记录"))
    return view


def rhythm_bar(skin, status, show_formula=True):
    """仪表盘节奏条：小标题 + 大数字（今天额度 / 已超支）+ 口径小字。"""
    view = rhythm_view(status)
    tone = {"danger": skin.danger, "warning": skin.warning,
            "accent": skin.accent}.get(view["tone"], skin.text2)
    controls = [
        ft.Text(view["label"], size=12, color=skin.text2),
        ft.Text(view["value"], size=32, weight=ft.FontWeight.BOLD, color=tone),
    ]
    if view["hint"]:
        controls.append(ft.Text(view["hint"], size=12,
                                color=tone if view["state"] in ("over", "zero")
                                else skin.text2))
    if show_formula and view["formula"]:
        controls.append(ft.Text(view["formula"], size=11, color=skin.text3))
    return ft.Column(controls, spacing=4)


def budget_line(skin, status, compact=False, on_set=None):
    view = budget_view(status)
    tone = skin.danger if view["tone"] == "danger" else (
        skin.accent if view["tone"] == "accent" else skin.text2)
    head = [
        ft.Text(view["main"], size=13, weight=ft.FontWeight.W_600, color=tone),
    ]
    if on_set:
        head.append(ft.TextButton(
            i18n.t("ledger.budget.set", "设置"), on_click=lambda e: on_set(),
            style=ft.ButtonStyle(
                color=skin.accent if view["state"] == "unset" else skin.text3,
                padding=ft.padding.symmetric(horizontal=8)),
        ))

    hint_row = [ft.Text(view["hint"], size=12, color=tone)]
    if view["state"] == "over":
        hint_row.insert(0, ft.Icon(ft.icons.WARNING_AMBER_ROUNDED, size=14,
                                   color=skin.danger))

    controls = [ft.Row(head, spacing=4,
                       vertical_alignment=ft.CrossAxisAlignment.CENTER)]
    if view["state"] != "unset":
        controls.append(ft.ProgressBar(
            value=min(view["ratio"], 1.0), bar_height=8 if not compact else 6,
            color=tone, bgcolor=skin.chart_track,
            border_radius=ft.border_radius.all(999)))
    controls.append(ft.Row(hint_row, spacing=4))
    return ft.Column(controls, spacing=6)


# ---------------------------------------------------------------
# 面板 / 折叠
# ---------------------------------------------------------------

class EntryPanel:
    """半透明面板，可折叠；折叠不丢内容、不写设置。"""

    def __init__(self, skin, title, content, collapsible=True):
        self.skin = skin
        self.body = ft.Container(content=content)
        self._collapsed = False
        self._toggle_btn = ft.IconButton(
            ft.icons.EXPAND_LESS, icon_size=18, icon_color=skin.text2,
            tooltip="收起", on_click=self._toggle)
        head = [ft.Text(title, size=12, color=skin.text2),
                ft.Container(expand=True)]
        if collapsible:
            head.append(self._toggle_btn)
        self.control = ft.Container(
            bgcolor=skin.panel, border_radius=ft.border_radius.all(skin.radius_panel),
            padding=ft.padding.all(20),
            content=ft.Column([ft.Row(head, spacing=4), self.body], spacing=12),
        )

    def _toggle(self, e):
        self._collapsed = not self._collapsed
        self.body.visible = not self._collapsed
        self._toggle_btn.icon = (ft.icons.EXPAND_MORE if self._collapsed
                                 else ft.icons.EXPAND_LESS)
        self._toggle_btn.tooltip = "展开" if self._collapsed else "收起"
        self.control.update()

    def expand(self):
        self._collapsed = False
        self.body.visible = True
        self._toggle_btn.icon = ft.icons.EXPAND_LESS
        self._toggle_btn.tooltip = "收起"


def entry_panel(skin, title, content, collapsible=True):
    return EntryPanel(skin, title, content, collapsible).control


# ---------------------------------------------------------------
# 空态 / 提示
# ---------------------------------------------------------------

def empty_state(skin, icon, title, desc, action_label=None, on_action=None):
    controls = [
        ft.Icon(icon, size=48, color=skin.text3),
        ft.Text(title, size=16, color=skin.text),
        ft.Text(desc, size=12, color=skin.text2, text_align=ft.TextAlign.CENTER),
    ]
    if action_label and on_action:
        controls.append(ft.TextButton(
            action_label, on_click=lambda e: on_action(),
            style=ft.ButtonStyle(color=skin.accent)))
    return ft.Container(
        padding=ft.padding.symmetric(vertical=40),
        alignment=ft.alignment.center,
        content=ft.Column(controls, spacing=8,
                          horizontal_alignment=ft.CrossAxisAlignment.CENTER),
    )


def toast(page, message, kind="success", action_label=None, on_action=None,
          duration=None):
    """SnackBar：成功金底深字 / 失败赤陶白字 / 提示对话框色。

    action_label + on_action：带动作按钮的 toast（如归档后的「撤销」）；
    有动作时默认停留 8 秒，给用户反应时间。
    """
    skin = _toast_skin(page)
    if kind == "error":
        bg, fg, close = skin.danger, "#FFFFFF", True
    elif kind == "success":
        bg, fg, close = skin.accent, skin.on_accent, False
    else:
        bg, fg, close = skin.dialog, skin.text, False
    if duration is None:
        duration = 6000 if kind == "error" else (8000 if action_label else 3000)
    page.snack_bar = ft.SnackBar(
        content=ft.Text(message, color=fg, size=12),
        bgcolor=bg, duration=duration,
        show_close_icon=close,
        action=action_label, on_action=(lambda e: on_action()) if on_action else None,
    )
    page.snack_bar.open = True
    page.update()


def _toast_skin(page):
    """页面构建时缓存的皮肤；缺省回退 cutout（避免 toast 依赖页面状态）。"""
    cached = getattr(page, "_mb_skin", None)
    if cached is not None:
        return cached
    from ui import skin as skin_mod
    cached = skin_mod.current()
    try:
        page._mb_skin = cached
    except Exception:
        pass
    return cached


# ---------------------------------------------------------------
# 建议 chips
# ---------------------------------------------------------------

def suggest_chips(skin, items, on_pick, empty_text=None):
    controls = []
    for item in items or []:
        controls.append(ft.Container(
            padding=ft.padding.symmetric(horizontal=8, vertical=3),
            border_radius=ft.border_radius.all(999), bgcolor=skin.input_bg,
            ink=True, on_click=lambda e, v=item: on_pick(v),
            content=ft.Text(item, size=11, color=skin.text2),
        ))
    if not controls and empty_text:
        controls.append(ft.Text(empty_text, size=11, color=skin.text3))
    return ft.Container(height=28, content=ft.Row(
        controls, spacing=6, vertical_alignment=ft.CrossAxisAlignment.CENTER))


# ---------------------------------------------------------------
# 打开本地文件（收藏夹文件 / 库存附件）
# ---------------------------------------------------------------

def open_path(path) -> bool:
    """用系统默认程序打开本地文件；文件不存在或打开失败返回 False。"""
    text = str(path or "")
    if not text or not os.path.isfile(text):
        return False
    try:
        if os.name == "nt":
            os.startfile(text)                  # noqa: S606（Windows 默认程序）
            return True
        import pathlib
        import webbrowser
        return webbrowser.open(pathlib.Path(text).absolute().as_uri())
    except Exception:
        return False


# ---------------------------------------------------------------
# 凭证缩略图
# ---------------------------------------------------------------

def read_base64(path):
    try:
        with open(path, "rb") as f:
            return base64.b64encode(f.read()).decode("ascii")
    except OSError:
        return None


def receipt_thumb(skin, rel=None, src_path=None, size=40, radius=10):
    path = src_path or (db.attachment_path(rel) if rel else None)
    if rel and not path:
        return ft.Container(
            width=size, height=size, border_radius=ft.border_radius.all(radius),
            bgcolor=skin.input_bg, alignment=ft.alignment.center,
            tooltip=i18n.t("ledger.receipt_missing", "凭证文件已丢失"),
            content=ft.Icon(ft.icons.BROKEN_IMAGE, size=18, color=skin.text3))
    if not path:
        return ft.Container(
            width=size, height=size, border_radius=ft.border_radius.all(radius),
            alignment=ft.alignment.center,
            content=ft.Icon(ft.icons.RECEIPT_LONG_OUTLINED, size=18, color=skin.text3))
    data = read_base64(path)
    if not data:
        return ft.Container(
            width=size, height=size, border_radius=ft.border_radius.all(radius),
            alignment=ft.alignment.center,
            content=ft.Icon(ft.icons.BROKEN_IMAGE, size=18, color=skin.text3))
    return ft.Image(src_base64=data, width=size, height=size,
                    fit=ft.ImageFit.COVER,
                    border_radius=ft.border_radius.all(radius))
