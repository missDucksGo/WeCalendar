"""Synthetic WeChat accessibility fixtures; the fixture binary never contacts WeChat."""
from datetime import date, timedelta
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


def node(role, identifier="", title="", frame=None, nodes=(), selected=False, value=""):
    return dict(role=role, id=identifier, title=title, value=value, frame=frame, nodes=list(nodes), selected=selected)


def bubble(text, y, identifier="chat_bubble_item_view"):
    return node("AXRow", identifier, text, [225, y, 300, 28])


def window(rows, selected="课程群", title="微信", header=None, duplicate=False, preview=""):
    controls = []
    if selected:
        controls += [node("AXRow", "session_item_" + selected, preview, selected=True)]
    if duplicate:
        controls += [node("AXRow", "session_item_" + selected, preview)]
    if header:
        controls += [node("AXStaticText", value=header, frame=[235, 57, 180, 30])]
    controls += [node("AXList", "chat_message_list", frame=[220, 90, 540, 430], nodes=rows)]
    return node("AXWindow", title=title, nodes=controls)


def desktop(*windows):
    # Keys represent stable AX window identities, independent of focus order.
    return node("AXApplication", nodes=[dict(contents, windowKey=key) for key, contents in windows])


@unittest.skipUnless(sys.platform == "darwin", "uses macOS AX frameworks")
class HistoryReaderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.path = Path(cls.tmp.name) / "reader"
        subprocess.run(["swiftc", "-D", "FIXTURE", "-module-cache-path", cls.tmp.name + "/cache",
                        str(Path(__file__).with_name("mac_history_common.swift")),
                        str(Path(__file__).with_name("mac_history.swift")), "-o", str(cls.path)], check=True)

    def read(self, *pages, since="2020-01-01", current=False, checkpoint=None):
        args = [str(self.path), "课程群", since] + (["current"] if current else [])
        if checkpoint is not None:
            args.append(checkpoint)
        result = subprocess.run(args, input=json.dumps({"pages": pages}),
                                text=True, capture_output=True, check=True)
        return json.loads(result.stdout)

    def test_all_history_keeps_undated_and_old_bubbles_across_disjoint_chunks(self):
        items = ["无日期的通知", "2003年10月5日", "旧通知", "收到", "收到"] + [f"单独消息{i}" for i in range(25)]
        pages = []
        for last in range(len(items), 4, -1):
            first = last - 5
            rows = [bubble(items[i], 115 + 32*(i-first), "" if i == 1 else "chat_bubble_item_view")
                    for i in range(first, last)]
            pages.append(window(rows))
        first = self.read(*pages, since="--all")
        self.assertEqual(first["stop_reason"], "batch_limit", first)
        tail = self.read(*pages[20:], since="--all", current=True, checkpoint=first["checkpoint"])
        self.assertEqual(tail["stop_reason"], "top", tail)
        self.assertEqual([r["text"] for r in tail["rows"] + first["rows"] if r["kind"] == "text"],
                         [items[0], *items[2:]])
        moved = self.read(*pages[21:], since="--all", current=True, checkpoint=first["checkpoint"])
        self.assertEqual((moved["status"], moved["rows"]), ("history_checkpoint_changed", []))

    def test_sorted_texts_boundaries_and_media(self):
        rows = [bubble("图片", 450), bubble("昨天 19:05", 140, ""), bubble("未呈现", 180, "virtual_cell"),
                bubble("请明天交表", 390), bubble("昨天 19:05", 360), bubble("已撤回消息", 320, ""),
                bubble("文件\n明天会议.pdf", 190), bubble("Video 0:05", 195),
                bubble("下周一报告.xlsx\n文件大小：250 KB", 205)]
        value = self.read(window(rows))
        self.assertEqual(value["status"], "ok")
        self.assertEqual(value["rows"], [
            {"kind": "time", "text": "昨天 19:05"}, {"kind": "time", "text": ""},
            {"kind": "text", "text": "昨天 19:05"}, {"kind": "text", "text": "请明天交表"}])

    def test_mismatched_chat_after_read_discards_every_page(self):
        original = window([bubble("目标消息", 160)])
        other = window([bubble("其他会话内容", 190)], selected="另一群", header="课程群")
        output = self.read(original, other)
        self.assertEqual(output["status"], "chat_mismatch")
        self.assertEqual(output["rows"], [])
        stale = self.read(window([bubble("仍在更新", 160)], header="上一群"))
        self.assertEqual((stale["status"], stale["rows"]), ("chat_mismatch", []))

    def test_header_and_separate_window_require_exact_title(self):
        rows = [bubble("举例", 210)]
        self.assertEqual(self.read(window(rows, selected=None, header="课程群（23）"))["status"], "ok")
        self.assertEqual(self.read(window(rows, selected=None, title="课程群"))["status"], "ok")
        self.assertEqual(self.read(window(rows, selected=None, header="课程群二期"))["status"], "chat_mismatch")
        self.assertEqual(self.read(window(rows, selected=None))["status"], "chat_mismatch")
        self.assertEqual(self.read(window(rows, duplicate=True))["status"], "ambiguous_chat")

    def test_resolves_detached_chat_behind_announcement_and_empty_main(self):
        announcement = node("AXWindow", title='"课程群"的群公告', nodes=[node("AXTextArea", value="公告内容")])
        main = node("AXWindow", title="微信", nodes=[node("AXRow", "session_item_课程群", "侧边栏预览")])
        other = window([bubble("其他群正文", 170)], selected=None, title="课程群二期 (39)")
        detached = window([bubble("目标正文", 170)], selected=None, title="课程群 (39)")
        result = self.read(desktop(("announcement", announcement), ("main", main),
                                   ("other", other), ("group", detached)))
        self.assertEqual((result["status"], result["rows"]), ("ok", [{"kind": "text", "text": "目标正文"}]))

    def test_duplicate_matching_windows_are_ambiguous(self):
        a = window([bubble("第一扇窗口", 170)])
        b = window([bubble("第二扇窗口", 170)], selected=None, title="课程群（39）")
        result = self.read(desktop(("main", a), ("detached", b)))
        self.assertEqual((result["status"], result["rows"]), ("ambiguous_chat", []))
        same_names = node("AXWindow", nodes=[node("AXRow", "session_item_课程群"), node("AXRow", "session_item_课程群")])
        result = self.read(desktop(("detached", b), ("main", same_names)))
        self.assertEqual((result["status"], result["rows"]), ("ambiguous_chat", []))

    def test_window_frame_only_explains_unavailable_wechat_controls(self):
        def shell(title, count):
            return node("AXWindow", title=title, nodes=[node("AXButton") for _ in range(count)])
        other = window([bubble("其他群正文", 170)], selected="其他群")
        chat = window([bubble("目标正文", 170)])
        for count in (2, 3):
            target = shell("课程群 (39)", count)
            result = self.read(desktop(("wrong", other), ("empty", target)))
            self.assertEqual((result["status"], result["rows"]), ("chat_controls_unavailable", []))
            self.assertEqual(self.read(desktop(("empty", target), ("readable", chat)))["status"], "ok")
        for candidate in [shell("微信", 3), shell('“课程群”的群公告', 2),
                          node("AXWindow", title="课程群", nodes=[node("AXTextArea")])]:
            self.assertEqual(self.read(candidate)["status"], "message_list_unavailable")

    def test_bound_group_survives_focus_changes_but_not_window_replacement(self):
        other = window([bubble("其他群正文", 170)], selected="其他群")
        initial = window([bubble("一", 170), bubble("二", 200)])
        earlier = window([bubble("更早", 140), bubble("一", 170), bubble("二", 200)])
        first = desktop(("target", initial), ("other", other))
        read = self.read(first, desktop(("other", other), ("target", earlier)))
        self.assertEqual([r["text"] for r in read["rows"]], ["更早", "一", "二"])
        self.assertEqual(self.read(desktop())["status"], "window_unavailable")
        for changed, status in [(desktop(("other", other), ("replacement", earlier)), "history_window_changed"),
                                (desktop(("target", other), ("replacement", earlier)), "chat_mismatch")]:
            with self.subTest(status=status):
                result = self.read(first, changed)
                self.assertEqual((result["status"], result["rows"]), (status, []))

    def test_never_match_body_or_sidebar_previews(self):
        rows = [bubble("课程群", 170), bubble("正文", 220)]
        self.assertEqual(self.read(window(rows, selected="家人", preview="课程群"))["rows"], [])
        spoofed = window(rows, selected=None)
        spoofed["nodes"].insert(0, node("AXStaticText", title="课程群", frame=[0, 60, 140, 20]))
        self.assertEqual(self.read(spoofed)["rows"], [])

    def test_inclusive_start_and_earlier_page_anchor(self):
        older = [bubble("绝不导出", 60), bubble("2020年10月3日 17:00", 90, ""),
                 bubble("2020年10月4日", 100, ""), bubble("10:30", 130, "")]
        older.extend(bubble(f"消息{i}", 150+i*20) for i in range(12))
        later = [bubble(f"消息{i}", 150+(i-8)*20) for i in range(8, 26)]
        result = self.read(window(later), window(older), since="2020-10-04")
        self.assertEqual(result["rows"], [{"kind": "time", "text": "2020年10月3日 17:00"},
                         {"kind": "time", "text": "2020年10月4日"}, {"kind": "time", "text": "10:30"}] +
                         [{"kind": "text", "text": f"消息{i}"} for i in range(26)])
        self.assertFalse(result["partial"])
        self.assertFalse(result["can_continue"])

    def test_boundary_requires_previous_day_and_not_bubble_content(self):
        for label in ["昨天 18:25", "Yesterday 6:25 PM", (date.today() - timedelta(days=1)).strftime("%Y/%m/%d")]:
            with self.subTest(label=label):
                output = self.read(window([bubble(label, 150, ""), bubble("今天 09:00", 230, ""), bubble("今日消息", 300)]),
                                   since=date.today().isoformat())
                self.assertFalse(output["partial"])
        for marker in ["今天 09:00", "2020/13/45", "未知（今天）", "2019/03/25 消息已撤回"]:
            rows = [bubble(marker, 120, ""), bubble("2019/03/25", 280)]
            self.assertTrue(self.read(window(rows), since=date.today().isoformat())["partial"])

    def test_dates_validated_and_current_mode_accepted(self):
        for invalid in ["20", "2025-02-29", "2020-2-1", "2999-01-01"]:
            self.assertEqual(self.read(since=invalid)["status"], "invalid_request")
        self.assertEqual(self.read(window([]), current=True)["status"], "ok")

    def test_no_guessing_gaps_and_repeated_rows(self):
        recent = window([bubble("收到", 180), bubble("收到", 240), bubble("新", 310)])
        for texts in (["旧", "收到", "收到"], ["旧", "中"], ["旧", "收到"]):
            older = window([bubble(v, 150+i*30) for i,v in enumerate(texts)])
            result = self.read(recent, older)
            self.assertTrue(result["partial"])
            self.assertTrue(result["can_continue"])
            self.assertEqual([r["text"] for r in result["rows"]], ["收到", "收到", "新"])
