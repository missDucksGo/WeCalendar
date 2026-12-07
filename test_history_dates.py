import unittest
from datetime import date, datetime
from zoneinfo import ZoneInfo

from history_dates import parse_date_range


def dates(*labels, now="2026-12-05T18:00"):
    rows = []
    for index, label in enumerate(labels):
        if label is not None:
            rows.append({"kind": "time", "text": label})
        rows.append({"kind": "text", "text": str(index)})
    reference = datetime.fromisoformat(now).replace(tzinfo=ZoneInfo("Asia/Shanghai"))
    result, _ = parse_date_range(rows, date.min, reference)
    found = {item["text"]: item["sent_at"] for item in result}
    return [found.get(str(i), "") for i in range(len(labels))]


class HistoryDateTests(unittest.TestCase):
    def test_preserves_visible_date_context_for_following_bubbles(self):
        self.assertEqual(dates("昨日 下午3:05", None, "今天 11:30"),
                         ["2026-12-04T15:05:00", "2026-12-04T15:05:00", "2026-12-05T11:30:00"])

    def test_month_year_rollover_and_24h_clock(self):
        self.assertEqual(dates("12月31日 23:57", "00:04", now="2027-01-01T00:06"),
                         ["2026-12-31T23:57:00", "2027-01-01T00:04:00"])

    def test_absolute_day_and_weekday_and_english_clock(self):
        self.assertEqual(dates("2026/12/1 09:01:02", "2026年12月3日（星期四） 下午1:02",
                               "Friday, 9:23 PM", "Today 12:00 AM"),
                         ["2026-12-01T09:01:02", "2026-12-03T13:02:00",
                          "2026-12-04T21:23:00", "2026-12-05T00:00:00"])

    def test_date_heading_scopes_clocks_without_guessing_midnight(self):
        self.assertEqual(dates("12月3日", "23:55", None, "00:04", "昨天 上午9:30"),
                         ["", "2026-12-03T23:55:00", "2026-12-03T23:55:00",
                          "", "2026-12-04T09:30:00"])

    def test_missing_time_future_and_malformed_reset_previous_stamp(self):
        self.assertEqual(dates(None, "昨天 09:00", "无法识别", None, "2029-01-01 08:00",
                               "明天 12:10", "2026-12-05T09:03:20", "25:61", "18:01"),
                         ["", "2026-12-04T09:00:00", "", "", "", "",
                          "2026-12-05T09:03:20", "", ""])

    def test_no_ambiguous_weekday_or_impossible_calendar_dates(self):
        self.assertEqual(dates("星期六 7:30", "2026年12月3日（星期二） 9:00",
                               "2月30日 10:00", "星期四 20:00"),
                         ["", "", "", "2026-12-03T20:00:00"])

    def test_bare_clock_in_older_page_cannot_be_today(self):
        self.assertEqual(dates("12:23", "2026年12月3日 19:00", "2026-12-02 10:00"),
                         ["", "", ""])

    def test_bare_clock_after_old_full_stamp_needs_bounds_that_fix_its_day(self):
        old = "2025-11-01 09:00"
        self.assertEqual(dates(old, "09:30", "10:00"), ["2025-11-01T09:00:00", "", ""])
        self.assertEqual(dates(old, "09:30", "2025-11-01 10:00"),
                         ["2025-11-01T09:00:00", "2025-11-01T09:30:00", "2025-11-01T10:00:00"])

    def test_unrecognized_heading_blocks_dateless_times_until_reliable_date(self):
        self.assertEqual(dates("2025年11月1日", "读不到的日期", "09:30", "09:45", "今天 10:00"),
                         ["", "", "", "", "2026-12-05T10:00:00"])

    def test_both_sides_of_reversed_explicit_dividers_are_flagged(self):
        self.assertEqual(dates("12月3日 12:00", "12月3日 10:00", "13:00", "12月4日 14:20"),
                         ["", "", "", "2026-12-04T14:20:00"])
        self.assertEqual(dates("明天 7:00", "07:20", "今天 08:00"),
                         ["", "", "2026-12-05T08:00:00"])

    def test_clock_after_yesterday_can_be_uniquely_today(self):
        self.assertEqual(dates("昨天 17:00", "09:30"),
                         ["2026-12-04T17:00:00", "2026-12-05T09:30:00"])
        self.assertEqual(dates("昨天 08:00", "09:30"), ["2026-12-04T08:00:00", ""])


