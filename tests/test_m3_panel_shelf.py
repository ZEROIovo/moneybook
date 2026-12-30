"""
tests/test_m3_panel_shelf.py — 悬浮文件中转小窗：几何吸附 / 拖入规则 / 跨进程协议 / 归档接线
（stdlib unittest，无需 GUI；PySide6 窗口本身不在 Linux 容器运行）

覆盖（沿用 tests/ 下临时库沙箱模式）：
  1. panels/shelf_geometry.py：左右上下吸附、未命中原位夹取、超屏夹回、多屏恢复、默认位置；
  2. services/drop_rules.py：文档/图片/压缩包/可执行/文件夹分类、单文件与单次上限、去重、体积文案；
  3. services/ipc.py：新增命令与事件进白名单、未知命令拒绝、drop_received → archive_result 往返；
  4. services/shelf_service.py：宿主配置下发、总开关关闭、目标类型与库存物品校验、
     归档真实落库（bookmark_file / inventory_attachment）、跳过与失败、按 batch_id 整批撤销。

图形部分（磁吸手感、拖动、置顶、系统拖入光标）**需 Windows 真机确认**。
"""

import contextlib
import os
import shutil
import sys
import tempfile
import threading
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import db  # noqa: E402
import settings  # noqa: E402
from panels import shelf_geometry as geo  # noqa: E402
from services import archive, drop_rules, ipc, shelf_service  # noqa: E402

AREA = (0, 0, 1920, 1040)
W, H = geo.PANEL_W, geo.PANEL_H


@contextlib.contextmanager
def sandbox_db():
    """把 db 三个路径全局量指向临时目录（与 M3 其它用例同法）。"""
    old = (db.DATA_DIR, db.DB_PATH, db.ATTACHMENTS_DIR)
    folder = tempfile.mkdtemp(prefix="moneybook-shelf-")
    db.DATA_DIR = folder
    db.DB_PATH = os.path.join(folder, "moneybook.db")
    db.ATTACHMENTS_DIR = os.path.join(folder, "attachments")
    src = os.path.join(folder, "src")
    os.makedirs(src, exist_ok=True)
    try:
        db.init_db()
        yield folder, src
    finally:
        db.DATA_DIR, db.DB_PATH, db.ATTACHMENTS_DIR = old
        shutil.rmtree(folder, ignore_errors=True)


