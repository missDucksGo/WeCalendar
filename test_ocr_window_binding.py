"""Test capture-window selection with synthetic window metadata only."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


DRIVER = """
import Foundation
struct Surface: Decodable {
    let x: Double
    let layer: Int
    let sc: String
    let cg: String
}
struct AX: Decodable {
    let x: Double
    let title: String
}
struct Input: Decodable {
    let screen: [Surface]
    let ax: [AX]
    let recover: Bool?
    let mainIndex: Int?
}
func frame(_ x: Double) -> CGRect { CGRect(x: x, y: 80, width: 600, height: 500) }
let input = try JSONDecoder().decode(Input.self, from: FileHandle.standardInput.readDataToEndOfFile())
do {
    let screen = input.screen.map {
        OCRWindowMetadata(frame: frame($0.x), layer: $0.layer, screenTitle: $0.sc, serverTitle: $0.cg)
    }
    let ax = input.ax.map { OCRAXMetadata(frame: frame($0.x), title: $0.title) }
    if input.recover == true {
        print(try ocrRecoveryWindow(titles: ax.map { $0.title }, mainIndex: input.mainIndex, group: "测试群"))
    } else {
        let result = try bindOCRWindow(screen, ax: ax, group: "测试群")
        print(result.screenIndex, result.axIndex, result.shared)
    }
} catch let failure as CaptureFailure {
    print(failure.status)
}
"""


def window(x, sc="", cg="", layer=0):
    return dict(x=x, layer=layer, sc=sc, cg=cg)


def label(x, title):
    return dict(x=x, title=title)


@unittest.skipUnless(sys.platform == "darwin", "uses macOS frameworks")
class WindowBindingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        path = Path(tmp.name)
        root = Path(__file__).resolve().parent
        (path / "main.swift").write_text(DRIVER)
        cls.bin = path / "test"
        subprocess.run(["/usr/bin/swiftc", "-module-cache-path", str(path / "cache"),
                        str(root / "mac_history_common.swift"), str(root / "mac_ocr_layout.swift"),
                        str(root / "mac_ocr_capture.swift"), str(path / "main.swift"), "-o", str(cls.bin)],
                       check=True)

    def bind(self, surfaces, accessibility, **options):
        return subprocess.check_output([str(self.bin)], text=True,
                                       input=json.dumps(dict(screen=surfaces, ax=accessibility, **options))).strip()

    def test_recovery_prefers_unique_detached_or_actual_main(self):
        windows = [label(0, "微信"), label(100, "测试群（39）"), label(200, "“测试群”的群公告")]
        self.assertEqual(self.bind([], windows, recover=True, mainIndex=0), "1")
        self.assertEqual(self.bind([], windows[:1], recover=True, mainIndex=0), "0")
        self.assertEqual(self.bind([], windows + [label(300, "测试群")], recover=True, mainIndex=0), "ambiguous_chat")

    def test_recovery_does_not_raise_a_similar_title_or_inferred_main(self):
        windows = [label(0, "测试群二"), label(100, "微信"), label(200, "“测试群”的群公告")]
        for main in (None, 0, 2):
            self.assertEqual(self.bind([], windows, recover=True, mainIndex=main), "ocr_window_missing")

    def test_prefer_exact_detached_to_main_and_ignore_announcements(self):
        windows = [window(0, "微信", "微信"), window(100, "测试群", "测试群"), window(200, "群公告", "群公告")]
        ax = [label(200, "群公告"), label(0, "微信"), label(100, "测试群")]
        self.assertEqual(self.bind(windows, ax), "1 2 false")
        self.assertEqual(self.bind(windows[:1], ax[1:2]), "0 0 true")

    def test_titleless_capture_and_pinned_surface_require_ax_name(self):
        self.assertEqual(self.bind([window(100, layer=3)], [label(101, "测试群 (42)")]), "0 0 false")
        self.assertEqual(self.bind([window(100, sc="测试群")], [label(100, "")]), "ocr_window_missing")
        self.assertEqual(self.bind([window(100, sc="测试群", cg="测试群", layer=3)], [label(100, "")]),
                         "ocr_window_missing")

    def test_discard_contradictions_and_ambiguous_frames(self):
        self.assertEqual(self.bind([window(0, sc="测试群", cg="其他群")], [label(0, "测试群")]),
                         "ocr_window_missing")
        self.assertEqual(self.bind([window(0), window(0, "其他群", "其他群")], [label(0, "测试群")]),
                         "ambiguous_chat")
        self.assertEqual(self.bind([window(0), window(100)], [label(0, "测试群"), label(100, "测试群")]),
                         "ambiguous_chat")

    def test_named_capture_has_no_scrollable_ax_peer(self):
        self.assertEqual(self.bind([window(0, "测试群", "测试群")], [label(30, "其他群")]),
                         "ocr_scroll_window_unverified")
