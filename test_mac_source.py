"""Exercise a simulated macOS notification UI without requesting Accessibility."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from uuid import uuid4


def node(role, *, subrole='', identifier='', value='', description='', children=()):
    return {
        'attributes': {'AXRole': role, 'AXSubrole': subrole, 'AXIdentifier': identifier,
                       'AXValue': value, 'AXDescription': description},
        'nodes': list(children),
    }


def banner(app='微信', group='研发一组', text='小顾：明天下午三点讨论需求', uid=None, sender=None):
    fields = [node('AXStaticText', identifier='title', value=group)]
    if sender is not None:
        fields.append(node('AXStaticText', identifier='subtitle', value=sender))
    fields.append(node('AXStaticText', identifier='body', value=text))
    description = app + ' ' + ', '.join(field['attributes']['AXValue'] for field in fields)
    return node('AXGroup', subrole='AXNotificationCenterBanner', identifier=uid or str(uuid4()),
                description=description, children=fields)


@unittest.skipUnless(sys.platform == 'darwin' and shutil.which('swiftc'), 'requires macOS and swiftc')
class NotificationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.exe = Path(cls.tmp.name, 'read-fixtures')
        subprocess.run(['swiftc', '-D', 'FIXTURE', '-module-cache-path', str(Path(cls.tmp.name, 'modules')),
                        str(Path(__file__).with_name('mac_source.swift')), '-o', str(cls.exe)], check=True)

    def snapshot(self, *rows, sources=('微信', 'WeChat'), other_names=()):
        window = node('AXWindow', subrole='AXSystemDialog', children=rows)
        fixture = {'windows': [window], 'sources': sources, 'otherNames': other_names}
        run = subprocess.run([self.exe, '研发一组'], input=json.dumps(fixture), text=True,
                             capture_output=True, check=True)
        self.assertEqual(run.stderr, '')
        return json.loads(run.stdout)

    def test_target_banner_deduplicates_across_visible_views(self):
        uid = str(uuid4())
        result = self.snapshot(banner(uid=uid), banner(app='WeChat', uid=uid))
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(result['notifications'], [
            {'id': uid.upper(), 'group': '研发一组', 'text': '明天下午三点讨论需求'}])

    def test_reject_unrelated_or_similar_names_without_content_leak(self):
        result = self.snapshot(banner(app='WeChat Work'), banner(app='微信读书'),
                               banner(group='研发一组家属群'), banner(group='小顾', text='研发一组：私聊'))
        self.assertEqual(result['notifications'], [])
        self.assertNotIn('私聊', json.dumps(result, ensure_ascii=False))

    def test_history_stacks_hidden_preview_and_incomplete_banners(self):
        stack = node('AXGroup', subrole='AXNotificationCenterBannerStack', children=[banner()])
        history = node('AXGroup', identifier='AXNotificationListItems', children=[banner()])
        result = self.snapshot(stack, history, banner(text='你收到一条新消息'), banner(uid='bad'),
                               banner(text='小顾：明天下午三点开会，明天……'))
        self.assertEqual(result['notifications'], [])
        self.assertEqual(result['diagnostics']['visible'], 3)
        self.assertEqual(result['diagnostics']['unreadable'], 3)

    def test_reject_free_form_or_duplicate_title_fields(self):
        unsafe = banner()
        unsafe['nodes'].append(node('AXStaticText', identifier='title', value='小顾'))
        self.assertEqual(self.snapshot(unsafe)['notifications'], [])

    def test_separate_sender_and_body_preserve_time_and_punctuation(self):
        result = self.snapshot(banner(sender='小顾', text='请在明天16:30提交初稿'))
        self.assertEqual(result['notifications'][0]['text'], '请在明天16:30提交初稿')

    def test_hide_summaries_ellipses_and_duplicate_sender_fields(self):
        duplicate = banner(sender='小顾')
        duplicate['nodes'].append(node('AXStaticText', identifier='subtitle', value='另一人'))
        marked = banner(sender='小顾')
        marked['nodes'].append(node('AXStaticText', identifier='summary', value='摘要'))
        result = self.snapshot(duplicate, marked, banner(sender='通知摘要', text='明天开会'),
                               banner(sender='小顾', text='3 条新消息'), banner(text='[3条]小顾：明天开会'),
                               banner(text='小顾：…明天开会'), banner(sender='小顾', text='你收到了一条新消息'))
        self.assertEqual(result['notifications'], [])
        self.assertEqual(result['diagnostics']['unreadable'], 7)

    def test_ignore_absent_wechat_and_ambiguous_app_name(self):
        self.assertEqual(self.snapshot(banner(), sources=())['status'], 'wechat_not_running')
        collision = self.snapshot(banner(), other_names=['微信'])
        self.assertEqual(collision['status'], 'ambiguous_source')
        self.assertEqual(collision['notifications'], [])


if __name__ == '__main__':
    unittest.main()
