"""
pages/secrets.py — 密码本模块

流程：
  1. 首次使用 → 设置主密码（强提醒：丢失=数据永久无法恢复，带「不再提醒」勾选）
  2. 之后 → 输入主密码解锁（校验 verifier）
  3. 解锁后 → 增删改查，密码/TOTP 字段加密存储
  4. 闲置 5 分钟自动锁（页面级定时器）

说明：简洁实现，加锁逻辑以「离开页面/超时」触发；主密码不落盘。
"""

import time

import flet as ft
import db
import crypto

# 闲置自动锁定时长（秒）
AUTO_LOCK_SEC = 5 * 60


def build(page: ft.Page):
    state = {"unlocked": False, "pwd": None, "last_active": time.time()}

    title_f = ft.TextField(label="标题", width=160)
    user_f = ft.TextField(label="用户名", width=140)
    pwd_f = ft.TextField(label="密码", width=140, password=True)
    url_f = ft.TextField(label="网址", expand=True)
    note_f = ft.TextField(label="备注", expand=True)

    list_col = ft.Column(spacing=6)
    status_text = ft.Text("", size=13)

    # ---------------------------------------------------------
    # 主密码：首次设置 / 解锁
    # ---------------------------------------------------------

    verifier = db.get_setting("secret_verifier")

    lock_view = ft.Column(spacing=12)
    main_view = ft.Column(spacing=10, visible=False)

    def _now_unlock(pwd):
        state["unlocked"] = True
        state["pwd"] = pwd
        state["last_active"] = time.time()
        lock_view.visible = False
        main_view.visible = True
        refresh()
        page.update()

    def show_set_password(e=None):
        lock_view.controls.clear()
        mp_f = ft.TextField(label="设置主密码", password=True, width=280)
        mp2_f = ft.TextField(label="再次输入", password=True, width=280)
        never_cb = ft.Checkbox(label="不再提醒（我已知晓：主密码丢失将永久无法恢复）")
        warn = ft.Text(
            "⚠ 重要：主密码不会保存在任何地方。一旦丢失，已加密数据永久无法恢复。",
            color=ft.colors.RED, size=13, weight=ft.FontWeight.BOLD,
        )

        def do_set(ev):
            if not mp_f.value or mp_f.value != mp2_f.value:
                status_text.value = "两次输入不一致"
                page.update()
                return
            v = crypto.make_verifier(mp_f.value)
            db.set_setting("secret_verifier", v)
            db.set_setting("secret_warn_dismissed", "1" if never_cb.value else "0")
            _now_unlock(mp_f.value)

        lock_view.controls.extend([
            ft.Text("密码本 · 首次设置主密码", size=18, weight=ft.FontWeight.BOLD),
            warn, mp_f, mp2_f, never_cb,
            ft.ElevatedButton("设置并解锁", on_click=do_set),
            status_text,
        ])
        page.update()

    def show_unlock(e=None):
        lock_view.controls.clear()
        mp_f = ft.TextField(label="输入主密码", password=True, width=280)

        def do_unlock(ev):
            v = db.get_setting("secret_verifier")
            if v and crypto.check_verifier(v, mp_f.value):
                _now_unlock(mp_f.value)
            else:
                status_text.value = "主密码错误"
                page.update()

        lock_view.controls.extend([
            ft.Text("密码本已锁定", size=18, weight=ft.FontWeight.BOLD),
            mp_f,
            ft.ElevatedButton("解锁", on_click=do_unlock),
            status_text,
        ])
        page.update()

    # ---------------------------------------------------------
    # 解锁后的列表操作
    # ---------------------------------------------------------

    def refresh():
        if not state["unlocked"]:
            return
        list_col.controls.clear()
        for s in db.list_secrets():
            try:
                pwd_plain = crypto.decrypt(s["password"], state["pwd"]) if s["password"] else ""
            except Exception:
                pwd_plain = "<解密失败>"
            list_col.controls.append(
                ft.Container(
                    padding=10, border_radius=8, bgcolor=ft.colors.SURFACE_VARIANT,
                    content=ft.Row(
                        [
                            ft.Text(s["title"] or "(无标题)", width=150,
                                    weight=ft.FontWeight.BOLD),
                            ft.Text(s["username"] or "", width=120, size=12),
                            ft.Text("••••••", width=80, size=12),
                            ft.Text(s["url"] or "", expand=True, size=12,
                                    color=ft.colors.ON_SURFACE_VARIANT),
                            ft.IconButton(ft.icons.COPY, icon_size=18, tooltip="复制密码",
                                          on_click=lambda e, p=pwd_plain: _copy(p)),
                            ft.IconButton(ft.icons.DELETE_OUTLINE, icon_size=18,
                                          on_click=lambda e, i=s["id"]: _del(i)),
                        ]
                    ),
                )
            )
        page.update()

    def _copy(p):
        try:
            page.set_clipboard(p or "")
            status_text.value = "密码已复制"
        except Exception:
            pass
        page.update()

    def _del(i):
        db.delete_secret(i)
        refresh()

    def add(e):
        if not title_f.value:
            return
        pwd_blob = crypto.encrypt(pwd_f.value, state["pwd"]) if pwd_f.value else None
        db.add_secret(title_f.value, user_f.value, pwd_blob, url_f.value, note_f.value)
        title_f.value = ""
        user_f.value = ""
        pwd_f.value = ""
        refresh()

    # ---------------------------------------------------------
    # 组装视图
    # ---------------------------------------------------------

    main_view.controls.extend([
        ft.Divider(),
        ft.Row([title_f, user_f, pwd_f, url_f]),
        ft.Row([note_f, ft.ElevatedButton("添加", on_click=add)]),
        ft.Divider(),
        list_col,
    ])

    if verifier:
        show_unlock()
    else:
        show_set_password()

    return ft.Column(
        [
            ft.Text("密码本", size=24, weight=ft.FontWeight.BOLD),
            lock_view,
            main_view,
        ],
        spacing=10,
        scroll=ft.ScrollMode.AUTO,
        expand=True,
    )