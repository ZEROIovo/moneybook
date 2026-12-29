"""
services/quick_entry.py — 全局热键快速记账：自然语言解析 + 提交防抖

对应 ADR-013 §9.3 / 《v1.3 三项交互设计》§3：
  - 输入「午饭 15 现金」→ 支出 15 元、备注「午饭」、账户「现金」；
  - 只认**已存在**的分类 / 账户，未命中的词留在备注，不自动建账户（设计 §3.5）；
  - 分类缺失回落「上次分类」→「其他」；账户缺失回落「上次账户」；
  - 解析失败返回可直接展示的文案，不抛异常（宿主用来画失败态）；
  - 300ms 内重复提交只放行一次（D11）。

本模块**不 import db、不 import Qt**，宿主进程（零数据库依赖）与主程序
都可以直接使用；真正的写库由主程序 `services/quick_entry_service.py` 完成。
"""

from __future__ import annotations

import re
import time
import unicodedata
from datetime import date as _date

EXPENSE = "expense"
INCOME = "income"

TYPE_TEXT = {EXPENSE: "支出", INCOME: "收入"}
DEFAULT_CATEGORY = "其他"
# 常见账户词：首次使用（历史里还没有）也能识别；只是 ledger.account 的文本值，
# 不新建账户实体（设计 §3.5「不自动建账户」）。
DEFAULT_ACCOUNTS = ("现金", "支付宝", "微信支付", "微信", "银行卡", "信用卡", "校园卡", "饭卡")
AMOUNT_MAX = 9_999_999.99
SUBMIT_DEBOUNCE_MS = 300

# 金额：可选货币符号 + 可选正负号 + 数字 + 可选元/块单位。
# 先做 NFKC，因此全角数字/小数点已转半角；￥ 会被规范成 ¥。
_AMOUNT_RE = re.compile(r"([¥￥]?)\s*([+-]?)(\d+(?:\.\d+)?)\s*(?:元|块钱|块)?")
_CURRENCY_CHARS = "¥￥"
# 类型标记：出现在句首/句尾都认；先于金额解析，避免「收入」被当成备注
_TYPE_MARKERS = (
    (INCOME, ("记为收入", "收入", "入账", "进账", "收到")),
    (EXPENSE, ("记为支出", "支出", "花费")),
)
_SPACE_RE = re.compile(r"\s+")
# 备注里清理失控的标点（账户/分类/金额被摘掉后常留下顿号或逗号）
_NOTE_TRIM = " \t\r\n,，、;；:：-—_"
_NOTE_MAX = 200


def _clean(text) -> str:
    """NFKC（全角→半角）+ 去首尾空白 + 合并空白。"""
    return _SPACE_RE.sub(" ", unicodedata.normalize("NFKC", str(text or ""))).strip()


def _remove_first(text: str, needle: str) -> str:
    """摘掉第一个命中的词（账户/分类/类型标记），其余原样保留。"""
    if not needle:
        return text
    pos = text.find(needle)
    if pos < 0:
        return text
    return (text[:pos] + " " + text[pos + len(needle):]).strip()


def _pick_amount(matches):
    """优先取带 ¥ 的最后一个，否则取最后一个数字（中文习惯「午饭 15」）。

    返回 (match, sign, value_text) 或 (None, "", "")。
    """
    if not matches:
        return None, "", ""
    with_currency = [m for m in matches if m.group(1) in _CURRENCY_CHARS]
    match = (with_currency or matches)[-1]
    return match, match.group(2), match.group(3)


def _format_amount(amount: float, type_: str) -> str:
    """设计 §3.2：支出 `−¥15.00`，收入 `＋¥15.00`（用 U+2212 / U+FF0B）。"""
    sign = "＋" if type_ == INCOME else "−"
    return "%s¥%s" % (sign, format(amount, ",.2f"))


def _fail(raw: str, message: str) -> dict:
    return {
        "ok": False,
        "raw": raw,
        "error": message,
        "hint": "试试「午饭 15 现金」",
        "can_open_form": True,
    }


