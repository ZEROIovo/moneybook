"""
utils/export.py — 数据导出 / 备份辅助

  - export_csv()：把记账记录导出 CSV（其他模块可按需扩展）
  - backup_db()：整库 + 附件打包备份到指定 zip（调用 db.backup_to）
"""

import csv

import db


def export_ledger_csv(dest_path):
    """导出全部记账记录为 CSV。返回 dest_path。"""
    rows = db.list_ledger()
    with open(dest_path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["id", "日期", "金额", "类型", "分类", "账户", "备注", "创建时间"])
        for r in rows:
            w.writerow([r["id"], r["date"], r["amount"], r["type"],
                        r["category"], r["account"], r["note"], r["created_at"]])
    return dest_path


def backup_db(dest_path=None):
    """整库 + 附件打包备份；dest_path 缺省时用数据目录默认名。返回 zip 路径。"""
    return db.backup_to(dest_path)