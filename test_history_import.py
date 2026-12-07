"""Exercise history preview, selection and idempotent imports without opening WeChat."""
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import Mock, patch

from app import Manager, NoticeSource, SourceError
from extractor import ExtractionError
from store import Store

GROUP = "历史测试群"
ROWS = [{"kind": "text", "text": "日期无法确定"},
        {"kind": "time", "text": "2025年12月1日 15:00"},
        {"kind": "text", "text": "早于所选范围"},
        {"kind": "time", "text": "2025年12月3日"},
        {"kind": "text", "text": "请明天交图"},
        {"kind": "time", "text": "2025年12月3日 09:00"},
        {"kind": "text", "text": "请明天交稿"}]
TASK = {"title": "提交样稿", "start": "2025-12-04", "all_day": True, "end": None}


class ImportHistoryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.reader = Mock()
        self.reader.read_history.return_value = {
            "status": "ok", "rows": ROWS, "partial": True, "can_continue": True, "reason": "仅当前页"}
        self.store = Store(Path(temp.name) / "test.sqlite3")
        self.manager = Manager(self.store, self.reader)
        self.config = self.store.save_config({**self.store.config(), "groups": [GROUP]})

    def read(self):
        return self.manager.read_history({"group": GROUP, "since": "2025-12-03"})

    def submit(self, preview, ids=("1",)):
        return self.manager.import_history({"token": preview["token"], "items": [
            {"id": key, "sent_at": "2025-12-03T09:00", "text": "应忽略客户端正文"} for key in ids]})

    def test_continue_only_on_request_with_same_inclusive_date(self):
        first = self.read()
        self.reader.read_history.assert_called_once_with(GROUP, date(2025, 12, 3), False)
        continued = self.manager.read_history({"group": GROUP, "since": first["since"], "from_current": True})
        self.reader.read_history.assert_called_with(GROUP, date(2025, 12, 3), True)
        self.assertEqual(continued["since"], first["since"])
        self.assertNotEqual(continued["token"], first["token"])
        with self.assertRaises(ValueError):
            self.submit(first)

    def test_window_check_is_read_only_and_keeps_preview(self):
        first = self.read()
        self.reader.check_window.return_value = "已定位"
        self.assertEqual(self.manager.check_window({"group": GROUP}), "已定位")
        self.assertEqual(self.manager.history_preview.token, first["token"])
        self.reader.check_window.assert_called_once_with(GROUP)
        self.reader.read_history.assert_called_once()
        with self.assertRaises(ValueError):
            self.manager.check_window({"group": "未配置"})
        self.reader.check_window.assert_called_once()

    def test_ocr_keeps_uncertain_dates_for_manual_confirmation(self):
        self.reader.read_history.return_value["reader"] = "ocr"
        preview = self.read()
        self.assertEqual(preview["reader"], "ocr")
        self.assertEqual(preview["messages"][0]["day"], "")
        self.assertEqual(preview["messages"][0]["sent_at"], "")
        self.assertIn("日期待核对", preview["notice"])
        self.assertNotIn("早于所选范围", [row["text"] for row in preview["messages"]])
        with self.assertRaises(ValueError):
            self.manager.import_history({"token": preview["token"], "items": [{"id": "0", "sent_at": ""}]})

    @patch("app.extract_tasks", return_value=[TASK])
    def test_preview_is_local_only_then_selected_source_is_used_once(self, extract):
        first = self.read()
        self.assertEqual([row["sent_at"] for row in first["messages"]], ["", "2025-12-03T09:00:00"])
        self.assertTrue(first["partial"])
        self.assertTrue(first["can_continue"])
        self.assertEqual(first["since"], "2025-12-03")
        self.assertEqual(first["messages"][0]["day"], "2025-12-03")
        self.assertIn("1 条无法判定所属日期", first["notice"])
        self.assertEqual(self.store.events(), [])
        self.assertEqual(self.store.pending(self.config), 0)
        extract.assert_not_called()
        self.assertFalse(self.submit(first)["failed"])
        self.assertEqual(extract.call_args.args[0], "请明天交稿")
        self.assertEqual(self.store.events()[0]["start"], "2025-12-04")
        with self.assertRaises(ValueError):
            self.submit(first)
        self.assertIn("跳过", self.submit(self.read())["message"])
        extract.assert_called_once()

    @patch("app.extract_tasks")
    def test_protected_selection_and_settings_changes(self, extract):
        for group, since in [("非目标群", "2025-12-03"), (GROUP, None), (GROUP, "2099-01-01"), (GROUP, "2025-02-31")]:
            with self.assertRaises(ValueError):
                self.manager.read_history({"group": group, "since": since})
        self.reader.read_history.assert_not_called()
        preview = self.read()
        for key, stamp in [("3", "2025-12-03T10:00"), ("0", ""), ("1", "2099-01-01T00:00"), ("1", "2025-12-02T23:59")]:
            with self.assertRaises(ValueError):
                self.manager.import_history({"token": preview["token"], "items": [{"id":key,"sent_at":stamp}]})
        self.manager.configure({**self.config, "provider": "ollama", "model": "qwen2.5:7b"})
        with self.assertRaises(ValueError):
            self.submit(preview)
        extract.assert_not_called()

    @patch("app.extract_tasks", side_effect=[[TASK], ExtractionError("暂时断线"), []])
    def test_partial_retry_only_processes_unsaved_items(self, extract):
        preview = self.read()
        result = self.submit(preview, ("0", "1"))
        self.assertEqual(result["failed"], ["1"])
        self.assertIn("暂时断线", result["message"])
        self.assertEqual(len(self.store.events()), 1)
        self.assertFalse(self.submit(preview)["failed"])
        self.assertEqual(extract.call_count, 3)
        self.assertIsNone(self.manager.snapshot()["history_progress"])

    @patch("app.extract_tasks", return_value=[dict(TASK, start="not-a-date")])
    def test_failed_save_can_be_retried(self, extract):
        preview = self.read()
        self.assertEqual(self.submit(preview)["failed"], ["1"])
        extract.return_value = [TASK]
        self.assertFalse(self.submit(preview)["failed"])
        self.assertEqual(len(self.store.events()), 1)


