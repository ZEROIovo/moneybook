"""panels/model.py — 小部件三卡的视图模型（payload → 展示文本，纯函数，无 Qt）。

数据由主程序下发（宿主零 DB 依赖），这里只做「口径 → 文案」的换算：
  - 今日支出：`¥62.50` + 笔数（副行只留笔数，本周日均等节奏条稳定后再加，Q-6）
  - 待办：最多 3 条未完成项，超出显示 `＋N 项`；空态 `暂无待办`；可脱敏
  - 低库存：最多 3 项「名称 + 余量 chip」；空态 `库存充足`

把文案层单独拆出来，是为了让「脱敏 / 空态 / 溢出 / 刷新失败」四类状态能在
Linux 单测里逐条断言，不必等 Windows 真机看渲染。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence

MAX_ROWS = 3
MASK_TEXT = "•••••••"

CARD_TODAY = "today"
CARD_TODO = "todo"
CARD_STOCK = "stock"
CARD_KEYS = (CARD_TODAY, CARD_TODO, CARD_STOCK)


@dataclass(frozen=True)
class Row:
    text: str
    meta: str = ""              # 右对齐：日期 / 余量 chip
    chip: bool = False          # True 时按 chip 画（danger on danger_tint）


@dataclass(frozen=True)
class Card:
    key: str
    title: str
    badge: str = ""             # 标题右侧小字
    value: Optional[str] = None  # 大数字（仅今日支出）
    sub: Optional[str] = None    # 大数字下方副行
    rows: Sequence[Row] = field(default_factory=tuple)
    more: str = ""              # `＋2 项`
    empty: str = ""             # 空态文案（替代 rows）
    alert: bool = False         # 刷新失败：标题前置危险圆点


@dataclass(frozen=True)
class Cards:
    today: Card
    todo: Card
    stock: Card
    stale: bool = False
    updated: str = ""

    def ordered(self) -> List[Card]:
        return [self.today, self.todo, self.stock]


def format_amount(amount) -> str:
    """金额：两位小数 + 千分位（¥1,234.50）；非法值按 0。"""
    try:
        value = float(amount or 0)
    except (TypeError, ValueError):
        value = 0.0
    if value < 0:
        value = 0.0
    return "¥{0:,.2f}".format(value)


def format_chip(qty, unit: str = "") -> str:
    """余量 chip：`余 1 包` / `余 2`（数量为整数时不带小数点）。"""
    try:
        number = float(qty)
    except (TypeError, ValueError):
        number = 0.0
    text = ("%d" % number) if number == int(number) else ("%g" % number)
    unit = (unit or "").strip()
    return "余 %s %s" % (text, unit) if unit else "余 %s" % text


def _today_card(payload: Dict, stale: bool, updated: str) -> Card:
    today = payload.get("today") or {}
    count = int(today.get("count") or 0)
    sub = "今天"
    if stale:
        sub = "显示 %s 的数据，稍后自动重试" % (updated or "上次")
    return Card(
        key=CARD_TODAY,
        title="今日支出",
        badge="%d 笔" % count if count else "—",
        value=format_amount(today.get("amount")),
        sub=sub,
        alert=stale,
    )


def _todo_card(payload: Dict, mask: bool, stale: bool) -> Card:
    todos = payload.get("todos") or {}
    done = int(todos.get("done") or 0)
    total = int(todos.get("total") or 0)
    items = list(todos.get("items") or [])[: MAX_ROWS + 1]
    rows = []
    for item in items[:MAX_ROWS]:
        text = str(item.get("text") or "")
        rows.append(Row(text=MASK_TEXT if mask else text,
                        meta=str(item.get("due") or "")))
    hidden = max(0, (total - done) - len(rows))
    more = "＋%d 项" % hidden if hidden else ""
    if not rows:
        return Card(key=CARD_TODO, title="待办", badge="0/0" if not total else "%d/%d" % (done, total),
                    empty="暂无待办", alert=stale)
    return Card(key=CARD_TODO, title="待办", badge="%d/%d" % (done, total),
                rows=tuple(rows), more=more, alert=stale)


def _stock_card(payload: Dict, stale: bool) -> Card:
    stock = payload.get("stock") or {}
    items = list(stock.get("items") or [])[:MAX_ROWS]
    count = int(stock.get("count") or 0)
    rows = tuple(
        Row(text=str(item.get("name") or "未命名"),
            meta=format_chip(item.get("qty", 0), item.get("unit") or ""),
            chip=True)
        for item in items
    )
    return Card(key=CARD_STOCK, title="低库存",
                badge="%d 项" % count if count else "0 项",
                rows=rows, empty="" if rows else "库存充足", alert=stale)


def build(payload: Optional[Dict], mask_todo: bool = False) -> Cards:
    """主入口：payload → 三卡。payload 为空时给全空态（宿主刚拉起、主程序还没推数据）。"""
    payload = payload or {}
    stale = bool(payload.get("stale"))
    updated = str(payload.get("updated_at") or "")
    return Cards(
        today=_today_card(payload, stale, updated),
        todo=_todo_card(payload, mask_todo, stale),
        stock=_stock_card(payload, stale),
        stale=stale,
        updated=updated,
    )


def empty() -> Cards:
    return build(None)


def card_at(cards: Cards, offset_y: int) -> str:
    """按展开态窗口内的 y 坐标判断点在哪张卡上（点击跳转用）。

    卡片从 0 开始依次 84 / 116 / 100 高、间隔 8；越界归到最近的一张，
    保证点在圆角或间隙上也能跳转，不出现「点了没反应」。
    """
    from . import geometry as geo

    y = max(0, int(offset_y))
    top = 0
    for key, height in zip(CARD_KEYS, geo.CARD_HEIGHTS):
        bottom = top + height
        if y < bottom:
            return key
        top = bottom + geo.CARD_GAP
    return CARD_KEYS[-1]
