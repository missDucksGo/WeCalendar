import unittest
from datetime import date

from wechat_transcript import parse_wechat_transcript


def rows(source, **kwargs):
    return [(body, stamp.strftime("%Y-%m-%d %H:%M:%S") if stamp else None)
            for body, stamp in parse_wechat_transcript(source, **kwargs)]


class WechatTranscriptTests(unittest.TestCase):
    def test_copy_from_group_with_date_dividers(self):
        record = ('Dear:\r\n微信群“合唱社”的聊天记录如下：\r\n'
                  '—————  2026-12-05  —————\r\n合唱团 小林  下午2:08\r\n'
                  '请明天排练。\r\n时间：2026年12月6日 14:30\r\n地点：音乐厅。\r\n'
                  '14:30 开始签到\r\n\r\n同学B  15:09:25\r\n收到！\r\n'
                  '—————  2026-12-06  —————\r\n组长  上午9:00\r\n下午带上乐谱')
        self.assertEqual(rows(record), [
            ('请明天排练。\n时间：2026年12月6日 14:30\n地点：音乐厅。\n14:30 开始签到', '2026-12-05 14:08:00'),
            ('收到！', '2026-12-05 15:09:25'), ('下午带上乐谱', '2026-12-06 09:00:00')])

    def test_full_date_and_speaker_in_either_order(self):
        record = ('小林 2026-12-05 14:08\n明天下午来排练。\n\n'
                  '[2026/12/6 09:20] 小周: 明天交读书笔记。\n'
                  '2026.12.7 10:23:45 小林\n报名。\n'
                  '小周(2026年12月8日 09:16)：好，周五见。')
        self.assertEqual(rows(record, reference_date=date(2001, 2, 3)), [
            ('明天下午来排练。', '2026-12-05 14:08:00'), ('明天交读书笔记。', '2026-12-06 09:20:00'),
            ('报名。', '2026-12-07 10:23:45'), ('好，周五见。', '2026-12-08 09:16:00')])

    def test_header_split_across_lines(self):
        record = ('以下是群聊“读书社”的聊天记录：\n2026年12月5日（周六）\n'
                  '14:08\n小林：\n明天带书。\n小周:\n14:20\n好的。\n'
                  '2026/12/06 10:10\n小周：到啦。')
        self.assertEqual(rows(record), [('明天带书。', '2026-12-05 14:08:00'),
                                       ('好的。', '2026-12-05 14:20:00'),
                                       ('到啦。', '2026-12-06 10:10:00')])

    def test_desktop_copy_with_nickname_on_its_own_line(self):
        records = ('小齐\n2026/1/5  1:08\n[Sticker]\n\nRiver.\n2026/1/5 10:15\n'
                   '请问报告几号交？\n\n小齐\n2026/1/5 10:18\n1月16日。\n\n'
                   'River.\n2026/1/6 18:30\n活动分为两部分。\n地点\n2026/1/10 14:00\n'
                   '按通知到场。\n\n请记得签到！\n\nRiver.\n2026/1/6 18:30\n[Photo] demo.dat')
        self.assertEqual(rows(records), [
            ('[Sticker]', '2026-01-05 01:08:00'), ('请问报告几号交？', '2026-01-05 10:15:00'),
            ('1月16日。', '2026-01-05 10:18:00'),
            ('活动分为两部分。\n地点\n2026/1/10 14:00\n按通知到场。\n\n请记得签到！', '2026-01-06 18:30:00'),
            ('[Photo] demo.dat', '2026-01-06 18:30:00')])

    def test_markdown_copy_and_plain_windows_paths(self):
        note = r'见 www\.example.org。请确认\~'
        path = 'C:\\test\\docs\\'
        records = ['甲', '2026/1/5 12:10', note, path, '', '乙', '2026/1/5 15:20', '收到']
        escaped = '\\\n'.join(records)
        self.assertEqual(rows(escaped), [('见 www.example.org。请确认~\n' + path, '2026-01-05 12:10:00'),
                                         ('收到', '2026-01-05 15:20:00')])
        self.assertEqual(rows('\n'.join(records))[0][0], note + '\n' + path)

    def test_keep_multiline_body_punctuation_and_dates(self):
        self.assertEqual(rows('小林 2026-12-05 14:08\n时间：\n2026-12-06 14:30\n地点：办公室\n\n  带上书。'),
                         [('时间：\n2026-12-06 14:30\n地点：办公室\n\n  带上书。', '2026-12-05 14:08:00')])

    def test_clock_only_preserves_messages_with_or_without_anchor(self):
        record = '小林 09:17\n明天集合\n小王 13:06\n收到'
        self.assertEqual(rows(record), [('明天集合', None), ('收到', None)])
        self.assertEqual(rows(record, reference_date=date(2026, 12, 5)),
                         [('明天集合', '2026-12-05 09:17:00'), ('收到', '2026-12-05 13:06:00')])
        self.assertEqual(rows(record.replace('13:06', '02:13'), reference_date=date(2026, 12, 5)),
                         [('明天集合', '2026-12-05 09:17:00'), ('收到', None)])

    def test_invalid_times_or_empty_body_fail_whole_transcript(self):
        for record in ('小林 2026-02-31 13:20\n通知', '小林 2026-02-21 27:14\n通知',
                       '小林 2026-02-12 10:00\n通知。\n小王 2026-02-12 11:10',
                       '微信群“读书社”的聊天记录如下：\n小林:\n明天集合'):
            with self.subTest(record=record), self.assertRaises(ValueError):
                rows(record)

    def test_plain_messages_use_existing_import(self):
        for text in ('明天开会。', '明天提交报告 18:00', '期末考试 2026年12月5日 14:30', '请查看群里的聊天记录',
                     '活动时间：2026年12月5日 14:30\n地点：图书馆',
                     '活动通知\n2026年12月5日 14:30\n请参加。', ''):
            self.assertEqual(rows(text), [])

    def test_separator_between_messages_only(self):
        record = '小林 2026-12-05 10:00\n活动时间为 14:30\n签到 14:30\n集合 14:40\n---\n须知\n--------\n小王 10:01\n收到\n--------'
        self.assertEqual(rows(record), [('活动时间为 14:30\n签到 14:30\n集合 14:40\n---\n须知', '2026-12-05 10:00:00'),
                                       ('收到', '2026-12-05 10:01:00')])

    def test_explicit_or_supplied_year_resolves_month_day_headers(self):
        messages = '小林 12月5日 14:08\n明天交书\n小周 12/06 15:30\n后天开会'
        self.assertEqual(rows(messages), [('明天交书', None), ('后天开会', None)])
        expected = [('明天交书', '2026-12-05 14:08:00'), ('后天开会', '2026-12-06 15:30:00')]
        self.assertEqual(rows(messages, reference_date=date(2026, 6, 1)), expected)
        self.assertEqual(rows(messages.replace('12月5日', '2026年12月5日')), expected)
        self.assertEqual(rows(messages.replace('12/06', '01/06'), reference_date=date(2026, 12, 5)),
                         [('明天交书', '2026-12-05 14:08:00'), ('后天开会', None)])

    def test_body_date_and_boundaries_survive_unknown_headers(self):
        messages = ('小林 16:08\n活动日期：\n2026-12-10\n-------\n小周 15:00\n收到\n'
                    '———— 12月5日 ————\n小周 16:00\n2026年12月9日开读书会。\n'
                    '小林 2026-12-06 10:00\n明天去图书馆。\n小周 10:10\n可以。')
        self.assertEqual(rows(messages), [('活动日期：\n2026-12-10', None), ('收到', None),
                                          ('2026年12月9日开读书会。', None),
                                          ('明天去图书馆。', '2026-12-06 10:00:00'),
                                          ('可以。', '2026-12-06 10:10:00')])

    def test_ambiguous_rollover_clears_previous_day(self):
        messages = ('小林 2026-12-05 21:00\n甲\n小周 08:00\n乙\n小林 11:00\n丙\n'
                    '小周 2026-12-07 10:15\n丁')
        self.assertEqual(rows(messages), [('甲', '2026-12-05 21:00:00'), ('乙', None),
                                          ('丙', None), ('丁', '2026-12-07 10:15:00')])

    def test_trailing_activity_date_is_body_not_sender_date(self):
        messages = '小林 2026-12-05 14:08\n排练日期：\n2026-12-10\n小周 14:10\n收到'
        self.assertEqual(rows(messages), [('排练日期：\n2026-12-10', '2026-12-05 14:08:00'),
                                          ('收到', '2026-12-05 14:10:00')])

    def test_relative_time_range_line_in_body_is_not_a_header(self):
        messages = ('示例甲\n2026/11/16  8:43\n周三 14:00\n明天 20:30\n\n'
                    '示例甲\n2026/11/18 21:42\n示例中心交流会（101会议室）\n'
                    '明天20:30-22:30\n请带上讨论材料\n\n'
                    '示例甲\n2026/11/19 15:08\n今天开会，周四见')
        self.assertEqual(rows(messages), [
            ('周三 14:00\n明天 20:30', '2026-11-16 08:43:00'),
            ('示例中心交流会（101会议室）\n明天20:30-22:30\n请带上讨论材料', '2026-11-18 21:42:00'),
            ('今天开会，周四见', '2026-11-19 15:08:00'),
        ])

    def test_parenthesized_deadline_body_line_is_not_a_header(self):
        messages = ('示例乙\n2026/12/06 21:01\n周二练习的截止时间为明天讨论课后（12月7日10：00）')
        self.assertEqual(rows(messages), [
            ('周二练习的截止时间为明天讨论课后（12月7日10：00）', '2026-12-06 21:01:00'),
        ])


if __name__ == "__main__":
    unittest.main()
