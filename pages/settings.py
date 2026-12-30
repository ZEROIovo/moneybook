"""
pages/settings.py — 正式设置页（M3 交接 §4.2 / 需求 v1.3 §12）

范围（本轮）：
  - 节奏条口径与公式显示：rhythm_basis / rhythm_show_formula
  - 密码本：查看时长、复制后剪贴板清空时长、自动锁阈值（secret_*）
  - 拖入归档：archive_* 设置键 + 「归档记录」撤销入口（ui/archive_view.py）
  - 整库备份与还原入口：db.backup_to / db.restore_from
  - 存储状态：db.journal_status() 降级提示 + 数据目录

约定：
  - 与其它页一致实现 build(page)，由 main.NAV_ITEMS 注册；on_show 时重读设置
  - 只读写 setting KV，不建表；改一项落一项，不用「保存」按钮
  - 颜色一律取 ui.skin 语义 token，不写死；warning 仍只留给节奏条额度用完
"""

from __future__ import annotations

import asyncio
import os

import flet as ft

import db
import settings
from services import backup as backup_service
from ui import archive_view
from ui import components
from ui import skin as skin_mod

_PAGE_CTX = {}

RHYTHM_BASIS_LABELS = (
    ("auto", "自动（有预算按预算）"),
    ("budget", "按预算"),
    ("balance", "按余额"),
)
REVEAL_OPTIONS = ((5, "5 秒"), (10, "10 秒"), (30, "30 秒"))
CLIP_OPTIONS = ((0, "关闭（不自动清空）"), (15, "15 秒"), (30, "30 秒"),
                (60, "60 秒"), (120, "120 秒"))
ARCHIVE_MODE_LABELS = (("copy", "复制（保留源文件）"), ("move", "移动（归档后删源）"))


def on_show(page):
    ctx = _PAGE_CTX.get(page)
    if ctx:
        ctx["refresh"]()


def _options(pairs, stringify=False):
    return [ft.dropdown.Option(str(k) if stringify else k, label) for k, label in pairs]


