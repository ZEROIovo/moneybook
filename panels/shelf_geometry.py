"""
panels/shelf_geometry.py — 悬浮文件中转小窗的几何计算（纯函数，不依赖 Qt / db / settings）

为什么单独一层：拖动吸附是宿主里唯一「一旦写错就要真机反复试」的部分，
把它压成无副作用的函数后，Linux 单测即可覆盖：
  - 松手时的边判定：窗口边距屏幕可用边 ≤ `EDGE_SNAP` 即吸附（取最近的一条边）；
  - 吸附后距边留 `EDGE_GAP`（给投影留空隙，与设计稿展开态「距边 8」一致）；
  - 任何情况下都夹回可用区，避免窗口跑到屏幕外找不回来；
  - 位置记忆恢复：多屏拔插 / 改分辨率后夹回最近的可见区。

坐标一律是 Qt 的逻辑像素、屏幕可用区（扣除任务栏）为 `(x, y, w, h)`，
右/下边界按 `x + w` / `y + h` 计算。

参照（未合并）m4/widget 的 `panels/geometry.py`：那里是 240×316 三卡小部件，
带折叠/展开与 WorkerW 挂载；本小窗固定 300×380、不折叠，因此只保留
「贴边 + 夹取 + 多屏夹回」这一段，不引入其折叠模型。
"""

from __future__ import annotations

# 小窗尺寸（沿用 filepanel.py 的 300×380，与设计稿 §5.2 确认卡尺寸一致）
PANEL_W = 300
PANEL_H = 380

EDGE_SNAP = 24          # 松手时距屏幕边 ≤ 24px 即吸附（沿用 EDGE_SNAP）
EDGE_GAP = 8            # 吸附后与屏幕边留 8px（投影空间）
DEFAULT_TOP = 80        # 首次出现：右上角，距顶 80px

EDGE_LEFT = "left"
EDGE_RIGHT = "right"
EDGE_TOP = "top"
EDGE_BOTTOM = "bottom"
EDGE_NONE = "none"
EDGE_SIDES = (EDGE_LEFT, EDGE_RIGHT, EDGE_TOP, EDGE_BOTTOM)


def normalize_edge(value) -> str:
    return value if value in EDGE_SIDES else EDGE_NONE


def is_valid_area(area) -> bool:
    try:
        _, _, w, h = area
        return int(w) > 0 and int(h) > 0
    except (TypeError, ValueError):
        return False


def clamp(x, y, w, h, area):
    """把窗口左上角夹进可用区；窗口比可用区还大时贴左上（宁可裁掉也不飞出屏幕）。"""
    if not is_valid_area(area):
        return int(x), int(y)
    ax, ay, aw, ah = (int(v) for v in area)
    max_x = ax + aw - int(w)
    max_y = ay + ah - int(h)
    cx = ax if max_x < ax else max(ax, min(int(x), max_x))
    cy = ay if max_y < ay else max(ay, min(int(y), max_y))
    return int(cx), int(cy)


def snap(x, y, w, h, area, threshold=EDGE_SNAP, gap=EDGE_GAP):
    """松手吸附：返回 (x, y, edge)。

    判定口径：四条边里距可用区边界最近、且 ≤ threshold 的那条；
    平局优先级 左 → 右 → 上 → 下（与视觉上「先贴竖边」一致）。
    未命中阈值时只做夹取，edge 为 none。
    """
    x, y, w, h = int(x), int(y), int(w), int(h)
    if not is_valid_area(area):
        return x, y, EDGE_NONE
    ax, ay, aw, ah = (int(v) for v in area)

    distances = (
        (EDGE_LEFT, x - ax),
        (EDGE_RIGHT, (ax + aw) - (x + w)),
        (EDGE_TOP, y - ay),
        (EDGE_BOTTOM, (ay + ah) - (y + h)),
    )
    edge = EDGE_NONE
    best = None
    for name, distance in distances:
        if distance <= int(threshold) and (best is None or distance < best[1]):
            best = (name, distance)
    if best is not None:
        edge = best[0]

    if edge == EDGE_LEFT:
        x = ax + int(gap)
    elif edge == EDGE_RIGHT:
        x = ax + aw - w - int(gap)
    elif edge == EDGE_TOP:
        y = ay + int(gap)
    elif edge == EDGE_BOTTOM:
        y = ay + ah - h - int(gap)

    nx, ny = clamp(x, y, w, h, area)
    return nx, ny, edge


def default_pos(w, h, area, gap=EDGE_GAP, top=DEFAULT_TOP):
    """首次出现的位置：右上角往下 80px；夹回可用区。"""
    if not is_valid_area(area):
        return 0, int(top)
    ax, ay, aw, ah = (int(v) for v in area)
    x = ax + aw - int(w) - int(gap)
    y = ay + int(top)
    return clamp(x, y, w, h, area)


def intersect_area(a, b) -> int:
    ax, ay, aw, ah = (int(v) for v in a)
    bx, by, bw, bh = (int(v) for v in b)
    left, top = max(ax, bx), max(ay, by)
    right, bottom = min(ax + aw, bx + bw), min(ay + ah, by + bh)
    if right <= left or bottom <= top:
        return 0
    return (right - left) * (bottom - top)


def best_area(x, y, w, h, areas):
    """挑与窗口交集面积最大的可用区；都不相交返回 None（多屏拔插后的回退）。"""
    best = None
    for area in areas or ():
        if not is_valid_area(area):
            continue
        overlap = intersect_area((x, y, w, h), area)
        if overlap <= 0:
            continue
        if best is None or overlap > best[1]:
            best = (area, overlap)
    return best[0] if best else None


def restore(saved, w, h, areas, gap=EDGE_GAP, top=DEFAULT_TOP):
    """位置记忆恢复：返回 (x, y)。

    - 没存过位置 / 存的不是两个整数 → 第一块屏右上角；
    - 存的坐标仍在某块屏上 → 夹进那块屏的可用区；
    - 完全不在任何屏上（拔掉显示器、分辨率变小）→ 回退到第一块屏右上角。
    """
    areas = [a for a in (areas or ()) if is_valid_area(a)]
    if not areas:
        return int(saved[0]) if saved else 0, int(saved[1]) if saved else int(top)
    try:
        x, y = int(saved[0]), int(saved[1])
    except (TypeError, IndexError, ValueError):
        return default_pos(w, h, areas[0], gap=gap, top=top)
    area = best_area(x, y, w, h, areas)
    if area is None:
        return default_pos(w, h, areas[0], gap=gap, top=top)
    return clamp(x, y, w, h, area)
