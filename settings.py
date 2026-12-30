"""
settings.py — MoneyBook 设置管理

设置在 db.py 的 setting 表里以 KV 形式存储。
本模块负责：默认值、类型转换、便捷读写。

设置项：
  theme            主题：light / dark / system
  language         语言：zh / en
  panel_enabled    悬浮小窗开关：0 / 1
  panel_x, panel_y 小窗位置（像素，-1 表示未设置过）
  autostart        开机自启：0 / 1
  totp_enabled     密码本 TOTP 开关（预留）
  last_unlock      上次解锁时间戳
  ui_skin          M2 皮肤：cutout / solid / paper（默认 cutout）
  ui_breakdown_chart  分类占比图：pie / bar（默认 pie，两页共用）
  ui_chart_palette 用户自定义图表配色（JSON：7 个分类色 + 其他；空 = 跟随皮肤）
  quick_entry_enabled 全局热键快速记账开关：0 / 1（默认 0）
  quick_hotkey     快速记账热键（默认 Ctrl+Alt+M）
  quick_entry_last_category / quick_entry_last_account 上次提交的分类/账户
  rhythm_enabled   仪表盘生活费节奏条开关（默认 1，需求 v1.3 §12.3）
  rhythm_basis     节奏条「本月剩余」口径：auto / budget / balance（默认 auto）
  rhythm_show_formula  是否显示「剩余 ÷ 天数」小字（默认 1）
  secret_*         M3 密码本一次性查看（需求 v1.3 §12.5 / ADR-013 D-4）
  archive_*        拖入归档的体积上限、模式与撤销保留期（需求 v1.3 §12.4）
"""

import json
import logging
import re

from db import RHYTHM_BASES, get_setting, set_setting

logger = logging.getLogger("moneybook.settings")

# 默认值表
DEFAULTS = {
    "theme": "system",
    "language": "zh",
    "panel_enabled": "0",
    "panel_x": "-1",
    "panel_y": "-1",
    "autostart": "0",
    "pin_window": "1",
    "ui_skin": "cutout",
    "ui_breakdown_chart": "pie",
    "ui_chart_palette": "",
    "quick_entry_enabled": "0",
    "quick_hotkey": "Ctrl+Alt+M",
    "quick_entry_last_category": "",
    "quick_entry_last_account": "",
    "rhythm_enabled": "1",
    "rhythm_basis": "auto",
    "rhythm_show_formula": "1",
    # —— M3 密码本一次性查看（需求 v1.3 §12.5）——
    "secret_mask_default": "1",          # 只读：默认必须遮罩
    "secret_reveal_sec": "10",           # 5 / 10 / 30
    "secret_clip_clear_sec": "30",       # 0 / 15 / 30 / 60 / 120；0 = 关闭自动清除
    "secret_clip_clear_only_if_same": "1",
    "secret_clip_warn_history": "1",     # 首次复制提示 Win+V 风险
    "secret_clip_clear_on_unknown": "0", # 1 = 读不到也盲清（需求 P-2 旧语义）
    "secret_auto_lock_sec": "300",       # 30–3600
    "secret_clip_guard": "",             # 仅 {token, expires_at}
    # —— 拖入归档（需求 v1.3 §12.4）：数据层已读取，设置页 UI 另行排期 ——
    "archive_enabled": "0",              # 总开关；默认关
    "archive_ask_before": "1",           # 每次拖入先确认
    "archive_mode": "copy",              # copy / move
    "archive_max_file_mb": "200",        # 单文件上限
    "archive_max_batch_mb": "1024",      # 单次上限
    "archive_undo_days": "30",           # 撤销记录保留天数
    "archive_undo_limit": "50",          # 撤销记录条数上限
    "archive_duplicate_check": "1",      # 相同 SHA-256 提示「已归档过」
}


# ---------------------------------------------------------------
# 基础读写
# ---------------------------------------------------------------

def get(key, default=None):
    """读取设置；库中不存在时返回 DEFAULTS 里的默认值。"""
    if default is None:
        default = DEFAULTS.get(key)
    val = get_setting(key, default)
    return val if val is not None else default


def set_(key, value):
    """写入设置（值统一转字符串存库）。"""
    set_setting(key, str(value))


# ---------------------------------------------------------------
# 类型化便捷接口
# ---------------------------------------------------------------

def get_bool(key, default=False):
    val = get(key)
    if val is None:
        return default
    return str(val).lower() in ("1", "true", "yes", "on")


def set_bool(key, value: bool):
    set_(key, "1" if value else "0")


def get_int(key, default=0):
    try:
        return int(get(key, default))
    except (TypeError, ValueError):
        return default


def set_int(key, value: int):
    set_(key, str(int(value)))


# ---------------------------------------------------------------
# 常用项快捷方法
# ---------------------------------------------------------------

def theme():
    return get("theme", "system")


def set_theme(v):
    set_("theme", v)


def language():
    return get("language", "zh")


def set_language(v):
    set_("language", v)


