"""
tests/test_m3_archive.py — schema v5 归档相关三张表 + services/archive 验收用例
（stdlib unittest，无需 GUI）

覆盖：
  数据层（ADR-013 §2.3.2–§2.3.5）
    - bookmark_file：写入校验、关键字/标签筛选、改名、删除（可选删文件）、按 SHA 查重
    - inventory_attachment：物品必须存在、一物多附件、删物品级联删记录但磁盘文件与归档日志保留
    - archive_log：kind / mode / batch_id 校验、默认只列未撤销、target_exists 标记、
      单条与整批撤销幂等、按保留期清理（只删日志行）
  服务层（需求 v1.3 §12.4）
    - 归档：复制进 attachments/archive/…、SHA-256 与字节数复核、源文件保留、
      同名自动改名、拒收可执行/快捷方式与文件夹、体积上限、查重、复制与写库失败不留孤儿
    - 撤销：按 batch_id 整批删除记录与副本、undone_at、只影响本批、文件已丢/目标已删的降级
"""

import hashlib
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
import unittest.mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import db  # noqa: E402
from services import archive, attachments  # noqa: E402

SHA_A = "a" * 64
SHA_B = "b" * 64


class Sandbox:
    """把 db 的三个路径全局量指向临时目录，测试之间互不影响。"""

    def __enter__(self):
        self.dir = tempfile.mkdtemp(prefix="moneybook-arch-")
        self.old = (db.DATA_DIR, db.DB_PATH, db.ATTACHMENTS_DIR)
        db.DATA_DIR = self.dir
        db.DB_PATH = os.path.join(self.dir, "moneybook.db")
        db.ATTACHMENTS_DIR = os.path.join(self.dir, "attachments")
        self.src = os.path.join(self.dir, "src")
        os.makedirs(self.src, exist_ok=True)
        return self

    def __exit__(self, *exc):
        db.DATA_DIR, db.DB_PATH, db.ATTACHMENTS_DIR = self.old
        shutil.rmtree(self.dir, ignore_errors=True)

    def path(self, *parts):
        return os.path.join(self.dir, *parts)

    def source(self, name, data=b"payload"):
        """在临时目录里造一个源文件，返回绝对路径。"""
        path = os.path.join(self.src, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)
        return path


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def archive_files_on_disk():
    """attachments/archive/ 下的全部文件（不含目录），用于「不留孤儿」断言。"""
    root = os.path.join(db.ATTACHMENTS_DIR, "archive")
    out = []
    for dirpath, _dirnames, filenames in os.walk(root):
        for name in filenames:
            out.append(os.path.join(dirpath, name))
    return sorted(out)