class HistoryFallbackTests(unittest.TestCase):
    sample = {"status": "ok", "rows": ROWS, "partial": False, "reason": "", "can_continue": False}

    @patch("app.platform.mac_ver", return_value=("14.0", (), "arm64"))
    def test_collapsed_chat_automatically_uses_local_ocr(self, _):
        source = NoticeSource(Path("."))
        with patch.object(source, "_run_helper", side_effect=[SourceError("chat_controls_unavailable", ""), self.sample]) as run:
            data = source.read_history(GROUP, date(2025, 12, 3), True)
        self.assertEqual(data["reader"], "ocr")
        self.assertEqual([call.args[1] for call in run.call_args_list], ["wechat-history-reader", "wechat-ocr-reader"])
        self.assertEqual(run.call_args.args[2], [GROUP, "2025-12-03", "current"])

    def test_existing_accessible_chat_and_permission_error(self):
        source = NoticeSource(Path("."))
        with patch.object(source, "_run_helper", return_value=self.sample) as run:
            self.assertEqual(source.read_history(GROUP, date(2025, 12, 3), False)["reader"], "accessibility")
            run.assert_called_once()
        with patch.object(source, "_run_helper", side_effect=SourceError("accessibility_denied", "")) as run:
            with self.assertRaises(SourceError):
                source.read_history(GROUP, date(2025, 12, 3), False)
            run.assert_called_once()

    def test_window_missing_before_read_uses_ocr_but_lost_binding_stops(self):
        source = NoticeSource(Path("."))
        with patch.object(source, "_run_helper", side_effect=SourceError("window_unavailable", "")), \
                patch.object(source, "_ocr", return_value=self.sample) as ocr:
            self.assertEqual(source.read_history(GROUP, date(2025, 12, 3), False)["reader"], "ocr")
            ocr.assert_called_once_with([GROUP, "2025-12-03"], 210)
        with patch.object(source, "_run_helper", side_effect=SourceError("history_window_changed", "")), \
                patch.object(source, "_ocr") as ocr:
            with self.assertRaises(SourceError):
                source.read_history(GROUP, date(2025, 12, 3), False)
            ocr.assert_not_called()