def panel_enabled():
    return get_bool("panel_enabled", False)


def set_panel_enabled(v: bool):
    set_bool("panel_enabled", v)


def autostart():
    return get_bool("autostart", False)


def set_autostart(v: bool):
    set_bool("autostart", v)


def panel_pos():
    """返回 (x, y)，未设置过返回 None。"""
    x = get_int("panel_x", -1)
    y = get_int("panel_y", -1)
    if x < 0 or y < 0:
        return None
    return x, y


def set_panel_pos(x, y):
    set_int("panel_x", x)
    set_int("panel_y", y)


# ---------------------------------------------------------------
# M2 UI：皮肤与图表偏好（不建表，沿用 setting KV）
# ---------------------------------------------------------------

SKINS = ("cutout", "solid", "paper")
CHART_MODES = ("pie", "bar")


def ui_skin():
    """当前皮肤名；未知值由 ui.skin.current() 回退，这里只读原始值。"""
    return get("ui_skin", "cutout")


def set_ui_skin(key):
    set_("ui_skin", key)


def breakdown_chart():
    """分类占比图偏好：pie / bar；非法值回退 pie。"""
    value = get("ui_breakdown_chart", "pie")
    return value if value in CHART_MODES else "pie"


def set_breakdown_chart(mode):
    set_("ui_breakdown_chart", "pie" if mode not in CHART_MODES else mode)


# ---------------------------------------------------------------
# v1.3 §12.3：仪表盘生活费节奏条（设置项，不建表）
# ---------------------------------------------------------------

def rhythm_enabled() -> bool:
    return get_bool("rhythm_enabled", True)


def set_rhythm_enabled(value: bool):
    set_bool("rhythm_enabled", value)


def rhythm_basis() -> str:
    """「本月剩余」口径：auto / budget / balance；非法值回退 auto。"""
    value = get("rhythm_basis", "auto")
    return value if value in RHYTHM_BASES else "auto"


def set_rhythm_basis(value):
    set_("rhythm_basis", value if value in RHYTHM_BASES else "auto")


def rhythm_show_formula() -> bool:
    return get_bool("rhythm_show_formula", True)


def set_rhythm_show_formula(value: bool):
    set_bool("rhythm_show_formula", value)


# ---------------------------------------------------------------
# M2 UI：自定义图表配色（7 个分类色 + 「其他」）
# ---------------------------------------------------------------

CHART_SLOT_COUNT = 7
_COLOR_RE = re.compile(r"^#[0-9A-F]{6}$")


def normalize_color(value):
    """把用户输入规范成 #RRGGBB；非法返回 None。"""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text.startswith("#"):
        text = "#" + text
    text = text.upper()
    return text if _COLOR_RE.match(text) else None


def chart_palette():
    """读取自定义配色；未设置或损坏时返回 None（由皮肤默认色兜底）。"""
    raw = get("ui_chart_palette", "")
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        logger.warning("自定义配色不是合法 JSON，回退皮肤默认色")
        return None
    if not isinstance(data, dict):
        logger.warning("自定义配色结构异常，回退皮肤默认色")
        return None
    raw_colors = data.get("colors")
    if not isinstance(raw_colors, list) or len(raw_colors) != CHART_SLOT_COUNT:
        logger.warning("自定义配色缺少 7 个分类色，回退皮肤默认色")
        return None
    colors = [normalize_color(c) for c in raw_colors]
    other = normalize_color(data.get("other"))
    if any(c is None for c in colors) or other is None:
        logger.warning("自定义配色含非法色值，回退皮肤默认色")
        return None
    return {"colors": colors, "other": other}


def set_chart_palette(colors, other):
    """保存 8 个色值；格式不合法抛 ValueError（消息可直接展示）。"""
    if not isinstance(colors, (list, tuple)) or len(colors) != CHART_SLOT_COUNT:
        raise ValueError("需要 %d 个分类颜色" % CHART_SLOT_COUNT)
    normalized = [normalize_color(c) for c in colors]
    normalized_other = normalize_color(other)
    if any(c is None for c in normalized) or normalized_other is None:
        raise ValueError("颜色格式应为 #RRGGBB")
    set_("ui_chart_palette", json.dumps(
        {"colors": normalized, "other": normalized_other}, ensure_ascii=False))


def reset_chart_palette():
    """清除自定义配色，恢复当前皮肤默认色。"""
    set_("ui_chart_palette", "")


# ---------------------------------------------------------------
# M3：全局热键快速记账（设置键，不建表；ADR-013 §6.1）
# ---------------------------------------------------------------

def quick_entry_enabled():
    return get_bool("quick_entry_enabled", False)


def set_quick_entry_enabled(v: bool):
    set_bool("quick_entry_enabled", v)


def quick_hotkey():
    return get("quick_hotkey", "Ctrl+Alt+M")


def set_quick_hotkey(value):
    set_("quick_hotkey", value)


def quick_entry_last_category():
    return get("quick_entry_last_category", "")


