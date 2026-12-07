"""Check the OCR layout against synthetic observations; no window access."""
import json
from pathlib import Path
import random
import subprocess
import sys
import tempfile
import unittest


def line(text, x, y, width, *, bubble=None, divider=None, confidence=0.98, height=14):
    return dict(text=text, x=x, y=y, width=width, height=height, confidence=confidence,
                bubble=bubble, divider=divider)


@unittest.skipUnless(sys.platform == "darwin", "uses the macOS Swift toolchain")
class OCRLayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.root = Path(temp.name)
        harness = cls.root / "main.swift"
        harness.write_text("""
import Foundation
let data = FileHandle.standardInput.readDataToEndOfFile()
if CommandLine.arguments.contains("--offset") {
    struct Viewports: Decodable {
        let older, recent: [UInt8]
        let columns, rows: Int
        let height: Double
        func signature(_ pixels: [UInt8]) -> OCRScrollSignature {
            OCRScrollSignature(grayscale: pixels, columns: columns, rows: rows, height: height)
        }
    }
    let input = try JSONDecoder().decode(Viewports.self, from: data)
    let older = input.signature(input.older), recent = input.signature(input.recent)
    if CommandLine.arguments.contains("--unchanged") {
        FileHandle.standardOutput.write(try JSONEncoder().encode(older.looksUnchanged(from: recent)))
    } else {
        FileHandle.standardOutput.write(try JSONEncoder().encode(older.confirmedOffset(fromRecent: recent)))
    }
} else {
    let page = try JSONDecoder().decode(OCRPage.self, from: data)
    FileHandle.standardOutput.write(try JSONEncoder().encode(ocrRows(page)))
}
""", encoding="utf-8")
        src = Path(__file__).resolve().parent
        cls.binary = cls.root / "read-layout"
        subprocess.run(["/usr/bin/swiftc", "-module-cache-path", str(cls.root / "cache"),
                        str(src / "mac_history_common.swift"), str(src / "mac_ocr_layout.swift"),
                        str(harness), "-o", str(cls.binary)], check=True)

    def read(self, *lines):
        page = {"width": 600, "height": 1000, "lines": lines}
        output = subprocess.check_output([self.binary], input=json.dumps(page).encode())
        return [(row["kind"], row["text"]) for row in json.loads(output)]

    def offset(self, older, recent, *options):
        data = dict(older=sum(older, []), recent=sum(recent, []), columns=len(older[0]),
                    rows=len(older), height=2 * len(older))
        return json.loads(subprocess.check_output([self.binary, "--offset", *options], input=json.dumps(data).encode()))

    def test_visual_alignment_requires_moving_distinctive_texture(self):
        rng = random.Random(93)
        scene = [[35] * 80 for _ in range(160)]
        for top in range(3, 150, 9):
            for x in range(rng.randrange(8, 17), rng.randrange(34, 67)):
                for y in range(top, top + rng.randrange(1, 5)):
                    scene[y][x] = rng.randrange(90, 180)
        self.assertEqual(self.offset(scene[:120], scene[29:149]), 58)
        blended = [[(a + b) // 2 for a, b in zip(upper, lower)]
                   for upper, lower in zip(scene[29:149], scene[30:150])]
        self.assertLessEqual(abs(self.offset(scene[:120], blended) - 59), 1)
        self.assertIsNone(self.offset(scene[:120], scene[:120]))
        self.assertTrue(self.offset(scene[:120], scene[:120], "--unchanged"))
        self.assertIsNone(self.offset(scene[29:149], scene[:120]))
        blank = [[35] * 80] * 120
        self.assertIsNone(self.offset(blank, blank))
        self.assertFalse(self.offset(blank, blank, "--unchanged"))
        repeated = scene[:12] * 14
        self.assertIsNone(self.offset(repeated[:120], repeated[29:149]))

    def test_message_time_vs_activity_time_and_two_distinct_balloons(self):
        rows = self.read(
            line("昨天 14:08", 266, 26, 68, divider=True),
            line("群成员昵称", 80, 65, 61, divider=False),
            line("活动通知", 86, 91, 80, bubble=7, divider=False),
            line("明天", 284, 115, 32, bubble=7, divider=True),
            line("14:30", 280, 135, 40, bubble=7, divider=True),
            line("教室213", 86, 160, 70, bubble=7),
            line("另一位群成员", 80, 200, 83, divider=False),
            line("收到", 88, 226, 30, bubble=8),
        )
        self.assertEqual(rows, [("time", "昨天 14:08"), ("text", "活动通知\n明天\n14:30\n教室213"), ("text", "收到")])

    def test_confidence_and_uncertain_background_do_not_create_timestamps(self):
        self.assertEqual(self.read(line("12月1日", 277, 10, 46, divider=None),
                                   line("09:30", 280, 32, 40, divider=True, confidence=0.41),
                                   line("明天中午开会", 85, 62, 90, bubble=7)),
                         [("time", ""), ("time", ""), ("text", "明天中午开会")])
        self.assertEqual(self.read(line("12月1日", 45, 10, 46, divider=True),
                                   line("12月1日", 277, 62, 46, divider=False)), [])

    def test_split_observations_share_the_same_baseline_and_cjk_typography(self):
        self.assertEqual(self.read(line("09：30", 298, 22, 42, divider=True),
                                   line("昨 天", 259, 20, 31, divider=True),
                                   line("请提交", 78, 70, 42, bubble=1),
                                   line("报告", 123, 71, 28, bubble=1),
                                   line("时间", 79, 92, 30, bubble=1)),
                         [("time", "昨天 09:30"), ("text", "请提交报告\n时间")])

    def test_region_order_not_derived_from_mapping_or_ocr_order(self):
        self.assertEqual(self.read(line("second", 82, 184, 60, bubble=1),
                                   line("18:05", 279, 140, 42, divider=True),
                                   line("first", 88, 100, 50, bubble=15)), [
                                       ("text", "first"), ("time", "18:05"), ("text", "second")])

    def test_english_fragments_of_one_line_keep_word_boundary(self):
        self.assertEqual(self.read(line("report", 124, 111, 40, bubble=8),
                                   line("test", 86, 110, 30, bubble=8)), [("text", "test report")])
