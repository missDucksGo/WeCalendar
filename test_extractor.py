import json
import unittest
from datetime import date, datetime
from unittest.mock import Mock, patch

import extractor
from extractor import ExtractionError, check_model, extract_tasks


SENT = datetime(2026, 12, 5, 14, 0)
GROUP = "测试用的群名"
TEXT = "请下周一15:30交周报"
TASK = {"title": "交周报", "when": "下周一15:30", "start": "2026-12-07T15:30",
        "end": None, "all_day": False}
CONTENT = json.dumps({"tasks": [TASK]})


class ExtractionTests(unittest.TestCase):
    @patch("extractor._chat", return_value='{"tasks":[],"undated":["完成实验报告","完成海报","完成实验报告"]}')
    def test_undated_group_assignment_is_grounded_and_optional(self, chat):
        source = "实验报告已发，请各位同学用心完成。"
        titles = []
        self.assertEqual(extract_tasks(source, GROUP, SENT, "test", "deepseek", undated=titles), [])
        self.assertEqual(titles, [{"title": "完成实验报告", "when": ""}])
        chat.assert_called_once()
        for other in ("实验报告的成绩已发布。", "陈同学，请完成实验报告。", "大家可以完成实验报告。",
                      "大家已经完成实验报告。", "好的，收到。", "请大家明天完成实验报告。"):
            with self.subTest(other):
                omitted = []
                self.assertEqual(extract_tasks(other, GROUP, SENT, "test", "deepseek", undated=omitted), [])
                self.assertFalse(omitted)
        self.assertEqual(extract_tasks(source, GROUP, SENT, "test", "deepseek"), [])

    @patch("extractor._chat", return_value='{"undated":["携带学生证","携带雨伞"]}')
    def test_undated_carry_instruction_checks_the_named_object(self, chat):
        assignments = []
        self.assertEqual(extract_tasks("请大家带好学生证。", GROUP, SENT, "test", "deepseek", undated=assignments), [])
        self.assertEqual(assignments, [{"title": "携带学生证", "when": ""}])

    @patch("extractor._chat", return_value='{"tasks":[],"undated":["完成HW7","完成Lab","完成HW8"]}')
    def test_new_coursework_for_class_is_distinct_from_grades_and_resources(self, chat):
        titles = []
        self.assertEqual(extract_tasks("各位同学，数据科学HW7与Lab已发布在课程系统。", GROUP,
                                       SENT, "test", "deepseek", undated=titles), [])
        chat.assert_called_once()
        self.assertEqual(titles, [{"title": "完成HW7", "when": ""}, {"title": "完成Lab", "when": ""}])
        for source in ("各位同学，HW7与Lab的成绩和评分明细已发布。", "各位同学，Lab考试资料已发布。",
                       "各位同学，HW7参考答案已发布。", "各位同学，Lab教材已发布。",
                       "各位同学，请问HW7已经发布了吗？", "小陈同学，HW7已经发布。"):
            with self.subTest(source=source):
                omitted = []
                self.assertEqual(extract_tasks(source, GROUP, SENT, "test", "deepseek", undated=omitted), [])
                self.assertFalse(omitted)

    @patch("extractor._request")
    def test_local_model_receives_one_message(self, request):
        request.side_effect = [
            {"model_info": {"general.architecture": "qwen2"}},
            {"done": True, "message": {"content": CONTENT}},
        ]
        tasks = extract_tasks(TEXT, GROUP, SENT, "qwen2.5:7b")
        self.assertEqual(tasks, [{"title": "交周报", "start": "2026-12-07T15:30:00",
                                  "all_day": False, "end": None}])
        self.assertEqual(request.call_args.args[:2], ("ollama", "/api/chat"))
        payload = request.call_args.args[2]
        self.assertIsInstance(payload["format"], dict)
        record = json.loads(payload["messages"][1]["content"])
        self.assertEqual(record["正文"], TEXT)
        self.assertEqual(record["发送时间"], "2026-12-05T14:00+08:00")
        self.assertNotIn(GROUP, str(payload))

    @patch("extractor._request", return_value={"remote_model": "cloud", "remote_host": "server"})
    def test_remote_ollama_alias_stops_before_chat(self, request):
        with self.assertRaises(ExtractionError):
            extract_tasks(TEXT, GROUP, SENT, "opaque-alias")
        request.assert_called_once_with("ollama", "/api/show", {"model": "opaque-alias"})

    @patch("extractor._request")
    def test_explicit_deepseek_sends_only_one_message(self, request):
        request.side_effect = [
            {"data": [{"id": "deepseek-flash"}]},
            {"choices": [{"finish_reason": "stop", "message": {"content": CONTENT}}]},
        ]
        check_model("deepseek-flash", "deepseek")
        tasks = extract_tasks(TEXT, GROUP, SENT, "deepseek-flash", "deepseek")
        self.assertEqual(tasks[0]["start"], "2026-12-07T15:30:00")
        self.assertEqual(request.call_args_list[0].args, ("deepseek", "/models"))
        provider, endpoint, payload = request.call_args.args
        self.assertEqual((provider, endpoint), ("deepseek", "/chat/completions"))
        self.assertEqual(payload["response_format"], {"type": "json_object"})
        self.assertEqual(json.loads(payload["messages"][1]["content"])["正文"], TEXT)
        self.assertNotIn(GROUP, str(payload))

    @patch("extractor.http.client.HTTPSConnection")
    @patch.dict("os.environ", {"DEEPSEEK_API_KEY": "test-only"})
    def test_redirect_never_resends_bearer_or_message(self, connect):
        response = Mock(status=307)
        connect.return_value.getresponse.return_value = response
        with self.assertRaisesRegex(ExtractionError, "307"):
            extract_tasks(TEXT, GROUP, SENT, "deepseek-flash", "deepseek")
        connect.assert_called_once_with("api.deepseek.com", timeout=120)
        call = connect.return_value.request.call_args
        self.assertEqual(call.args[:2], ("POST", "/chat/completions"))
        self.assertEqual(call.args[3]["Authorization"], "Bearer test-only")
        self.assertEqual(connect.return_value.request.call_count, 1)

    @patch("extractor.http.client.HTTPSConnection")
    @patch.dict("os.environ", {"DEEPSEEK_API_KEY": ""})
    def test_cloud_requires_key(self, connect):
        with self.assertRaisesRegex(ExtractionError, "DEEPSEEK_API_KEY"):
            check_model("deepseek-flash", "deepseek")
        connect.assert_not_called()

    @patch("extractor._request")
    def test_every_nonblank_message_reaches_the_selected_ai(self, request):
        request.side_effect = [{"model_info": {"arch": "qwen2"}}, {"done": True, "message": {"content": '{"tasks":[]}'}},
                               {"choices": [{"finish_reason": "stop", "message": {"content": '{"tasks":[]}'}}]}]
        for service in ("ollama", "deepseek"):
            self.assertEqual(extract_tasks("收到", GROUP, None, "test-model", service), [])
            payload = request.call_args.args[2]
            message = json.loads(payload["messages"][1]["content"])
            self.assertEqual(message, {"正文": "收到", "发送日期": "未知"})
        self.assertEqual(request.call_count, 3)
        self.assertEqual(extract_tasks("  ", GROUP, SENT, "qwen2.5:7b"), [])
        self.assertEqual(request.call_count, 3)

    @patch("extractor._request")
    def test_known_date_without_clock_resolves_relative_day(self, request):
        request.side_effect = [{"model_info": {"arch": "qwen2"}}, {"done": True, "message": {"content": CONTENT}}]
        self.assertEqual(extract_tasks(TEXT, GROUP, date(2026, 12, 5), "model")[0]["start"], "2026-12-07T15:30:00")
        message = json.loads(request.call_args.args[2]["messages"][1]["content"])
        self.assertEqual(message["发送日期"], "2026-12-05")
        self.assertNotIn("发送时间", message)

    def test_unknown_send_day_accepts_only_explicit_calendar_dates(self):
        for phrase in ("下周一", "明天", "12月7日", "周一", "7号"):
            event = dict(TASK, all_day=True, when=phrase, start="2026-12-07")
            self.assertEqual(extractor._validate(json.dumps({"tasks": [event]}), phrase + "交周报", None), [])
        for phrase in ("2026 年 12 月 7 日", "2026-12-07", "Dec 7, 2026", "7 December 2026"):
            event = dict(TASK, all_day=True, when=phrase, start="2026-12-07")
            self.assertEqual(extractor._validate(json.dumps({"tasks": [event]}), phrase + "交周报", None)[0]["start"],
                             "2026-12-07")
            event["start"] = "2027-12-07"
            with self.assertRaises(ExtractionError):
                extractor._validate(json.dumps({"tasks": [event]}), phrase + "交周报", None)

    def test_unknown_send_day_handles_end_of_grounded_range(self):
        for phrase, expected in (("2026年12月7日至9日", "2026-12-10"), ("2026年12月7日", None)):
            event = dict(TASK, title="开会", all_day=True, when=phrase, start="2026-12-07", end="2026-12-09")
            self.assertEqual(extractor._validate(json.dumps({"tasks": [event]}), phrase + "开会", None)[0]["end"],
                             expected)

    @patch("extractor._chat")
    def test_unknown_send_day_can_collect_time_quotes_in_the_same_model_call(self, chat):
        text = "明天上午9点交周报，12月15日开读书会，2026年12月16日定稿会。"
        tomorrow = dict(TASK, when="明天上午9点", start="2099-12-30T09:00")
        partial = dict(TASK, title="读书会", when="12月15日", start="", all_day=True)
        certain = dict(TASK, title="定稿会", when="2026年12月16日", start="2026-12-16", all_day=True)
        chat.return_value = json.dumps({"tasks": [tomorrow, tomorrow, partial, certain]})
        pending = []
        tasks = extract_tasks(text, GROUP, None, "test", "deepseek", unresolved=pending)
        chat.assert_called_once()
        self.assertEqual([(task["title"], task["start"]) for task in tasks], [("定稿会", "2026-12-16")])
        self.assertEqual(pending, [{"title": "交周报", "when": "明天上午9点"},
                                   {"title": "读书会", "when": "12月15日"}])

    def test_unresolved_needs_grounded_time_and_subject(self):
        text = "明天提交样稿。"
        candidates = [dict(TASK, title="提交样稿", when="后天"), dict(TASK, title="虚构事项", when="明天"),
                      dict(TASK, title="提交样稿", when="样稿")]
        pending = {}
        self.assertEqual(extractor._validate(json.dumps({"tasks": candidates}), text, None, pending=pending), [])
        self.assertEqual(pending, {})

    @patch("extractor._chat")
    def test_malformed_batch_cannot_leak_partial_unresolved_results(self, chat):
        pending = []
        chat.side_effect = [json.dumps({"tasks": [dict(TASK, title="提交样稿", when="明天"), None]}),
                            '{"tasks":[]}']
        self.assertEqual(extract_tasks("明天提交样稿。", GROUP, None, "test", "deepseek", unresolved=pending), [])
        self.assertEqual(pending, [])

    def test_normalizes_all_day_range(self):
        event = dict(TASK, title="参会", all_day=True, start="2026-12-07", end="2026-12-09", when="7日至9日")
        tasks = extractor._validate(json.dumps({"tasks": [event, event]}), "7日至9日参会", SENT.date())
        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]["end"], "2026-12-10")

    def test_invented_date_evidence_or_clock_is_ignored(self):
        for event in (dict(TASK, when="大后天15:30"), dict(TASK, when="下周一")):
            self.assertEqual(extractor._validate(json.dumps({"tasks": [event]}), TEXT, SENT.date()), [])

    def test_explicit_date_range_survives_omitted_parenthesized_weekday(self):
        source = "地图绘制工作坊，时间：2026年12月7日（周一）09:15—11:45。"
        for when in ("2026年12月7日09:15—11:45", "2026年12月7日 09:15—11:45"):
            with self.subTest(when=when):
                task = dict(TASK, title="地图绘制工作坊", when=when, start="2026-12-07T09:15")
                result = extractor._validate(json.dumps({"tasks": [task]}), source, None)
                self.assertEqual(result, [{"title": "地图绘制工作坊", "start": "2026-12-07T09:15:00",
                                           "end": "2026-12-07T11:45:00", "all_day": False}])

    def test_omitted_weekday_does_not_allow_conflicts_or_disconnected_clocks(self):
        quote = "2026年12月7日 09:15—11:45"
        actual = "2026年12月7日（周一）09:15—11:45"
        for source, when in (
            (actual.replace("周一", "周二"), quote),
            (actual, quote.replace("日 ", "日（周二）")),
            (actual, quote.replace("11:45", "12:45")),
            ("报名日期：2026年12月7日（周一）\n开放时段：09:15—11:45", quote),
        ):
            with self.subTest(source=source, when=when):
                task = dict(TASK, title="地图绘制工作坊", when=when, start="2026-12-07T09:15")
                result = extractor._validate(json.dumps({"tasks": [task]}), "地图绘制工作坊\n" + source, None)
                self.assertEqual(result, [])

    def test_relative_date_mismatch_uses_grounded_date_and_clock(self):
        event = dict(TASK, start="2026-12-08T15:30")
        corrected, = extractor._validate(json.dumps({"tasks": [event]}), TEXT, SENT.date())
        self.assertEqual(corrected["start"], "2026-12-07T15:30:00")

    @patch("extractor._request")
    def test_real_orphan_time_fragment_is_seen_once_without_writing(self, request):
        fragment = "12月10 日12:30至"
        proposed = dict(TASK, title=fragment, when=fragment, start="2026-12-10T12:30", end="2026-12-10T17:00")
        for content in (json.dumps({"tasks": [proposed]}), "malformed"):
            request.reset_mock()
            request.side_effect = [{"model_info": {"arch": "qwen2"}}, {"done": True, "message": {"content": content}}]
            self.assertEqual(extract_tasks(fragment, GROUP, SENT, "qwen2.5:7b"), [])
            self.assertEqual(request.call_count, 2)  # model check + one chat

    def test_label_only_or_unrelated_title_cannot_ground_an_event(self):
        text = "请参加药理研讨会，12月10日12:30至14:00。"
        task = dict(TASK, when="12月10日12:30至14:00", start="2026-12-10T12:30")
        for title in ("12月10日12:30", "活动时间安排", "无关的班级比赛", "提交虚构报告"):
            proposed = json.dumps({"tasks": [dict(task, title=title)]})
            self.assertEqual(extractor._validate(proposed, text, SENT.date()), [])
        task["title"] = "药理研讨会"
        event, = extractor._validate(json.dumps({"tasks": [task]}), text, SENT.date())
        self.assertEqual(event["end"], "2026-12-10T14:00:00")
        for when in ("12月10日12:30", "12月10日12:30至"):
            proposed = json.dumps({"tasks": [dict(task, when=when, end="2027-12-10T17:00")]})
            event, = extractor._validate(proposed, text, SENT.date())
            self.assertEqual(event["end"], "2026-12-10T14:00:00")

    def test_compressed_citation_uses_the_named_events_clock_range(self):
        text = "将在下周（4.19）于艺术中心举行毕业答辩，时间是14:15-16:25（130分钟）。"
        for when in ("下周（4.19）14:15-16:25", "下周（4.19）下午14:15-16:25"):
            with self.subTest(when=when):
                item = dict(TASK, title="毕业答辩", when=when, start="2027-04-19T14:15")
                result, = extractor._validate(json.dumps({"tasks": [item]}), text, date(2027, 4, 12))
                self.assertEqual((result["title"], result["start"], result["end"]),
                                 ("毕业答辩", "2027-04-19T14:15:00", "2027-04-19T16:25:00"))

    def test_compressed_citation_cannot_take_another_events_date_or_clock(self):
        item = dict(TASK, title="毕业答辩", when="4.19 14:15-16:25", start="2027-04-19T14:15")
        source_parts = (
            "4.19举行典礼。毕业答辩，时间是14:15-16:25。",
            "4.19举行典礼，毕业答辩，时间是14:15-16:25。",
            "4.19至4.21举行毕业答辩，时间是14:15-16:25。",
            "4.19举行毕业答辩，彩排时间是14:15-16:25。",
            "4.19举行毕业答辩，时间是14:15-15:25。",
        )
        for source in source_parts:
            with self.subTest(source=source):
                self.assertEqual(extractor._validate(json.dumps({"tasks": [item]}), source, date(2027, 4, 12)), [])

    def test_incomplete_range_and_ungrounded_year_or_clock(self):
        when = "12月10日12:30"
        task = dict(TASK, title="药理研讨会", when=when, start="2026-12-10T12:30", end="2026-12-10T14:00")
        content = json.dumps({"tasks": [task]})
        self.assertEqual(extractor._validate(content, "药理研讨会 " + when + "至", SENT.date()), [])
        event, = extractor._validate(content, "药理研讨会 " + when, SENT.date())
        self.assertIsNone(event["end"])
        with self.assertRaises(ExtractionError):
            extractor._validate(json.dumps({"tasks": [dict(task, start="2036-12-10T12:30")]}),
                                "药理研讨会 " + when, SENT.date())
        self.assertEqual(extractor._validate(json.dumps({"tasks": [dict(task, start="2026-12-10T13:00")]}),
                                             "药理研讨会 " + when, SENT.date()), [])

    def test_numeric_identifiers_in_subject_are_preserved(self):
        for title, different in (("四六级报名", "四级报名"), ("提交实验2", "提交实验1"), ("报名H5比赛", "报名H6比赛")):
            text = title + "，明天下午三点前截止。"
            task = dict(TASK, title=title, when="明天下午三点前", start="2026-12-06T15:00")
            result, = extractor._validate(json.dumps({"tasks": [task]}), text, SENT.date())
            self.assertEqual(result["title"], title)
            self.assertFalse(extractor._grounded_title(different, text))
        self.assertFalse(extractor._grounded_title("Dec 10th, 2026 12:30", "Dec 10th, 2026 12:30"))

    def test_named_and_dotted_clocks(self):
        for clock, start in (("noon", "12:00"), ("midnight", "00:00"), ("9 a.m.", "09:00"),
                             ("1 p.m.", "13:00"), ("8:35 p.m.", "20:35")):
            when = "December 10, 2026 at " + clock
            task = dict(TASK, title="实验报告", when=when, start="2026-12-10T" + start)
            result, = extractor._validate(json.dumps({"tasks": [task]}), when + " 提交实验报告", SENT.date())
            self.assertEqual(result["start"], task["start"] + ":00")
        task = dict(TASK, title="教室集合", when="明天14:00", start="2026-12-06T14:00")
        result, = extractor._validate(json.dumps({"tasks": [task]}), "明天14:00到教室集合", SENT.date())
        self.assertEqual(result["title"], "教室集合")

    @patch("extractor._request")
    def test_repair_keeps_already_grounded_task_only_once(self, request):
        text = "明天下午三点，报告会、研讨会同时举行。"
        good = dict(TASK, title="报告会", when="明天下午三点", start="2026-12-06T15:00")
        second = dict(good, title="研讨会")
        def response(tasks):
            return {"done": True, "message": {"content": json.dumps({"tasks": tasks})}}
        request.side_effect = [{"model_info": {"arch": "qwen2"}}, response([good, dict(good, title="活动时间")]),
                               response([good, second, second])]
        tasks = extract_tasks(text, GROUP, SENT, "model")
        self.assertEqual([task["title"] for task in tasks], ["报告会", "研讨会"])

    @patch("extractor._request")
    def test_one_repair_recovers_grounded_name_and_full_range(self, request):
        text = "活动主题：药理研讨会。活动时间：12月10 日12:30至14:00。"
        first = dict(TASK, when="12月10 日12:30至", title="12月10 日12:30至", start="2026-12-10T12:30")
        def chat(task):
            return {"done": True, "message": {"content": json.dumps({"tasks": [task]})}}
        for title, expected in (("药理研讨会", 1), ("活动时间", 0)):
            request.side_effect = [{"model_info": {"arch": "qwen2"}}, chat(first),
                                   chat(dict(first, title=title, when="12月10 日12:30至14:00"))]
            request.reset_mock()
            tasks = extract_tasks(text, GROUP, SENT, "qwen2.5:7b")
            self.assertEqual(request.call_count, 3)
            self.assertEqual(len(tasks), expected)
            if tasks:
                self.assertEqual(tasks[0]["end"], "2026-12-10T14:00:00")

    @patch("extractor._request")
    def test_one_repair_for_grounded_relative_task_with_bad_output(self, request):
        source = "请各组在明天下午3点前提交实验报告。"
        valid = dict(TASK, title="提交实验报告", when="明天下午3点前", start="2026-12-07T15:00")
        for invalid in ("bad json", json.dumps({"tasks": [dict(valid, start="2026-12-07T03:00")]})):
            request.reset_mock()
            request.side_effect = [{"model_info": {"arch": "qwen2"}},
                                   {"done": True, "message": {"content": invalid}},
                                   {"done": True, "message": {"content": json.dumps({"tasks": [valid]})}}]
            task, = extract_tasks(source, GROUP, datetime(2026, 12, 6, 9), "model")
            self.assertEqual((task["title"], task["start"]), ("提交实验报告", "2026-12-07T15:00:00"))
            self.assertEqual(request.call_count, 3)

        request.reset_mock()
        wrong_day = json.dumps({"tasks": [dict(valid, start="2026-12-06T15:00:00")]})
        request.side_effect = [{"model_info": {"arch": "qwen2"}}, {"done": True, "message": {"content": wrong_day}}]
        task, = extract_tasks(source, GROUP, datetime(2026, 12, 6, 9), "model")
        self.assertEqual(task["start"], "2026-12-07T15:00:00")
        self.assertEqual(request.call_count, 2)

    @patch("extractor._request")
    def test_blank_or_truncated_cloud_response_is_retryable(self, request):
        for reason in ("length", "stop"):
            request.return_value = {"choices": [{"finish_reason": reason, "message": {"content": "   "}}]}
            with self.assertRaises(ExtractionError):
                extract_tasks(TEXT, GROUP, SENT, "deepseek-flash", "deepseek")

    @patch("extractor._chat")
    def test_end_of_day_2400_and_period_dotted_clock(self, chat):
        ddl_text = "问卷ddl为【11.16（周一）24:00前】，超过ddl还未填写的话将不再收集信息"
        for candidate, expected in (
            ({"title": "填写问卷", "when": "11.16（周一）24:00前", "start": "2026-11-16T23:59:00", "end": None, "all_day": False},
             ("2026-11-16T23:59:00", False)),
            ({"title": "填写问卷", "when": "11.16（周一）24:00前", "start": "2026-11-17T00:00:00", "end": None, "all_day": False},
             ("2026-11-17T00:00:00", False)),
            ({"title": "填写问卷", "when": "11.16（周一）24:00前", "start": "2026-11-16", "end": None, "all_day": True},
             ("2026-11-16", True)),
        ):
            with self.subTest(expected=expected):
                chat.return_value = json.dumps({"tasks": [candidate]})
                task, = extract_tasks(ddl_text, GROUP, date(2026, 11, 16), "test", "deepseek")
                self.assertEqual((task["start"], task["all_day"]), expected)

        # Same-day 00:00 is 24 hours too early for 24:00 and must be rejected.
        chat.return_value = json.dumps({"tasks": [
            {"title": "填写问卷", "when": "11.16（周一）24:00前", "start": "2026-11-16T00:00:00", "end": None, "all_day": False}
        ]})
        self.assertEqual(extract_tasks(ddl_text, GROUP, date(2026, 11, 16), "test", "deepseek"), [])

        # Period + dot clock such as "周三晚上8.45" must not be misparsed as August 45.
        dot_text = "预计在『周三晚上8.45』进行排练录音频"
        chat.return_value = json.dumps({"tasks": [
            {"title": "排练录音频", "when": "周三晚上8.45", "start": "2026-11-18T20:45:00", "end": None, "all_day": False}
        ]})
        task, = extract_tasks(dot_text, GROUP, date(2026, 11, 16), "test", "deepseek")
        self.assertEqual(task["start"], "2026-11-18T20:45:00")

        # Group invoice reminder without a date triggers undated extraction.
        undated = []
        chat.return_value = json.dumps({"undated": ["发发票"]})
        self.assertEqual(extract_tasks("大家记得给我发发票哦[嘿哈]", GROUP, date(2026, 12, 4),
                                       "test", "deepseek", undated=undated), [])
        self.assertEqual(undated, [{"title": "发发票", "when": ""}])

    @patch("extractor._chat")
    def test_compact_clock_range_not_misparsed_as_month_day(self, chat):
        text = "示例中心交流会（101会议室）\n明天20:30-22:30\n请带上讨论材料"
        chat.return_value = json.dumps({"tasks": [{
            "title": "示例中心交流会（101会议室）",
            "when": "明天20:30-22:30",
            "start": "2026-11-19T20:30:00",
            "end": "2026-11-19T22:30:00",
            "all_day": False,
        }]})
        task, = extract_tasks(text, GROUP, date(2026, 11, 18), "test", "deepseek")
        self.assertEqual((task["start"], task["end"]), ("2026-11-19T20:30:00", "2026-11-19T22:30:00"))

        # Even if a small model miscalculates the relative date on a single-day clock range,
        # it is corrected to the exact relative date rather than crashing.
        chat.return_value = json.dumps({"tasks": [{
            "title": "示例中心交流会（101会议室）",
            "when": "明天20:30-22:30",
            "start": "2026-11-18T20:30:00",
            "end": "2026-11-18T22:30:00",
            "all_day": False,
        }]})
        task, = extract_tasks(text, GROUP, date(2026, 11, 18), "test", "deepseek")
        self.assertEqual((task["start"], task["end"]), ("2026-11-19T20:30:00", "2026-11-19T22:30:00"))

        # Pure clock range without a date must not invent a date from "00-17".
        chat.return_value = json.dumps({"tasks": [{
            "title": "排练彩排",
            "when": "14:00-17:30",
            "start": "2026-11-22T14:00:00",
            "end": "2026-11-22T17:30:00",
            "all_day": False,
        }]})
        self.assertEqual(extract_tasks("排练彩排 14:00-17:30", GROUP, date(2026, 11, 18), "test", "deepseek"), [])

    @patch("extractor.http.client.HTTPSConnection")
    @patch.dict("os.environ", {"DEEPSEEK_API_KEY": ""})
    def test_explicit_api_key_works_without_env_var(self, connect):
        response = Mock(status=200)
        response.read.return_value = json.dumps({"data": [{"id": "deepseek-flash"}]}).encode("utf-8")
        connect.return_value.getresponse.return_value = response
        check_model("deepseek-flash", "deepseek", api_key="sk-saved-key")
        headers = connect.return_value.request.call_args.args[3]
        self.assertEqual(headers["Authorization"], "Bearer sk-saved-key")

    @patch("extractor._request")
    def test_relevance_and_user_profile_are_passed_and_validated(self, request):
        content = json.dumps({"tasks": [{
            "title": "提交报销单",
            "when": "明天15:00",
            "start": "2026-12-06T15:00",
            "end": None,
            "all_day": False,
            "relevance": "others",
            "relevance_reason": "仅指定小王",
        }]})
        request.return_value = {"choices": [{"finish_reason": "stop", "message": {"content": content}}]}
        tasks = extract_tasks(
            "@小王 明天15:00提交报销单", GROUP, SENT, "deepseek-flash", "deepseek",
            api_key="sk-test", user_profile={"names": "小林", "roles": "前端开发"},
        )
        self.assertEqual(tasks, [{
            "title": "提交报销单",
            "start": "2026-12-06T15:00:00",
            "end": None,
            "all_day": False,
            "relevance": "others",
            "relevance_reason": "仅指定小王",
        }])
        payload = request.call_args.args[2]
        user_msg = json.loads(payload["messages"][1]["content"])
        self.assertEqual(user_msg["我的称呼"], "小林")
        self.assertEqual(user_msg["我的角色分工"], "前端开发")
        self.assertNotIn(GROUP, str(payload))
        self.assertEqual(request.call_args.kwargs, {"api_key": "sk-test"})

    @patch("extractor._chat")
    def test_undated_personal_mention_extracts_object_relevance(self, chat):
        chat.return_value = json.dumps({"undated": [
            {"title": "发周报", "relevance": "mine", "relevance_reason": "点名小林"}
        ]})
        undated = []
        extract_tasks("@小林 记得把周报发群里", GROUP, SENT, "deepseek-flash", "deepseek",
                      undated=undated, user_profile={"names": "小林", "roles": ""})
        self.assertEqual(undated, [{"title": "发周报", "when": "", "relevance": "mine", "relevance_reason": "点名小林"}])


if __name__ == "__main__":
    unittest.main()
