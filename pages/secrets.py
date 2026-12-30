"""
pages/secrets.py — 密码本（M3 一次性查看，需求 v1.3 §12.5）

交互：
  - 列表与详情默认 `••••••`，点眼睛才显示明文，倒计时到点自动回遮；
    再点一次立即回遮。不提供「默认明文」开关。
  - 复制密码 → 写剪贴板 + 倒计时；到点按 SAME / DIFFERENT / UNKNOWN 三态
    判定后才清（见 services/clipboard_guard.py）；读不到默认不清、只提示。
  - 解锁状态不再放在页面闭包里：services/secrets_session.py 是应用级
    单例，闲置 / 锁屏 / 休眠恢复 / 手动都会锁；锁定时先清剪贴板、
    再清零主密码、最后清空页面里的明文与输入框。

页面缓存（main.py 的 cache）意味着 build 只跑一次，切页由 on_show 同步。
"""

import asyncio
import threading

import flet as ft

import crypto
import db
import settings
from services import clipboard_guard
from services.secrets_session import session as secrets_session

MASK = "••••••"

LOCK_REASON_TEXT = {
    "manual": "已手动锁定",
    "idle": "闲置超时，已自动锁定",
    "system_idle": "系统闲置超时，已自动锁定",
    "locked": "检测到锁屏，已自动锁定",
    "resume": "检测到休眠/挂起恢复，已自动锁定",
}

_PAGE_CTX = {}


def on_show(page):
    """页面缓存后重新显示：按会话状态同步视图。"""
    ctx = _PAGE_CTX.get(page)
    if ctx:
        ctx["sync"]()


def touch(page):
    """主程序键盘事件调用：密码本页有输入就刷新活动时间。"""
    secrets_session().touch()


