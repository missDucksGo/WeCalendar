"""Regression coverage for the project calendar and its shared WeChat import path."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from app import Manager
from planner import Planner, timeline_for
from store import Store


class PlannerTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name) / "calendar.sqlite3")
        self.planner = Planner(self.store)

    def task(self, title, **fields):
        return self.planner.save_task(dict(title=title, **fields))["id"]

    def get(self, key):
        return next(t for t in self.planner.snapshot()["tasks"] if t["id"] == key)

    def test_project_lifecycle_keeps_tasks_and_timeline(self):
        project = self.planner.save_project({"name": "论文", "color": "emerald"})["id"]
        key = self.task("校样", project_id=project, section="定稿", start="2027-03-02T14:00",
                        end="2027-03-02T14:30")
        self.planner.generate({"id": key})
        saved = self.get(key)
        self.assertEqual(saved["effort"], 30)
        self.assertEqual([b["label"] for b in saved["blocks"]], ["准备", "执行", "收尾"])
        self.planner.save_project({"id": project, "name": "论文定稿", "color": "ocean", "description": "修订"})
        self.planner.save_task(dict(saved, title="终校"))
        self.planner.delete_project({"id": project})
        task = self.get(key)
        self.assertIsNone(task["project_id"])
        self.assertEqual((task["title"], task["section"], task["blocks"]), ("终校", "", saved["blocks"]))
        reopened = Planner(Store(self.store.path))
        self.assertEqual(reopened.snapshot()["tasks"], [task])

    def test_double_clicks_and_completion_use_one_timeline(self):
        key = self.task("排练", start="2027-03-02T09:00", end="2027-03-02T10:00")
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda _: self.planner.generate({"id": key}), range(4)))
        blocks = self.get(key)["blocks"]
        self.assertEqual(len(blocks), 3)
        for i in range(3):
            self.planner.set_done({"id": key, "ordinal": i, "done": True})
        self.assertTrue(self.get(key)["done"])
        self.planner.set_done({"id": key, "ordinal": 0, "done": False})
        self.assertFalse(self.get(key)["done"])
        self.planner.set_done({"id": key, "done": True})
        self.assertTrue(all(b["done"] for b in self.get(key)["blocks"]))
        self.planner.save_task(dict(self.get(key), effort=45))
        self.assertEqual(self.get(key)["blocks"], [])

    def test_scheduler_subtracts_occupied_time_and_honors_a_timed_deadline(self):
        target = self.task("组会准备", start="2027-03-01T09:00", due="2027-03-03T11:00", effort=360)
        self.task("出访", start="2027-03-02", end="2027-03-03")
        self.task("讨论", start="2027-03-01T09:30", end="2027-03-01T11:00")
        self.planner.generate({"id": target})
        blocks = self.get(target)["blocks"]
        self.assertEqual(blocks[0]["start"], "2027-03-01T09:00")
        self.assertEqual(blocks[-1]["end"], "2027-03-03T11:00")
        self.assertFalse(any("2027-03-02" in b["start"] for b in blocks))
        self.assertFalse(any(b["start"] < "2027-03-01T11:00" and b["end"] > "2027-03-01T09:30" for b in blocks))
        self.assertEqual(sum((datetime.fromisoformat(b["end"]) - datetime.fromisoformat(b["start"])).total_seconds()
                             for b in blocks), 360 * 60)

    def test_short_night_window_and_insufficient_capacity_are_atomic(self):
        key = self.task("夜间观测", start="2027-03-01T23:45", end="2027-03-02T00:15")
        self.planner.generate({"id": key})
        first = self.get(key)["blocks"]
        self.assertEqual((first[0]["start"], first[-1]["end"]), ("2027-03-01T23:45", "2027-03-02T00:15"))
        second = self.task("值守", start="2027-03-01T23:45", end="2027-03-02T00:15", effort=10)
        with self.assertRaisesRegex(ValueError, "可用 0 分钟"):
            self.planner.generate({"id": second})
        self.assertEqual(self.get(second)["blocks"], [])
        self.planner.delete_task({"id": key})
        self.planner.generate({"id": second})
        self.assertEqual(len(self.get(second)["blocks"]), 3)

    def test_unplanned_task_can_generate_without_dates_or_ai(self):
        clock = datetime(2027, 3, 1, 17, 50, 1)
        spans = timeline_for({"start": "", "end": "", "due": "", "effort": 90}, [], clock)
        self.assertEqual(spans[0][1], "2027-03-01T17:51")
        self.assertEqual(spans[-1][2], "2027-03-02T10:21")
        self.assertTrue(all(a[11:] >= "09:00" and b[11:] <= "18:00" for _, a, b in spans))

    def test_wechat_import_and_reimport_keep_the_same_editable_task(self):
        manager = Manager(self.store, Mock())
        manager.configure(dict(self.store.config(), groups=["示例读书会"], provider="ollama", model="test"))
        event = {"title": "笔记提交截止", "start": "2027-03-04T11:00:00", "end": None, "all_day": False}
        message = {"group": "示例读书会", "text": "请在3月4日上午11点前交笔记", "sent_at": "2027-03-01"}
        with patch("app.extract_tasks", return_value=[event]):
            key = manager.manual(message)["scheduled"][0]["id"]
            t = self.get(key)
            self.assertEqual((t["group_name"], t["due"], t["start"]), ("示例读书会", "2027-03-04T11:00", ""))
            project = self.planner.save_project({"name": "读书", "color": "amber"})["id"]
            self.planner.save_task(dict(t, project_id=project, title="提交阅读手记"))
            manager.manual(message)
            self.assertEqual([x["title"] for x in self.planner.snapshot()["tasks"]], ["提交阅读手记"])
            self.assertEqual(self.get(key)["project_id"], project)
            self.planner.delete_task({"id": key})
            manager.manual(message)
        self.assertEqual(Planner(self.store).snapshot()["tasks"], [])
        self.assertEqual(self.store.get_event(key)["title"], event["title"])

    def test_group_default_applies_to_notifications_history_and_paste(self):
        manager = Manager(self.store, Mock())
        project = self.planner.save_project({"name": "读书", "color": "amber"})["id"]
        group = '读书会 · "周三"'
        config = dict(self.store.config(), groups=[group, "写作群", "兴趣群"], provider="ollama", model="test",
                      group_projects={group: project, "写作群": project})
        manager.configure(config)
        stamp = "2027-03-01T09:00:00"
        event = {"title": "分享书目", "start": "2027-03-04", "all_day": True}
        self.store.remember("notice", group, "分享书目", stamp, config)
        notice, = self.store.finish("notice", group, [event], "")
        self.store.queue_history("写作群", [{"source_id": "history", "text": "分享书目", "sent_at": stamp}], config)
        history, = self.store.complete_history("写作群", "history", [event], config)
        with patch("app.extract_tasks", return_value=[dict(event, title="整理笔记")]):
            paste = manager.manual({"group": group, "text": "整理笔记"})["scheduled"][0]["id"]
            other = manager.manual({"group": "兴趣群", "text": "整理笔记"})["scheduled"][0]["id"]
        self.assertEqual([self.get(k)["project_id"] for k in (notice, history, paste, other)],
                         [project, project, project, None])

    def test_rebinding_or_unlinking_only_affects_future_tasks(self):
        first = self.planner.save_project({"name": "课题", "color": "ocean"})["id"]
        second = self.planner.save_project({"name": "论文", "color": "coral"})["id"]
        group = "课题组"
        config = dict(self.store.config(), groups=[group])
        event = {"title": "第一项", "start": "2027-03-04", "all_day": True}
        old, = self.store.add_events(group, [event], "")
        self.store.save_config(dict(config, group_projects={group: first}))
        routed, = self.store.add_events(group, [dict(event, title="第二项")], "")
        moved, = self.store.add_events(group, [dict(event, title="第三项")], "")
        self.planner.save_task(dict(self.get(moved), project_id=None))
        self.store.save_config(dict(config, group_projects={group: second}))
        self.store.add_events(group, [event, dict(event, title="第二项"), dict(event, title="第三项")], "")
        new, = self.store.add_events(group, [dict(event, title="第四项")], "")
        self.store.save_config(dict(config, group_projects={}))
        last, = self.store.add_events(group, [dict(event, title="第五项")], "")
        Planner(Store(self.store.path))
        self.assertEqual([self.get(k)["project_id"] for k in (old, routed, moved, new, last)],
                         [None, first, None, second, None])
        self.assertEqual(len(self.planner.snapshot()["tasks"]), 5)

    def test_group_settings_follow_project_identity_and_reject_stale_selections_atomically(self):
        project = self.planner.save_project({"name": "设计", "color": "plum"})["id"]
        groups = ["设计群", "评审群"]
        saved = self.store.save_config(dict(self.store.config(), groups=groups,
                                            group_projects=dict.fromkeys(groups, project)))
        self.planner.save_project({"id": project, "name": "设计交付", "color": "teal"})
        self.assertEqual(Store(self.store.path).config(), saved)
        for invalid in ([], {"设计群": "removed"}, {"设计群": 1}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.store.save_config(dict(saved, calendar="另一个日历", group_projects=invalid))
            self.assertEqual(self.store.config(), saved)
        legacy_client = dict(saved, groups=["设计群"])
        del legacy_client["group_projects"]
        self.assertEqual(self.store.save_config(legacy_client)["group_projects"], {"设计群": project})
        self.assertEqual(self.store.save_config(dict(legacy_client, groups=groups))["group_projects"], {"设计群": project})
        self.planner.delete_project({"id": project})
        self.assertEqual(self.store.config()["group_projects"], {})
        key, = self.store.add_events("设计群", [{"title": "校对", "start": "2027-03-05", "all_day": True}], "")
        self.assertIsNone(self.get(key)["project_id"])

    def test_upgrading_legacy_event_trigger_keeps_existing_assignments(self):
        project = self.planner.save_project({"name": "练习", "color": "slate"})["id"]
        group = "练习群"
        with self.store._connection(write=True) as conn:
            conn.execute("DROP TRIGGER planner_import_event")
            conn.execute("DROP TABLE group_projects")
            conn.execute("""CREATE TRIGGER planner_new_event AFTER INSERT ON events BEGIN
                INSERT INTO planner_tasks (id,event_id,title) VALUES (NEW.id,NEW.id,NEW.title); END""")
        event = {"title": "画草图", "start": "2027-03-07", "all_day": True}
        old, = self.store.add_events(group, [event], "")
        upgraded = Store(self.store.path)
        Planner(upgraded)
        upgraded.save_config(dict(upgraded.config(), groups=[group], group_projects={group: project}))
        new, = upgraded.add_events(group, [dict(event, title="定稿")], "")
        self.assertEqual([self.get(k)["project_id"] for k in (old, new)], [None, project])

    def test_invalid_fields_leave_existing_plan_and_memos_intact(self):
        key = self.task("写讲稿", start="2027-03-01T09:00", end="2027-03-01T11:00", effort=75)
        self.planner.generate({"id": key})
        t = self.get(key)
        for change in [dict(effort=-1), dict(project_id="missing"), dict(due="2027-03-01T08:30"), dict(end=t["start"])]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.planner.save_task(dict(t, **change))
        self.assertEqual(self.get(key), t)
        memo = self.planner.save_memo({"body": "核对图表", "pinned": False})["id"]
        self.planner.save_memo({"id": memo, "body": "核对引用", "pinned": True})
        self.assertEqual(self.planner.snapshot()["memos"][0]["body"], "核对引用")
        self.planner.delete_memo({"id": memo})
        self.assertEqual(self.planner.snapshot()["memos"], [])


if __name__ == "__main__":
    unittest.main()
