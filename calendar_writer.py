"""Write an extracted task to a uniquely named Apple Calendar on macOS."""

import fcntl
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from datetime import date, datetime, time, timedelta


class CalendarError(RuntimeError):
    pass


def _event_payload(calendar: str, uid: str, event: dict, group: str) -> dict:
    for value in (calendar, uid, event.get("title"), group):
        if not isinstance(value, str) or not value.strip():
            raise ValueError("日历名称、任务标识、标题和来源群均不能为空。")

    all_day = event.get("all_day")
    if not isinstance(all_day, bool):
        raise ValueError("任务必须指定是否为全天事件。")
    start_text = event.get("start")
    end_text = event.get("end")
    if not isinstance(start_text, str) or (end_text is not None and not isinstance(end_text, str)):
        raise ValueError("任务日期格式错误。")

    if all_day:
        first_day = date.fromisoformat(start_text)
        end_day = date.fromisoformat(end_text) if end_text else first_day + timedelta(days=1)
        start = datetime.combine(first_day, time.min)
        end = datetime.combine(end_day, time.min)
    else:
        if len(start_text) <= 10 or (end_text and len(end_text) <= 10):
            raise ValueError("定时事件缺少具体时间。")
        start = datetime.fromisoformat(start_text)
        end = datetime.fromisoformat(end_text) if end_text else None

    # Naive datetimes use the Mac's local time zone, including its offset on that date.
    start_ms = round(start.timestamp() * 1000)
    end_ms = round(end.timestamp() * 1000) if end is not None else start_ms + 30 * 60 * 1000
    if end_ms <= start_ms:
        raise ValueError("任务结束时间必须晚于开始时间。")
    digest = hashlib.sha256(uid.encode("utf-8")).hexdigest()
    return {
        "calendar": calendar, "marker": "wechatcalendar://event/" + digest,
        "title": event["title"], "notes": "来源微信群：" + group,
        "startMs": start_ms, "endMs": end_ms, "allDay": all_day,
    }


def upsert_event(calendar: str, uid: str, event: dict, group: str) -> None:
    """Use the same uid on retries. An explicit all-day end is an exclusive date."""
    payload = _event_payload(calendar, uid, event, group)
    if sys.platform != "darwin":
        raise CalendarError("写入苹果日历需要在 Mac 上运行。")

    script = Path(__file__).with_name("write_calendar.js")
    # Serialize lookup + creation on this Mac, including separate monitor processes.
    lock = Path(tempfile.gettempdir()) / f"wechatcalendar-write-{os.getuid()}.lock"
    fd = os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+") as writer_lock:
        fcntl.flock(writer_lock, fcntl.LOCK_EX)
        try:
            result = subprocess.run(
                ["/usr/bin/osascript", "-l", "JavaScript", str(script)],
                input=json.dumps(payload, ensure_ascii=False), text=True,
                encoding="utf-8", capture_output=True, timeout=180,
            )
        except subprocess.TimeoutExpired as exc:
            raise CalendarError("苹果日历未及时响应，请确认系统权限后重试。") from exc
    if result.returncode == 0:
        return

    messages = {
        "calendar_missing": "找不到指定名称的日历，请先在苹果日历中新建或检查名称。",
        "calendar_ambiguous": "多个日历使用相同名称，请为目标日历设置唯一名称。",
        "calendar_readonly": "所选日历为只读，请选择可写入的日历。",
        "duplicate_marker": "日历已存在多个相同标识的事件，请检查重复项后重试。",
        "-1743": "请在系统设置的「隐私与安全性 → 自动化」中允许启动本程序的应用控制日历。",
    }
    for code, message in messages.items():
        if code in result.stderr:
            raise CalendarError(message)
    raise CalendarError("写入苹果日历失败，请检查日历是否可用，以及系统是否允许自动化访问。")
