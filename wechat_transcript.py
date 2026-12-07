"""Read the headers WeChat includes when several chat messages are copied."""

import re
import unicodedata
from datetime import date, datetime
from typing import NamedTuple, Optional

from history_dates import _divider


_MONTH_DAY = re.compile(r"(\d{1,2})([-/.月])\s*(\d{1,2})[日号]?")
_DAY = (r"(?:(?:\d{4}[-/.])?\d{1,2}[-/.]\d{1,2}|(?:\d{4}年\s*)?\d{1,2}月\s*\d{1,2}[日号]?)"
        r"(?:\s*[（(]?(?:星期|周|礼拜)[一二三四五六日天][）)]?)?")
_CLOCK = r"(?:(?:上午|下午|早上|晚上|中午|凌晨|am|pm)\s*)?\d{1,2}[:：]\d{2}(?:[:：]\d{2})?(?:\s*[AP]M)?"
_STAMP = rf"(?P<stamp>(?:{_DAY}(?:[ T\t]+|(?<=[^\d])))?{_CLOCK})"
_BARE_STAMP = re.compile(rf"[\[【（(]?{_STAMP}[\]】）)]?", re.I)
_FULL_STAMP_LINE = re.compile(rf"(?=\d{{4}}[-/.年]){_DAY}[ T\t]+{_CLOCK}", re.I)
_URL = re.compile(r"(?:https?://|www\\?\.)[^\s，。；、]+", re.I)
_SENDER_FIRST = re.compile(
    rf"(?P<sender>.{{1,96}}?)(?:[ \t]+|(?<!\d)[:：][ \t]*|[:：][ \t]+|(?=[\[【（(]))[\[【（(]?{_STAMP}[\]】）)]?"
    r"(?:[ \t]*[:：][ \t]*(?P<body>.*))?", re.I)
_STAMP_FIRST = re.compile(
    rf"[\[【（(]?{_STAMP}(?:[\]】）)][ \t]*|[ \t]+)(?P<sender>[^:：]{{1,96}}?)"
    r"(?:[ \t]*[:：][ \t]*(?P<body>.*))?", re.I)
_SPEAKER = re.compile(r"(?P<sender>[^:：]{1,96}?)\s*[:：][ \t]*(?P<body>.*)")
_INTRO = re.compile(r"(?:(?:以下(?:是|为|為).*|(?:微信)?群聊.+的|.+(?:和|与|與).+的)?"
                    r"聊天[记記][录錄](?:\s*如下)?|.+的聊天[记記][录錄]\s*如下)\s*[:：]?")
_BAR = re.compile(r"[-—–─━=－]{3,}")
_LABEL = re.compile(r"(?:.*(?:时间|日期|地点|安排|截止|时段|ddl|deadline)(?:为|是|在)?|"
                    r"注意事项|备注|说明|主题|地址|联系人|报名|签到|报到|集合|开始|结束|开场|散场|日程|内容)", re.I)


class _Header(NamedTuple):
    stamp: str
    body: str
    lines: int
    sender: str = ""


def _sender(name):
    name = name.strip()
    # A labelled date in a notice belongs to the body of its message.
    return (bool(name) and not _LABEL.fullmatch(name) and not re.search(r"[\n，。！？；：:]", name)
            and not re.search(r"(?:ddl|deadline)\s*(?:为|是|在)", name, re.I)
            and not re.search(
                r"(?:\d+月\d+[日号]?|\d+[-/.]\d+|昨天|今天|前天|明天|后天|大后天|"
                r"今晚|明晚|上午|下午|晚上|中午|凌晨|(?:本|这|下)?(?:周|星期|礼拜)[一二三四五六日天])$",
                name))