def build(page: ft.Page):
    skin = skin_mod.current()
    try:
        page._mb_skin = skin
    except Exception:
        pass

    def toast(message, kind="success"):
        components.toast(page, message, kind=kind)

    # ---------- 行布局：左标题 + 说明，右控件 ----------
    def row(label, control, hint=None):
        left = [ft.Text(label, size=13, color=skin.text)]
        if hint:
            left.append(ft.Text(hint, size=11, color=skin.text3))
        return ft.Row(
            [ft.Column(left, spacing=2, expand=True), control],
            spacing=16, vertical_alignment=ft.CrossAxisAlignment.CENTER)

    def number_control(value, on_save, low, high, unit, label):
        """数字输入：失焦 / 回车时校验并落库，越界只标错不写。"""
        field = components.input_field(
            skin, width=88, value=str(value), text_size=13,
            keyboard_type=ft.KeyboardType.NUMBER)

        def save(e=None):
            try:
                parsed = int((field.value or "").strip())
            except (TypeError, ValueError):
                parsed = None
            if parsed is None or not low <= parsed <= high:
                field.error_text = "%d–%d" % (low, high)
                page.update()
                return
            field.error_text = None
            actual = on_save(parsed)
            field.value = str(actual)
            page.update()
            toast("%s已改为 %d %s" % (label, actual, unit))

        field.on_blur = save
        field.on_submit = save
        return ft.Row([field, ft.Text(unit, size=12, color=skin.text2)],
                      spacing=6, tight=True), field, save

    # ---------- 节奏条 ----------
    def _save_rhythm_enabled():
        settings.set_rhythm_enabled(bool(rhythm_sw.value))
        page.update()

    rhythm_sw = ft.Switch(
        value=settings.rhythm_enabled(), active_color=skin.accent,
        on_change=lambda e: _save_rhythm_enabled())

    basis_dd = components.dropdown(
        skin, width=220, value=settings.rhythm_basis(),
        options=_options(RHYTHM_BASIS_LABELS))

    def on_basis(e=None):
        settings.set_rhythm_basis(basis_dd.value)
        basis_dd.value = settings.rhythm_basis()
        page.update()
        toast("节奏条口径：%s" % dict(RHYTHM_BASIS_LABELS)[basis_dd.value])

    basis_dd.on_change = on_basis

    def _save_formula():
        settings.set_rhythm_show_formula(bool(formula_sw.value))
        page.update()

    formula_sw = ft.Switch(
        value=settings.rhythm_show_formula(), active_color=skin.accent,
        on_change=lambda e: _save_formula())

    rhythm_panel = components.entry_panel(skin, "仪表盘节奏条", ft.Column([
        row("在仪表盘显示节奏条", rhythm_sw, "关闭后仪表盘不显示「今天还能花多少」"),
        row("「本月剩余」口径", basis_dd,
            "自动：有预算按预算，没有预算按本月收入 − 支出"),
        row("显示「剩余 ÷ 天数」小字", formula_sw),
    ], spacing=14))

    # ---------- 密码本 ----------
    reveal_dd = components.dropdown(
        skin, width=220, value=str(settings.secret_reveal_sec()),
        options=_options(REVEAL_OPTIONS, stringify=True))

    def on_reveal(e=None):
        settings.set_secret_reveal_sec(reveal_dd.value)
        reveal_dd.value = str(settings.secret_reveal_sec())
        page.update()
        toast("查看时长：%s" % dict(REVEAL_OPTIONS)[int(reveal_dd.value)])

    reveal_dd.on_change = on_reveal

    clip_dd = components.dropdown(
        skin, width=220, value=str(settings.secret_clip_clear_sec()),
        options=_options(CLIP_OPTIONS, stringify=True))

    def apply_clip(value):
        settings.set_secret_clip_clear_sec(value)
        clip_dd.value = str(settings.secret_clip_clear_sec())
        page.update()
        toast("复制后清空剪贴板：%s" % dict(CLIP_OPTIONS)[int(clip_dd.value)])

    def on_clip(e=None):
        value = int(clip_dd.value)
        if value != 0:
            apply_clip(value)
            return
        # 关闭自动清空要二次确认（需求 v1.3 §12.5：0 = 关闭，需二次确认）
        previous = str(settings.secret_clip_clear_sec())

        def keep_on(ev):
            clip_dd.value = previous
            dlg.open = False
            page.update()

        def turn_off(ev):
            dlg.open = False
            apply_clip(0)

        dlg = ft.AlertDialog(
            modal=True, bgcolor=skin.dialog,
            shape=ft.RoundedRectangleBorder(radius=20),
            title=ft.Text("关闭自动清空剪贴板？", size=16,
                          weight=ft.FontWeight.W_600, color=skin.text),
            content=ft.Text(
                "复制密码后剪贴板会一直保留明文，直到你复制别的内容或手动清空。"
                "锁屏 / 退出应用时仍会清空。", size=12, color=skin.text2),
            actions=[ft.TextButton("保持开启", on_click=keep_on),
                     ft.TextButton("仍然关闭", on_click=turn_off,
                                   style=ft.ButtonStyle(color=skin.danger))],
        )
        page.open(dlg)

    clip_dd.on_change = on_clip

    def _save_autolock(value):
        settings.set_secret_auto_lock_sec(value)
        return settings.secret_auto_lock_sec()

    autolock_row, autolock_field, save_autolock = number_control(
        settings.secret_auto_lock_sec(), _save_autolock,
        settings.SECRET_AUTO_LOCK_MIN, settings.SECRET_AUTO_LOCK_MAX,
        "秒", "自动锁阈值")

    secret_panel = components.entry_panel(skin, "密码本", ft.Column([
        row("点眼睛后明文显示", reveal_dd, "到时自动回遮，再点一次立即回遮"),
        row("复制后清空剪贴板", clip_dd, "只在本程序写入的内容未变时才清"),
        row("闲置自动锁", autolock_row, "页面闲置、系统闲置、锁屏、休眠恢复都会锁"),
    ], spacing=14))

    # ---------- 拖入归档 ----------
    archive_sw = ft.Switch(
        value=settings.archive_enabled(), active_color=skin.accent,
        on_change=lambda e: _save_archive_switch("archive_enabled", archive_sw))
    ask_sw = ft.Switch(
        value=settings.archive_ask_before(), active_color=skin.accent,
        on_change=lambda e: _save_archive_switch("archive_ask_before", ask_sw))
    dup_sw = ft.Switch(
        value=settings.archive_duplicate_check(), active_color=skin.accent,
        on_change=lambda e: _save_archive_switch("archive_duplicate_check", dup_sw))

    def _save_archive_switch(key, control):
        settings.set_bool(key, bool(control.value))
        page.update()

    mode_dd = components.dropdown(
        skin, width=220, value=settings.archive_mode(),
        options=_options(ARCHIVE_MODE_LABELS))

    def on_mode(e=None):
        settings.set_archive_mode(mode_dd.value)
        mode_dd.value = settings.archive_mode()
        page.update()
        toast("归档方式：%s" % dict(ARCHIVE_MODE_LABELS)[mode_dd.value])

    mode_dd.on_change = on_mode

    def _save_archive_int(setter, getter, value):
        setter(value)
        return getter()

    file_mb_row, _, _ = number_control(
        settings.archive_max_file_mb(),
        lambda v: _save_archive_int(settings.set_archive_max_file_mb,
                                    settings.archive_max_file_mb, v),
        1, 2000, "MB", "单文件上限")
    batch_mb_row, _, _ = number_control(
        settings.archive_max_batch_mb(),
        lambda v: _save_archive_int(settings.set_archive_max_batch_mb,
                                    settings.archive_max_batch_mb, v),
        1, 4096, "MB", "单次上限")
    undo_days_row, _, _ = number_control(
        settings.archive_undo_days(),
        lambda v: _save_archive_int(settings.set_archive_undo_days,
                                    settings.archive_undo_days, v),
        1, 3650, "天", "撤销记录保留")
    undo_limit_row, _, _ = number_control(
        settings.archive_undo_limit(),
        lambda v: _save_archive_int(settings.set_archive_undo_limit,
                                    settings.archive_undo_limit, v),
        1, 1000, "条", "撤销记录上限")

    # ---------- 归档记录（撤销入口）----------
    records_hint = ft.Text("", size=12, color=skin.text3, text_align=ft.TextAlign.RIGHT)
    records_btn = ft.TextButton(
        "归档记录", icon=ft.icons.HISTORY,
        style=ft.ButtonStyle(color=skin.accent),
        on_click=lambda e: archive_view.open_archive_dialog(
            page, skin, on_changed=refresh))

    def refresh_record_counts():
        """可撤销 / 已撤销条数（撤销后由对话框回调刷新）。"""
        try:
            active = len(db.list_archive_log(limit=None))
            undone = len(db.list_archive_log(limit=None, include_undone=True)) - active
        except Exception:
            active = undone = 0
        records_hint.value = "可撤销 %d 条 · 已撤销 %d 条" % (active, undone)

    records_box = ft.Column([records_btn, records_hint], spacing=0, tight=True,
                            horizontal_alignment=ft.CrossAxisAlignment.END)

    archive_panel = components.entry_panel(skin, "拖入归档", ft.Column([
        row("启用拖入归档", archive_sw, "关闭时小窗不接收文件拖入"),
        row("归档前确认", ask_sw, "每次拖入先选目标；可勾选「同类文件以后都这样」"),
        row("归档方式", mode_dd, "移动只在复制与校验成功后才删源文件"),
        row("单文件上限", file_mb_row),
        row("单次上限", batch_mb_row, "不小于单文件上限"),
        row("撤销记录保留", undo_days_row, "与条数上限先到者为准"),
        row("撤销记录上限", undo_limit_row),
        row("相同文件重复提示", dup_sw, "按 SHA-256 判断，只提示不拦截"),
        row("归档记录与撤销", records_box,
            "单条或整批撤销，撤销后归档副本删除、源文件不动"),
    ], spacing=14))

    # ---------- 备份与还原 ----------
    backup_picker = ft.FilePicker(on_result=lambda e: _backup_done(e))
    restore_picker = ft.FilePicker(on_result=lambda e: _restore_picked(e))
    page.overlay.append(backup_picker)
    page.overlay.append(restore_picker)

    def start_backup(e=None):
        backup_picker.save_file(
            dialog_title="整库备份", file_name=backup_service.format_backup_name(),
            allowed_extensions=["zip"])

    def _backup_done(e):
        path = getattr(e, "path", None)
        if not path:
            return

        async def run():
            try:
                await asyncio.to_thread(db.backup_to, path)
            except Exception as exc:
                toast("备份失败：%s" % exc, kind="error")
                return
            toast("已备份到 %s" % os.path.basename(path))

        page.run_task(run)

    def start_restore(e=None):
        restore_picker.pick_files(
            dialog_title="选择备份文件", allow_multiple=False,
            allowed_extensions=["zip", "db"])

    def _restore_picked(e):
        files = getattr(e, "files", None) or []
        if not files:
            return
        path = files[0].path

        def close(ev=None):
            dlg.open = False
            page.update()

        def confirm(ev=None):
            close()

            async def run():
                try:
                    await asyncio.to_thread(db.restore_from, path)
                except Exception as exc:
                    toast("还原失败：%s" % exc, kind="error")
                    return
                toast("已还原，请重启 MoneyBook 让各页面重新加载")

            page.run_task(run)

        dlg = ft.AlertDialog(
            modal=True, bgcolor=skin.dialog,
            shape=ft.RoundedRectangleBorder(radius=20),
            title=ft.Text("从备份还原？", size=16, weight=ft.FontWeight.W_600,
                          color=skin.text),
            content=ft.Container(
                width=340,
                content=ft.Column([
                    ft.Text(os.path.basename(path), size=12, color=skin.text,
                            selectable=True),
                    ft.Text("会覆盖当前数据库与附件；建议先「立即备份」。"
                            "还原失败不会改动现有数据。", size=12, color=skin.text2),
                ], spacing=8, tight=True)),
            actions=[ft.TextButton("取消", on_click=close),
                     ft.TextButton("还原", on_click=confirm,
                                   style=ft.ButtonStyle(color=skin.danger))],
        )
        page.open(dlg)

    backup_panel = components.entry_panel(skin, "备份与还原", ft.Column([
        ft.Text("备份包含数据库与 attachments/ 附件，存成一个 zip；还原前会先校验包内结构。",
                size=12, color=skin.text2),
        ft.Row([
            ft.ElevatedButton("立即备份", icon=ft.icons.SAVE_ALT_OUTLINED,
                              bgcolor=skin.accent, color=skin.on_accent,
                              on_click=start_backup),
            ft.OutlinedButton("从备份还原", icon=ft.icons.RESTORE,
                              on_click=start_restore,
                              style=ft.ButtonStyle(color=skin.text2)),
        ], spacing=12),
    ], spacing=12))

    # ---------- 存储状态 ----------
    journal_title = ft.Text("", size=13, color=skin.text)
    journal_desc = ft.Text("", size=11, color=skin.text2)
    journal_icon = ft.Icon(ft.icons.CHECK_CIRCLE_OUTLINE, size=17,
                           color=skin.text2)
    data_dir_text = ft.Text(db.DATA_DIR, size=11, color=skin.text3,
                            selectable=True)

    def refresh_journal():
        state = db.journal_status()
        if state.get("fallback"):
            journal_icon.icon = ft.icons.INFO_OUTLINE
            journal_title.value = "日志模式已降级为 %s" % (state.get("mode") or "delete")
            journal_desc.value = ("当前磁盘不支持 WAL（常见于网络盘 / 特殊文件系统）。"
                                  "数据仍会保存，但并发写入更慢；备份/还原期间请勿强制结束程序。"
                                  "把数据目录移到本机磁盘可恢复 WAL。")
        else:
            journal_icon.icon = ft.icons.CHECK_CIRCLE_OUTLINE
            journal_title.value = "日志模式：WAL（正常）"
            journal_desc.value = "备份走在线一致性快照，不需要关闭程序。"

    storage_panel = components.entry_panel(skin, "存储", ft.Column([
        ft.Row([journal_icon, ft.Column([journal_title, journal_desc],
                                        spacing=2, expand=True)],
               spacing=10, vertical_alignment=ft.CrossAxisAlignment.START),
        ft.Column([ft.Text("数据目录", size=12, color=skin.text2), data_dir_text],
                  spacing=2),
    ], spacing=14))

    # ---------- 组装 ----------
    header = ft.Column([
        ft.Text("设置", size=22, weight=ft.FontWeight.BOLD, color=skin.text),
        ft.Text("所有改动立即生效，只保存在本机", size=12, color=skin.text2),
    ], spacing=4)

    root = ft.Column(
        [header, rhythm_panel, secret_panel, archive_panel, backup_panel,
         storage_panel],
        spacing=16, scroll=ft.ScrollMode.AUTO, expand=True)

    def refresh(update=True):
        rhythm_sw.value = settings.rhythm_enabled()
        basis_dd.value = settings.rhythm_basis()
        formula_sw.value = settings.rhythm_show_formula()
        reveal_dd.value = str(settings.secret_reveal_sec())
        clip_dd.value = str(settings.secret_clip_clear_sec())
        autolock_field.value = str(settings.secret_auto_lock_sec())
        autolock_field.error_text = None
        archive_sw.value = settings.archive_enabled()
        ask_sw.value = settings.archive_ask_before()
        dup_sw.value = settings.archive_duplicate_check()
        mode_dd.value = settings.archive_mode()
        for control, getter in ((file_mb_row, settings.archive_max_file_mb),
                                (batch_mb_row, settings.archive_max_batch_mb),
                                (undo_days_row, settings.archive_undo_days),
                                (undo_limit_row, settings.archive_undo_limit)):
            control.controls[0].value = str(getter())
            control.controls[0].error_text = None
        refresh_record_counts()
        refresh_journal()
        if update:
            page.update()

    refresh(update=False)
    _PAGE_CTX[page] = {"refresh": refresh}
    return root
