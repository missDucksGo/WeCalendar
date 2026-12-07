"""Exercise the same monitor and import paths as the local dashboard using fixtures."""
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from app import Manager
from store import Store

TASK = {"title": "提交样稿", "start": "2026-12-08T18:00:00", "end": None, "all_day": False}
COPIED_CHAT = ("小林 2026-12-05 14:08\n请明天提交样稿。\n请在系统中提交。\n\n"
               "小周 2026-12-06 09:20\n明天开读书会。")


def notice(identifier, group="测试群"):
    return {"id": identifier, "group": group, "text": "请在12月8日18:00前提交样稿"}


class MonitorTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = Store(Path(directory.name) / "test.db")
        self.source = Mock()
        self.manager = Manager(self.store, self.source)
        self.settings = {"groups": ["测试群"], "provider": "ollama", "model": "test", "calendar": "测试日历"}
        self.manager.configure(self.settings)

    def test_live_notifications_and_calendar(self):
        first = threading.Event()
        def sample(groups):
            if not first.is_set():
                first.set()
                return {"notifications": [notice("old")]}
            return {"notifications": [notice("old"), notice("new"), notice("other", "其他群")]}
        self.source.sample.side_effect = sample
        with patch("app.check_model"), patch("app.extract_tasks", return_value=[TASK]) as extract, patch("app.upsert_event") as writer:
            self.manager.start()
            try:
                deadline = time.monotonic() + 6
                while time.monotonic() < deadline:
                    events = self.store.events()
                    if events and events[0]["sync"] == "synced":
                        break
                    time.sleep(0.04)
                self.assertEqual(len(events), 1)
                self.assertEqual(events[0]["sync"], "synced")
                self.assertEqual(self.manager.snapshot()["monitor"]["matched"], 1)
                extract.assert_called_once()
                writer.assert_called_once()
            finally:
                self.manager.stop()
                while self.manager.snapshot()["monitor"]["state"] != "stopped" and time.monotonic() < deadline + 2:
                    time.sleep(0.04)

    def test_import_retries_without_duplicate_or_reaching_other_group(self):
        data = {"group": "测试群", "text": "明天交样稿", "sent_at": "2026-12-07T09:00"}
        with patch("app.extract_tasks", return_value=[TASK]) as extract, patch("app.upsert_event", side_effect=OSError("模拟失败")):
            self.assertIn("失败", self.manager.manual(data))
            self.assertEqual(extract.call_args.args[2].day, 7)
            with self.assertRaises(ValueError):
                self.manager.manual(dict(data, group="另一个群"))
            self.assertEqual(extract.call_count, 1)
        event = self.store.events()[0]
        self.assertEqual(event["sync"], "error")
        with patch("app.upsert_event") as writer:
            self.manager.retry({"id": event["id"]})
            with self.assertRaises(ValueError):
                self.manager.retry({"id": event["id"]})
            writer.assert_called_once()
        self.assertEqual(self.store.events()[0]["sync"], "synced")

    def test_copied_chat_uses_each_original_timestamp_and_supports_partial_retry(self):
        data = {"group": "测试群", "text": COPIED_CHAT, "sent_at": "2026-12-01T05:10"}
        with patch("app.extract_tasks", side_effect=[[TASK], RuntimeError("模型断线"), []]) as extract, \
                patch("app.upsert_event") as write:
            first = self.manager.manual(data)
            self.assertEqual(first["failed"], [2])
            self.assertIn("模型断线", first["message"])
            self.assertFalse(self.manager.manual(data)["failed"])
            self.assertFalse(self.manager.manual(data)["failed"])
            self.assertEqual([(c.args[0], c.args[2].strftime("%m-%d %H:%M")) for c in extract.call_args_list],
                             [("请明天提交样稿。\n请在系统中提交。", "12-05 14:08"),
                              ("明天开读书会。", "12-06 09:20"), ("明天开读书会。", "12-06 09:20")])
            write.assert_called_once()
            self.assertEqual(len(self.store.events()), 1)

    def test_plain_paste_with_unknown_send_time_passes_no_invented_reference(self):
        with patch("app.extract_tasks", return_value=[]) as extract:
            self.assertIn("没有识别到", self.manager.manual({"group": "测试群", "text": "明天交样稿"}))
            self.assertIsNone(extract.call_args.args[2])

    def test_clock_only_records_remain_importable_and_pending_tasks_can_be_reopened(self):
        pending_task = {"title": "交样稿", "when": "明天"}
        def extract(text, group, stamp, model, provider, *, unresolved=None, undated=None):
            if "明天" in text and stamp is None:
                unresolved.append(pending_task)
                return []
            return [TASK]

        payload = {"group": "测试群", "text": "小林 09:00\n明天交样稿\n小周 11:00\n12月8日的通知（详见附件）"}
        with patch("app.extract_tasks", side_effect=extract) as mocked, patch("app.upsert_event") as write:
            first = self.manager.manual(payload)
            self.assertEqual(first["unresolved"], [pending_task])
            self.assertEqual([call.args[2] for call in mocked.call_args_list], [None, None])
            self.assertEqual(self.manager.manual(payload)["unresolved"], [pending_task])
            self.assertEqual(mocked.call_count, 3)
            resolved = self.manager.manual(dict(payload, sent_at="2026-12-07"))
            self.assertFalse(resolved["unresolved"])
            self.assertEqual([call.args[2].hour for call in mocked.call_args_list[-2:]], [9, 11])
            write.assert_called_once()

    def test_three_line_deadline_reply_reuses_dates_and_can_be_reviewed_after_a_retry(self):
        text = ("小甲\n2026/10/14 14:08\n[Sticker]\n\n"
                "小乙\n2026/10/14 14:12\n请问读书报告的截止日期是哪一天？\n\n"
                "小甲\n2026/10/14 14:20\n11月10日")
        data = {"group": "测试群", "text": text}
        with patch("app.extract_tasks", return_value=[]) as extract, patch("app.upsert_event") as write:
            first = self.manager.manual(data)
            self.assertEqual(extract.call_count, 2)
            self.assertIn("另有 1 条图片或表情占位", first["message"])
            self.assertEqual([e["start"] for e in first["scheduled"]], ["2026-11-10"])
            self.assertTrue(first["scheduled"][0]["all_day"])
            self.assertIn("读书报告", first["scheduled"][0]["title"])
            self.assertEqual(self.manager.manual(data)["scheduled"], first["scheduled"])
            self.assertEqual(extract.call_count, 2)
            write.assert_called_once()

    def test_deadline_answer_resolves_only_the_named_assignment(self):
        def extract(text, group, stamp, model, provider, *, unresolved, undated):
            if "已发布" in text:
                undated.extend([{"title": "完成练习A", "when": ""}, {"title": "完成练习B", "when": ""}])
            return []

        data = {"group": "测试群", "text":
                "小甲\n2026/11/11 14:00\n各位同学，练习A与练习B已发布。\n\n"
                "小乙\n2026/11/11 14:10\n请问练习B的截止日期是什么时候？\n\n"
                "小甲\n2026/11/11 14:15\n12月18日"}
        with patch("app.extract_tasks", side_effect=extract), patch("app.upsert_event") as write:
            result = self.manager.manual(data)
            self.assertEqual(result["undated"], [{"title": "完成练习A", "when": ""}])
            self.assertEqual([event["title"] for event in result["scheduled"]], ["练习B 截止"])
            events = self.store.events()
            self.assertEqual([(e["title"], e["start"], e["undated"], e["calendar"], e["sync"]) for e in events], [
                ("完成练习A", "2026-11-11", True, "", "local"),
                ("练习B 截止", "2026-12-18", False, "测试日历", "synced"),
            ])
            write.assert_called_once()

    def test_plain_undated_task_with_sent_date_records_to_web_calendar_only(self):
        def extract(text, group, stamp, model, provider, *, unresolved, undated):
            undated.append({"title": "发发票", "when": ""})
            return []

        with patch("app.extract_tasks", side_effect=extract), patch("app.upsert_event") as write:
            result = self.manager.manual({"group": "测试群", "text": "大家记得给我发发票哦", "sent_at": "2026-12-04"})
            self.assertEqual(result["undated"], [{"title": "发发票", "when": ""}])
            events = self.store.events()
            self.assertEqual(len(events), 1)
            self.assertEqual((events[0]["title"], events[0]["start"], events[0]["undated"], events[0]["calendar"], events[0]["sync"]),
                             ("发发票", "2026-12-04", True, "", "local"))
            write.assert_not_called()

    def test_plain_relative_task_is_shown_without_writing_an_event(self):
        def extract(text, group, stamp, model, provider, *, unresolved, undated):
            self.assertIsNone(stamp)
            unresolved.append({"title": "交样稿", "when": "明天"})
            return []

        with patch("app.extract_tasks", side_effect=extract), patch("app.upsert_event") as write:
            result = self.manager.manual({"group": "测试群", "text": "明天交样稿"})
            self.assertEqual(result["unresolved"], [{"title": "交样稿", "when": "明天"}])
            self.assertFalse(self.store.events())
            write.assert_not_called()

    def test_deepseek_secret_profile_and_relevance_override(self):
        self.manager.configure({
            "groups": ["产品群", "设计群"],
            "group_colors": {"产品群": "ocean", "设计群": "coral"},
            "user_profile": {"names": "小林", "roles": "后端开发"},
            "provider": "deepseek",
            "model": "deepseek-flash",
            "calendar": "测试日历",
            "deepseek_api_key": "sk-secret-key",
        })
        snap = self.manager.snapshot()
        self.assertEqual(snap["deepseek_key"], {"configured": True, "source": "saved"})
        self.assertNotIn("sk-secret-key", str(snap))
        self.assertEqual(snap["config"]["group_colors"], {"产品群": "ocean", "设计群": "coral"})

        with patch("app.check_model") as checker:
            msg = self.manager.test_model({"provider": "deepseek", "model": "deepseek-flash"})
            self.assertIn("连接成功", msg)
            checker.assert_called_once_with("deepseek-flash", "deepseek", api_key="sk-secret-key")

        other_task = {**TASK, "relevance": "others", "relevance_reason": "仅指定小王"}
        with patch("app.extract_tasks", return_value=[other_task]) as extract, patch("app.upsert_event") as write:
            res = self.manager.manual({"group": "产品群", "text": "@小王 明天提交样稿", "sent_at": "2026-12-07T09:00"})
            self.assertEqual(extract.call_args.kwargs["api_key"], "sk-secret-key")
            self.assertEqual(extract.call_args.kwargs["user_profile"], {"names": "小林", "roles": "后端开发"})
            self.assertEqual(res["scheduled"][0]["relevance"], "others")
            write.assert_not_called()

        event = self.store.events()[0]
        self.assertEqual((event["relevance"], event["calendar"], event["sync"]), ("others", "", "local"))
        with patch("app.upsert_event") as write:
            msg = self.manager.update_relevance({"id": event["id"], "relevance": "mine"})
            self.assertIn("需我处理", msg)
            write.assert_called_once()
        updated = self.store.get_event(event["id"])
        self.assertEqual((updated["relevance"], updated["calendar"], updated["sync"]), ("mine", "测试日历", "synced"))


if __name__ == "__main__":
    unittest.main()