def parse(text, *, categories=None, accounts=None,
          last_category=None, last_account=None, today=None) -> dict:
    """把一行自然语言解析成记账字段。

    参数：
      categories: {type: [分类名...]}，来自主程序下发的上下文；缺省只用「其他」。
      accounts:   [账户名...]，来自历史记录；只做**精确命中**，不新建。
      last_category / last_account: 上次成功提交的分类/账户，用于缺失回落。
      today:      date 或 'YYYY-MM-DD'，默认当天。

    返回：
      成功 {ok: True, type, amount, amount_text, type_text, category, account,
            note, date, raw, display}
      失败 {ok: False, raw, error, hint, can_open_form}
    """
    raw = str(text or "")
    cleaned = _clean(raw)
    if not cleaned:
        return _fail(raw, "先输入一句话，例如「午饭 15 现金」")

    work = cleaned
    # 千分位：1,200 / 1，200 → 1200（否则会被拆成两个数字）
    work = re.sub(r"(?<=\d)[,，](?=\d)", "", work)
    # ---- 1. 类型：显式标记 > 金额正负号 > 默认支出 ----
    type_ = None
    for candidate, markers in _TYPE_MARKERS:
        for marker in markers:
            if marker in work:
                type_ = candidate
                work = _remove_first(work, marker)
                break
        if type_:
            break

    # ---- 2. 金额 ----
    matches = list(_AMOUNT_RE.finditer(work))
    match, sign, value_text = _pick_amount(matches)
    if match is None:
        return _fail(raw, "没找到金额，试试「午饭 15 现金」")
    if type_ is None:
        type_ = INCOME if sign == "+" else EXPENSE

    decimals = value_text.split(".", 1)[1] if "." in value_text else ""
    if len(decimals) > 2:
        return _fail(raw, "金额最多两位小数")
    try:
        amount = float(value_text)
    except ValueError:
        return _fail(raw, "金额只能是数字，例如 25.50")
    if amount <= 0:
        return _fail(raw, "金额需大于 0")
    if amount > AMOUNT_MAX:
        return _fail(raw, "金额过大，请检查")
    amount = round(amount, 2)

    # 从文本中摘掉金额（含符号/单位），保留其余词做备注
    work = (work[:match.start()] + " " + work[match.end():]).strip()

    # ---- 3. 账户：只认已知账户，长词优先；未命中留在备注 ----
    account = None
    account_pool = sorted({str(a) for a in (accounts or []) if str(a).strip()}
                          | set(DEFAULT_ACCOUNTS),
                          key=len, reverse=True)
    for name in account_pool:
        if name in work:
            account = name
            work = _remove_first(work, name)
            break
    if account is None:
        fallback = str(last_account or "").strip()
        if fallback:
            account = fallback

    # ---- 4. 分类：显式命中优先，否则上次分类 → 其他 ----
    pool_map = categories or {}
    type_pool = [str(c) for c in (pool_map.get(type_) or []) if str(c).strip()]
    category = None
    for name in sorted(type_pool, key=len, reverse=True):
        if name in work:
            category = name
            work = _remove_first(work, name)
            break
    if category is None:
        fallback = str(last_category or "").strip()
        if fallback and (not type_pool or fallback in type_pool):
            category = fallback
        elif DEFAULT_CATEGORY in type_pool or not type_pool:
            category = DEFAULT_CATEGORY
        else:
            category = type_pool[0]

    # ---- 5. 备注 = 原文去掉金额/账户/分类/类型标记 ----
    note = _SPACE_RE.sub(" ", work).strip(_NOTE_TRIM)
    if len(note) > _NOTE_MAX:
        note = note[:_NOTE_MAX]
    note = note or None

    if today is None:
        day = _date.today().isoformat()
    elif isinstance(today, _date):
        day = today.isoformat()
    else:
        day = str(today)

    amount_text = _format_amount(amount, type_)
    return {
        "ok": True,
        "raw": raw,
        "text": cleaned,
        "type": type_,
        "type_text": TYPE_TEXT[type_],
        "amount": amount,
        "amount_text": amount_text,
        "category": category,
        "account": account,
        "note": note,
        "date": day,
        "display": "%s %s · %s" % (TYPE_TEXT[type_], amount_text, note or category),
    }


class SubmitGate:
    """300ms 提交防抖（D11）：同一时间窗内只放行一次 Enter。"""

    def __init__(self, debounce_ms=SUBMIT_DEBOUNCE_MS, clock=None):
        self.debounce = max(0, int(debounce_ms)) / 1000.0
        self._clock = clock or time.monotonic
        self._last = None

    def allow(self) -> bool:
        now = self._clock()
        if self._last is not None and now - self._last < self.debounce:
            return False
        self._last = now
        return True

    def reset(self):
        self._last = None
