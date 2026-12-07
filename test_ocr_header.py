"""Verify group-header matching using OCR observations, independent of live chats."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


def box(text, x=150, y=12, width=85, confidence=.9):
    return dict(text=text, x=x, y=y, width=width, confidence=confidence)


@unittest.skipUnless(sys.platform == "darwin", "uses Apple's OCR framework")
class OCRHeaderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        path = Path(temp.name)
        main = path / "main.swift"
        main.write_text("""
import Foundation

struct Observation: Decodable {
    let text: String
    let x, y, width, confidence: Double
    var box: TextBox {
        TextBox(text: text, rect: CGRect(x: x, y: y, width: width, height: 16), confidence: confidence)
    }
}
struct Input: Decodable {
    let group: String
    let first, second: [Observation]
}

let input = try JSONDecoder().decode(Input.self, from: FileHandle.standardInput.readDataToEndOfFile())
if let first = readChatHeader(input.first.map { $0.box }, group: input.group) {
    if first.confidence >= 0.55 { print("strong") }
    else if let second = readChatHeader(input.second.map { $0.box }, group: input.group),
            corroboratesChatHeader(first, second) { print("corroborated") }
    else { print("unverified") }
} else { print("unverified") }
""", encoding="utf-8")
        src = Path(__file__).parent.resolve()
        cls.binary = path / "header"
        subprocess.run(["/usr/bin/swiftc", "-module-cache-path", str(path / "cache"),
                        str(src / "mac_history_common.swift"), str(src / "mac_ocr_layout.swift"),
                        str(src / "mac_ocr_capture.swift"), str(main), "-o", str(cls.binary)], check=True)

    def classify(self, first, second=(), group="药学4班"):
        data = json.dumps(dict(first=first, second=second, group=group)).encode()
        return subprocess.check_output([self.binary], input=data).decode().strip()

    def test_low_confidence_dark_header_requires_corroboration(self):
        # Scores observed on the actual header crop and its contrast inversion.
        original = [box("药学4班（39）", confidence=.30)]
        self.assertEqual(self.classify(original, [box("药学4班 (39)", y=13, confidence=.50)]), "corroborated")
        self.assertEqual(self.classify(original, []), "unverified")
        self.assertEqual(self.classify(original, [box("药学4班 (38)")]), "unverified")
        self.assertEqual(self.classify(original, [box("药学4班 (39)", x=180)]), "unverified")

    def test_separate_observations_require_adjacent_count_on_same_line(self):
        name = box("药学4班", width=53)
        self.assertEqual(self.classify([name, box("（39）", x=206, width=25)]), "strong")
        self.assertEqual(self.classify([name, box("(39)", x=224, width=25)]), "unverified")
        self.assertEqual(self.classify([name, box("(39)", x=206, y=20, width=25)]), "unverified")
        self.assertEqual(self.classify([name]), "unverified")

    def test_preserves_distinct_names_and_rejects_ambiguous_layout(self):
        self.assertEqual(self.classify([box("药学 4 班 (39)")]), "unverified")
        self.assertEqual(self.classify([box("药学 4 班 (39)")], group="药学 4 班"), "strong")
        self.assertEqual(self.classify([box("新", x=133, width=14), box("药学4班（39）")]), "unverified")
        self.assertEqual(self.classify([box("药学4班 (39)"), box("药学4班 (39)", x=335)]), "unverified")