def set_quick_entry_last_category(value):
    set_("quick_entry_last_category", str(value or ""))


def quick_entry_last_account():
    return get("quick_entry_last_account", "")


def set_quick_entry_last_account(value):
    set_("quick_entry_last_account", str(value or ""))


# ---------------------------------------------------------------
# M3 密码本一次性查看（需求 v1.3 §12.5 / ADR-013 D-4）
# ---------------------------------------------------------------

SECRET_REVEAL_OPTIONS = (5, 10, 30)
SECRET_CLIP_CLEAR_OPTIONS = (0, 15, 30, 60, 120)
SECRET_AUTO_LOCK_MIN = 30
SECRET_AUTO_LOCK_MAX = 3600
DEFAULT_AUTO_LOCK_SEC = 300


def secret_mask_default():
    """列表/详情默认遮罩：固定开启，不提供关闭（需求 12.5 默认值）。"""
    return True


def secret_reveal_sec():
    """查看明文时长；非法值回退 10 秒。"""
    value = get_int("secret_reveal_sec", 10)
    return value if value in SECRET_REVEAL_OPTIONS else 10


def secret_clip_clear_sec():
    """复制后自动清空剪贴板的秒数；0 = 关闭；非法值回退 30。"""
    value = get_int("secret_clip_clear_sec", 30)
    return value if value in SECRET_CLIP_CLEAR_OPTIONS else 30


def secret_auto_lock_sec():
    """闲置自动锁阈值，夹到 30–3600 秒；非法值回退 300。"""
    try:
        value = int(get("secret_auto_lock_sec", DEFAULT_AUTO_LOCK_SEC))
    except (TypeError, ValueError):
        return DEFAULT_AUTO_LOCK_SEC
    return max(SECRET_AUTO_LOCK_MIN, min(SECRET_AUTO_LOCK_MAX, value))


def set_secret_reveal_sec(value):
    """写入查看时长；不在 5/10/30 内回退 10。"""
    value = int(value)
    set_int("secret_reveal_sec", value if value in SECRET_REVEAL_OPTIONS else 10)


def set_secret_clip_clear_sec(value):
    """写入剪贴板清空时长；不在 0/15/30/60/120 内回退 30。"""
    value = int(value)
    set_int("secret_clip_clear_sec",
            value if value in SECRET_CLIP_CLEAR_OPTIONS else 30)


def set_secret_auto_lock_sec(value):
    """写入自动锁阈值，夹到 30–3600 秒。"""
    set_int("secret_auto_lock_sec",
            max(SECRET_AUTO_LOCK_MIN, min(SECRET_AUTO_LOCK_MAX, int(value))))


# ---------------------------------------------------------------
# 拖入归档（需求 v1.3 §12.4 / ADR-013 §2.3）
# 本轮只提供数据层读取，设置页控件另行排期。
# ---------------------------------------------------------------

ARCHIVE_MODES = ("copy", "move")


def archive_enabled() -> bool:
    return get_bool("archive_enabled", False)


def set_archive_enabled(value: bool):
    set_bool("archive_enabled", value)


def archive_ask_before() -> bool:
    return get_bool("archive_ask_before", True)


def set_archive_ask_before(value: bool):
    set_bool("archive_ask_before", value)


def archive_mode() -> str:
    """归档模式：copy / move；非法值回退 copy（源文件保留更安全）。"""
    value = get("archive_mode", "copy")
    return value if value in ARCHIVE_MODES else "copy"


def set_archive_mode(value):
    set_("archive_mode", value if value in ARCHIVE_MODES else "copy")


def archive_max_file_mb() -> int:
    """单文件上限（MB），夹到 1–2000；非法值回退 200。"""
    value = get_int("archive_max_file_mb", 200)
    return max(1, min(2000, value))


def set_archive_max_file_mb(value):
    set_int("archive_max_file_mb", max(1, min(2000, int(value))))


def archive_max_batch_mb() -> int:
    """单次上限（MB），夹到 1–4096 且不小于单文件上限；非法值回退 1024。"""
    value = get_int("archive_max_batch_mb", 1024)
    return max(archive_max_file_mb(), min(4096, value))


def set_archive_max_batch_mb(value):
    set_int("archive_max_batch_mb", max(1, min(4096, int(value))))


def archive_undo_days() -> int:
    """撤销记录保留天数，夹到 1–3650。"""
    value = get_int("archive_undo_days", 30)
    return max(1, min(3650, value))


def set_archive_undo_days(value):
    set_int("archive_undo_days", max(1, min(3650, int(value))))


def archive_undo_limit() -> int:
    """撤销记录条数上限，夹到 1–1000。"""
    value = get_int("archive_undo_limit", 50)
    return max(1, min(1000, value))


def set_archive_undo_limit(value):
    set_int("archive_undo_limit", max(1, min(1000, int(value))))


def archive_duplicate_check() -> bool:
    return get_bool("archive_duplicate_check", True)


def set_archive_duplicate_check(value: bool):
    set_bool("archive_duplicate_check", value)
