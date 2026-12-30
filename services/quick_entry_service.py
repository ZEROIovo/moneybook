"""
services/quick_entry_service.py — 快速记账的主程序侧业务（唯一写库方）

职责（ADR-013 §3.3 硬约束 3 / §9.1）：
  - 从 db 生成解析上下文（分类、账户、上次选择）下发给宿主；
  - 收到宿主的 `quick_entry_submit` 后**重新解析并校验**，再走
    `services.ledger.add_record()` 写库；
  - 成功/失败都返回可直接展示的文案，宿主只负责画状态；
  - 记住本次分类/账户，供下次缺失回落（设计 §3.5）。

宿主不 import 本模块；这里 import db 是安全的。
"""

from __future__ import annotations

import db
import settings
from services import ledger as ledger_service
from services import quick_entry


def build_context(limit_accounts=20) -> dict:
    """宿主解析预览 + 主程序权威解析共用的上下文。"""
    categories = {}
    for row in db.list_categories():
        categories.setdefault(row["type"], []).append(row["name"])
    return {
        "categories": categories,
        "accounts": db.list_accounts(limit=limit_accounts),
        "last_category": settings.quick_entry_last_category() or None,
        "last_account": settings.quick_entry_last_account() or None,
    }


def parse_text(text, category=None, account=None) -> dict:
    return quick_entry.parse(text, **build_context(),
                             category_override=category, account_override=account)


def submit(text, category=None, account=None) -> dict:
    """解析 + 落库。返回 {ok, ...}；不抛异常（文案直接给宿主 / toast）。

    category / account：输入条 chip 的手动选择，与宿主解析用同一套覆盖口径；
    主程序仍以这里的结果为准（宿主说了不算）。
    """
    context = build_context()
    parsed = quick_entry.parse(text, **context,
                               category_override=category,
                               account_override=account)
    if not parsed.get("ok"):
        return {"ok": False, "error": parsed.get("error", "没读懂这句话"),
                "parsed": parsed, "can_open_form": True}

    try:
        added = ledger_service.add_record(
            date_=parsed["date"],
            amount=parsed["amount"],
            type_=parsed["type"],
            category=parsed["category"],
            account=parsed["account"],
            note=parsed["note"],
        )
    except Exception as exc:
        return {"ok": False, "error": "没记上：%s" % exc, "parsed": parsed,
                "can_open_form": True}

    if parsed.get("category"):
        settings.set_quick_entry_last_category(parsed["category"])
    if parsed.get("account"):
        settings.set_quick_entry_last_account(parsed["account"])

    message = "已记%s %s · %s" % (
        parsed["type_text"], parsed["amount_text"], parsed["note"] or parsed["category"])
    return {"ok": True, "id": added["id"], "parsed": parsed,
            "message": message, "amount": parsed["amount"]}
