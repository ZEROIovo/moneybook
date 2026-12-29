"""
pages/ledger.py — 记账模块（《M2-UI设计.md》v0.4 第 6–13 节）

结构：
  顶行（月份 · 笔数 / 分类管理 / 导出）
  → 结余区（40px 结余 + 预算行）
  → 记一笔面板（可折叠；类型/金额/日期/分类；账户/标签/备注/凭证）
  → 筛选行（月份 / 分类 / 搜索 / 统计）
  → 列表（首屏 100 + 加载更多）｜ 分类占比（饼图/条形可切换）

契约：
  - build(page) 返回 Column；新增可选 on_show(page) / focus_amount(page)；
  - P-02 A：分类改名只改 ledger_category，历史记录保留旧名；
  - P-07：饼图默认，可切横向条形，偏好存 setting.ui_breakdown_chart；
  - P-16：图表色板只用于占比图。
"""

from __future__ import annotations

import os
from datetime import date, datetime

import flet as ft

import db
from services import ledger as ledger_service
from ui import charts, components
from ui import skin as skin_mod
from ui.budget_dialog import open_budget_dialog
from utils import i18n

_PAGE_CTX = {}                       # page -> {refresh, focus}（底栏胶囊聚焦用）
_WEEKDAYS = "一二三四五六日"
_ALL = "__all__"                     # 筛选下拉「全部分类」的哨兵值


# ---------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------

def _current_month() -> str:
    today = date.today()
    return "%04d-%02d" % (today.year, today.month)


def _month_label(month: str) -> str:
    return "%s 年 %02d 月" % (month[:4], int(month[5:]))


