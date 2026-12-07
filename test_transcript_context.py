import unittest
from datetime import datetime, timedelta

from transcript_context import deadline_reply


class DeadlineReplyTests(unittest.TestCase):
    asked = datetime.fromisoformat("2026-11-11T22:51:00+08:00")
    answered = asked + timedelta(minutes=12)

    def pair(self, question, reply, at=None):
        return deadline_reply((question, self.asked), (reply, at or self.answered))

    def test_named_deadline_and_date_with_posting_note(self):
        task = self.pair("请问插画作业的截止时间是什么时候呀，谢谢老师[花]",
                         "12月20日～我稍后把ddl加到课程网上")
        self.assertEqual(task, {"title": "插画作业 截止", "start": "2026-12-20",
                                "end": None, "all_day": True})

    def test_exclusively_uses_the_answer_date_and_optional_clock(self):
        task = self.pair("请问读书笔记截止日期是11月15日吗？", "是11月16日下午3点")
        self.assertEqual(task["start"], "2026-11-16T15:00:00")
        self.assertFalse(task["all_day"])
        self.assertIsNone(task["end"])
        task = self.pair("读书笔记什么时候截止？", "1月2日")
        self.assertEqual(task["start"], "2027-01-02")

    def test_relative_day_uses_time_of_reply_after_midnight(self):
        next_morning = self.answered.replace(day=12, hour=0)
        task = self.pair("统计报告的DDL是哪天？", "明天", at=next_morning)
        self.assertEqual(task["start"], "2026-11-13")

    def test_no_answer_on_cancelled_uncertain_or_unrelated_text(self):
        question = "小组报告的截止日期是什么时候？"
        for reply in ("大概12月20日", "12月20日？", "12月20日左右", "12月20日～",
                      "12月20日或12月21日", "12月20日不对", "12月20日是期中考试",
                      "12月20日，我不确定", "听说是12月20日", "> 12月20日", "12月20日～12月24日",
                      "12月20日～我稍后把ddl加到课程网上再修改", "2月30日", "12月20日25:00"):
            with self.subTest(reply=reply):
                self.assertIsNone(self.pair(question, reply))

    def test_requires_direct_single_topic_and_adjacent_in_time(self):
        for question in ("请问截止时间是什么时候？", "请问这个什么时候截止？", "12月10日的截止时间是几号？",
                         "引用小组报告什么时候截止？",
                         "请问报告和笔记的截止时间是什么时候呀？", "报告和笔记哪个先交？",
                         "请问报告的截止日期是哪天？练习又是几号？", "请问什么时候开会？",
                         "今天是截止时间。"):
            with self.subTest(question=question):
                self.assertIsNone(self.pair(question, "12月20日"))
        self.assertIsNone(deadline_reply(None, ("12月20日", self.answered)))
        self.assertIsNone(deadline_reply(("报告什么时候截止？", None), ("12月20日", self.answered)))
        self.assertIsNone(self.pair("报告什么时候截止？", "12月20日", self.asked - timedelta(minutes=1)))
        self.assertIsNone(self.pair("报告什么时候截止？", "12月20日", self.asked + timedelta(days=1)))


if __name__ == "__main__":
    unittest.main()
