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
        # 外壳 / 仪表盘 / 图表（M2）
        "shell.version": "v0.3",
        "shell.quick_add": "＋ 记一笔",
        "shell.panel_toggle": "悬浮文件中转小窗",
        "shell.local_only": "数据仅保存在本机",
        "dashboard.balance": "本月生活费余额",
        "dashboard.budget": "本月预算",
        "dashboard.inventory": "库存预警",
        "dashboard.inventory_ok": "库存充足",
        "dashboard.rhythm.label": "今天还能花",
        "dashboard.rhythm.zero_label": "今天额度",
        "dashboard.rhythm.over_label": "本月已超支",
        "dashboard.rhythm.formula": "按{basis} · 剩余 {remaining} ÷ {days} 天",
        "dashboard.rhythm.over_formula": "按{basis} · 本月已超支",
        "dashboard.rhythm.basis.budget": "预算",
        "dashboard.rhythm.basis.balance": "余额",
        "dashboard.rhythm.future": "含未来日期记录",
        "dashboard.rhythm.guide": "记一笔收入或设置预算",
        "dashboard.rhythm.used_up": "本月额度已用完",
        "dashboard.rhythm.over_hint": "今日额度按 ¥0.00 计",
        "chart.title": "本月支出构成",
        "chart.total": "共 {amount}",
        "chart.pie": "饼图",
        "chart.bar": "横向条形",
        "chart.other": "其他（{n} 类）",
        "chart.legend.tip": "{category} {amount} · {pct}% · {count} 笔",
        "chart.empty": "本月还没有支出",
        "chart.empty_hint": "记一笔后这里显示分类占比",
        "chart.readonly_hint": "完整视图与筛选在「记账」页",
        "chart.month_expense": "本月支出",
        "chart.center.pct": "占比 {pct}",
        "chart.other.short": "其他",
        "chart.palette": "自定义配色",
        "chart.palette.title": "自定义图表配色",
        "chart.palette.slot": "分类色 {n}",
        "chart.palette.other": "其他（汇总）",
        "chart.palette.hint": "输入 #RRGGBB；分类色按当月金额排名依次使用。保存后记账页和仪表盘同步，重启保留。",
        "chart.palette.invalid": "颜色格式应为 #RRGGBB",
        "chart.palette.saved": "配色已保存",
        "chart.palette.reset": "恢复默认",
        "chart.palette.reset_done": "已恢复皮肤默认配色",
        "chart.palette.close": "关闭",
        "ledger.balance": "本月结余",
        "ledger.budget.inline": "预算 {pct}% 还剩 {amount}",
        "ledger.budget.not_set": "未设置本月预算",
        "ledger.budget.set": "设置",
        "ledger.budget.spent": "{spent} / {budget}",
        "ledger.budget.near": "预算快用完了，还剩 {amount}",
        "ledger.budget.used_up": "预算已用完",
        "ledger.budget.over": "已超支 {amount}（超 {pct}%）",
        "category.rename.hint": "改名只影响以后的新记录；已有 {n} 条记录仍显示「{old}」",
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
        "shell.version": "v0.3",
        "shell.quick_add": "+ Add",
        "shell.panel_toggle": "Floating file panel",
        "shell.local_only": "All data stays on this device",
        "dashboard.balance": "Monthly balance",
        "dashboard.budget": "Monthly budget",
        "dashboard.inventory": "Low stock",
        "dashboard.inventory_ok": "Stock is sufficient",
        "dashboard.rhythm.label": "Spend today",
        "dashboard.rhythm.zero_label": "Today's allowance",
        "dashboard.rhythm.over_label": "Over budget",
        "dashboard.rhythm.formula": "{basis} · {remaining} left ÷ {days} days",
        "dashboard.rhythm.over_formula": "{basis} · over budget this month",
        "dashboard.rhythm.basis.budget": "By budget",
        "dashboard.rhythm.basis.balance": "By balance",
        "dashboard.rhythm.future": "includes future-dated records",
        "dashboard.rhythm.guide": "Add income or set a budget",
        "dashboard.rhythm.used_up": "Monthly allowance used up",
        "dashboard.rhythm.over_hint": "Today's allowance is ¥0.00",
        "chart.title": "Spending breakdown",
        "chart.total": "Total {amount}",
        "chart.pie": "Pie",
        "chart.bar": "Bars",
        "chart.other": "Other ({n})",
        "chart.legend.tip": "{category} {amount} · {pct}% · {count} items",
        "chart.empty": "No spending this month",
        "chart.empty_hint": "Add an expense to see the breakdown",
        "chart.readonly_hint": "Full view and filters are on Ledger",
        "chart.month_expense": "Spent",
        "chart.center.pct": "{pct} of spending",
        "chart.other.short": "Other",
        "chart.palette": "Custom colors",
        "chart.palette.title": "Chart colors",
        "chart.palette.slot": "Color {n}",
        "chart.palette.other": "Other (grouped)",
        "chart.palette.hint": "Enter #RRGGBB. Category colors apply by amount rank. Saved colors are shared by Ledger and Overview and persist after restart.",
        "chart.palette.invalid": "Color must be #RRGGBB",
        "chart.palette.saved": "Chart colors saved",
        "chart.palette.reset": "Reset",
        "chart.palette.reset_done": "Reset to skin defaults",
        "chart.palette.close": "Close",
        "ledger.balance": "Balance",
        "ledger.budget.inline": "Budget {pct}% · {amount} left",
        "ledger.budget.not_set": "No budget for this month",
        "ledger.budget.set": "Set",
        "ledger.budget.spent": "{spent} / {budget}",
        "ledger.budget.near": "Budget almost used, {amount} left",
        "ledger.budget.used_up": "Budget used up",
        "ledger.budget.over": "Over budget by {amount} ({pct}%)",
        "category.rename.hint": "Renaming only affects new records; {n} existing records still show \"{old}\"",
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
