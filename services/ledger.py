"""
services/ledger.py — 记账 UI 的表单校验与写操作编排（M2 §7.5 / §9.6）

职责：
  - 金额 / 标签 / 账户 / 日期的用户可见校验（文案对应设计稿 §7.5、§9.6）；
  - add_record()：先落凭证图片，再写库；写库失败时删除刚复制的文件（补偿）；
  - delete_record() / export_csv()：转发数据层，页面不直接操作文件/数据库。

本模块不依赖 Flet，便于用 unittest 直接覆盖。
"""

from __future__ import annotations

import os
import re
import unicodedata

import db
from services import attachments
from utils import export

# 设计稿 §7.2：0 < x ≤ 9,999,999.99，≤2 位小数
AMOUNT_MAX = 9_999_999.99
# 设计稿 §7.2 / §9.6：单张凭证 ≤10 MB
RECEIPT_MAX_BYTES = 10 * 1024 * 1024
TAG_MAX_COUNT = 5
TAG_MAX_LEN = 10
ACCOUNT_MAX_LEN = 20

_DECIMAL_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)$")
_TAG_SPLIT_RE = re.compile(r"[,，、\s]+")


def _raise(message):
    raise db.ValidationError(message)


def _normalize_number_text(value) -> str:
    """全角转半角，去 ¥/千分位/空白（'1,200' → '1200'）。"""
    text = unicodedata.normalize("NFKC", str(value or "")).strip()
    for ch in ("¥", "￥", ",", " ", "\u00a0"):
        text = text.replace(ch, "")
    return text


def validate_amount(value) -> float:
    """金额校验，返回 float；错误文案可直接展示。"""
    text = _normalize_number_text(value)
    if not text:
        _raise("请输入金额")
    if not _DECIMAL_RE.match(text):
        _raise("金额只能是数字，例如 25.50")
    if "." in text and len(text.split(".", 1)[1]) > 2:
        _raise("金额最多两位小数")
    amount = float(text)
    if amount <= 0:
        _raise("金额需大于 0")
    if amount > AMOUNT_MAX:
        _raise("金额过大，请检查")
    return round(amount, 2)


def validate_date(value) -> str:
    try:
        return db.parse_date(value)
    except db.ValidationError:
        _raise("请选择日期")


def parse_tags(value) -> list[str]:
    """按 `, ， 、 空格` 拆分，去空去重保序。"""
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        raw = [str(v) for v in value]
    else:
        raw = _TAG_SPLIT_RE.split(str(value))
    out = []
    for tag in raw:
        tag = " ".join(tag.split())
        if tag and tag not in out:
            out.append(tag)
    return out


def validate_tags(value) -> list[str]:
    tags = parse_tags(value)
    if len(tags) > TAG_MAX_COUNT:
        _raise("最多添加 %d 个标签" % TAG_MAX_COUNT)
    for tag in tags:
        if len(tag) > TAG_MAX_LEN:
            _raise("单个标签不超过 %d 个字" % TAG_MAX_LEN)
    return tags


def validate_account(value) -> str | None:
    text = str(value or "").strip()
    if len(text) > ACCOUNT_MAX_LEN:
        _raise("账户名称不超过 %d 个字" % ACCOUNT_MAX_LEN)
    return text or None


def validate_receipt(src_path) -> str | None:
    """只校验用户选中的源图；返回绝对路径（未选返回 None）。"""
    if not src_path:
        return None
    ext = os.path.splitext(src_path)[1].lower()
    if ext not in attachments.ALLOWED_EXTS:
        _raise("仅支持 JPG / PNG / WebP / BMP 图片")
    if not os.path.isfile(src_path):
        _raise("无法读取该图片，请换一张")
    if os.path.getsize(src_path) > RECEIPT_MAX_BYTES:
        _raise("图片不能超过 %d MB" % (RECEIPT_MAX_BYTES // (1024 * 1024)))
    return src_path


def validate_category(category, type_) -> str | None:
    name = db._normalize_category(category)
    if not name:
        _raise("请选择分类")
    return name


def add_record(date_, amount, type_, category=None, account=None,
               tags=None, note=None, receipt_src=None) -> dict:
    """校验 → 复制凭证 → 写入 ledger；写库失败删除刚复制的图片。"""
    amount = validate_amount(amount)
    date_ = validate_date(date_)
    category = validate_category(category, type_)
    account = validate_account(account)
    tags = validate_tags(tags)

    rel = None
    try:
        receipt_src = validate_receipt(receipt_src)
        if receipt_src:
            rel = attachments.save(receipt_src)
        rid = db.add_ledger(
            date_=date_, amount=amount, type_=type_, category=category,
            account=account, tags=tags, note=note, attachment=rel)
    except Exception:
        if rel:
            attachments.delete(rel)
        raise
    return {"id": rid, "attachment": rel, "amount": amount}


def delete_record(id_, delete_file=False):
    """删除记录；delete_file=True 时一并删除凭证图片。"""
    return db.delete_ledger(id_, delete_file=delete_file)


def export_csv(dest_path, month=None):
    return export.export_ledger_csv(dest_path, month=month)
