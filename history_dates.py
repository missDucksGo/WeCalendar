"""Associate WeChat's rendered time dividers with the following text bubbles."""

import re
import unicodedata
from datetime import date, datetime, time, timedelta

_CLOCK = re.compile(
    r"(?<!\d)(?:(上午|下午|早上|凌晨|中午|晚上|am|pm)\s*)?"
    r"(\d{1,2}):(\d{2})(?::(\d{2}))?\s*(am|pm)?$", re.I,
)
_WEEK = re.compile(r"(?:星期|周|礼拜|週|禮拜)([一二三四五六日天])")
_ENGLISH_DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


def _weekday(label):
    match = _WEEK.fullmatch(label)
    if match:
        return "一二三四五六日".index(match[1].replace("天", "日"))
    for number, name in enumerate(_ENGLISH_DAYS):
        if label in (name, name[:3]):
            return number
    return None


def _date_label(label, today):
    relative = {"今天": 0, "今日": 0, "today": 0, "昨天": 1, "昨日": 1, "yesterday": 1,
                "前天": 2}
    if label in relative:
        return today - timedelta(days=relative[label])
    weekday = _weekday(label)
    if weekday is not None:
        days_back = (today.weekday() - weekday) % 7
        # E.g. a bare Saturday on Saturday could refer to today or last Saturday.
        return today - timedelta(days=days_back) if days_back else None
    # Chinese date dividers can include a redundant weekday.
    match = re.fullmatch(r"(.+?)\s*[(]?((?:星期|周|礼拜|週|禮拜)[一二三四五六日天])[)]?", label)
    if match:
        label, suffix = match.groups()
        weekday = _weekday(suffix)
    parts = re.fullmatch(r"(?:(\d{4})年)?(\d{1,2})月(\d{1,2})[日号號]?", label)
    if parts is None:
        parts = re.fullmatch(r"(?:(\d{4})[-/.])?(\d{1,2})[-/.](\d{1,2})", label)
    if not parts:
        return None
    year, month, day = parts.groups()
    month, day = int(month), int(day)
    # A year-less date in history denotes its most recent past occurrence.
    inferred_year = today.year - ((month, day) > (today.month, today.day))
    value = date(int(year) if year else inferred_year, month, day)
    if weekday is not None and value.weekday() != weekday:
        return None
    return value


def _divider(label, today):
    """Return (date, clock). Either part can be absent; both absent means unknown."""
    label = " ".join(unicodedata.normalize("NFKC", label).lower().split())
    label = re.sub(r"(?<=\d)t(?=\d{1,2}:)", " ", label)
    match = _CLOCK.search(label)
    try:
        if match is None:
            return _date_label(label, today), None
        prefix, hour, minute, second, suffix = match.groups()
        hour = int(hour)
        if prefix or suffix:
            if (prefix and suffix) or not 1 <= hour <= 12:
                return None, None
            period = prefix or suffix
            if period == "中午":
                if hour not in (11, 12, 1, 2):
                    return None, None
                hour = hour + 12 if hour <= 2 else hour
            elif period == "晚上" and hour == 12:
                return None, None  # ambiguous which side of midnight
            else:
                hour = hour % 12 + (12 if period in ("下午", "晚上", "pm") else 0)
        clock = time(hour, int(minute), int(second or 0))
        date_text = label[:match.start()].strip(" ,")
        if not date_text:
            return None, clock
        day = _date_label(date_text, today)
        return (day, clock) if day else (None, None)
    except (ValueError, OverflowError):
        return None, None


def _bounded_clock(clock, lower, upper):
    """Return a time only when exactly one day in the known interval fits."""
    first = datetime.combine(lower.date(), clock)
    if first < lower:
        first += timedelta(days=1)
    last = datetime.combine(upper.date(), clock)
    if last > upper:
        last -= timedelta(days=1)
    return first if first == last else None


def _message_dates(rows, now: datetime):
    """Yield text, date and divider time in display order.

    WeChat displays time dividers, not timestamps on every bubble. A text row
    before a usable divider has no timestamp. A clock without a date needs
    a preceding date heading or bounds that identify exactly one possible
    day. The first visible row can belong to an older page of history.
    """
    today = now.date()
    dividers = {i: _divider(row["text"], today) for i, row in enumerate(rows)
                if row.get("kind") == "time" and isinstance(row.get("text"), str)}
    upper_bounds = {}
    ceiling = now
    for index, (day, clock) in reversed(list(dividers.items())):
        upper_bounds[index] = ceiling
        if day is not None and datetime.combine(day, clock or time.min) <= now:
            ceiling = min(ceiling, datetime.combine(day, clock or time.max))

    section_day = lower = current = message_day = None
    blocked = False
    for i, row in enumerate(rows):
        if row.get("kind") == "time":
            day, clock = dividers.get(i, (None, None))
            current = message_day = None
            upper = upper_bounds.get(i, now)
            if day is not None:
                first = datetime.combine(day, clock or time.min)
                last = datetime.combine(day, clock or time.max)
                blocked = first > upper or (lower is not None and last < lower)
                # Even an out-of-order dated divider constrains its neighbours.
                if first <= now:
                    lower = max(first, lower) if lower else first
                section_day = day if clock is None and not blocked else None
                if not blocked or first > now:
                    # An explicit future marker stays identifiable so the range
                    # filter can discard its rows, including later text bubbles.
                    message_day = day
                    current = first if clock is not None else None
            elif clock is None:
                blocked = True
                section_day = None
            elif not blocked and lower is not None:
                if section_day is not None:
                    stamp = datetime.combine(section_day, clock)
                else:
                    stamp = _bounded_clock(clock, lower, upper)
                if stamp is not None and lower <= stamp <= upper:
                    current = lower = stamp
                    message_day = stamp.date()
                else:
                    blocked = True
        elif row.get("kind") == "text" and isinstance(row.get("text"), str) and row["text"].strip():
            yield row["text"], message_day, current


def all_messages(rows, now: datetime):
    """Keep every text bubble, including ones without a usable WeChat divider."""
    wall_clock = now.replace(tzinfo=None)
    for text, day, stamp in _message_dates(rows, wall_clock):
        if day is not None and day <= wall_clock.date() and (stamp is None or stamp <= wall_clock):
            yield text, stamp or day
        else:
            yield text, None


def parse_date_range(rows, since: date, now: datetime, *, include_unconfirmed=False):
    """Return eligible messages since local midnight and the number without a reliable day.

    A date-only heading supplies day without inventing a time. The user may
    enter a time for such a bubble before extracting its tasks.
    """
    now = now.replace(tzinfo=None)  # the caller supplies Mac-local wall time
    today = now.date()
    if since > today:
        raise ValueError("起始日期不能晚于今天。")
    messages = []
    unknown_count = 0
    for text, day, stamp in _message_dates(rows, now):
        if day is None:
            unknown_count += 1
            if include_unconfirmed:
                messages.append({"text": text, "day": "", "sent_at": ""})
        elif since <= day <= today and (stamp is None or stamp <= now):
            messages.append({"text": text, "day": day.isoformat(),
                             "sent_at": stamp.isoformat(timespec="seconds") if stamp else ""})
    return messages, unknown_count
