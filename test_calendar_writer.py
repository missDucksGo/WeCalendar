import json
import subprocess
import sys
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from calendar_writer import CalendarError, _event_payload, upsert_event


class CalendarWriterTests(unittest.TestCase):
    def setUp(self):
        self.task = {"title": "模拟任务", "start": "2026-12-31T23:50", "all_day": False}

    def test_timed_default_crosses_midnight(self):
        payload = _event_payload("日历", "stable", self.task, "群")
        self.assertEqual(payload["endMs"] - payload["startMs"], 30 * 60 * 1000)
        self.assertEqual(datetime.fromtimestamp(payload["endMs"] / 1000), datetime(2027, 1, 1, 0, 20))

    def test_all_day_uses_exclusive_end(self):
        task = dict(self.task, start="2026-12-31", all_day=True)
        short = _event_payload("日历", "key", task, "群")
        long = _event_payload("日历", "key", dict(task, end="2027-01-03"), "群")
        self.assertEqual(short["endMs"], datetime(2027, 1, 1).timestamp() * 1000)
        self.assertEqual(long["endMs"], datetime(2027, 1, 3).timestamp() * 1000)
        self.assertEqual(short["marker"], long["marker"])
        with self.assertRaises(ValueError):
            _event_payload("日历", "key", dict(task, end=task["start"]), "群")

    @unittest.skipUnless(sys.platform == "darwin", "Calendar uses macOS JXA")
    def test_stdin_payload_and_permission_error(self):
        failed = subprocess.CompletedProcess([], 1, stderr="Not authorized (-1743)")
        with patch("calendar_writer.subprocess.run", return_value=failed) as run:
            with self.assertRaisesRegex(CalendarError, "自动化"):
                upsert_event("日历", "key", self.task, "群")
        command = run.call_args.args[0]
        serialized = json.loads(run.call_args.kwargs["input"])
        self.assertNotIn(self.task["title"], command)
        self.assertEqual(serialized["title"], self.task["title"])

    @unittest.skipUnless(sys.platform == "darwin", "Calendar uses macOS JXA")
    def test_retry_and_reschedule_through_jxa(self):
        # Only the pure update function runs. The synthetic calendar implements
        # the JXA property getter/setter behavior used by this function.
        code = Path(__file__).with_name("write_calendar.js").read_text()
        pure_function = "function writeEvent(" + code.split("function writeEvent(", 1)[1]
        self.assertNotIn("Application(", pure_function)
        harness = """
        function run() {
            let entries = [];
            const calendar = {name: () => '日历', writable: () => true, events: {
                push: value => entries.push(value),
                whose: q => () => entries.filter(e => e.url() === q.url)
            }};
            const app = {calendars: () => [calendar], Event: state => new Proxy(state, {
                get: (s, k) => () => s[k],
                set: (s, k, v) => {
                    if ((k === 'endDate' && v <= s.startDate) ||
                        (k === 'startDate' && v >= s.endDate)) throw Error('invalid range');
                    s[k] = v;
                    return true;
                }
            })};
            const task = {calendar: '日历', title: '模拟', marker: 'test:42', notes: '群',
                startMs: 1000, endMs: 2000, allDay: false};
            writeEvent(app, task);
            writeEvent(app, task);
            writeEvent(app, Object.assign({}, task, {title: '改期', startMs: 3000, endMs: 4000}));
            writeEvent(app, Object.assign({}, task, {title: '提早', startMs: 100, endMs: 200}));
            return JSON.stringify([entries.length, entries[0].summary(), entries[0].startDate().getTime()]);
        }
        """
        result = subprocess.run(["/usr/bin/osascript", "-l", "JavaScript", "-e", pure_function + harness],
                                capture_output=True, text=True, check=True, timeout=10)
        self.assertEqual(json.loads(result.stdout), [1, "提早", 100])