def _copy_lines(text):
    lines = text.strip().lstrip("\ufeff").strip().splitlines()
    # Some paste surfaces insert Markdown hard breaks on every line. Detect
    # those on the copied sender and timestamp, before touching any body.
    if any(line.endswith("\\") and _FULL_STAMP_LINE.fullmatch(line[:-1].strip())
           and i and lines[i - 1].endswith("\\") and _sender(lines[i - 1][:-1])
           for i, line in enumerate(lines)):
        cleaned = []
        for line in lines:
            if line.endswith("\\"):
                line = line[:-1]
            line = _URL.sub(lambda m: m[0].replace(r"\.", "."), line)
            line = re.sub(r"(?<=[\u3400-\u9fff])\\~(?=\s|$)", "~", line)
            cleaned.append(line)
        return cleaned
    return lines


def _header(lines, i):
    line = lines[i].strip()
    # Read standalone timestamps before looking for a sender: a date must
    # never become the sender in a clock-only header.
    timestamp = _BARE_STAMP.fullmatch(line)
    if timestamp:
        if i + 1 < len(lines):
            speaker = _SPEAKER.fullmatch(lines[i + 1].strip())
            if speaker and _sender(speaker["sender"]):
                return _Header(timestamp["stamp"], speaker["body"], 2, speaker["sender"].strip())
        return None
    for pattern in (_SENDER_FIRST, _STAMP_FIRST):
        match = pattern.fullmatch(line)
        if not match or not _sender(match["sender"]):
            continue
        if (pattern is _SENDER_FIRST and match["body"] is None
                and re.search(r"[（(]\s*" + re.escape(match["stamp"]) + r"\s*[）)]\s*$", line)):
            continue  # A body line can end with a parenthesized date and time.
        if (pattern is _STAMP_FIRST and match["body"] is None and
                not re.match(rf"(?:[\[【（(]|{_DAY})", line)):
            continue  # "14:30 开始签到" is an ordinary line of a notice.
        return _Header(match["stamp"], match["body"] or "", 1, match["sender"].strip())
    speaker = _SPEAKER.fullmatch(line)
    if speaker and _sender(speaker["sender"]) and not speaker["body"] and i + 1 < len(lines):
        timestamp = _BARE_STAMP.fullmatch(lines[i + 1].strip())
        if timestamp:
            return _Header(timestamp["stamp"], "", 2, speaker["sender"].strip())
    # Desktop copies can put the nickname alone on the first line of a
    # block. A fully dated timestamp on the next line distinguishes this
    # layout from time rows or date fields in the middle of a message.
    at_boundary = i == 0 or not lines[i - 1].strip() or _BAR.fullmatch(lines[i - 1].strip()) or _INTRO.fullmatch(lines[i - 1].strip())
    if (at_boundary and i + 1 < len(lines) and len(line) <= 96 and _sender(line)
            and not line.endswith(("通知", "公告", "说明"))):
        timestamp = _FULL_STAMP_LINE.fullmatch(lines[i + 1].strip())
        if timestamp:
            return _Header(timestamp[0], "", 2, line)
    return None


def _date_heading(line):
    label = line.strip()
    match = re.fullmatch(rf"{_BAR.pattern}\s*(.+?)\s*{_BAR.pattern}", label)
    label = match[1] if match else label
    return label if re.fullmatch(_DAY, label) else None


def _parts(label, anchor, latest_day, previous=None):
    """Read a valid header, leaving its day unknown when no year/day is grounded."""
    label = unicodedata.normalize("NFKC", label)
    partial = _MONTH_DAY.match(label)
    if partial:
        month, separator, day_number = partial.groups()
        month_day = (int(month), int(day_number))
        if not anchor or (latest_day and month_day < (latest_day.month, latest_day.day)):
            # A leap year validates a month and day without assigning a sending year.
            try:
                date(2000, *month_day)
            except ValueError as exc:
                raise ValueError("聊天记录中的发送日期无效，请核对消息头。") from exc
            clock_part = re.search(_CLOCK + "$", label, re.I)
            if not clock_part:
                return None, None
            label, anchor = clock_part[0], None
        else:
            label = str(anchor.year) + ("年" if separator == "月" else separator) + label
    day, clock = _divider(label, date.min)
    if day is None and clock is None:
        raise ValueError("聊天记录中的发送日期或时间无效，请核对消息头。")
    if day is None and anchor and (not previous or clock >= previous.time()):
        day = anchor
    return day, clock