def make_file(folder, name, data=b"payload"):
    path = os.path.join(folder, name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as handle:
        handle.write(data)
    return path


# ---------------------------------------------------------------
# 1. 几何：吸附 / 夹取 / 多屏
# ---------------------------------------------------------------

class ShelfGeometryTests(unittest.TestCase):

    def test_snap_left_edge(self):
        self.assertEqual(geo.snap(5, 300, W, H, AREA), (geo.EDGE_GAP, 300, geo.EDGE_LEFT))

    def test_snap_right_edge(self):
        x = AREA[2] - W - 6
        self.assertEqual(geo.snap(x, 300, W, H, AREA),
                         (AREA[2] - W - geo.EDGE_GAP, 300, geo.EDGE_RIGHT))

    def test_snap_top_and_bottom(self):
        self.assertEqual(geo.snap(800, 2, W, H, AREA),
                         (800, geo.EDGE_GAP, geo.EDGE_TOP))
        self.assertEqual(geo.snap(800, AREA[3] - H - 3, W, H, AREA),
                         (800, AREA[3] - H - geo.EDGE_GAP, geo.EDGE_BOTTOM))

    def test_no_snap_keeps_position_but_clamps(self):
        self.assertEqual(geo.snap(600, 400, W, H, AREA), (600, 400, geo.EDGE_NONE))
        # 拖出屏幕右侧：仍按「距边 ≤24px」判定吸附（负距离也算），夹回可用区
        x, y, edge = geo.snap(3000, -200, W, H, AREA)
        self.assertEqual(edge, geo.EDGE_RIGHT)
        self.assertEqual((x, y), (AREA[2] - W - geo.EDGE_GAP, 0))

    def test_left_wins_on_corner_tie(self):
        # 左上角同时满足左右上下：按 左 → 右 → 上 → 下 的平局优先级
        self.assertEqual(geo.snap(10, 10, W, H, AREA)[2], geo.EDGE_LEFT)

    def test_invalid_area_is_identity(self):
        self.assertEqual(geo.snap(10, 20, W, H, (0, 0, 0, 0)), (10, 20, geo.EDGE_NONE))

    def test_panel_larger_than_area_sticks_top_left(self):
        x, y, _edge = geo.snap(50, 50, 900, 700, (0, 0, 600, 500))
        self.assertEqual((x, y), (0, 0))

    def test_default_pos_is_right_top(self):
        self.assertEqual(geo.default_pos(W, H, AREA),
                         (AREA[2] - W - geo.EDGE_GAP, geo.DEFAULT_TOP))

    def test_restore_second_screen(self):
        second = (1920, 0, 1280, 1024)
        x, y = geo.restore((2000, 300), W, H, [AREA, second])
        self.assertEqual((x, y), (2000, 300))

    def test_restore_when_monitor_unplugged(self):
        x, y = geo.restore((2600, 300), W, H, [AREA])   # 存在不存在的第二块屏
        self.assertEqual((x, y), geo.default_pos(W, H, AREA))

    def test_restore_clamps_inside_area(self):
        # 仍与屏幕有交集：夹回可用区，不当作「找不到屏幕」
        self.assertEqual(geo.restore((1800, -50), W, H, [AREA]),
                         (AREA[2] - W, 0))

    def test_restore_offscreen_falls_back_to_default(self):
        # 完全在屏幕外：回退到第一块屏右上角，避免窗口找不回来
        self.assertEqual(geo.restore((5000, -50), W, H, [AREA]),
                         geo.default_pos(W, H, AREA))

    def test_restore_without_saved_position(self):
        self.assertEqual(geo.restore(None, W, H, [AREA]),
                         geo.default_pos(W, H, AREA))
        self.assertEqual(geo.restore(None, W, H, []), (0, geo.DEFAULT_TOP))

    def test_normalize_edge(self):
        self.assertEqual(geo.normalize_edge("right"), geo.EDGE_RIGHT)
        self.assertEqual(geo.normalize_edge("diagonal"), geo.EDGE_NONE)
        self.assertEqual(geo.normalize_edge(None), geo.EDGE_NONE)


# ---------------------------------------------------------------
# 2. 拖入规则（需求 v1.3 §12.4）
# ---------------------------------------------------------------

class DropRulesTests(unittest.TestCase):

    def test_document_and_archive_go_to_bookmarks(self):
        for name in ("报告.pdf", "课表.xlsx", "笔记.md", "资料.zip", "课件.pptx"):
            info = drop_rules.classify(name, size=10, is_dir=False)
            self.assertFalse(info["blocked"], name)
            self.assertEqual(info["target"], drop_rules.TARGET_BOOKMARK, name)

    def test_image_asks(self):
        info = drop_rules.classify("截图.PNG", size=10, is_dir=False)
        self.assertEqual(info["category"], drop_rules.CATEGORY_IMAGE)
        self.assertEqual(info["target"], drop_rules.TARGET_ASK)

    def test_unknown_type_asks(self):
        info = drop_rules.classify("data.xyz", size=10, is_dir=False)
        self.assertEqual(info["category"], drop_rules.CATEGORY_OTHER)
        self.assertEqual(info["target"], drop_rules.TARGET_ASK)

    def test_executables_and_shortcuts_are_blocked(self):
        for name in ("setup.exe", "启动.lnk", "run.bat", "x.cmd", "a.ps1", "b.msi"):
            info = drop_rules.classify(name, size=10, is_dir=False)
            self.assertTrue(info["blocked"], name)
            self.assertEqual(info["target"], drop_rules.TARGET_NONE, name)
            self.assertEqual(info["reason"], drop_rules.REASON_BLOCKED, name)

    def test_folder_blocked(self):
        info = drop_rules.classify("/tmp/资料", is_dir=True)
        self.assertEqual(info["category"], drop_rules.CATEGORY_FOLDER)
        self.assertEqual(info["reason"], drop_rules.REASON_FOLDER)

    def test_missing_file_blocked(self):
        info = drop_rules.classify(os.path.join(tempfile.gettempdir(), "不存在的文件-xyz.pdf"))
        self.assertTrue(info["blocked"])
        self.assertEqual(info["reason"], drop_rules.REASON_MISSING)

    def test_single_file_limit(self):
        info = drop_rules.classify("大文件.zip", size=3 * 1024 * 1024,
                                   is_dir=False, max_file_bytes=2 * 1024 * 1024)
        self.assertTrue(info["blocked"])
        self.assertTrue(info["over_limit"])
        self.assertIn("单文件上限", info["reason"])

    def test_batch_limit_with_injected_sizes(self):
        # classify_many 走磁盘；这里用真实小文件验证累计上限（每个 1 字节）
        folder = tempfile.mkdtemp(prefix="moneybook-drop-")
        try:
            one = make_file(folder, "a.pdf", b"1")
            two = make_file(folder, "b.pdf", b"2")
            checked = drop_rules.classify_many([one, two], max_batch_bytes=1)
            self.assertEqual(checked["accepted_count"], 1)
            self.assertEqual(checked["blocked_count"], 1)
            self.assertIn("单次上限", checked["blocked"][0]["reason"])
        finally:
            shutil.rmtree(folder, ignore_errors=True)

    def test_dedupe_and_empty_filter(self):
        paths = ["/a/b.pdf", "/a/b.pdf", "", None, "/a/c.pdf"]
        self.assertEqual(drop_rules.dedupe_paths(paths), ["/a/b.pdf", "/a/c.pdf"])
        self.assertEqual(drop_rules.dedupe_paths(None), [])

    def test_format_size(self):
        self.assertEqual(drop_rules.format_size(0), "0 B")
        self.assertEqual(drop_rules.format_size(820), "820 B")
        self.assertEqual(drop_rules.format_size(46 * 1024), "46 KB")
        self.assertEqual(drop_rules.format_size(int(1.3 * 1024 * 1024)), "1.3 MB")
        self.assertEqual(drop_rules.format_size(1024 ** 3), "1 GB")

    def test_summary_counts_only_accepted(self):
        folder = tempfile.mkdtemp(prefix="moneybook-drop-")
        try:
            good = make_file(folder, "报告.pdf", b"12345")
            bad = make_file(folder, "setup.exe", b"x")
            checked = drop_rules.classify_many([good, bad])
            self.assertEqual(checked["count"], 2)
            self.assertEqual(checked["accepted_count"], 1)
            self.assertEqual(checked["blocked_count"], 1)
            self.assertEqual(checked["summary"], "1 个文件 · 5 B")
        finally:
            shutil.rmtree(folder, ignore_errors=True)


# ---------------------------------------------------------------
# 3. 跨进程协议（命令白名单 + 事件往返）
# ---------------------------------------------------------------

class IpcProtocolTests(unittest.TestCase):

    def test_shelf_commands_and_events_are_whitelisted(self):
        for command in ("shelf_show", "shelf_hide", "shelf_toggle",
                        "shelf_config", "archive_result"):
            self.assertIn(command, ipc.HOST_COMMANDS)
        for event in ("drop_received", "geometry_changed", "shelf_visibility"):
            self.assertIn(event, ipc.HOST_EVENTS)

    def test_encode_decode_keeps_chinese_paths(self):
        message = {"type": "drop_received", "request_id": "r1",
                   "paths": [r"C:\Users\小明\课程 报告.pdf"],
                   "kind": "bookmark_file", "item_id": None}
        self.assertEqual(ipc.decode(ipc.encode(message)), message)

    def test_unknown_command_is_rejected_locally(self):
        client = ipc.IpcClient(os.path.join(tempfile.gettempdir(), "never.sock"))
        reply = client.request("drop_everything", timeout=0.1)
        self.assertFalse(reply["ok"])
        self.assertIn("不认识的命令", reply["error"])

    def test_shelf_request_and_drop_event_roundtrip(self):
        folder = tempfile.mkdtemp(prefix="moneybook-ipc-shelf-")
        address = os.path.join(folder, "panels.sock")
        server = ipc.IpcServer(address=address)
        received = {}
        replies = {}

        def serve():
            peer = server.accept()
            config = peer.recv(timeout=5)
            received["config"] = config
            peer.send({"reply_to": config["req_id"], "type": "pong", "ok": True})
            peer.send({"type": "drop_received", "request_id": "r1",
                       "paths": ["/tmp/a.pdf"], "kind": "bookmark_file",
                       "item_id": None})
            replies["archive"] = peer.recv(timeout=5)
            peer.close()

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        events = []
        client = ipc.IpcClient(address, on_event=events.append)
        try:
            self.assertTrue(client.connect(timeout=5))
            self.assertTrue(client.request("shelf_config", timeout=5,
                                           config={"archive": {"enabled": True}}))
            self.assertTrue(client.send({"type": "archive_result", "request_id": "r1",
                                         "ok": True, "archived": 1}))
            thread.join(timeout=5)
            self.assertEqual(received["config"]["type"], "shelf_config")
            self.assertEqual(replies["archive"]["archived"], 1)
            self.assertEqual(events[0]["type"], "drop_received")
            self.assertEqual(events[0]["paths"], ["/tmp/a.pdf"])
        finally:
            client.close()
            server.close()
            shutil.rmtree(folder, ignore_errors=True)


# ---------------------------------------------------------------
# 4. 主程序侧归档接线
# ---------------------------------------------------------------

class ShelfServiceTests(unittest.TestCase):

    def test_host_config_shape(self):
        with sandbox_db() as (_folder, _src):
            db.add_inventory("抽纸", quantity=2, unit="包")
            item_id = db.list_inventory()[0]["id"]
            settings.set_archive_enabled(True)
            config = shelf_service.build_host_config(rect={"x": 10, "y": 20},
                                                     theme="light")
            self.assertEqual(config["rect"], {"x": 10, "y": 20})
            self.assertEqual(config["theme"], "light")
            self.assertTrue(config["archive"]["enabled"])
            self.assertEqual(config["archive"]["mode"], settings.archive_mode())
            self.assertEqual(len(config["inventory_items"]), 1)
            self.assertEqual(config["inventory_items"][0]["id"], item_id)
            self.assertEqual(config["inventory_items"][0]["name"], "抽纸")

    def test_drop_refused_when_archive_disabled(self):
        with sandbox_db() as (_folder, src):
            path = make_file(src, "报告.pdf")
            reply = shelf_service.handle_drop(
                {"paths": [path], "kind": "bookmark_file"})
            self.assertFalse(reply["ok"])
            self.assertIn("拖入归档已关闭", reply["error"])
            self.assertIsNone(reply["batch_id"])

    def test_drop_archives_document_into_bookmarks(self):
        with sandbox_db() as (_folder, src):
            settings.set_archive_enabled(True)
            path = make_file(src, "课程报告.pdf", b"hello-pdf")
            reply = shelf_service.handle_drop(
                {"paths": [path], "kind": "bookmark_file", "item_id": None})
            self.assertTrue(reply["ok"], reply)
            self.assertEqual(reply["archived"], 1)
            self.assertTrue(reply["batch_id"])
            self.assertIn("收藏夹", reply["message"])
            self.assertEqual(len(db.list_bookmark_files()), 1)
            self.assertTrue(os.path.exists(path))            # 源文件保留

    def test_drop_archives_into_inventory_attachment(self):
        with sandbox_db() as (_folder, src):
            settings.set_archive_enabled(True)
            db.add_inventory("洗发水", quantity=1, unit="瓶")
            item_id = db.list_inventory()[0]["id"]
            path = make_file(src, "发票.png", b"png-bytes")
            reply = shelf_service.handle_drop(
                {"paths": [path], "kind": "inventory_attachment",
                 "item_id": item_id})
            self.assertTrue(reply["ok"], reply)
            self.assertEqual(len(db.list_inventory_attachments(item_id)), 1)
            self.assertIn("库存附件", reply["message"])

    def test_inventory_target_requires_existing_item(self):
        with sandbox_db() as (_folder, src):
            settings.set_archive_enabled(True)
            path = make_file(src, "发票.png")
            missing = shelf_service.handle_drop(
                {"paths": [path], "kind": "inventory_attachment", "item_id": 999})
            self.assertFalse(missing["ok"])
            self.assertIn("库存物品不存在", missing["error"])
            no_id = shelf_service.handle_drop(
                {"paths": [path], "kind": "inventory_attachment"})
            self.assertFalse(no_id["ok"])
            self.assertIn("必须指定物品", no_id["error"])

    def test_unknown_kind_is_rejected(self):
        with sandbox_db() as (_folder, src):
            settings.set_archive_enabled(True)
            path = make_file(src, "报告.pdf")
            reply = shelf_service.handle_drop({"paths": [path], "kind": "ledger"})
            self.assertFalse(reply["ok"])
            self.assertIn("不支持的归档目标", reply["error"])

    def test_blocked_file_is_skipped_by_main(self):
        with sandbox_db() as (_folder, src):
            settings.set_archive_enabled(True)
            good = make_file(src, "报告.pdf", b"1")
            bad = make_file(src, "setup.exe", b"2")
            checked = shelf_service.validate_drop(
                {"paths": [good, bad], "kind": "bookmark_file"})
            self.assertTrue(checked["ok"])
            self.assertEqual(checked["paths"], [good])
            self.assertEqual(len(checked["skipped"]), 1)

            reply = shelf_service.handle_drop(
                {"paths": [bad], "kind": "bookmark_file"})
            self.assertFalse(reply["ok"])
            self.assertIn("不支持直接归档", reply["error"])

    def test_drop_undo_by_batch_removes_records_and_copies(self):
        with sandbox_db() as (_folder, src):
            settings.set_archive_enabled(True)
            one = make_file(src, "a.pdf", b"a")
            two = make_file(src, "b.pdf", b"b")
            reply = shelf_service.handle_drop(
                {"paths": [one, two], "kind": "bookmark_file"})
            self.assertTrue(reply["ok"])
            self.assertEqual(reply["archived"], 2)
            self.assertEqual(len(db.list_bookmark_files()), 2)

            undone = archive.undo_batch(reply["batch_id"])
            self.assertEqual(undone["undone"], 2)
            self.assertEqual(len(db.list_bookmark_files()), 0)
            self.assertTrue(os.path.exists(one) and os.path.exists(two))

    def test_ask_before_does_not_block_archiving(self):
        # ask_before 只是宿主侧是否弹确认卡；主程序照常归档（宿主已确认过）
        with sandbox_db() as (_folder, src):
            settings.set_archive_enabled(True)
            settings.set_archive_ask_before(True)
            path = make_file(src, "截图.png", b"img")
            reply = shelf_service.handle_drop(
                {"paths": [path], "kind": "bookmark_file"})
            self.assertTrue(reply["ok"])
            self.assertEqual(reply["archived"], 1)


if __name__ == "__main__":
    unittest.main()