class DateRangeTests(unittest.TestCase):
    now = datetime(2026, 12, 5, 18, 0, tzinfo=ZoneInfo("Asia/Shanghai"))

    def grouped(self, *pairs):
        return [{"kind": kind, "text": text} for label, body in pairs
                for kind, text in (("time", label), ("text", body)) if text is not None]

    def test_inclusive_since_through_now_and_separate_unknown_count(self):
        rows = self.grouped((None, "无锚点"), ("12月2日 23:59", "范围之前"),
                            ("12月3日 00:00", "起始日零点"), ("12月4日", "只有日期"),
                            (None, "同一天无具体钟点"), ("今天 18:00", "截至此刻"),
                            ("今天 18:01", "晚于此刻"), ("2026-12-06", "未来日期"))
        result, unknown = parse_date_range(rows, date(2026, 12, 3), self.now)
        self.assertEqual(unknown, 1)
        self.assertEqual(result, [
            {"text": "起始日零点", "day": "2026-12-03", "sent_at": "2026-12-03T00:00:00"},
            {"text": "只有日期", "day": "2026-12-04", "sent_at": ""},
            {"text": "同一天无具体钟点", "day": "2026-12-04", "sent_at": ""},
            {"text": "截至此刻", "day": "2026-12-05", "sent_at": "2026-12-05T18:00:00"},
        ])

    def test_date_only_headings_outside_range_and_invalid_headings(self):
        rows = self.grouped(("12月2日", "较早的消息"), ("12月3日", "纳入"),
                            ("无法解析的时间", "日期不确定"), (None, "另一条不确定的消息"),
                            ("昨天 07:30", "重新得到原日期"))
        result, unknown = parse_date_range(rows, date(2026, 12, 3), self.now)
        self.assertEqual(unknown, 2)
        self.assertEqual([m["text"] for m in result], ["纳入", "重新得到原日期"])

    def test_leading_clocks_of_an_older_continuation_have_no_proven_day(self):
        rows = self.grouped(("09:00", "第一页"), ("09:15", "第二条"), (None, "第三条"))
        self.assertEqual(parse_date_range(rows, self.now.date(), self.now), ([], 3))
        rows += self.grouped(("今天 10:00", "今天有日期依据"))
        messages, unknown = parse_date_range(rows, self.now.date(), self.now)
        self.assertEqual((len(messages), unknown), (1, 3))
        self.assertEqual(messages[0]["text"], "今天有日期依据")

    def test_repeated_text_with_a_dated_anchor_and_empty_history(self):
        rows = self.grouped(("今天 09:00", "提交报告"), (None, "提交报告"))
        messages, unknown = parse_date_range(rows, self.now.date(), self.now)
        self.assertEqual((len(messages), unknown), (2, 0))
        self.assertEqual(messages[0], messages[1])
        self.assertEqual(parse_date_range([], self.now.date(), self.now), ([], 0))

    def test_range_does_not_stop_after_an_arbitrary_number_of_messages(self):
        rows = self.grouped(("昨天 上午 9:00", "0"), *((None, str(i)) for i in range(1, 150)))
        result, unknown = parse_date_range(rows, date(2026, 12, 4), self.now)
        self.assertEqual((len(result), result[-1]["text"], unknown), (150, "149", 0))

    def test_future_since_is_invalid(self):
        with self.assertRaises(ValueError):
            parse_date_range([], date(2026, 12, 6), self.now)
