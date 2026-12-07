"""End-to-end worker and durable retry tests for the dashboard's default history action."""
import tempfile
import threading
import time
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import Mock, patch

from app import Manager
from extractor import ExtractionError
from store import Store


class AllHistoryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = Store(Path(folder.name) / "calendar.sqlite3")
        self.group = "实习通知群"
        self.config = self.store.save_config({**self.store.config(), "groups": [self.group]})
        self.source = Mock()
        self.manager = Manager(self.store, self.source)
        self.enter = {"group": self.group}

    def batch(self, *rows, stop="top", checkpoint=None):
        return dict(reader="ocr", rows=[dict(kind=k, text=t) for k, t in rows],
                    partial=stop != "top", reason="", can_continue=stop != "top",
                    stop_reason=stop, checkpoint=checkpoint)

    def wait(self):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            result = self.manager.snapshot()["history_progress"]
            if not result["running"]:
                self.assertFalse(self.manager.manual_busy)
                return result
            time.sleep(.01)
        self.fail("history job did not finish")

    @patch("app.check_model")
    @patch("app.extract_tasks", return_value=[])
    def test_all_age_and_unknown_dates_reach_ai_once_across_batches(self, model, _):
        latest = self.batch(("time", "2024年11月9日"), ("text", "明天交作业"), ("text", "收到"), ("text", "收到"),
                            stop="batch_limit", checkpoint="one")
        older = self.batch(("text", "无日期仍交给模型"), ("time", "2022年8月1日 09:00"), ("text", "两年前的聊天"))
        self.source.read_history.side_effect = [latest, older, latest, older]
        self.manager.read_history(self.enter)
        result = self.wait()
        self.assertEqual((result["stage"], result["read_count"], result["processed"]), ("done", 5, 5))
        inputs = [c.args[:3] for c in model.call_args_list]
        self.assertEqual(sum(t[0] == "收到" for t in inputs), 2)
        self.assertIn(("无日期仍交给模型", self.group, None), inputs)
        self.assertIn(("明天交作业", self.group, date(2024, 11, 9)), inputs)
        self.assertEqual(self.source.read_history.call_args.kwargs, {"reader": "ocr", "checkpoint": "one"})
        self.manager.read_history(self.enter)
        second = self.wait()
        self.assertEqual(second["duplicates"], 5)
        self.assertEqual(model.call_count, 5)

    @patch("app.check_model")
    @patch("app.extract_tasks")
    def test_model_errors_retry_without_opening_wechat_or_repeating_other_messages(self, model, _):
        self.source.read_history.return_value = self.batch(("text", "第一条"), ("text", "第二条"))
        model.side_effect = [ExtractionError("模型响应异常"), [], []]
        self.manager.read_history(self.enter)
        result = self.wait()
        self.assertEqual((result["done"], result["processed"], result["failed"]), (2, 1, 1))
        self.assertEqual(self.manager.snapshot()["history_pending"][self.group], 1)
        self.manager = Manager(self.store, self.source)
        self.manager.start_history_job(self.enter, retry=True)
        result = self.wait()
        self.assertEqual((result["processed"], result["failed"]), (1, 0))
        self.assertEqual(model.call_args.args[0], model.call_args_list[0].args[0])
        self.source.read_history.assert_called_once()

    @patch("app.check_model")
    @patch("app.extract_tasks", return_value=[])
    def test_interruption_stops_capture_and_keeps_found_messages(self, model, _):
        self.source.read_history.return_value = self.batch(("text", "这页也交给模型"), stop="interrupted")
        self.manager.read_history(self.enter)
        result = self.wait()
        self.assertTrue(result["partial"])
        self.assertTrue(result["can_continue"])
        self.source.read_history.assert_called_once()
        model.assert_called_once()

    def test_background_job_excludes_other_groups_and_duplicate_clicks(self):
        gate = threading.Event()
        def wait_for_page(*args, **kwargs):
            gate.wait(4)
            return self.batch()
        self.source.read_history.side_effect = wait_for_page
        try:
            with self.assertRaises(ValueError):
                self.manager.read_history({"group": "别的群"})
            self.assertTrue(self.manager.read_history(self.enter)["running"])
            self.assertTrue(self.manager.read_history(self.enter)["running"])
            with self.assertRaises(ValueError):
                self.manager.configure(self.config)
        finally:
            gate.set()
        self.wait()
        self.source.read_history.assert_called_once()
