"""
utils/export.py — 数据导出 / 备份辅助

  - export_csv()：把记账记录导出 CSV（其他模块可按需扩展）
  - backup_db()：整库 + 附件打包备份到指定 zip（调用 db.backup_to）
"""

import csv
import os

import db

# CSV 表头（顺序与输出一致；Excel 打开按 utf-8-sig 识别，中文不乱码）
LEDGER_CSV_HEADER = (
    "ID", "日期", "金额", "类型", "分类", "账户", "标签", "备注",
    "凭证", "创建时间", "更新时间",
)


def export_ledger_csv(dest_path, month=None):
    """导出记账记录为 CSV（行数 = 记录数 + 1 表头），返回 dest_path。

    month: 'YYYY-MM' 只导出该月；缺省导出全部记录。
    """
    rows = db.list_ledger(month=month)
    parent = os.path.dirname(os.path.abspath(dest_path))
    os.makedirs(parent, exist_ok=True)
    with open(dest_path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(LEDGER_CSV_HEADER)
        for r in rows:
            w.writerow([
                r["id"], r["date"], r["amount"], r["type"], r["category"] or "",
                r["account"] or "", r["tags"] or "", r["note"] or "",
                r["attachment"] or "", r["created_at"] or "", r["updated_at"] or "",
            ])
    return dest_path


def backup_db(dest_path=None):
    """整库 + 附件打包备份；dest_path 缺省时用数据目录默认名。返回 zip 路径。"""
    return db.backup_to(dest_path)
