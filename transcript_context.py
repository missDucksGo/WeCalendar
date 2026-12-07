"""Resolve a short deadline answer against the immediately preceding question."""

import re
import unicodedata
from datetime import date, datetime, time, timedelta

from extractor import _clocks, _grounded_title, _relative_date


_DAY = (r"(?:(?:\d{4}年\s*)?\d{1,2}月\s*\d{1,2}[日号]|"
        r"(?:\d{4}[-/.])?\d{1,2}[-/.]\d{1,2}|今天|明天|后天|"
        r"(?:本|这|下)(?:周|星期)[一二三四五六日天])")
_CLOCK = (r"(?:(?:上午|下午|中午|晚上|凌晨)?\s*(?:\d{1,2}[:：]\d{2}(?::\d{2})?|"
          r"[\d零一二两三四五六七八九十]{1,3}[点时](?:半|[\d零一二三四五六七八九十]{1,3}分?)?))")
_DEADLINE = r"(?:截止(?:时间|日期)?|ddl|deadline)"
_ASK_TIME = r"(?:什么时间|什么时候|啥时候|哪一?天|几月几[日号]|几[号点])"
_TOPIC = r"(?P<topic>[\w（()）\-· ]{1,45}?)"
_QUESTION = [
    re.compile(_TOPIC + rf"(?:的)?{_DEADLINE}(?:是|在|到)?\s*(?:{_ASK_TIME}|{_DAY}(?:\s*{_CLOCK})?吗)"
               r"[呢啊呀嘛吗]?", re.I),
    re.compile(_TOPIC + rf"(?:是)?\s*{_ASK_TIME}\s*(?:{_DEADLINE}|(?:要|需要)?(?:上交|提交|交))"
               r"[呢啊呀嘛吗]?", re.I),
]
_ANSWER = re.compile(rf"(?:(?:{_DEADLINE}\s*)?(?:是|为|到|定在)\s*)?"
                     rf"(?P<day>{_DAY})(?:[ \t]*(?P<clock>{_CLOCK}))?(?P<tail>.*)", re.I)
_ADMIN_FOLLOWUP = re.compile(rf"(?:我|我们|老师|助教)?(?:稍后|一会儿?|等下|晚点|随后|待会儿?)"
                             rf"(?:会)?(?:把|将)?(?:具体的?|这个)?{_DEADLINE}"
                             r"(?:加到|写到|补到|更新到|贴到|发到|发布在|公布在)"
                             r"[\w ]{0,16}(?:网(?:站)?|平台|公告|课程表|群|页面)(?:上|里|中)?", re.I)
_DEADLINE_IN_TOPIC = re.compile(_DEADLINE, re.I)


def deadline_names_task(event, task):
    """Check if this reply supplies the deadline of the preceding assignment."""
    topic = event["title"].removesuffix(" 截止")
    title = re.sub(r"^(?:完成|提交|上交|做)\s*", "", task["title"])
    def key(value):
        return "".join(unicodedata.normalize("NFKC", value).casefold().split())
    return key(title) == key(topic)


def _question_topic(text):
    # Keep only a single deadline question. A closing thank-you and its emoji
    # are common in copied messages and do not supply another topic.
    text = re.sub(r"(?:[，,。！？?!\s]+)(?:谢谢|感谢)(?:老师|助教|大家|您)?"
                  r"(?:\[[^\[\]\n]{1,10}\])*[!！。\s]*$", "", text.strip())
    text = re.sub(r"^(?:(?:老师|助教)[，,：:\s]+)?(?:请问(?:一下)?|想问一下|想问下)?[，,\s]*", "", text)
    for form in _QUESTION:
        match = form.fullmatch(text.strip("？?。 \t"))
        if match:
            topic = match["topic"].strip()
            if (not _grounded_title(topic, topic)
                    or topic in {"这个", "那个", "这次", "那次", "它", "它们", "老师", "助教"}
                    or re.search(r"(?:以及|还是|或者|和|与|如果|假如|转述|转发|引用|请问)", topic)
                    or _DEADLINE_IN_TOPIC.search(topic)):
                return None
            return topic
    return None


def deadline_reply(previous, current):
    """Return one grounded deadline for an adjacent, affirmative date answer.

    Both records are (body, sent_at) from a single chat in display order.
    A day without a clock is an all-day deadline. A proposed day in a
    question never supplies the deadline: only the affirmative reply does.
    """
    answer, sent_at = current
    if previous is None:
        return None
    question, asked_at = previous
    if not isinstance(asked_at, datetime) or not isinstance(sent_at, datetime):
        return None
    if not timedelta(0) <= sent_at - asked_at <= timedelta(hours=6):
        return None
    reply = _ANSWER.fullmatch(unicodedata.normalize("NFKC", answer.strip()))
    if not reply:
        return None
    # A range, different subject, correction or tentative answer must not
    # become a deadline. Allow only a bare date or a note about posting it.
    tail = reply["tail"].strip(" \t，,。.!！")
    if tail and not _ADMIN_FOLLOWUP.fullmatch(tail.lstrip("~～ ")):
        return None
    topic = _question_topic(question)
    if not topic:
        return None
    try:
        day = _relative_date(reply["day"], sent_at.date())
        if day is None:
            digits = [int(part) for part in re.findall(r"\d+", reply["day"])]
            month, number = digits[-2:]
            # Same New Year convention as a dated single-message extraction.
            year = digits[0] if len(digits) == 3 else sent_at.year + (sent_at.month >= 11 and month <= 2)
            day = date(year, month, number)
        if reply["clock"]:
            clocks = _clocks(reply["clock"])
            if len(clocks) != 1:
                return None
            start = datetime.combine(day, time(*clocks[0][3])).isoformat()
        else:
            start = day.isoformat()
    except (ValueError, OverflowError):
        return None
    return {"title": f"{topic} 截止", "start": start, "end": None, "all_day": not reply["clock"]}
