"""Exercise scrolling and cross-page OCR stitching with synthetic screenshots' line geometry."""
from datetime import date, datetime
import json
from pathlib import Path
import random
import subprocess
import sys
import tempfile
import unittest

from history_dates import parse_date_range


def body(text, y, bubble=1):
    return dict(text=text, x=58, y=y, width=145, height=12, confidence=.94, bubble=bubble, divider=False)


def divider(text, y):
    return dict(text=text, x=187, y=y, width=126, height=12, confidence=.99, divider=True)


def nickname(text, y):
    return dict(text=text, x=52, y=y, width=85, height=12, confidence=.98, divider=False)


def page(lines, *, bottom=None, top=None):
    return dict(width=500, height=180, lines=lines, atBottom=bottom, atTop=top)


@unittest.skipUnless(sys.platform == "darwin", "Swift helper is part of the Mac dashboard")
class OCRScanTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.reader = Path(tmp.name) / "ocr"
        root = Path(__file__).parent
        subprocess.run(["/usr/bin/swiftc", "-D", "OCR_FIXTURE", "-module-cache-path", tmp.name + "/cache",
                        str(root / "mac_history_common.swift"), str(root / "mac_ocr_layout.swift"),
                        str(root / "mac_ocr_scan.swift"), "-o", str(cls.reader)], check=True)

    def read(self, pages, since="2025-10-04", *, current=False, checkpoint=None, group="示例群", **opts):
        args = [str(self.reader), group, since]
        if current:
            args.append("current")
        if checkpoint is not None:
            args.append(checkpoint)
        p = subprocess.run(args, input=json.dumps(dict(pages=pages, **opts)), capture_output=True,
                           text=True, check=True, timeout=10)
        return json.loads(p.stdout)

    def test_all_history_partitions_at_whole_bubbles_and_verifies_the_continuation(self):
        items = [body("没有时间的早期通知", 10, 1), divider("2004年7月1日", 40)]
        items += [body(f"完整文字消息{i}", 70+30*i, i+2) for i in range(31)]
        # This bubble straddles the chunk viewport's midpoint.
        for index in (8, 9, 10):
            items[index]["bubble"] = 801
        for index in (16, 17):
            items[index]["text"] = "收到"
        pages = []
        for offset in range(840, -1, -30):
            visible = [dict(row, y=row["y"] - offset) for row in items if offset <= row["y"] < offset + 163]
            pages.append(page(visible, top=offset == 0, bottom=offset == 840))
        first = self.read(pages, since="--all")
        self.assertEqual(first["stop_reason"], "batch_limit", first)
        second = self.read(pages[20:], since="--all", current=True, checkpoint=first["checkpoint"])
        self.assertEqual(second["stop_reason"], "top", second)
        messages = [v["text"] for v in second["rows"] + first["rows"] if v["kind"] == "text"]
        expected = [row["text"] for row in items if "bubble" in row]
        expected[7:10] = ["\n".join(expected[7:10])]
        self.assertEqual(messages, expected)
        changed = self.read(pages[21:], since="--all", current=True, checkpoint=first["checkpoint"])
        self.assertEqual((changed["status"], changed["rows"]), ("history_checkpoint_changed", []))

    def test_checkpoint_tolerates_local_redraw_but_rejects_scroll_window_or_ambiguous_seam(self):
        lines = [body(f"不同的测试通知{i:02}", 10 + i * 24, i + 1) for i in range(32)]
        pages = [page([dict(a, y=a["y"] - dy) for a in lines if 0 <= a["y"] - dy < 158],
                      bottom=dy == 600, top=dy == 0) for dy in range(600, -1, -24)]
        checkpoint = self.read(pages, since="--all")["checkpoint"]
        self.assertLess(len(checkpoint), 12000)
        rest = pages[20:]
        start = rest[0]
        visual_noise = dict(columns=64, height=start["height"], lines=[dict(light=0, dark=0)]*90)

        def resume(lines, group="示例群"):
            varied = dict(start, lines=lines, signature=visual_noise)
            return self.read([varied, *rest[1:]], since="--all", current=True, checkpoint=checkpoint, group=group)

        jitter = [dict(a, y=a["y"]+1) for a in start["lines"]]
        jitter[-1] = dict(jitter[-1], text="某处文字发生变化")
        good = resume(jitter)
        self.assertEqual((good["status"], good.get("stop_reason")), ("ok", "top"), good)
        for bad in [resume([dict(a, y=a["y"]+6) for a in start["lines"]]),
                    resume([dict(a, text="收到") for a in start["lines"]]),
                    resume(jitter, group="第二个群")]:
            self.assertEqual((bad["status"], bad["rows"]), ("history_checkpoint_changed", []))

    def test_all_history_distinguishes_gap_stall_interruption_and_exhaustion(self):
        recent = page([body("没有日期的文字", 20)], bottom=True)
        cases = [([recent], {"rejectScroll": True}, "interrupted"),
                 ([recent], {}, "stalled"),
                 ([recent, page([body("另一页无法对齐", 70)])], {}, "overlap_gap"),
                 ([dict(recent, atTop=True)], {}, "top")]
        for pages, options, expected in cases:
            with self.subTest(stop=expected):
                out = self.read(pages, since="--all", **options)
                self.assertEqual(out["stop_reason"], expected, out)
                self.assertEqual([r["text"] for r in out["rows"]], ["没有日期的文字"])
                self.assertNotIn("checkpoint", out)

    def test_scrolls_multiple_pages_to_inclusive_cutoff_and_reassembles_bubble(self):
        long_message = ["请同学们参加周末活动", "请带上分组用的材料", "本次课程分成三个小组",
                        "下午两点半在礼堂集合", "报名截止时间是明天", "请各组组长收齐回执", "最终场地为第二教学楼"]
        all_lines = [body("不应返回", 2, 5), divider("2025年10月3日 17:00", 18),
                     divider("2025年10月4日 09:00", 40)]
        all_lines += [body(text, 64 + i * 24, 1) for i, text in enumerate(long_message)]
        all_lines += [divider("2025年10月4日 21:00", 238), body("保留单独回复", 262, 2)]
        pages = []
        for index, offset in enumerate([135, 70, 0]):
            visible = []
            for item in all_lines:
                y = item["y"] - offset
                if 0 <= y <= 166:
                    moved = dict(item, y=y)
                    if "bubble" in moved:
                        moved["bubble"] += index * 100
                    visible.append(moved)
            pages.append(page(visible, bottom=index == 0))
        out = self.read(pages)
        self.assertEqual(out["status"], "ok")
        self.assertFalse(out["partial"], out)
        self.assertEqual([r["text"] for r in out["rows"] if r["kind"] == "text"],
                         ["\n".join(long_message), "保留单独回复"])
        selected, unknown = parse_date_range(out["rows"], date(2025, 10, 4), datetime(2025, 10, 6))
        self.assertEqual(unknown, 0)
        self.assertEqual([m["sent_at"] for m in selected], ["2025-10-04T09:00:00", "2025-10-04T21:00:00"])

    def test_body_date_is_never_a_divider_and_leading_clock_is_unconfirmed(self):
        first = page([divider("14:08", 15), body("2020年12月1日", 57), body("活动14:30开始", 79)], top=True)
        out = self.read([first], current=True)
        self.assertTrue(out["partial"])
        self.assertEqual([r["text"] for r in out["rows"] if r["kind"] == "time"], ["14:08"])
        selected, unknown = parse_date_range(out["rows"], date(2025, 10, 4), datetime(2025, 10, 6))
        self.assertEqual((selected, unknown), ([], 1))

    def test_takes_latest_first_unless_user_selects_continue(self):
        pages = [page([divider("2025年10月3日", 12), divider("2025年10月4日", 45),
                       body("最新可见活动", 96)], bottom=True),
                 page([divider("2025年10月3日", 18), divider("2025年10月4日", 53),
                       body("停留处的活动", 101)])]
        for current, expected in ((False, "最新可见活动"), (True, "停留处的活动")):
            out = self.read(pages, current=current, startIndex=1)
            self.assertEqual(out["rows"][-1]["text"], expected)

    def test_gap_and_ambiguous_repeated_short_text_keep_confirmed_batch_only(self):
        recent = page([body("收到", 20, 1), body("收到", 55, 2)], bottom=True)
        for old in [page([body("无重叠项", 15)]),
                    page([body("前面", 30, 3), body("收到", 80, 4), body("收到", 115, 5)])]:
            out = self.read([recent, old])
            self.assertTrue(out["partial"])
            self.assertTrue(out["can_continue"])
            self.assertEqual([r["text"] for r in out["rows"]], ["收到", "收到"])

    def test_visual_overlap_joins_repeated_replies_and_image_only_seams(self):
        # Sampled every two points. The older view starts 30 sample rows earlier.
        rng = random.Random(23)
        pattern = []
        for _ in range(120):
            light = rng.getrandbits(32)
            pattern.append(dict(light=light, dark=rng.getrandbits(32) & ~light))
        periodic = (pattern[:11] * 11)[:120]
        for with_replies in (True, False):
            recent_replies = [body("收到", 20, 1), body("收到", 60, 2)] if with_replies else []
            older_replies = [body("收到", 80, 9), body("收到", 120, 10)] if with_replies else []
            recent = page([*recent_replies, body("最新通知", 145, 3)], bottom=True)
            older = page([divider("2025年10月3日", 2), divider("2025年10月4日", 23),
                          body("较早的通知", 43, 8), *older_replies])
            for confirmed, edges in ((True, pattern), (False, periodic)):
                with self.subTest(replies=with_replies, unique_texture=confirmed):
                    recent["signature"] = dict(columns=64, height=180, lines=edges[30:])
                    older["signature"] = dict(columns=64, height=180, lines=edges[:90])
                    out = self.read([recent, older])
                    self.assertEqual(out["status"], "ok")
                    self.assertEqual(out["partial"], not confirmed, out)
                    self.assertEqual(out["can_continue"], not confirmed, out)
                    text = [r["text"] for r in out["rows"] if r["kind"] == "text"]
                    self.assertEqual(text, (["较早的通知"] if confirmed else []) +
                                     (["收到", "收到"] if with_replies else []) + ["最新通知"])

    def test_unique_nickname_and_its_short_reply_corroborate_sparse_overlap(self):
        recent = page([nickname("同学昵称示意", 18), body("交表", 46), body("最新回复", 147, 2)], bottom=True)
        old = page([divider("2025年10月3日", 8), divider("2025年10月4日", 40),
                    nickname("同学昵称示意", 78), body("交表", 106, 90)])
        out = self.read([recent, old])
        self.assertFalse(out["partial"], out)
        self.assertEqual([r["text"] for r in out["rows"] if r["kind"] == "text"], ["交表", "最新回复"])

    def test_unrelated_repeated_or_misaligned_nicknames_do_not_join_short_replies(self):
        recent = page([nickname("同学昵称示意", 18), body("交表", 46)], bottom=True)
        for labels, reply in [
            ([nickname("同学昵称示意", 78)], "接龙"),
            ([nickname("另一个同学", 78)], "交表"),
            ([nickname("同学昵称示意", 18), nickname("同学昵称示意", 78)], "交表"),
            ([nickname("同学昵称示意", 70)], "交表"),
            ([dict(nickname("同学昵称示意", 78), confidence=.4)], "交表"),
        ]:
            with self.subTest(labels=labels, reply=reply):
                old = page([divider("2025年10月3日", 3), *labels, body(reply, 106, 90)])
                out = self.read([recent, old])
                self.assertTrue(out["can_continue"])
                self.assertEqual([r["text"] for r in out["rows"]], ["交表"])

    def test_distinct_unclassified_lines_identify_one_displacement(self):
        labels = [nickname("第一项", 22), nickname("第二项", 52), nickname("第三项", 82)]
        recent = page([*labels, body("最新文字", 147)], bottom=True)
        shifted = [dict(line, y=line["y"] + 60, divider=None) for line in labels]
        old = page([divider("2025年10月3日", 3), divider("2025年10月4日", 22),
                    body("上方的文字", 42), *shifted])
        out = self.read([recent, old])
        self.assertFalse(out["partial"], out)
        self.assertEqual([r["text"] for r in out["rows"] if r["kind"] == "text"], ["上方的文字", "最新文字"])
        for changes in [
            [*shifted, dict(shifted[0], y=55)],
            [*shifted[:2], dict(shifted[2], y=shifted[2]["y"] - 10)],
            [dict(shifted[0], confidence=.5), *shifted[1:]],
        ]:
            with self.subTest(changes=changes):
                out = self.read([recent, page([*old["lines"][:3], *changes])])
                self.assertTrue(out["can_continue"], out)
                self.assertEqual(out["rows"], [dict(kind="text", text="最新文字")])

    def test_long_distinct_caption_and_short_bubble_agree_despite_repeated_metadata(self):
        caption = nickname("详细安排请参见上面的说明", 18)
        repeated = dict(nickname("反复出现的群昵称", 42), confidence=.5)
        recent = page([caption, repeated, body("交表", 70), body("最近一条", 149, 2)], bottom=True)
        old = page([divider("2025年10月3日", 3), divider("2025年10月4日", 21),
                    dict(repeated, y=58), dict(caption, y=78, divider=None), dict(repeated, y=102),
                    body("交表", 130, 5)])
        out = self.read([recent, old])
        self.assertFalse(out["partial"], out)
        self.assertEqual([r["text"] for r in out["rows"] if r["kind"] == "text"], ["交表", "最近一条"])
        old["lines"][-1]["y"] -= 9
        self.assertTrue(self.read([recent, old])["can_continue"])

    def test_geometric_seam_rejects_conflicting_bubble_ids(self):
        recent = page([nickname("图文说明", 15), body("其一", 45), body("其二", 82, 2)], bottom=True)
        old = page([divider("2025年10月3日", 3), nickname("图文说明", 75),
                    dict(body("其一", 105, 9), divider=None), dict(body("其二", 142, 9), divider=None)])
        out = self.read([recent, old])
        self.assertTrue(out["can_continue"], out)
        self.assertEqual([r["text"] for r in out["rows"]], ["其一", "其二"])

    def test_unverified_bottom_is_reported_even_when_lower_bound_is_found(self):
        sample = page([divider("2025年10月3日", 20), divider("2025年10月4日 10:00", 52),
                       body("达到了起始日期", 95)])
        out = self.read([sample])
        self.assertTrue(out["partial"])
        self.assertFalse(out["can_continue"])
        self.assertIn("最新一页", out["reason"])

    def test_latest_media_only_page_does_not_hide_earlier_text(self):
        older = page([divider("2025年10月3日 18:00", 18), divider("2025年10月4日 09:00", 54),
                      body("上方有活动通知", 98)])
        out = self.read([page([], bottom=True), older])
        self.assertEqual(out["rows"][-1]["text"], "上方有活动通知")
        self.assertTrue(out["partial"])
        self.assertFalse(out["can_continue"])
        self.assertIn("无可辨认文字", out["reason"])

    def test_capture_or_identity_failure_mid_read_returns_no_messages(self):
        recent = page([body("群内活动", 24)], bottom=True)
        out = self.read([recent, recent], failAt=1)
        self.assertNotEqual(out["status"], "ok")
        self.assertEqual(out["rows"], [])

    def test_future_dates_invalid_and_blocked_scroll_can_continue(self):
        recent = page([body("本次记录", 18)], bottom=True)
        self.assertEqual(self.read([recent], since="2080-01-01")["status"], "invalid_request")
        out = self.read([recent], rejectScroll=True)
        self.assertTrue(out["partial"])
        self.assertTrue(out["can_continue"])