class ArchiveDataLayerTests(unittest.TestCase):

    def setUp(self):
        self.box = Sandbox().__enter__()
        db.init_db()

    def tearDown(self):
        self.box.__exit__()

    # ---------- bookmark_file ----------

    def test_add_bookmark_file_roundtrip(self):
        fid = db.add_bookmark_file("archive/bookmarks/2026/12/a.pdf", "报告.pdf", 12, SHA_A,
                                   mime="application/pdf", title="课程报告",
                                   tags="学习, 期末")
        row = db.get_bookmark_file(fid)
        self.assertEqual(row["rel_path"], "archive/bookmarks/2026/12/a.pdf")
        self.assertEqual(row["original_name"], "报告.pdf")
        self.assertEqual(row["size"], 12)
        self.assertEqual(row["sha256"], SHA_A)
        self.assertEqual(row["mime"], "application/pdf")
        self.assertEqual(row["title"], "课程报告")
        self.assertEqual(row["tags"], "学习,期末")
        self.assertRegex(row["created_at"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$")

    def test_bookmark_file_rejects_bad_values(self):
        bad_cases = [
            dict(rel_path="/etc/passwd"),
            dict(rel_path="../outside.pdf"),
            dict(rel_path=None),
            dict(original_name=""),
            dict(size=-1),
            dict(size="big"),
            dict(sha256="not-a-hash"),
        ]
        base = dict(rel_path="archive/bookmarks/2026/12/a.pdf", original_name="报告.pdf",
                    size=12, sha256=SHA_A)
        for patch in bad_cases:
            with self.assertRaises(db.ValidationError, msg=str(patch)):
                db.add_bookmark_file(**dict(base, **patch))
        self.assertEqual(db.list_bookmark_files(), [])

    def test_list_bookmark_files_filters(self):
        first = db.add_bookmark_file("archive/bookmarks/2026/12/a.pdf", "课程报告.pdf", 12,
                                     SHA_A, tags="学习")
        second = db.add_bookmark_file("archive/bookmarks/2026/12/b.zip", "素材.zip", 20,
                                      SHA_B, title="素材包", tags="资源")
        self.assertEqual([r["id"] for r in db.list_bookmark_files()], [second, first])
        self.assertEqual([r["id"] for r in db.list_bookmark_files(keyword="课程")], [first])
        self.assertEqual([r["id"] for r in db.list_bookmark_files(keyword="素材包")], [second])
        self.assertEqual([r["id"] for r in db.list_bookmark_files(tag="学习")], [first])
        self.assertEqual([r["id"] for r in db.list_bookmark_files(limit=1)], [second])

    def test_update_bookmark_file_fields(self):
        fid = db.add_bookmark_file("archive/bookmarks/2026/12/a.pdf", "报告.pdf", 12, SHA_A)
        self.assertTrue(db.update_bookmark_file(fid, title="学期报告", tags=["学习", "期末"]))
        row = db.get_bookmark_file(fid)
        self.assertEqual(row["title"], "学期报告")
        self.assertEqual(row["tags"], "学习,期末")
        with self.assertRaises(db.ValidationError):
            db.update_bookmark_file(fid, rel_path="archive/x.pdf")
        self.assertFalse(db.update_bookmark_file(999, title="无"))

    def test_delete_bookmark_file_keeps_file_by_default(self):
        src = self.box.source("keep.png")
        rel = attachments.save(src, root=db.ATTACHMENTS_DIR)
        fid = db.add_bookmark_file(rel, "keep.png", os.path.getsize(src), SHA_A)
        self.assertEqual(db.delete_bookmark_file(fid), rel)
        self.assertIsNone(db.get_bookmark_file(fid))
        self.assertTrue(attachments.exists(rel, root=db.ATTACHMENTS_DIR))

    def test_delete_bookmark_file_with_file(self):
        src = self.box.source("drop.png")
        rel = attachments.save(src, root=db.ATTACHMENTS_DIR)
        fid = db.add_bookmark_file(rel, "drop.png", os.path.getsize(src), SHA_A)
        db.delete_bookmark_file(fid, delete_file=True)
        self.assertFalse(attachments.exists(rel, root=db.ATTACHMENTS_DIR))
        self.assertIsNone(db.delete_bookmark_file(999))

    def test_find_bookmark_files_by_sha(self):
        fid = db.add_bookmark_file("archive/bookmarks/2026/12/a.pdf", "报告.pdf", 12, SHA_A)
        self.assertEqual([r["id"] for r in db.find_bookmark_files_by_sha(SHA_A)], [fid])
        self.assertEqual(db.find_bookmark_files_by_sha(SHA_B), [])
        with self.assertRaises(db.ValidationError):
            db.find_bookmark_files_by_sha("xyz")

    # ---------- inventory_attachment ----------

    def test_inventory_attachment_requires_existing_item(self):
        with self.assertRaises(db.ValidationError):
            db.add_inventory_attachment(999, "archive/inventory/999/a.png", "a.png", 3, SHA_A)
        self.assertEqual(db.list_inventory_attachments(), [])

    def test_inventory_attachment_one_item_many_files(self):
        db.add_inventory("A4 纸", 3, "包")
        item_id = db.list_inventory()[0]["id"]
        first = db.add_inventory_attachment(item_id, "archive/inventory/%d/a.png" % item_id,
                                            "a.png", 3, SHA_A, mime="image/png")
        second = db.add_inventory_attachment(item_id, "archive/inventory/%d/b.png" % item_id,
                                             "b.png", 5, SHA_B, mime="image/png")
        self.assertEqual(db.count_inventory_attachments(item_id), 2)
        self.assertEqual([r["id"] for r in db.list_inventory_attachments(item_id)], [second, first])
        self.assertEqual(db.list_inventory_attachments(), db.list_inventory_attachments())
        self.assertIsNone(db.get_inventory_attachment(999))

    def test_delete_inventory_cascades_rows_but_keeps_file_and_log(self):
        """ADR-013 A7：删物品 → 附件行消失、磁盘文件仍在、archive_log 行保留。"""
        db.add_inventory("墨水", 2, "瓶")
        item_id = db.list_inventory()[0]["id"]
        src = self.box.source("label.png")
        result = archive.archive_files([src], "inventory_attachment", item_id=item_id)
        self.assertEqual(len(result["items"]), 1)
        rel = result["items"][0]["rel_path"]
        self.assertTrue(os.path.isfile(db.attachment_path(rel)))

        db.delete_inventory(item_id)

        self.assertEqual(db.list_inventory_attachments(item_id), [])
        self.assertTrue(os.path.isfile(db.attachment_path(rel)))
        logs = db.list_archive_log(include_undone=True)
        self.assertEqual(len(logs), 1)
        self.assertEqual(logs[0]["target_exists"], 0)

    # ---------- archive_log ----------

    def test_add_archive_log_validation(self):
        good = dict(kind="bookmark_file", target_id=1, batch_id="b1",
                    rel_path="archive/bookmarks/2026/12/a.pdf", original_name="a.pdf",
                    size=1, sha256=SHA_A)
        for patch in (dict(kind="secret"), dict(mode="link"), dict(batch_id=""),
                      dict(sha256="zz"), dict(size=-1), dict(rel_path="/abs/a.pdf")):
            with self.assertRaises(db.ValidationError, msg=str(patch)):
                db.add_archive_log(**dict(good, **patch))
        self.assertEqual(db.list_archive_log(include_undone=True), [])

    def test_list_archive_log_default_excludes_undone(self):
        first = db.add_archive_record("bookmark_file", "archive/bookmarks/2026/12/a.pdf",
                                      "a.pdf", 1, SHA_A, batch_id="b1", mode="copy")
        second = db.add_archive_record("bookmark_file", "archive/bookmarks/2026/12/b.pdf",
                                       "b.pdf", 2, SHA_B, batch_id="b2")
        db.mark_archive_undone(first["log_id"])

        rows = db.list_archive_log()
        self.assertEqual([r["id"] for r in rows], [second["log_id"]])
        everything = db.list_archive_log(include_undone=True)
        self.assertEqual(len(everything), 2)
        self.assertEqual(everything[-1]["undone_at"] is not None, True)
        self.assertEqual(db.list_archive_log(batch_id="b2")[0]["target_exists"], 1)
        self.assertEqual(len(db.list_archive_batch("b1")), 0)
        self.assertEqual(len(db.list_archive_batch("b1", include_undone=True)), 1)

    def test_mark_undone_idempotent(self):
        record = db.add_archive_record("bookmark_file", "archive/bookmarks/2026/12/a.pdf",
                                       "a.pdf", 1, SHA_A, batch_id="b1")
        self.assertTrue(db.mark_archive_undone(record["log_id"]))
        self.assertFalse(db.mark_archive_undone(record["log_id"]))
        self.assertFalse(db.mark_archive_undone(999))

    def test_mark_batch_undone_only_that_batch(self):
        db.add_archive_record("bookmark_file", "archive/bookmarks/2026/12/a.pdf", "a.pdf",
                              1, SHA_A, batch_id="b1")
        db.add_archive_record("bookmark_file", "archive/bookmarks/2026/12/b.pdf", "b.pdf",
                              2, SHA_B, batch_id="b2")
        self.assertEqual(db.mark_batch_undone("b1"), 1)
        self.assertEqual(db.mark_batch_undone("b1"), 0)
        self.assertEqual(len(db.list_archive_log()), 1)
        self.assertEqual(len(db.list_archive_log(include_undone=True)), 2)

    def test_purge_archive_log_by_age_and_keep(self):
        for index in range(5):
            db.add_archive_record("bookmark_file", "archive/bookmarks/2026/12/%d.pdf" % index,
                                  "%d.pdf" % index, index, SHA_A, batch_id="b%d" % index)
        conn = sqlite3.connect(db.DB_PATH)
        try:
            conn.execute("UPDATE archive_log SET created_at='2026-01-01T00:00:00' "
                         "WHERE batch_id IN ('b0','b1')")
            conn.commit()
        finally:
            conn.close()

        from datetime import datetime
        # 30 天前的两条按「天数」清掉；剩下的 3 条再按「最近 keep 条」保留 2 条
        self.assertEqual(db.purge_archive_log(days=30, keep=2,
                                              now=datetime(2026, 12, 30, 12, 0, 0)), 3)
        self.assertEqual(len(db.list_archive_log(include_undone=True, limit=None)), 2)
        # 两个维度都关闭时不删任何行
        self.assertEqual(db.purge_archive_log(days=0, keep=0), 0)


class ArchiveServiceTests(unittest.TestCase):

    def setUp(self):
        self.box = Sandbox().__enter__()
        db.init_db()

    def tearDown(self):
        self.box.__exit__()

    def test_archive_bookmark_files_copies_verifies_and_logs(self):
        data = b"pdf-bytes"
        src = self.box.source("报告.pdf", data)
        result = archive.archive_files([src], "bookmark_file")

        self.assertEqual(result["skipped"], [])
        self.assertEqual(result["failed"], [])
        self.assertEqual(len(result["items"]), 1)
        item = result["items"][0]
        self.assertEqual(item["sha256"], sha256_bytes(data))
        self.assertEqual(item["size"], len(data))
        self.assertTrue(item["rel_path"].startswith("archive/bookmarks/"))
        self.assertTrue(item["rel_path"].endswith("/报告.pdf"))
        self.assertFalse(item["duplicate"])

        stored = db.attachment_path(item["rel_path"])
        self.assertTrue(stored and os.path.isfile(stored))
        with open(stored, "rb") as f:
            self.assertEqual(f.read(), data)
        self.assertTrue(os.path.isfile(src), "复制模式必须保留源文件")

        record = db.get_bookmark_file(item["target_id"])
        self.assertEqual(record["sha256"], item["sha256"])
        self.assertEqual(record["original_name"], "报告.pdf")
        logs = archive.list_records()
        self.assertEqual(len(logs), 1)
        self.assertEqual(logs[0]["batch_id"], result["batch_id"])
        self.assertEqual(logs[0]["mode"], "copy")
        self.assertEqual(logs[0]["source_path"], src)
        self.assertEqual(logs[0]["target_exists"], 1)

    def test_archive_inventory_attachment_destination(self):
        db.add_inventory("A4 纸", 3, "包")
        item_id = db.list_inventory()[0]["id"]
        src = self.box.source("发票.png", b"png")
        result = archive.archive_files(src, "inventory_attachment", item_id=item_id)

        self.assertEqual(len(result["items"]), 1)
        rel = result["items"][0]["rel_path"]
        self.assertEqual(rel, "archive/inventory/%d/发票.png" % item_id)
        self.assertEqual(result["items"][0]["mime"], "image/png")
        self.assertEqual(db.count_inventory_attachments(item_id), 1)

    def test_batch_undo_removes_records_and_files_but_not_sources(self):
        first = self.box.source("a.pdf", b"aaa")
        second = self.box.source("b.pdf", b"bbbb")
        result = archive.archive_files([first, second], "bookmark_file")
        self.assertEqual(len(result["items"]), 2)
        self.assertEqual(len({i["log_id"] for i in result["items"]}), 2)

        undo = archive.undo_batch(result["batch_id"])

        self.assertEqual(undo["undone"], 2)
        self.assertEqual(undo["files_removed"], 2)
        self.assertEqual(undo["targets_missing"], 0)
        self.assertFalse(undo["already_undone"])
        self.assertEqual(db.list_bookmark_files(), [])
        self.assertEqual(archive_files_on_disk(), [])
        self.assertEqual(archive.list_records(), [])
        self.assertEqual(len(archive.list_records(include_undone=True)), 2)
        self.assertTrue(os.path.isfile(first) and os.path.isfile(second))

        again = archive.undo_batch(result["batch_id"])
        self.assertTrue(again["already_undone"])
        self.assertEqual(again["undone"], 0)

    def test_batch_ids_isolate_undo(self):
        first = archive.archive_files([self.box.source("a.pdf", b"a")], "bookmark_file")
        second = archive.archive_files([self.box.source("b.pdf", b"b")], "bookmark_file")
        self.assertNotEqual(first["batch_id"], second["batch_id"])

        archive.undo_batch(first["batch_id"])

        self.assertEqual(len(db.list_bookmark_files()), 1)
        self.assertEqual(len(archive.list_records()), 1)
        self.assertEqual(archive.list_records()[0]["batch_id"], second["batch_id"])

    def test_same_name_auto_rename(self):
        first = self.box.source("报告.pdf", b"first")
        second = self.box.source(os.path.join("sub", "报告.pdf"), b"second")
        result = archive.archive_files([first, second], "bookmark_file")

        names = sorted(os.path.basename(i["rel_path"]) for i in result["items"])
        self.assertEqual(names, sorted(["报告.pdf", "报告(1).pdf"]))
        self.assertEqual(len({i["rel_path"] for i in result["items"]}), 2)

    def test_blocked_folder_and_missing_are_skipped(self):
        exe = self.box.source("setup.exe", b"MZ")
        link = self.box.source("快捷方式.lnk", b"lnk")
        folder = os.path.join(self.box.src, "素材")
        os.makedirs(folder, exist_ok=True)

        result = archive.archive_files([exe, link, folder, os.path.join(self.box.src, "无.pdf")],
                                       "bookmark_file")

        self.assertEqual(result["items"], [])
        self.assertEqual(len(result["skipped"]), 4)
        reasons = " ".join(s["reason"] for s in result["skipped"])
        self.assertIn("压缩为 zip", reasons)
        self.assertIn("文件夹", reasons)
        self.assertIn("文件不存在", reasons)
        self.assertEqual(db.list_bookmark_files(), [])
        self.assertEqual(archive_files_on_disk(), [])
        self.assertTrue(os.path.isfile(exe), "被拒的文件不能动源")

    def test_file_and_batch_size_limits(self):
        big = self.box.source("big.pdf", b"12345")
        small = self.box.source("small.pdf", b"12")
        result = archive.archive_files([big, small], "bookmark_file", max_file_bytes=1)
        self.assertEqual(result["items"], [])
        self.assertEqual(len(result["skipped"]), 2)
        self.assertTrue(all("上限" in s["reason"] for s in result["skipped"]))

        result = archive.archive_files([small, self.box.source("b.pdf", b"345")],
                                       "bookmark_file", max_file_bytes=10,
                                       max_batch_bytes=4)
        self.assertEqual(len(result["items"]), 1)
        self.assertEqual(len(result["skipped"]), 1)
        self.assertIn("单次上限", result["skipped"][0]["reason"])

    def test_duplicate_detection(self):
        first = archive.archive_files([self.box.source("a.pdf", b"same")], "bookmark_file")
        self.assertFalse(first["items"][0]["duplicate"])

        duplicates = archive.duplicates_of([self.box.source("copy.pdf", b"same")],
                                           "bookmark_file")
        self.assertEqual(len(duplicates[0]["existing"]), 1)

        skipped = archive.archive_files([self.box.source("b.pdf", b"same")],
                                        "bookmark_file", allow_duplicates=False)
        self.assertEqual(skipped["items"], [])
        self.assertIn("已归档过", skipped["skipped"][0]["reason"])

        allowed = archive.archive_files([self.box.source("c.pdf", b"same")],
                                        "bookmark_file", allow_duplicates=True)
        self.assertEqual(len(allowed["items"]), 1)
        self.assertTrue(allowed["items"][0]["duplicate"])
        self.assertEqual(len(db.list_bookmark_files()), 2)

    def test_copy_failure_leaves_no_trace(self):
        src = self.box.source("a.pdf", b"data")
        with unittest.mock.patch.object(archive.shutil, "copyfile",
                                        side_effect=OSError("磁盘已满")):
            result = archive.archive_files([src], "bookmark_file")

        self.assertEqual(result["items"], [])
        self.assertEqual(len(result["failed"]), 1)
        self.assertIn("磁盘已满", result["failed"][0]["reason"])
        self.assertEqual(db.list_bookmark_files(), [])
        self.assertEqual(db.list_archive_log(include_undone=True), [])
        self.assertEqual(archive_files_on_disk(), [])
        self.assertTrue(os.path.isfile(src))

    def test_db_failure_removes_copied_file(self):
        src = self.box.source("a.pdf", b"data")
        with unittest.mock.patch.object(db, "add_archive_record",
                                        side_effect=db.ValidationError("写库失败")):
            result = archive.archive_files([src], "bookmark_file")

        self.assertEqual(result["items"], [])
        self.assertEqual(len(result["failed"]), 1)
        self.assertEqual(archive_files_on_disk(), [])
        self.assertTrue(os.path.isfile(src))

    def test_undo_when_file_already_gone(self):
        result = archive.archive_files([self.box.source("a.pdf", b"data")], "bookmark_file")
        item = result["items"][0]
        os.remove(db.attachment_path(item["rel_path"]))

        undo = archive.undo_batch(result["batch_id"])

        self.assertEqual(undo["undone"], 1)
        self.assertEqual(undo["files_removed"], 0)
        self.assertEqual(undo["files_missing"], 1)
        self.assertEqual(db.list_bookmark_files(), [])
        self.assertEqual(archive.list_records(), [])

    def test_undo_when_target_record_deleted(self):
        db.add_inventory("墨水", 2, "瓶")
        item_id = db.list_inventory()[0]["id"]
        result = archive.archive_files([self.box.source("a.png", b"png")],
                                       "inventory_attachment", item_id=item_id)
        db.delete_inventory(item_id)          # 级联删掉附件行，文件还在

        undo = archive.undo_batch(result["batch_id"])

        self.assertEqual(undo["undone"], 1)
        self.assertEqual(undo["targets_missing"], 1)
        self.assertEqual(undo["files_removed"], 1)
        self.assertEqual(archive_files_on_disk(), [])
        self.assertEqual(archive.list_records(), [])

    def test_undo_single_record(self):
        result = archive.archive_files([self.box.source("a.pdf", b"a"),
                                        self.box.source("b.pdf", b"b")], "bookmark_file")
        first_log = result["items"][0]["log_id"]
        second_log = result["items"][1]["log_id"]

        undo = archive.undo_archive(first_log)

        self.assertEqual(undo["undone"], 1)
        self.assertEqual(len(db.list_bookmark_files()), 1)
        self.assertEqual([r["id"] for r in archive.list_records()], [second_log])
        self.assertTrue(archive.undo_archive(first_log)["already_undone"])

    def test_undo_unknown_batch_or_record_raises(self):
        with self.assertRaises(archive.ArchiveError):
            archive.undo_batch("no-such-batch")
        with self.assertRaises(archive.ArchiveError):
            archive.undo_batch("")
        with self.assertRaises(archive.ArchiveError):
            archive.undo_archive(999)

    def test_move_mode_removes_source_after_success(self):
        moved = self.box.source("move.pdf", b"mv")
        blocked = self.box.source("jump.lnk", b"lnk")

        result = archive.archive_files([moved, blocked], "bookmark_file", mode="move")

        self.assertEqual(len(result["items"]), 1)
        self.assertEqual(len(result["skipped"]), 1)
        self.assertFalse(os.path.exists(moved), "移动模式校验成功后删源")
        self.assertTrue(os.path.isfile(blocked), "被拒的文件不能删源")
        self.assertEqual(archive.list_records()[0]["mode"], "move")

    def test_invalid_targets_raise(self):
        with self.assertRaises(archive.ArchiveError):
            archive.archive_files([self.box.source("a.pdf")], "secret")
        with self.assertRaises(archive.ArchiveError):
            archive.archive_files([self.box.source("a.pdf")], "inventory_attachment")
        with self.assertRaises(archive.ArchiveError):
            archive.archive_files([self.box.source("a.pdf")], "inventory_attachment",
                                  item_id=999)
        with self.assertRaises(archive.ArchiveError):
            archive.archive_files([self.box.source("a.pdf")], "inventory_attachment",
                                  item_id="abc")
        with self.assertRaises(archive.ArchiveError):
            archive.archive_files([self.box.source("a.pdf")], "bookmark_file", mode="link")

    def test_empty_batch_still_returns_batch_id(self):
        result = archive.archive_files([], "bookmark_file")
        self.assertTrue(result["batch_id"])
        self.assertEqual(result["items"], [])
        self.assertEqual(result["bytes"], 0)

    def test_sanitize_filename(self):
        self.assertEqual(archive.sanitize_filename('a<b>c:d"e|f?g*h.txt'),
                         "a_b_c_d_e_f_g_h.txt")
        self.assertEqual(archive.sanitize_filename("CON.txt"), "_CON.txt")
        self.assertEqual(archive.sanitize_filename("报告.pdf ."), "报告.pdf")
        self.assertEqual(archive.sanitize_filename("   "), "file")
        long_name = archive.sanitize_filename("字" * 300 + ".pdf")
        self.assertTrue(long_name.endswith(".pdf"))
        self.assertLessEqual(len(long_name), 130, "超长文件名需截断且保留扩展名")


class ArchiveSettingsTests(unittest.TestCase):
    """归档设置键：默认值、非法值回退与范围夹取（设置页 UI 另行排期）。"""

    def setUp(self):
        self.box = Sandbox().__enter__()
        db.init_db()
        import settings
        self.settings = settings

    def tearDown(self):
        self.box.__exit__()

    def test_defaults(self):
        s = self.settings
        self.assertFalse(s.archive_enabled())
        self.assertTrue(s.archive_ask_before())
        self.assertEqual(s.archive_mode(), "copy")
        self.assertEqual(s.archive_max_file_mb(), 200)
        self.assertEqual(s.archive_max_batch_mb(), 1024)
        self.assertEqual(s.archive_undo_days(), 30)
        self.assertEqual(s.archive_undo_limit(), 50)
        self.assertTrue(s.archive_duplicate_check())

    def test_invalid_values_fall_back_and_clamp(self):
        s = self.settings
        s.set_("archive_mode", "link")
        self.assertEqual(s.archive_mode(), "copy")
        s.set_("archive_max_file_mb", "0")
        self.assertEqual(s.archive_max_file_mb(), 1)
        s.set_("archive_undo_days", "-5")
        self.assertEqual(s.archive_undo_days(), 1)
        s.set_("archive_undo_limit", "99999")
        self.assertEqual(s.archive_undo_limit(), 1000)
        # 单次上限不得小于单文件上限
        s.set_("archive_max_file_mb", "300")
        s.set_("archive_max_batch_mb", "100")
        self.assertEqual(s.archive_max_batch_mb(), 300)


if __name__ == "__main__":
    unittest.main(verbosity=2)
