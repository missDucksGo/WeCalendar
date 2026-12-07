import stat
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from pathlib import Path
from unittest.mock import patch

from store import Store, history_source_id


GROUP = "示例项目群"
TASK = {"title": "交周报", "start": "2026-12-07T15:00:00", "end": None, "all_day": False}
SENT = "2026-12-05T14:00:00+08:00"
MESSAGE = "下周一15:00交周报。这条仅供测试的正文应在处理后删除。"


class StoreTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "private" / "local.db"
        self.store = Store(self.path)
        self.settings = {**self.store.config(), "groups": [GROUP]}

    def remember(self, uid="n1", baseline=False):
        return self.store.remember(uid, GROUP, MESSAGE, SENT, self.settings, baseline)

    def test_config_is_validated_normalized_and_persistent(self):
        value = {**self.settings, "groups": [GROUP, " " + GROUP], "model": " new-model "}
        saved = self.store.save_config(value)
        self.assertEqual(saved["groups"], [GROUP])
        self.assertEqual(saved["model"], "new-model")
        self.assertEqual(Store(self.path).config(), saved)
        with self.assertRaises(ValueError):
            self.store.save_config({**saved, "provider": "unknown"})
        self.assertEqual(self.store.config(), saved)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.path.parent.stat().st_mode), 0o700)

    def test_allowlist_and_baseline_store_no_plaintext(self):
        self.assertFalse(self.store.remember("untargeted", "别的群", MESSAGE, SENT, self.settings))
        self.assertTrue(self.remember(baseline=True))
        self.assertFalse(self.remember())
        self.assertEqual(self.store.pending(self.settings), 0)
        self.assertNotIn(MESSAGE.encode(), self.path.read_bytes())

    def test_invalid_config_does_not_reach_command_line_or_sql(self):
        for change in ({"groups": ["a"] * 101}, {"groups": ["x" * 129]}, {"groups": ["a\0b"]},
                       {"calendar": "x" * 257}, {"model": "x\ny"}, {"model": "x" * 257}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.store.save_config({**self.settings, **change})

    def test_repeat_capture_promotes_local_event_once_to_the_chosen_calendar(self):
        uid, = self.store.add_events(GROUP, [TASK], "")
        self.settings["calendar"] = "工作"
        self.assertTrue(self.remember())
        self.assertEqual(self.store.finish("n1", GROUP, [TASK], "工作"), [uid])
        self.assertEqual(self.store.get_event(uid)["sync"], "pending")
        self.assertEqual(self.store.get_event(uid)["calendar"], "工作")
        self.store.set_sync(uid, "synced")
        self.assertEqual(self.store.add_events(GROUP, [TASK], "个人"), [])
        self.assertEqual(self.store.add_events(GROUP, [TASK], ""), [])
        self.assertEqual(self.store.add_events(GROUP, [TASK], "工作"), [uid])
        self.assertIsNone(self.store.next_sync("个人", [GROUP]))
        self.assertEqual(self.store.get_event(uid)["sync"], "synced")
        self.assertEqual(self.store.get_event(uid)["calendar"], "工作")
        self.assertEqual(len(self.store.events()), 1)

    def test_sharing_and_routing_settings_preserved_on_restart(self):
        self.assertTrue(self.remember())
        restarted = Store(self.path)
        for change in ({"groups": ["别的群"]}, {"provider": "ollama"},
                       {"model": "new-model"}, {"calendar": "另一个日历"}):
            config = {**self.settings, **change}
            self.assertEqual(restarted.pending(config), 0)
            self.assertIsNone(restarted.next_pending(config))
        self.assertEqual(restarted.next_pending(self.settings),
                         {"id": "n1", "group": GROUP, "text": MESSAGE, "sent_at": SENT})
        self.assertIsNone(self.store.next_pending(self.settings))

    def test_failed_model_result_rolls_back_then_retries(self):
        self.remember()
        with patch("store.time.time", return_value=100):
            self.store.next_pending(self.settings)
            with self.assertRaises(ValueError):
                self.store.finish("n1", GROUP, [TASK, dict(TASK, start="无日期")], "")
            self.assertEqual(self.store.events(), [])
            self.store.fail("n1")
            self.assertIsNone(self.store.next_pending(self.settings))
        with patch("store.time.time", return_value=105):
            self.assertIsNotNone(self.store.next_pending(self.settings))
            ids = self.store.finish("n1", GROUP, [TASK], "")
            self.assertEqual(self.store.get_event(ids[0])["sync"], "local")
            self.assertEqual(self.store.pending(self.settings), 0)
            self.assertFalse(self.remember())
            self.assertNotIn(MESSAGE.encode(), self.path.read_bytes())

    def test_history_rows_survive_failure_and_restart_then_erase_on_success(self):
        first = {"source_id": "h1", "text": MESSAGE, "sent_at": ""}
        second = {"source_id": "h2", "text": "收到", "sent_at": "2026-12-05"}
        self.assertEqual(self.store.queue_history(GROUP, [first, second, first], self.settings), 2)
        self.assertEqual(self.store.queue_history(GROUP, [first], self.settings), 0)
        self.store = Store(self.path)
        pending = self.store.next_history(GROUP, self.settings)
        self.assertEqual((pending["text"], pending["id"], pending["sent_at"]), (MESSAGE, "h1", ""))
        with self.assertRaises(ValueError):
            self.store.complete_history(GROUP, pending["id"], [TASK, dict(TASK, start="错误日期")], self.settings)
        self.assertEqual(self.store.events(), [])
        self.assertFalse(self.store.has_seen("h1"))
        self.assertEqual(self.store.history_pending_counts(self.settings), {GROUP: 2})
        self.assertEqual(self.store.history_pending_counts({**self.settings, "groups": []}), {})
        self.assertIsNone(self.store.next_history(GROUP, {**self.settings, "model": "other"}))
        other = self.store.next_history(GROUP, self.settings, after=pending["seq"])
        self.assertEqual(other["id"], "h2")
        self.assertEqual(self.store.complete_history(GROUP, "h2", [], self.settings), [])
        self.assertIsNone(self.store.next_history(GROUP, self.settings, after=pending["seq"]))
        self.assertEqual(self.store.history_pending(GROUP, self.settings), 1)
        self.assertEqual(len(self.store.complete_history(GROUP, "h1", [TASK], self.settings)), 1)
        self.assertIsNone(self.store.complete_history(GROUP, "h1", [TASK], self.settings))
        self.assertEqual(self.store.queue_history(GROUP, [first, second], self.settings), 0)
        self.assertNotIn(MESSAGE.encode(), self.path.read_bytes())

    def test_history_bubble_identity_preserves_distinct_dates_and_copies(self):
        stamp = datetime.fromisoformat(SENT)
        first = history_source_id(GROUP, MESSAGE, stamp, self.settings)
        self.assertEqual(first, history_source_id(GROUP, MESSAGE, stamp.astimezone(), self.settings))
        self.assertEqual(len({first, history_source_id(GROUP, MESSAGE, stamp, self.settings, 1),
                              history_source_id(GROUP, MESSAGE, stamp.date(), self.settings),
                              history_source_id(GROUP, MESSAGE, date(2026, 12, 4), self.settings),
                              history_source_id(GROUP, MESSAGE, None, self.settings)}), 5)
        self.store.add_events(GROUP, [], "", source_id=first)
        self.assertEqual(self.store.queue_history(GROUP, [{"source_id": first, "text": MESSAGE, "sent_at": SENT}],
                                                 self.settings), 0)

    def test_history_concurrent_completion_stores_tasks_once(self):
        self.store.queue_history(GROUP, [{"source_id": "h", "text": MESSAGE, "sent_at": SENT}], self.settings)
        with ThreadPoolExecutor(max_workers=2) as jobs:
            results = list(jobs.map(lambda _: self.store.complete_history(GROUP, "h", [TASK], self.settings), range(2)))
        self.assertEqual(sum(result is not None for result in results), 1)
        self.assertEqual(len(self.store.events()), 1)

    def test_concurrent_claim_and_duplicate_events(self):
        self.remember()
        with ThreadPoolExecutor(max_workers=2) as jobs:
            claims = list(jobs.map(self.store.next_pending, [self.settings, self.settings]))
        self.assertEqual(sum(c is not None for c in claims), 1)
        ids = self.store.finish("n1", GROUP, [dict(TASK, title="交  Ａ报告")], "")
        self.assertEqual(ids, self.store.add_events(GROUP, [dict(TASK, start="2026-12-07T15:00",
                                                                title="交 a报告")], ""))
        self.assertEqual(len(self.store.events()), 1)

    def test_calendar_lease_backoff_and_stable_id(self):
        uid, = self.store.add_events(GROUP, [TASK], "工作")
        self.assertIsNone(self.store.next_sync("个人", [GROUP]))
        self.assertIsNone(self.store.next_sync("工作", []))
        with patch("store.time.time", return_value=100):
            self.assertEqual(self.store.next_sync("工作", [GROUP])["id"], uid)
            self.assertIsNone(self.store.next_sync("工作", [GROUP]))
            self.store.set_sync(uid, "error", "测试错误")
            self.assertIsNone(self.store.next_sync("工作", [GROUP]))
        with patch("store.time.time", return_value=105):
            self.assertEqual(self.store.next_sync("工作", [GROUP])["id"], uid)
            self.store.set_sync(uid, "synced")
            self.store.set_sync(uid, "error", "旧的失败响应")
            self.assertIsNone(self.store.next_sync("工作", [GROUP]))
            self.assertEqual(self.store.get_event(uid)["error"], "")

    def test_abandoned_claim_is_recoverable(self):
        self.remember()
        uid, = self.store.add_events(GROUP, [TASK], "工作")
        with patch("store.time.time", return_value=100):
            self.store.next_pending(self.settings)
            self.store.next_sync("工作", [GROUP])
        with patch("store.time.time", return_value=401):
            self.assertEqual(self.store.next_pending(self.settings)["id"], "n1")
            self.assertEqual(self.store.next_sync("工作", [GROUP])["id"], uid)

    def test_undated_events_stay_web_only_and_distinct_from_dated_events(self):
        undated = {"title": "发发票", "start": "2026-12-04", "end": None, "all_day": True, "undated": True}
        dated = {"title": "发发票", "start": "2026-12-04", "end": None, "all_day": True}
        uid1, = self.store.add_events(GROUP, [undated], "工作")
        uid2, = self.store.add_events(GROUP, [undated], "工作")
        self.assertEqual(uid1, uid2)
        saved = self.store.get_event(uid1)
        self.assertTrue(saved["undated"])
        self.assertEqual((saved["calendar"], saved["sync"]), ("", "local"))
        self.assertIsNone(self.store.next_sync("工作", [GROUP]))
        dated_id, = self.store.add_events(GROUP, [dated], "工作")
        self.assertNotEqual(uid1, dated_id)
        self.assertFalse(self.store.get_event(dated_id)["undated"])
        self.assertEqual(self.store.next_sync("工作", [GROUP])["id"], dated_id)

    def test_group_colors_profile_secrets_and_relevance_rules(self):
        self.assertEqual(self.store.config()["provider"], "deepseek")
        self.assertEqual(self.store.config()["model"], "deepseek-flash")
        saved = self.store.save_config({
            **self.settings,
            "groups": ["群A", "群B", "群C"],
            "group_colors": {"群A": "berry", "群C": "ocean"},
            "user_profile": {"names": "小林, Lin", "roles": "后端开发"},
        })
        self.assertEqual(saved["group_colors"]["群A"], "berry")
        self.assertEqual(saved["group_colors"]["群C"], "ocean")
        self.assertNotIn(saved["group_colors"]["群B"], ("berry", "ocean"))
        self.assertEqual(saved["user_profile"], {"names": "小林, Lin", "roles": "后端开发"})

        self.store.set_secret("deepseek_api_key", "sk-test-123")
        self.assertEqual(self.store.get_secret("deepseek_api_key"), "sk-test-123")
        with self.assertRaises(ValueError):
            self.store.set_secret("deepseek_api_key", "bad\nkey")
        self.store.set_secret("deepseek_api_key", "")
        self.assertEqual(self.store.get_secret("deepseek_api_key"), "")

        others_task = {**TASK, "title": "小王提交报销", "relevance": "others", "relevance_reason": "仅指定小王"}
        mine_task = {**TASK, "title": "全员提交周报", "relevance": "mine", "relevance_reason": "面向全体成员"}
        other_id, mine_id = self.store.add_events(GROUP, [others_task, mine_task], "工作")
        other_event = self.store.get_event(other_id)
        self.assertEqual((other_event["relevance"], other_event["relevance_reason"], other_event["calendar"], other_event["sync"]),
                         ("others", "仅指定小王", "", "local"))
        mine_event = self.store.get_event(mine_id)
        self.assertEqual((mine_event["relevance"], mine_event["calendar"], mine_event["sync"]),
                         ("mine", "工作", "pending"))

        promoted = self.store.set_relevance(other_id, "mine", reason="手动标记", calendar="工作")
        self.assertEqual((promoted["relevance"], promoted["relevance_reason"], promoted["calendar"], promoted["sync"]),
                         ("mine", "手动标记", "工作", "pending"))


if __name__ == "__main__":
    unittest.main()