def parse_wechat_transcript_detailed(text: str, *, reference_date: Optional[date] = None) -> list[tuple[str, str, Optional[datetime]]]:
    """Return (sender, body, sent_at) tuples, or [] for plain text."""
    lines = _copy_lines(text)
    if not lines:
        return []
    if len(lines) == 1:
        header = _header(lines, 0)
        if not header or not header.body:
            return []  # An ordinary single-line event can end with a date and clock.
    i = 0
    if lines[0].strip().lower() in ("dear:", "dear："):
        following = next((n for n in range(1, len(lines)) if lines[n].strip()), None)
        if following is not None and _INTRO.fullmatch(lines[following].strip()):
            i = following
    structured = bool(_INTRO.fullmatch(lines[i].strip()))
    if structured:
        i += 1
    section = reference_date
    latest_day = None
    previous = stamp = None
    sender = ""
    body = None
    messages = []

    def finish():
        if body is None:
            return
        value = "\n".join(body).strip("\n")
        if not value.strip():
            raise ValueError("有一条聊天记录只有发送者和时间，请补上正文。")
        messages.append((sender, value, stamp))

    while i < len(lines):
        line = lines[i]
        label = line.strip()
        if _BAR.fullmatch(label) and body is not None:
            j = i + 1
            while j < len(lines) and not lines[j].strip():
                j += 1
            if j == len(lines) or _header(lines, j) or _date_heading(lines[j]):
                i = j
                continue
        if label:
            date_label = _date_heading(label)
            if date_label:
                # A bare date inside a notice is content unless followed by
                # another message header. The decorated day is WeChat metadata.
                j = i + 1
                while j < len(lines) and not lines[j].strip():
                    j += 1
                # In a multiline notice a date can itself be the value of a
                # field, immediately before the next person's message.
                previous_line = lines[i - 1].strip() if i else ""
                follows_field = body is not None and previous_line.endswith(("：", ":"))
                if _BAR.match(label) or (not follows_field and j < len(lines) and _header(lines, j)):
                    day, _ = _parts(date_label, section, latest_day)
                    finish()
                    structured = True
                    section, previous, stamp, sender, body = day, None, None, "", None
                    latest_day = day
                    i = j
                    continue
        header = _header(lines, i) if label else None
        if header:
            finish()
            day, clock = _parts(header.stamp, section, latest_day, previous)
            if clock is None:
                raise ValueError("聊天记录中的发送日期或时间无效，请核对消息头。")
            section = day
            latest_day = section
            stamp = datetime.combine(section, clock).astimezone() if section else None
            previous = stamp
            sender = header.sender
            body = [header.body] if header.body else []
            structured = True
            i += header.lines
            continue
        if body is not None:
            body.append(line)
        elif label and not _BAR.fullmatch(label):
            if not structured:
                return []
            raise ValueError("无法辨认这条聊天记录的消息头。请保留每条消息的发送者和时分，以及所属日期。")
        i += 1
    finish()
    if structured and not messages:
        raise ValueError("聊天记录中没有带发送时间的消息，请一并复制消息头和正文。")
    return messages


def parse_wechat_transcript(text: str, *, reference_date: Optional[date] = None) -> list[tuple[str, Optional[datetime]]]:
    """Return bodies with a Mac-local sending time or None, or [] for plain text.

    A manually supplied date may anchor a group of clock-only headers. Embedded
    full dates take precedence. Without a reliable sending day, the message
    body can still contain a complete event date.
    """
    return [(body, stamp) for _, body, stamp in parse_wechat_transcript_detailed(text, reference_date=reference_date)]
