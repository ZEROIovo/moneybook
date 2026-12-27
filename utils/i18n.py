"""utils/i18n.py — 极简中英文本地化

用法：
    from utils import i18n
    i18n.set_lang(settings.get_language())   # 'zh' / 'en'
    i18n.t("nav.ledger")                     # -> "记账" / "Ledger"

说明：
- 语言键缺省回落到中文，再回落到键名本身，避免 KeyError。
- 文案表为扁平字典，后期要加语言只需补一张 dict。
- 目前主界面文案多数已在各 page 中硬编码中文；
  本模块为后续整体替换预留统一入口，不影响现有代码运行。
"""

from __future__ import annotations

_DEFAULT_LANG = "zh"
_lang = _DEFAULT_LANG

_TEXT = {
    "zh": {
        # 窗口与导航
        "app.title": "MoneyBook 记账本",
        "nav.dashboard": "总览",
        "nav.ledger": "记账",
        "nav.inventory": "库存",
        "nav.bookmarks": "收藏夹",
        "nav.secrets": "密码本",
        "nav.panel": "文件中转小窗",
        # 记账
        "ledger.title": "记账",
        "ledger.add": "添加",
        "ledger.type.expense": "支出",
        "ledger.type.income": "收入",
        "ledger.amount": "金额",
        "ledger.category": "分类",
        "ledger.date": "日期",
        "ledger.note": "备注",
        "ledger.income": "收入合计",
        "ledger.expense": "支出合计",
        # 库存
        "inventory.title": "库存",
        "inventory.name": "物品名称",
        "inventory.quantity": "数量",
        "inventory.location": "存放位置",
        "inventory.low_stock": "低库存",
        "inventory.low_warn": "库存不足预警",
        # 收藏夹
        "bookmark.title": "收藏夹",
        "bookmark.search": "搜索",
        "bookmark.open": "在浏览器打开",
        # 密码本
        "secret.title": "密码本",
        "secret.unlock": "解锁",
        "secret.lock": "锁定",
        "secret.copy": "复制密码",
        "secret.master_pw": "主密码",
        "secret.set_master_pw": "设置主密码",
        "secret.warn": "主密码丢失 = 数据永久无法恢复，请务必自行牢记。",
        "secret.warn_dismiss": "不再提醒",
        # 通用
        "common.add": "添加",
        "common.del": "删除",
        "common.save": "保存",
        "common.cancel": "取消",
        "common.confirm": "确认",
    },
    "en": {
        "app.title": "MoneyBook",
        "nav.dashboard": "Overview",
        "nav.ledger": "Ledger",
        "nav.inventory": "Inventory",
        "nav.bookmarks": "Bookmarks",
        "nav.secrets": "Passwords",
        "nav.panel": "File Drop Panel",
        "ledger.title": "Ledger",
        "ledger.add": "Add",
        "ledger.type.expense": "Expense",
        "ledger.type.income": "Income",
        "ledger.amount": "Amount",
        "ledger.category": "Category",
        "ledger.date": "Date",
        "ledger.note": "Note",
        "ledger.income": "Total income",
        "ledger.expense": "Total expense",
        "inventory.title": "Inventory",
        "inventory.name": "Item",
        "inventory.quantity": "Qty",
        "inventory.location": "Location",
        "inventory.low_stock": "Low stock",
        "inventory.low_warn": "Low stock warning",
        "bookmark.title": "Bookmarks",
        "bookmark.search": "Search",
        "bookmark.open": "Open in browser",
        "secret.title": "Passwords",
        "secret.unlock": "Unlock",
        "secret.lock": "Lock",
        "secret.copy": "Copy",
        "secret.master_pw": "Master password",
        "secret.set_master_pw": "Set master password",
        "secret.warn": "Lost master password = data is permanently unrecoverable. Remember it well.",
        "secret.warn_dismiss": "Don't remind me again",
        "common.add": "Add",
        "common.del": "Delete",
        "common.save": "Save",
        "common.cancel": "Cancel",
        "common.confirm": "Confirm",
    },
}


def set_lang(lang: str) -> str:
    """设置当前语言，返回实际生效的语言码。支持 'zh'/'zh-CN'/'en'/'en-US'。"""
    global _lang
    if not lang:
        return _lang
    code = str(lang).lower().replace("_", "-")
    if code.startswith("zh"):
        _lang = "zh"
    elif code.startswith("en"):
        _lang = "en"
    return _lang


def get_lang() -> str:
    return _lang


def t(key: str, default: str | None = None) -> str:
    """取文案。顺序：当前语言 -> 中文 -> default -> key 本身。"""
    table = _TEXT.get(_lang, {})
    if key in table:
        return table[key]
    zh = _TEXT.get(_DEFAULT_LANG, {})
    if key in zh:
        return zh[key]
    return default if default is not None else key


def available_langs() -> list[str]:
    return sorted(_TEXT.keys())