def _shift_month(month: str, delta: int) -> str:
    year, mon = int(month[:4]), int(month[5:])
    index = year * 12 + (mon - 1) + delta
    return "%04d-%02d" % (index // 12, index % 12 + 1)


def _date_label(iso: str) -> str:
    try:
        d = date.fromisoformat(iso)
    except (TypeError, ValueError):
        return iso or ""
    return "%02d-%02d 周%s" % (d.month, d.day, _WEEKDAYS[d.weekday()])


def _money(value) -> str:
    return "¥%s" % format(float(value or 0), ",.2f")


def _amount_label(type_, amount) -> str:
    sign = "−" if type_ == "expense" else "+"
    return "%s¥%s" % (sign, format(abs(float(amount or 0)), ",.2f"))


def _split_tags(tags) -> list[str]:
    return [t for t in str(tags or "").split(",") if t]


def focus_amount(page):
    """底栏「＋ 记一笔」：展开表单并聚焦金额（契约新增，可选）。"""
    ctx = _PAGE_CTX.get(page)
    if ctx:
        ctx["focus"]()


def on_show(page):
    """页面缓存后重新显示时刷新数据。"""
    ctx = _PAGE_CTX.get(page)
    if ctx:
        ctx["refresh"]()


# ---------------------------------------------------------------
# 页面
# ---------------------------------------------------------------

def build(page: ft.Page):
    skin = skin_mod.current()
    try:
        page._mb_skin = skin
    except Exception:
        pass

    state = {
        "month": _current_month(),
        "category": None,
        "keyword": "",
        "limit": 100,
        "saving": False,
        "receipt": None,
        "export_mode": "month",
    }

    def toast(msg, kind="success"):
        components.toast(page, msg, kind=kind)

    # ---------- 顶行 ----------
    header_text = ft.Text("", size=13, color=skin.text2)
    export_picker = ft.FilePicker(on_result=lambda e: _export_done(e))

    def open_categories(e=None):
        _open_category_dialog()

    header = ft.Row(
        [header_text, ft.Container(expand=True),
         ft.TextButton("分类管理", on_click=open_categories,
                       style=ft.ButtonStyle(color=skin.text2)),
         ft.PopupMenuButton(
             content=ft.Container(
                 padding=ft.padding.symmetric(horizontal=8, vertical=6),
                 border_radius=ft.border_radius.all(8), ink=True,
                 content=ft.Row([
                     ft.Text("导出", size=13, color=skin.text2),
                     ft.Icon(ft.icons.ARROW_DROP_DOWN, size=16, color=skin.text2),
                 ], spacing=2)),
             items=[
                 ft.PopupMenuItem(text="导出本月", icon=ft.icons.DOWNLOAD_OUTLINED,
                                  on_click=lambda e: start_export("month")),
                 ft.PopupMenuItem(text="导出全部", icon=ft.icons.DOWNLOAD_OUTLINED,
                                  on_click=lambda e: start_export("all")),
             ])],
        spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER)

    # ---------- 结余区 ----------
    balance_value = ft.Text("¥0.00", size=40, weight=ft.FontWeight.BOLD,
                            color=skin.text)
    income_text = ft.Text("", size=12, color=skin.accent)
    expense_text = ft.Text("", size=12, color=skin.text)
    budget_host = ft.Container()

    def open_budget():
        open_budget_dialog(page, state["month"], skin, on_saved=lambda: refresh())

    balance_block = ft.Column(
        [ft.Text(i18n.t("ledger.balance", "本月结余"), size=12, color=skin.text2),
         balance_value,
         ft.Row([income_text, ft.Container(width=20), expense_text], spacing=8),
         budget_host],
        spacing=8)

    # ---------- 表单控件 ----------
    amount_field = components.input_field(
        skin, width=150, text_size=22, prefix_text="¥",
        keyboard_type=ft.KeyboardType.NUMBER, hint_text="25.00", on_submit=lambda e: submit())
    date_text = ft.Text(date.today().isoformat(), size=14, color=skin.text, expand=True)
    date_box = ft.Container(
        width=168, height=44, bgcolor=skin.input_bg,
        border_radius=ft.border_radius.all(skin.radius_control),
        padding=ft.padding.symmetric(horizontal=12), ink=True, on_click=lambda e: page.open(date_picker),
        content=ft.Row([date_text, ft.Icon(ft.icons.CALENDAR_MONTH, size=18,
                                          color=skin.text2)], spacing=6))
    date_picker = ft.DatePicker(
        first_date=date(2000, 1, 1), last_date=date.today(), value=datetime.now(),
        on_change=lambda e: _date_picked(e))

    type_seg = ft.SegmentedButton(
        segments=[ft.Segment(value="expense", label=ft.Text("支出", size=13)),
                  ft.Segment(value="income", label=ft.Text("收入", size=13))],
        selected={"expense"}, allow_empty_selection=False,
        allow_multiple_selection=False, show_selected_icon=False,
        style=ft.ButtonStyle(color=skin.text2, bgcolor=skin.input_bg,
                             overlay_color=skin.accent_tint),
        on_change=lambda e: load_form_categories())

    cat_dd = components.dropdown(skin, label="分类", width=150, value=None, options=[],
                                 on_change=lambda e: None)
    account_field = components.input_field(
        skin, label="账户", width=180, hint_text="微信/支付宝/现金…",
        on_change=lambda e: update_account_suggest())
    tags_field = components.input_field(skin, label="标签", width=220,
                                        hint_text="聚餐, 同学")
    note_field = components.input_field(skin, label="备注", width=280, max_length=200,
                                        hint_text="和室友聚餐")
    account_suggest_host = ft.Container(height=28)
    tag_suggest_host = ft.Container(height=28)

    # 凭证
    receipt_src_text = ft.Text("", size=11, color=skin.text3, max_lines=1,
                               overflow=ft.TextOverflow.ELLIPSIS)
    receipt_preview = ft.Container(
        width=56, height=56, border_radius=ft.border_radius.all(10),
        bgcolor=skin.input_bg, alignment=ft.alignment.center,
        content=ft.Icon(ft.icons.IMAGE_OUTLINED, size=20, color=skin.text3))
    receipt_remove = ft.IconButton(ft.icons.CLOSE, icon_size=14, icon_color=skin.text3,
                                   tooltip="移除凭证", visible=False,
                                   on_click=lambda e: clear_receipt())
    receipt_picker = ft.FilePicker(on_result=lambda e: _receipt_picked(e))
    page.overlay.append(receipt_picker)

    receipt_block = ft.Row(
        [receipt_preview,
         ft.Column([
             ft.TextButton("＋ 凭证", on_click=lambda e: _pick_receipt(),
                           style=ft.ButtonStyle(color=skin.accent)),
             receipt_src_text,
         ], spacing=0, width=150),
         receipt_remove],
        spacing=4, vertical_alignment=ft.CrossAxisAlignment.CENTER)

    pill = components.GoldPill(skin, "＋ 记一笔", lambda e: submit(),
                               busy_text="保存中…")

    def current_type():
        return next(iter(type_seg.selected or {"expense"}))

    def load_form_categories(update=True):
        cats = db.list_categories(current_type())
        cat_dd.options = [ft.dropdown.Option(c["name"], c["name"]) for c in cats]
        cat_dd.value = cats[0]["name"] if cats else None
        cat_dd.disabled = not cats
        cat_dd.error_text = "请先添加分类" if not cats else None
        if update:
            page.update()

    def update_account_suggest(update=True):
        q = (account_field.value or "").strip()
        items = db.list_accounts(8)
        if q:
            items = [a for a in items if q in a][:4]
        else:
            items = items[:6]
        account_suggest_host.content = ft.Row(
            [ft.Text("最近：", size=11, color=skin.text3),
             components.suggest_chips(skin, items, lambda v: _fill_account(v))],
            spacing=4, vertical_alignment=ft.CrossAxisAlignment.CENTER)
        if update:
            page.update()

    def _fill_account(value):
        account_field.value = value
        update_account_suggest()

    def update_tag_suggest(update=True):
        items = db.list_tags(4)
        tag_suggest_host.content = ft.Row(
            [ft.Text("标签：", size=11, color=skin.text3),
             components.suggest_chips(skin, items, lambda v: _append_tag(v))],
            spacing=4, vertical_alignment=ft.CrossAxisAlignment.CENTER)
        if update:
            page.update()

    def _append_tag(tag):
        existing = ledger_service.parse_tags(tags_field.value)
        if tag not in existing:
            existing.append(tag)
        tags_field.value = ", ".join(existing)
        page.update()

    def _date_picked(e):
        value = e.control.value
        if value:
            date_text.value = value.date().isoformat() if isinstance(value, datetime) else str(value)[:10]
            page.update()

    def _pick_receipt():
        receipt_picker.pick_files(dialog_title="选择凭证图片",
                                  file_type=ft.FilePickerFileType.IMAGE,
                                  allow_multiple=False)

    def _receipt_picked(e):
        files = getattr(e, "files", None) or []
        if not files:
            return
        path = files[0].path
        try:
            ledger_service.validate_receipt(path)
        except db.ValidationError as exc:
            toast(str(exc), "error")
            return
        state["receipt"] = path
        data = components.read_base64(path)
        if data:
            receipt_preview.content = ft.Image(
                src_base64=data, width=56, height=56, fit=ft.ImageFit.COVER,
                border_radius=ft.border_radius.all(10))
        receipt_src_text.value = files[0].name or path
        receipt_remove.visible = True
        page.update()

    def clear_receipt():
        state["receipt"] = None
        receipt_src_text.value = ""
        receipt_remove.visible = False
        receipt_preview.content = ft.Icon(ft.icons.IMAGE_OUTLINED, size=20,
                                          color=skin.text3)
        page.update()

    def reset_inputs():
        amount_field.value = ""
        note_field.value = ""
        tags_field.value = ""
        amount_field.error_text = None
        clear_receipt()

    def submit():
        if state["saving"]:
            return
        if not cat_dd.value:
            cat_dd.error_text = "请选择分类"
            page.update()
            return
        state["saving"] = True
        pill.set_busy(True, "保存中…")
        page.update()
        try:
            result = ledger_service.add_record(
                date_text.value, amount_field.value, current_type(),
                category=cat_dd.value, account=account_field.value,
                tags=tags_field.value, note=note_field.value,
                receipt_src=state["receipt"])
        except db.ValidationError as exc:
            toast(str(exc), "error")
            return
        except Exception as exc:                  # DB/文件异常：保留输入
            toast("保存失败：%s，输入已保留" % exc, "error")
            return
        finally:
            state["saving"] = False
            pill.set_busy(False)
            page.update()

        type_label = "支出" if current_type() == "expense" else "收入"
        category = cat_dd.value
        reset_inputs()
        state["limit"] = 100
        refresh()
        toast("已记录：%s %s · %s" % (type_label, _money(result["amount"]), category))
        amount_field.focus()
        page.update()

    form = ft.Column(
        [ft.Row([type_seg, amount_field, date_box, cat_dd], spacing=12, wrap=True,
                vertical_alignment=ft.CrossAxisAlignment.CENTER),
         ft.Row([
             ft.Column([account_field, account_suggest_host], spacing=2, width=180),
             ft.Column([tags_field, tag_suggest_host], spacing=2, width=220),
             ft.Column([note_field], spacing=2, width=280),
             receipt_block,
         ], spacing=12, wrap=True, vertical_alignment=ft.CrossAxisAlignment.START),
         ft.Row([ft.Container(expand=True),
                 ft.TextButton("清空", on_click=lambda e: reset_inputs(),
                               style=ft.ButtonStyle(color=skin.text3)),
                 pill.control], spacing=12,
                vertical_alignment=ft.CrossAxisAlignment.CENTER)],
        spacing=14)

    panel = components.EntryPanel(skin, "记一笔", form)

    # ---------- 筛选行 ----------
    month_btn = ft.TextButton("", on_click=lambda e: page.open(month_picker),
                              style=ft.ButtonStyle(color=skin.text))
    prev_btn = ft.IconButton(ft.icons.CHEVRON_LEFT, icon_size=20,
                             icon_color=skin.text2, on_click=lambda e: shift_month(-1))
    next_btn = ft.IconButton(ft.icons.CHEVRON_RIGHT, icon_size=20,
                             icon_color=skin.text2, on_click=lambda e: shift_month(1))
    this_month_btn = ft.TextButton("本月", on_click=lambda e: goto_current_month(),
                                   style=ft.ButtonStyle(color=skin.accent))
    month_picker = ft.DatePicker(
        first_date=date(2000, 1, 1), last_date=date.today(), value=datetime.now(),
        on_change=lambda e: _month_picked(e))

    filter_cat = components.dropdown(
        skin, width=150, value=_ALL,
        options=[ft.dropdown.Option(_ALL, "全部分类")],
        on_change=lambda e: pick_filter_category(
            None if e.control.value == _ALL else e.control.value))
    search_field = components.input_field(
        skin, width=260, hint_text="搜备注/标签/分类/账户", prefix_icon=ft.icons.SEARCH,
        on_submit=lambda e: apply_search())
    stats_text = ft.Text("", size=12, color=skin.text2)

    filter_row = ft.Row(
        [prev_btn, month_btn, next_btn, this_month_btn, filter_cat,
         search_field, ft.IconButton(ft.icons.SEARCH, icon_size=18,
                                     icon_color=skin.text2,
                                     on_click=lambda e: apply_search()),
         stats_text],
        spacing=6, wrap=True, vertical_alignment=ft.CrossAxisAlignment.CENTER)

    # ---------- 列表 ----------
    list_host = ft.Column(spacing=0)
    load_more_host = ft.Container(visible=False)

    def _entry_row(row):
        tags = _split_tags(row.get("tags"))
        tag_text = ""
        if tags:
            shown = " ".join("#" + t for t in tags[:2])
            if len(tags) > 2:
                shown += " +%d" % (len(tags) - 2)
            tag_text = shown
        meta = " · ".join([x for x in (row.get("account"), row.get("note")) if x])

        amount_color = skin.accent if row["type"] == "income" else skin.text
        first = ft.Row(
            [ft.Text(_date_label(row["date"]), size=12, color=skin.text3, width=84),
             ft.Text(row.get("category") or "未分类", size=14,
                     weight=ft.FontWeight.W_600, color=skin.text),
             ft.Text(tag_text, size=11, color=skin.accent, opacity=0.6,
                     max_lines=1, overflow=ft.TextOverflow.ELLIPSIS, expand=True)],
            spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER)
        second = ft.Text(meta, size=12, color=skin.text2, max_lines=1,
                         overflow=ft.TextOverflow.ELLIPSIS)

        def on_hover(e):
            box.bgcolor = skin.panel_hover if e.data == "true" else None
            box.update()

        def on_row_click(e):
            if row.get("attachment"):
                open_receipt(row)

        menu = ft.PopupMenuButton(
            icon=ft.icons.MORE_VERT, icon_size=18, icon_color=skin.text3,
            items=[
                ft.PopupMenuItem(text="查看凭证", icon=ft.icons.IMAGE_OUTLINED,
                                 disabled=not row.get("attachment"),
                                 on_click=lambda e, r=row: open_receipt(r)),
                ft.PopupMenuItem(text="删除记录", icon=ft.icons.DELETE_OUTLINE,
                                 on_click=lambda e, r=row: open_delete(r)),
            ])

        box = ft.Container(
            height=72, padding=ft.padding.symmetric(horizontal=8, vertical=6),
            border_radius=ft.border_radius.all(skin.radius_row),
            on_hover=on_hover, on_click=on_row_click,
            ink=bool(row.get("attachment")),
            content=ft.Row([
                components.receipt_thumb(skin, rel=row.get("attachment")),
                ft.Column([first, second], spacing=2, expand=True),
                ft.Container(width=120, alignment=ft.alignment.center_right,
                             content=ft.Text(_amount_label(row["type"], row["amount"]),
                                             size=18, weight=ft.FontWeight.W_600,
                                             color=amount_color)),
                menu,
            ], spacing=12, vertical_alignment=ft.CrossAxisAlignment.CENTER))

        return box

    # ---------- 占比 ----------
    chart_host = ft.Container()

    def pick_category(name):
        state["category"] = name
        state["limit"] = 100
        refresh()

    # ---------- 刷新 ----------
    def refresh():
        m = state["month"]
        summary = db.month_summary(m)
        stats = db.ledger_stats(m, keyword=state["keyword"], category=state["category"])
        month_count = db.ledger_stats(m)["count"]

        header_text.value = "%s · 共 %d 笔" % (_month_label(m), month_count)
        month_btn.text = _month_label(m)
        next_btn.disabled = m >= _current_month()
        next_btn.icon_color = skin.text3 if next_btn.disabled else skin.text2
        this_month_btn.visible = m != _current_month()

        balance_value.value = _money(summary["balance"])
        balance_value.color = skin.danger if summary["balance"] < 0 else skin.text
        income_text.value = "收入 +%s" % _money(summary["income"])
        expense_text.value = "支出 −%s" % _money(summary["expense"])
        budget_host.content = components.budget_line(
            skin, db.budget_status(m), on_set=open_budget)

        reload_filter_categories()

        rows = db.list_ledger(month=m, keyword=state["keyword"],
                              category=state["category"], limit=state["limit"])
        list_host.controls.clear()
        if rows:
            list_host.controls.extend(_entry_row(r) for r in rows)
        else:
            if state["keyword"] or state["category"]:
                list_host.controls.append(components.empty_state(
                    skin, ft.icons.SEARCH_OFF, "没有符合条件的记录",
                    "换个关键词，或清空筛选", "清空筛选", clear_filters))
            else:
                list_host.controls.append(components.empty_state(
                    skin, ft.icons.RECEIPT_LONG_OUTLINED, "本月还没有记账",
                    "记下第一笔，月底不再对不上账", "＋ 记一笔", focus_amount_now))

        load_more_host.content = None
        load_more_host.visible = False
        if stats["count"] > len(rows):
            load_more_host.content = ft.Row(
                [ft.TextButton("加载更多（还有 %d 条）" % (stats["count"] - len(rows)),
                               on_click=lambda e: load_more(),
                               style=ft.ButtonStyle(color=skin.accent))],
                alignment=ft.MainAxisAlignment.CENTER)
            load_more_host.visible = True

        stats_text.value = "共 %d 笔 · 支出 %s" % (stats["count"], _money(stats["expense"]))

        items = db.category_breakdown_with_counts(m)
        breakdown = charts.CategoryBreakdown(
            page, items, skin, readonly=False, on_pick=pick_category)
        chart_host.content = breakdown.control
        page.update()

    def reload_filter_categories():
        used = db.list_used_categories(state["month"])
        if state["category"] and state["category"] not in used:
            state["category"] = None
        filter_cat.options = [ft.dropdown.Option(_ALL, "全部分类")] + [
            ft.dropdown.Option(name, name) for name in used]
        filter_cat.value = state["category"] or _ALL

    def load_more():
        state["limit"] += 100
        refresh()

    def shift_month(delta):
        target = _shift_month(state["month"], delta)
        if target > _current_month():
            return
        state["month"] = target
        state["category"] = None
        state["limit"] = 100
        refresh()

    def goto_current_month():
        state["month"] = _current_month()
        state["category"] = None
        state["limit"] = 100
        refresh()

    def _month_picked(e):
        value = e.control.value
        if not value:
            return
        month = "%04d-%02d" % (value.year, value.month)
        if month > _current_month():
            toast("不能筛选未来的月份", "info")
            return
        state["month"] = month
        state["category"] = None
        state["limit"] = 100
        refresh()

    def pick_filter_category(name):
        state["category"] = name
        state["limit"] = 100
        refresh()

    def apply_search():
        state["keyword"] = (search_field.value or "").strip()
        state["limit"] = 100
        refresh()

    def clear_filters():
        state["keyword"] = ""
        state["category"] = None
        state["limit"] = 100
        search_field.value = ""
        refresh()

    def focus_amount_now():
        panel.expand()
        amount_field.focus()
        page.update()

    # ---------- 凭证大图 ----------
    def open_receipt(row):
        rel = row.get("attachment")
        path = db.attachment_path(rel) if rel else None
        if not path:
            toast("凭证文件已丢失（可能被移动或删除）", "error")
            return
        data = components.read_base64(path)
        if not data:
            toast("无法读取该图片，请换一张", "error")
            return
        size_mb = os.path.getsize(path) / (1024 * 1024)
        title = "凭证 · %s" % row["date"]
        subtitle = "%s · %s · %s" % (row.get("category") or "未分类",
                                     _amount_label(row["type"], row["amount"]),
                                     row.get("account") or "—")
        dlg = ft.AlertDialog(
            modal=True, bgcolor=skin.dialog,
            shape=ft.RoundedRectangleBorder(radius=20),
            title=ft.Column([ft.Text(title, size=16, weight=ft.FontWeight.W_600,
                                     color=skin.text),
                             ft.Text(subtitle, size=12, color=skin.text2)], spacing=2),
            content=ft.Container(
                width=680, height=420, bgcolor="#111111",
                border_radius=ft.border_radius.all(12),
                alignment=ft.alignment.center,
                content=ft.Image(src_base64=data, fit=ft.ImageFit.CONTAIN)),
            actions=[ft.Text("%s · %.1f MB" % (rel.split("/")[-1], size_mb),
                             size=11, color=skin.text3),
                     ft.TextButton("关闭", on_click=lambda e: _close_dialog(dlg),
                                   style=ft.ButtonStyle(color=skin.accent))],
        )
        page.open(dlg)

    def _close_dialog(dlg):
        dlg.open = False
        page.update()

    # ---------- 删除记录 ----------
    def open_delete(row):
        has_rel = bool(row.get("attachment"))
        file_ok = bool(db.attachment_path(row["attachment"])) if has_rel else False
        radio = ft.RadioGroup(
            value="keep",
            content=ft.Column([
                ft.Radio(value="keep", label="保留图片（默认）"),
                ft.Radio(value="delete", label="一并删除图片", disabled=not file_ok),
            ], spacing=0))
        body = [
            ft.Text("%s · %s · %s" % (_date_label(row["date"]),
                                        row.get("category") or "未分类",
                                        _amount_label(row["type"], row["amount"])),
                    size=13, color=skin.text),
            ft.Text("删除后不可撤销。", size=12, color=skin.text2),
        ]
        if has_rel:
            body.append(ft.Text("凭证图片", size=12, color=skin.text2))
            body.append(radio)
            body.append(ft.Text("保留的图片仍占用磁盘，但不再显示在应用内。",
                                size=11, color=skin.text3))
            if not file_ok:
                body.append(ft.Text("凭证文件已丢失，只能删除记录。", size=11,
                                    color=skin.danger))

        dlg = ft.AlertDialog(
            modal=True, bgcolor=skin.dialog,
            shape=ft.RoundedRectangleBorder(radius=20),
            title=ft.Text("删除这条记录？", size=16, weight=ft.FontWeight.W_600,
                          color=skin.text),
            content=ft.Column(body, spacing=10, tight=True, width=360),
            actions=[
                ft.TextButton("取消", on_click=lambda e: _close_dialog(dlg),
                              style=ft.ButtonStyle(color=skin.text2)),
                ft.ElevatedButton(
                    "删除记录", bgcolor=skin.danger, color="#FFFFFF",
                    on_click=lambda e: _do_delete(dlg, row, radio.value)),
            ])

        def _do_delete(dialog, target, mode):
            try:
                ledger_service.delete_record(target["id"], delete_file=(mode == "delete"))
            except Exception as exc:
                toast("删除失败：%s" % exc, "error")
                return
            _close_dialog(dialog)
            refresh()
            toast("已删除记录", "info")

        page.open(dlg)

    # ---------- 分类管理（P-02 A） ----------
    def _open_category_dialog():
        cat_state = {"type": "expense", "mode": "list", "editing": None,
                     "deleting": None}
        content_host = ft.Container()
        add_field = components.input_field(skin, label="新分类", width=240)
        cat_type = ft.SegmentedButton(
            segments=[ft.Segment(value="expense", label=ft.Text("支出", size=13)),
                      ft.Segment(value="income", label=ft.Text("收入", size=13))],
            selected={"expense"}, allow_empty_selection=False,
            allow_multiple_selection=False, show_selected_icon=False,
            style=ft.ButtonStyle(color=skin.text2, bgcolor=skin.input_bg,
                                 overlay_color=skin.accent_tint),
            on_change=lambda e: _cat_type_changed())

        def _cat_type_changed():
            cat_state["type"] = next(iter(cat_type.selected or {"expense"}))
            cat_state["mode"] = "list"
            _render_categories()

        def _add_category(e):
            name = (add_field.value or "").strip()
            if not name:
                add_field.error_text = "分类名不能为空"
                page.update()
                return
            if len(name) > 10:
                add_field.error_text = "分类名 1–10 个字"
                page.update()
                return
            try:
                db.add_category(name, cat_state["type"])
            except db.ValidationError as exc:
                add_field.error_text = str(exc)
                page.update()
                return
            add_field.value = ""
            add_field.error_text = None
            load_form_categories()
            _render_categories()

        def _start_rename(cat):
            cat_state.update(mode="edit", editing=cat)
            _render_categories()

        def _cancel_edit():
            cat_state.update(mode="list", editing=None, deleting=None)
            _render_categories()

        def _save_rename(cat, field):
            new_name = (field.value or "").strip()
            if not new_name:
                field.error_text = "分类名不能为空"
                page.update()
                return
            if len(new_name) > 10:
                field.error_text = "分类名 1–10 个字"
                page.update()
                return
            old = cat["name"]
            count = db.count_ledger_by_category(old, cat["type"])
            try:
                db.rename_category(cat["id"], new_name)
            except db.ValidationError as exc:
                field.error_text = str(exc)
                page.update()
                return
            cat_state.update(mode="list", editing=None)
            load_form_categories()
            refresh()
            _render_categories()
            toast("已改名为「%s」；%d 条历史记录仍显示「%s」" % (new_name, count, old))

        def _start_delete(cat):
            cat_state.update(mode="delete", deleting=cat)
            _render_categories()

        def _do_delete_category(cat):
            db.delete_category(cat["id"])
            cat_state.update(mode="list", deleting=None)
            if state["category"] == cat["name"]:
                state["category"] = None
            load_form_categories()
            refresh()
            _render_categories()
            toast("已删除分类「%s」；历史记录仍显示原分类名" % cat["name"], "info")

        def _rows_view(cats):
            controls = []
            for cat in cats:
                count = db.count_ledger_by_category(cat["name"], cat["type"])
                if cat_state["mode"] == "edit" and cat_state["editing"] and \
                        cat_state["editing"]["id"] == cat["id"]:
                    field = components.input_field(skin, value=cat["name"],
                                                   width=220, autofocus=True)
                    field.error_text = None
                    controls.append(ft.Column([
                        ft.Row([field,
                                ft.IconButton(ft.icons.CHECK, icon_size=18,
                                              icon_color=skin.accent,
                                              on_click=lambda e, c=cat, f=field:
                                              _save_rename(c, f)),
                                ft.IconButton(ft.icons.CLOSE, icon_size=18,
                                              icon_color=skin.text3,
                                              on_click=lambda e: _cancel_edit())],
                               spacing=4),
                        ft.Text(i18n.t(
                            "category.rename.hint",
                            "改名只影响以后的新记录；已有 {n} 条记录仍显示「{old}」"
                        ).format(n=count, old=cat["name"]), size=11, color=skin.text3),
                    ], spacing=2))
                    continue
                can_delete = len(cats) > 1
                controls.append(ft.Row([
                    ft.Text(cat["name"], size=14, color=skin.text, expand=True),
                    ft.Text(("预设 · %d 笔" if cat.get("is_default") else "%d 笔") % count,
                            size=11, color=skin.text3),
                    ft.IconButton(ft.icons.EDIT_OUTLINED, icon_size=16,
                                  icon_color=skin.text2,
                                  on_click=lambda e, c=cat: _start_rename(c)),
                    ft.IconButton(ft.icons.DELETE_OUTLINE, icon_size=16,
                                  icon_color=skin.text3, disabled=not can_delete,
                                  tooltip=None if can_delete else "至少保留一个分类",
                                  on_click=lambda e, c=cat: _start_delete(c)),
                ], spacing=6, vertical_alignment=ft.CrossAxisAlignment.CENTER))
            if not controls:
                controls.append(ft.Text("该类型还没有分类，请先添加。", size=12,
                                        color=skin.text3))
            return ft.Column(controls, spacing=8)

        def _render_categories():
            cats = db.list_categories(cat_state["type"], include_inactive=False)
            if cat_state["mode"] == "delete" and cat_state["deleting"]:
                cat = cat_state["deleting"]
                count = db.count_ledger_by_category(cat["name"], cat["type"])
                content_host.content = ft.Column([
                    ft.Text("删除分类「%s」？" % cat["name"], size=14,
                            weight=ft.FontWeight.W_600, color=skin.text),
                    ft.Text("该分类下有 %d 条历史记录；删除后历史仍显示原分类名，"
                            "但新记账与筛选不再出现。" % count, size=12, color=skin.text2),
                    ft.Row([
                        ft.TextButton("取消", on_click=lambda e: _cancel_edit(),
                                      style=ft.ButtonStyle(color=skin.text2)),
                        ft.ElevatedButton("删除分类", bgcolor=skin.danger, color="#FFFFFF",
                                          on_click=lambda e: _do_delete_category(cat)),
                    ], alignment=ft.MainAxisAlignment.END, spacing=8),
                ], spacing=12, tight=True, width=380)
            else:
                content_host.content = _rows_view(cats)
            page.update()

        dlg = ft.AlertDialog(
            modal=True, bgcolor=skin.dialog,
            shape=ft.RoundedRectangleBorder(radius=20),
            title=ft.Row([ft.Text("分类管理", size=16, weight=ft.FontWeight.W_600,
                                  color=skin.text),
                          ft.Container(expand=True),
                          ft.IconButton(ft.icons.CLOSE, icon_size=18,
                                        icon_color=skin.text3,
                                        on_click=lambda e: _close_dialog(dlg))]),
            content=ft.Column([
                cat_type,
                ft.Row([add_field, ft.ElevatedButton(
                    "添加", on_click=_add_category, bgcolor=skin.accent,
                    color=skin.on_accent)], spacing=8),
                content_host,
                ft.Text("修改立即生效；改名与删除都不改写历史。", size=11,
                        color=skin.text3),
            ], spacing=14, tight=True, width=400),
            actions=[ft.TextButton("关闭", on_click=lambda e: _close_dialog(dlg),
                                   style=ft.ButtonStyle(color=skin.accent))],
        )
        page.open(dlg)
        _render_categories()

    # ---------- CSV 导出 ----------
    def start_export(mode):
        state["export_mode"] = mode
        month = state["month"]
        file_name = ("moneybook-%s.csv" % month if mode == "month"
                     else "moneybook-全部-%s.csv" % date.today().isoformat())
        export_picker.save_file(dialog_title="导出 CSV", file_name=file_name,
                                allowed_extensions=["csv"])

    def _export_done(e):
        if not getattr(e, "path", None):
            return
        month = state["month"] if state["export_mode"] == "month" else None
        try:
            ledger_service.export_csv(e.path, month=month)
            count = len(db.list_ledger(month=month))
        except Exception as exc:
            toast("导出失败：%s" % exc, "error")
            return
        if count:
            toast("已导出 %d 条记录 · %s" % (count, e.path.split("/")[-1]))
        else:
            toast("本月没有记录，已导出表头", "info")

    page.overlay.append(export_picker)

    # ---------- 组装 ----------
    main_area = ft.ResponsiveRow([
        ft.Container(list_host, col={"sm": 12, "md": 12, "lg": 6}),
        ft.Container(chart_host, col={"sm": 12, "md": 12, "lg": 6}),
    ], spacing=24, run_spacing=24)

    root = ft.Column(
        [header, balance_block, panel.control, filter_row, main_area,
         load_more_host],
        spacing=24, scroll=ft.ScrollMode.AUTO, expand=True)

    load_form_categories(update=False)
    update_account_suggest(update=False)
    update_tag_suggest(update=False)
    refresh()

    _PAGE_CTX[page] = {"refresh": refresh, "focus": focus_amount_now}
    return root