def build(page: ft.Page):
    sess = secrets_session()
    state = {"reveal_id": None, "reveal_gen": 0}

    title_f = ft.TextField(label="标题", width=160)
    user_f = ft.TextField(label="用户名", width=140)
    pwd_f = ft.TextField(label="密码", width=140, password=True)
    url_f = ft.TextField(label="网址", expand=True)
    note_f = ft.TextField(label="备注", expand=True)

    list_col = ft.Column(spacing=6)
    status_text = ft.Text("", size=13)          # 解锁后的复制 / 查看提示
    lock_status = ft.Text("", size=13)          # 锁定视图的提示（原因 / 密码错误）
    clip_hint = ft.Text("", size=12, color=ft.colors.ON_SURFACE_VARIANT)
    retry_btn = ft.TextButton("重试", visible=False)
    lock_btn = ft.TextButton(
        "立即锁定", icon=ft.icons.LOCK_OUTLINE, visible=False)

    lock_view = ft.Column(spacing=12)
    main_view = ft.Column(spacing=10, visible=False)

    # ---------------------------------------------------------
    # 小工具
    # ---------------------------------------------------------

    def _run(handler, *args):
        """起一个页面任务（Flet 要求传协程函数）；页面已关闭时静默忽略。"""
        try:
            page.run_task(handler, *args)
        except Exception:
            pass

    def _reveal_sec():
        return settings.secret_reveal_sec()

    def _master():
        return secrets_session().password

    def _plain(item):
        """按需解密单条（不做全量解密，避免明文常驻内存）。"""
        master = _master()
        if not master:
            raise RuntimeError("密码本已锁定")
        blob = item.get("password")
        if not blob:
            return ""
        return crypto.decrypt(blob, master)

    def _reset_reveal():
        """回遮当前明文（如果有），并让旧倒计时任务自行退出。"""
        current = state.get("controls")
        if current:
            pwd_text, hint, btn = current
            pwd_text.value = MASK
            hint.value = ""
            btn.icon = ft.icons.VISIBILITY_OUTLINED
        state["controls"] = None
        state["reveal_id"] = None
        state["reveal_gen"] += 1

    # ---------------------------------------------------------
    # 遮罩 / 限时查看
    # ---------------------------------------------------------

    def _hide_reveal(pwd_text, hint, btn):
        pwd_text.value = MASK
        hint.value = ""
        btn.icon = ft.icons.VISIBILITY_OUTLINED
        _reset_reveal()

    def _toggle_reveal(item, pwd_text, hint, btn):
        sess.touch()
        sid = item["id"]
        if state["reveal_id"] == sid:
            _hide_reveal(pwd_text, hint, btn)
            page.update()
            return
        try:
            plain = _plain(item)
        except Exception:
            status_text.value = "解密失败，无法查看"
            page.update()
            return

        _reset_reveal()                     # 先把上一条回遮，任何时刻只露一条
        state["reveal_id"] = sid
        state["controls"] = (pwd_text, hint, btn)
        gen = state["reveal_gen"]
        pwd_text.value = plain or "（空）"
        btn.icon = ft.icons.VISIBILITY_OFF_OUTLINED
        hint.value = "%ds 后自动回遮" % _reveal_sec()
        page.update()
        _run(_reveal_loop, gen, sid, pwd_text, hint, btn)

    async def _reveal_loop(gen, sid, pwd_text, hint, btn):
        try:
            for left in range(_reveal_sec(), 0, -1):
                if gen != state["reveal_gen"] or state["reveal_id"] != sid:
                    return
                hint.value = "%ds 后自动回遮" % left
                page.update()
                await asyncio.sleep(1)
            if gen != state["reveal_gen"]:
                return
            _hide_reveal(pwd_text, hint, btn)
            page.update()
        except Exception:                   # 页面关闭 / 控件已移除
            return

    # ---------------------------------------------------------
    # 复制（写 token + 倒计时 + 三态清空）
    # ---------------------------------------------------------

    def _warn_history_once():
        """首次复制提示 Win+V 风险，只提示一次。"""
        try:
            if not settings.get_bool("secret_clip_warn_history", True):
                return
            settings.set_bool("secret_clip_warn_history", False)
            status_text.value += (
                "；提示：Windows 剪贴板历史（Win+V）可能保留副本，本程序无法清除")
        except Exception:
            pass

    def _copy(item):
        sess.touch()
        try:
            text = _plain(item)
        except Exception:
            status_text.value = "解密失败，无法复制"
            page.update()
            return
        if not text:
            status_text.value = "该条没有密码可复制"
            page.update()
            return

        guard = clipboard_guard.get_guard()
        if not guard.supported():
            # 非 Windows（开发机）：不假装能自动清除，如实提示
            try:
                page.set_clipboard(text)
                status_text.value = "已复制（当前系统不支持自动清除剪贴板）"
            except Exception:
                status_text.value = "复制失败"
            page.update()
            return

        if guard.copy(text) != clipboard_guard.COPY_OK:
            status_text.value = "复制失败，剪贴板可能被其他程序占用"
            page.update()
            return

        ttl = guard.clear_sec()
        if ttl > 0:
            status_text.value = "已复制，%d 秒后自动清除（剩 %ds）" % (ttl, ttl)
            _run(_copy_loop)
        else:
            status_text.value = "已复制（自动清除已关闭，锁定/退出时仍会清空）"
        _warn_history_once()
        page.update()

    async def _copy_loop():
        """每秒刷新剩余秒数；守卫判定结束就退出。"""
        guard = clipboard_guard.get_guard()
        ttl = guard.clear_sec()
        try:
            while guard.pending:
                await asyncio.sleep(1)
                left = int(round(guard.remaining()))
                if left <= 0:
                    return
                status_text.value = "已复制，%d 秒后自动清除（剩 %ds）" % (
                    ttl, left)
                page.update()
        except Exception:
            return

    def _retry_clip(e=None):
        clip_hint.value = "正在重试清除…"
        retry_btn.visible = False
        page.update()
        threading.Thread(
            target=lambda: clipboard_guard.get_guard().check_and_clear(
                reason="retry", retries=3),
            daemon=True).start()

    def _on_guard_event(event, payload):
        """守卫事件回调（可能在计时线程里），只做轻量 UI 更新。"""
        try:
            if event == clipboard_guard.EVENT_CLEARED:
                retry_btn.visible = False
                clip_hint.value = "剪贴板已自动清除"
            elif event == clipboard_guard.EVENT_KEPT:
                retry_btn.visible = False
                clip_hint.value = "剪贴板已是其他内容，未做清除"
            elif event == clipboard_guard.EVENT_UNKNOWN:
                retry_btn.visible = True
                clip_hint.value = (
                    "无法确认剪贴板内容，请手动清空（Ctrl+C 覆盖），或点重试")
            elif event == clipboard_guard.EVENT_FAILED:
                retry_btn.visible = True
                clip_hint.value = "剪贴板被占用，未能自动清除，请手动清空或点重试"
            else:
                return
            page.update()
        except Exception:
            pass

    retry_btn.on_click = _retry_clip

    # ---------------------------------------------------------
    # 列表
    # ---------------------------------------------------------

    def _secret_row(item):
        pwd_text = ft.Text(MASK, width=140, size=12, no_wrap=True,
                           overflow=ft.TextOverflow.ELLIPSIS)
        hint = ft.Text("", size=10, width=96,
                       color=ft.colors.ON_SURFACE_VARIANT)
        eye = ft.IconButton(ft.icons.VISIBILITY_OUTLINED, icon_size=18,
                            tooltip="查看（%d 秒后自动隐藏）" % _reveal_sec())
        eye.on_click = lambda e, it=item, t=pwd_text, h=hint, b=eye: (
            _toggle_reveal(it, t, h, b))
        return ft.Container(
            padding=10, border_radius=8, bgcolor=ft.colors.SURFACE_VARIANT,
            content=ft.Row(
                [
                    ft.Text(item["title"] or "(无标题)", width=150,
                            weight=ft.FontWeight.BOLD),
                    ft.Text(item["username"] or "", width=120, size=12),
                    pwd_text, hint,
                    ft.Text(item["url"] or "", expand=True, size=12,
                            color=ft.colors.ON_SURFACE_VARIANT),
                    eye,
                    ft.IconButton(ft.icons.COPY, icon_size=18, tooltip="复制密码",
                                  on_click=lambda e, it=item: _copy(it)),
                    ft.IconButton(ft.icons.DELETE_OUTLINE, icon_size=18,
                                  on_click=lambda e, i=item["id"]: _del(i)),
                ]
            ),
        )

    def refresh():
        if not sess.unlocked:
            return
        _reset_reveal()
        list_col.controls.clear()
        rows = db.list_secrets()
        for item in rows:
            list_col.controls.append(_secret_row(item))
        if not rows:
            list_col.controls.append(ft.Text(
                "还没有条目，先在上方添加一条。", size=12,
                color=ft.colors.ON_SURFACE_VARIANT))
        page.update()

    def _del(secret_id):
        sess.touch()
        db.delete_secret(secret_id)
        refresh()

    def add(e):
        sess.touch()
        if not title_f.value:
            return
        pwd_blob = (crypto.encrypt(pwd_f.value, _master())
                    if pwd_f.value else None)
        db.add_secret(title_f.value, user_f.value, pwd_blob,
                      url_f.value, note_f.value)
        title_f.value = ""
        user_f.value = ""
        pwd_f.value = ""
        url_f.value = ""
        note_f.value = ""
        refresh()

    # ---------------------------------------------------------
    # 锁定 / 解锁视图
    # ---------------------------------------------------------

    def _clear_plain_ui():
        """锁定时清空所有明文与输入框（不是隐藏）。"""
        _reset_reveal()
        for field in (title_f, user_f, pwd_f, url_f, note_f):
            field.value = ""
        list_col.controls.clear()
        # clip_hint / retry_btn 不清：清除失败要留到解锁后提示用户手动清

    def _show_lock(reason=None):
        _clear_plain_ui()
        lock_status.value = LOCK_REASON_TEXT.get(reason, "") if reason else ""
        status_text.value = ""
        main_view.visible = False
        lock_view.visible = True
        lock_btn.visible = False
        verifier = db.get_setting("secret_verifier")
        if verifier:
            show_unlock()
        else:
            show_set_password()
        page.update()

    def _on_lock(reason):
        """会话锁定回调（可能来自自动锁轮询）。"""
        try:
            _show_lock(reason)
        except Exception:
            pass

    def _now_unlock(master_password):
        sess.unlock(master_password)
        lock_view.visible = False
        main_view.visible = True
        lock_btn.visible = True
        status_text.value = ""
        refresh()
        page.update()

    def show_set_password(e=None):
        session_pwd = ft.TextField(label="设置主密码", password=True, width=280)
        confirm_pwd = ft.TextField(label="再次输入", password=True, width=280)
        never_cb = ft.Checkbox(label="不再提醒（我已知晓：主密码丢失将永久无法恢复）")
        warn = ft.Text(
            "⚠ 重要：主密码不会保存在任何地方。一旦丢失，已加密数据永久无法恢复。",
            color=ft.colors.RED, size=13, weight=ft.FontWeight.BOLD,
        )

        def do_set(ev):
            if not session_pwd.value or session_pwd.value != confirm_pwd.value:
                lock_status.value = "两次输入不一致"
                page.update()
                return
            verifier = crypto.make_verifier(session_pwd.value)
            db.set_setting("secret_verifier", verifier)
            db.set_setting("secret_warn_dismissed",
                           "1" if never_cb.value else "0")
            _now_unlock(session_pwd.value)

        lock_view.controls.clear()
        lock_view.controls.extend([
            ft.Text("密码本 · 首次设置主密码", size=18,
                    weight=ft.FontWeight.BOLD),
            warn, session_pwd, confirm_pwd, never_cb,
            ft.ElevatedButton("设置并解锁", on_click=do_set),
            lock_status,
        ])
        page.update()

    def show_unlock(e=None):
        pwd_input = ft.TextField(label="输入主密码", password=True, width=280)

        def do_unlock(ev):
            verifier = db.get_setting("secret_verifier")
            if verifier and crypto.check_verifier(verifier, pwd_input.value):
                _now_unlock(pwd_input.value)
            else:
                lock_status.value = "主密码错误"
                page.update()

        lock_view.controls.clear()
        lock_view.controls.extend([
            ft.Text("密码本已锁定", size=18, weight=ft.FontWeight.BOLD),
            pwd_input,
            ft.ElevatedButton("解锁", on_click=do_unlock),
            lock_status,
        ])
        page.update()

    def sync():
        """切回本页 / on_show：跟随会话状态。"""
        sess.touch()
        was_locked = not sess.unlocked
        lock_view.visible = was_locked
        main_view.visible = not was_locked
        lock_btn.visible = not was_locked
        if was_locked:
            _show_lock(sess.lock_reason if sess.lock_reason else None)
        else:
            refresh()

    # ---------------------------------------------------------
    # 组装视图
    # ---------------------------------------------------------

    lock_btn.on_click = lambda e: sess.lock("manual")

    main_view.controls.extend([
        ft.Row([
            ft.Text("明文只在你点「查看」后短暂显示；复制的内容会自动清除。",
                    size=12, color=ft.colors.ON_SURFACE_VARIANT),
            ft.Container(expand=True),
            lock_btn,
        ], vertical_alignment=ft.CrossAxisAlignment.CENTER),
        ft.Divider(),
        ft.Row([title_f, user_f, pwd_f, url_f]),
        ft.Row([note_f, ft.ElevatedButton("添加", on_click=add)]),
        ft.Divider(),
        list_col,
        clip_hint,
        retry_btn,
        status_text,
    ])

    # 会话与剪贴板守卫的监听者（页面缓存只 build 一次）
    sess.add_lock_listener(_on_lock)
    clipboard_guard.get_guard().add_listener(_on_guard_event)

    if sess.unlocked:
        lock_view.visible = False
        main_view.visible = True
        lock_btn.visible = True
        refresh()
    else:
        _show_lock(sess.lock_reason)

    body = ft.Column(
        [
            ft.Text("密码本", size=24, weight=ft.FontWeight.BOLD),
            lock_view,
            main_view,
        ],
        spacing=10,
        scroll=ft.ScrollMode.AUTO,
        expand=True,
        on_scroll=lambda e: sess.touch(),
    )

    # 点击 / 拖动也算活动，避免「鼠标停在密码本页不动」被判定闲置
    view = ft.GestureDetector(
        content=body, expand=True,
        on_tap_down=lambda e: sess.touch(),
        on_pan_start=lambda e: sess.touch(),
    )

    _PAGE_CTX[page] = {"sync": sync}
    return view
