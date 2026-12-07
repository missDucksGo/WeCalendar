"""Project planning and working-time allocation in the local calendar database."""

from datetime import date, datetime, time, timedelta
from uuid import uuid4

from store import GROUP_COLORS, _multiline, _name


def _stamp(value):
    return value.isoformat(timespec="minutes")


def _date_field(value):
    if value is None or value == "":
        return ""
    if not isinstance(value, str):
        raise ValueError("日期格式无效。")
    try:
        if len(value) == 10:
            day = date.fromisoformat(value)
            if day.isoformat() == value:
                return value
        if len(value) in (16, 19) and value[10] == "T":
            clock = datetime.fromisoformat(value)
            if clock.tzinfo is None:
                return _stamp(clock)
    except ValueError:
        pass
    raise ValueError("请填写有效的本地日期和时间。")


def _key(data, name="id"):
    return _name(data.get(name), "记录编号", 100)


def _flag(data, name):
    value = data.get(name)
    if type(value) is not bool:
        raise ValueError("状态值无效。")
    return value


def _duration(value):
    if type(value) is not int or not 1 <= value <= 10080:
        raise ValueError("预计用时须为 1 至 10080 分钟。")
    return value


def _working_slots(first, last, occupied, continuous):
    """Intersect working hours with the task window, then subtract occupied intervals."""
    spans = sorted((max(a, first), min(b, last)) for a, b in occupied if b > first and a < last)
    free = []
    i = 0
    day = first.date()
    while day <= last.date():
        a = first if continuous else max(first, datetime.combine(day, time(9)))
        b = last if continuous else min(last, datetime.combine(day, time(18)))
        while i < len(spans) and spans[i][1] <= a:
            i += 1
        j = i
        while j < len(spans) and spans[j][0] < b:
            start, end = spans[j]
            if a < start:
                free.append((a, start))
            a = max(a, end)
            j += 1
        if a < b:
            free.append((a, b))
        if continuous or day == last.date():
            break
        day += timedelta(days=1)
    return free


def timeline_for(task, occupied, now):
    start, end, due = task["start"], task["end"], task["due"]
    effort = task["effort"]
    today = now.date()
    if start:
        day = date.fromisoformat(start[:10])
        first = datetime.fromisoformat(start) if "T" in start else datetime.combine(day, time(9))
    else:
        # A distant deadline gets a focused week. Past deadlines can still be planned.
        day = today
        if due:
            deadline = date.fromisoformat(due[:10])
            week_before = date.fromordinal(max(1, deadline.toordinal() - 6))
            day = min(deadline, max(today, week_before))
        first = datetime.combine(day, time(9))
    if not start and first.date() == today:
        current_minute = now.replace(second=0, microsecond=0)
        if now > current_minute:
            current_minute += timedelta(minutes=1)
        first = max(first, current_minute)

    deadline = None
    if due:
        deadline = datetime.fromisoformat(due) if "T" in due else datetime.combine(date.fromisoformat(due), time(18))
    if end:
        last = datetime.fromisoformat(end)
    elif deadline:
        last = deadline
    else:
        horizon = min(21, (date.max - first.date()).days)
        last = first + timedelta(days=horizon) if horizon else datetime.combine(date.max, time(23, 59))
    if deadline and end:
        last = min(last, deadline)
    if last <= first:
        raise ValueError("排期窗口已结束，请调整开始时间或截止日期。")

    continuous = "T" in start and "T" in end and last - first <= timedelta(days=1)
    free = _working_slots(first, last, occupied, continuous)
    lengths = [int((b-a).total_seconds() // 60) for a, b in free]
    total = sum(lengths)
    if total < effort:
        raise ValueError(f"排期窗口内可用 {total} 分钟，少于预计的 {effort} 分钟。请延长窗口或缩短用时。")

    if effort < 3:
        phases = [("执行", effort)]
    else:
        edge = max(1, effort // 4)
        phases = [("准备", edge), ("执行", effort - 2 * edge), ("收尾", edge)]
    spare = total - effort if (end or due) else 0
    position = 0
    result = []
    for index, (label, minutes) in enumerate(phases):
        # Use a cumulative free-minute coordinate, so a phase can cross a break.
        offset = position + (spare * index // max(1, len(phases)-1))
        remaining = minutes
        for (a, _), length in zip(free, lengths):
            if offset >= length:
                offset -= length
                continue
            count = min(length - offset, remaining)
            begin = a + timedelta(minutes=offset)
            result.append((label, _stamp(begin), _stamp(begin + timedelta(minutes=count))))
            remaining -= count
            offset = 0
            if not remaining:
                break
        position += minutes
    return result


class Planner:
    def __init__(self, store):
        self.store = store
        deadline = """(NOT undated AND "end" IS NULL AND
                      (instr(title, '截止') > 0 OR instr(upper(title), 'DDL') > 0 OR instr(lower(title), 'deadline') > 0))"""
        imported = f"""INSERT OR IGNORE INTO planner_tasks
            (id, event_id, title, start, end, due, effort, project_id)
            SELECT id, id, title,
                CASE WHEN undated OR {deadline} THEN '' ELSE substr(start,1,16) END,
                CASE WHEN undated THEN '' ELSE substr(coalesce("end",''),1,16) END,
                CASE WHEN {deadline} THEN substr(start,1,16) ELSE '' END,
                CASE WHEN NOT all_day AND julianday("end")-julianday(start) <= 1
                     THEN max(1,round((julianday("end")-julianday(start))*1440))
                     WHEN NOT all_day AND "end" IS NULL AND NOT {deadline} THEN 30
                     ELSE 60 END"""
        with store._connection() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS planner_tasks (
                    id TEXT PRIMARY KEY, event_id TEXT UNIQUE REFERENCES events(id),
                    project_id TEXT REFERENCES projects(id) ON DELETE SET NULL,
                    section TEXT NOT NULL DEFAULT '', title TEXT NOT NULL, notes TEXT NOT NULL DEFAULT '',
                    start TEXT NOT NULL DEFAULT '', end TEXT NOT NULL DEFAULT '', due TEXT NOT NULL DEFAULT '',
                    effort INTEGER NOT NULL DEFAULT 60, done INTEGER NOT NULL DEFAULT 0,
                    hidden INTEGER NOT NULL DEFAULT 0);
                CREATE INDEX IF NOT EXISTS planner_by_project ON planner_tasks(project_id);
                CREATE TABLE IF NOT EXISTS planner_blocks (
                    task_id TEXT NOT NULL REFERENCES planner_tasks(id) ON DELETE CASCADE,
                    ordinal INTEGER NOT NULL, label TEXT NOT NULL, start TEXT NOT NULL,
                    end TEXT NOT NULL, done INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(task_id, ordinal));
                CREATE TABLE IF NOT EXISTS planner_memos (
                    id TEXT PRIMARY KEY, body TEXT NOT NULL, pinned INTEGER NOT NULL DEFAULT 0);
            """)
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("DROP TRIGGER IF EXISTS planner_new_event")
            conn.execute(f"""CREATE TRIGGER IF NOT EXISTS planner_import_event AFTER INSERT ON events BEGIN
                {imported}, (SELECT project_id FROM group_projects WHERE group_name=NEW.group_name)
                FROM events WHERE id=NEW.id; END""")
            # Only new captures use the group's current default. Leave earlier captures in the inbox.
            conn.execute(f"{imported}, NULL FROM events")

    def snapshot(self):
        with self.store._connection() as conn:
            conn.execute("BEGIN")
            projects = [dict(row) for row in conn.execute("SELECT * FROM projects ORDER BY rowid")]
            tasks = [dict(row) for row in conn.execute("""
                SELECT t.id,t.title,t.project_id,t.section,t.start,t.end,t.due,t.effort,t.notes,
                       t.done,e.group_name,e.relevance FROM planner_tasks t LEFT JOIN events e ON t.event_id=e.id
                WHERE NOT t.hidden ORDER BY t.rowid""")]
            items = {t["id"]: t for t in tasks}
            for t in tasks:
                t["done"] = bool(t["done"])
                t["blocks"] = []
            for b in conn.execute("SELECT * FROM planner_blocks ORDER BY task_id,ordinal"):
                block = dict(b)
                task = items.get(block.pop("task_id"))
                if task is not None:
                    block["done"] = bool(block["done"])
                    task["blocks"].append(block)
            memos = [dict(row) for row in conn.execute("SELECT * FROM planner_memos ORDER BY pinned DESC,rowid DESC")]
            return {"projects": projects, "tasks": tasks, "memos": memos}

    def save_project(self, data):
        name = _name(data.get("name"), "项目名称", 100)
        description = _multiline(data.get("description", ""), "项目说明", 2000)
        color = data.get("color")
        if color not in GROUP_COLORS:
            raise ValueError("请选择项目颜色。")
        with self.store._connection(write=True) as conn:
            if data.get("id"):
                key = _key(data)
                changed = conn.execute("UPDATE projects SET name=?,description=?,color=? WHERE id=?",
                                       (name, description, color, key))
                if not changed.rowcount:
                    raise ValueError("项目已移除。")
            else:
                key = uuid4().hex
                conn.execute("INSERT INTO projects VALUES (?,?,?,?)", (key, name, description, color))
        return {"id": key}

    def delete_project(self, data):
        key = _key(data)
        with self.store._connection(write=True) as conn:
            conn.execute("UPDATE planner_tasks SET section='' WHERE project_id=?", (key,))
            conn.execute("DELETE FROM projects WHERE id=?", (key,))
        return {"message": "项目已移除，原有任务已转入未分组。"}

    def save_task(self, data):
        title = _name(data.get("title"), "任务名称", 200)
        project = _name(data.get("project_id") or "", "项目编号", 100, allow_empty=True) or None
        section = _name(data.get("section", ""), "子项目", 100, allow_empty=True) if project else ""
        notes = _multiline(data.get("notes", ""), "任务备注", 3000)
        start, end = (_date_field(data.get(k)) for k in ("start", "end"))
        due = _date_field(data.get("due"))
        effort = data.get("effort")
        if end and (not start or len(start) != len(end) or end <= start):
            raise ValueError("结束时间须晚于开始时间，并使用相同的日期格式。")
        if due and start and (due[:10] < start[:10] or ("T" in due and due < start)):
            raise ValueError("截止时间须在开始时间当天或之后。")
        if effort is None and "T" in start and end:
            minutes = (datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds() // 60
            if minutes <= 1440:
                effort = int(minutes)
        effort = _duration(60 if effort is None else effort)
        fields = (title, project, section, notes, start, end, due, effort)
        with self.store._connection(write=True) as conn:
            if project and not conn.execute("SELECT 1 FROM projects WHERE id=?", (project,)).fetchone():
                raise ValueError("所选项目已移除，请重新选择。")
            if data.get("id"):
                key = _key(data)
                old = self._task(conn, key)
                if (start, end, due, effort) != tuple(old[k] for k in ("start", "end", "due", "effort")):
                    conn.execute("DELETE FROM planner_blocks WHERE task_id=?", (key,))
                conn.execute("UPDATE planner_tasks SET title=?,project_id=?,section=?,notes=?,"
                             "start=?,end=?,due=?,effort=? WHERE id=?", (*fields, key))
            else:
                key = uuid4().hex
                conn.execute("INSERT INTO planner_tasks (title,project_id,section,notes,start,end,due,effort,id)"
                             " VALUES (?,?,?,?,?,?,?,?,?)", (*fields, key))
        return {"id": key}

    @staticmethod
    def _task(conn, key):
        task = conn.execute("SELECT * FROM planner_tasks WHERE id=? AND NOT hidden", (key,)).fetchone()
        if task is None:
            raise ValueError("任务已移除。")
        return task

    def delete_task(self, data):
        key = _key(data)
        with self.store._connection(write=True) as conn:
            conn.execute("DELETE FROM planner_blocks WHERE task_id=?", (key,))
            conn.execute("DELETE FROM planner_tasks WHERE id=? AND event_id IS NULL", (key,))
            # Keep an imported task's identity so a repeated import cannot resurrect it.
            conn.execute("UPDATE planner_tasks SET hidden=1 WHERE id=?", (key,))
        return {"message": "任务已从工作台移除。"}

    def set_done(self, data):
        key, done = _key(data), _flag(data, "done")
        with self.store._connection(write=True) as conn:
            self._task(conn, key)
            if "ordinal" in data:
                index = data["ordinal"]
                if type(index) is not int or not conn.execute(
                        "UPDATE planner_blocks SET done=? WHERE task_id=? AND ordinal=?",
                        (done, key, index)).rowcount:
                    raise ValueError("该阶段已更新，请重新打开任务。")
                done = conn.execute("SELECT min(done) FROM planner_blocks WHERE task_id=?", (key,)).fetchone()[0]
            else:
                conn.execute("UPDATE planner_blocks SET done=? WHERE task_id=?", (done, key))
            conn.execute("UPDATE planner_tasks SET done=? WHERE id=?", (done, key))
        return {"id": key}

    def generate(self, data):
        key = _key(data)
        with self.store._connection(write=True) as conn:
            task = self._task(conn, key)
            if conn.execute("SELECT 1 FROM planner_blocks WHERE task_id=?", (key,)).fetchone():
                return {"id": key, "message": "已打开该任务的阶段安排。"}
            occupied = []
            for row in conn.execute("""
                SELECT b.start,b.end,t.effort FROM planner_blocks b JOIN planner_tasks t ON b.task_id=t.id
                    WHERE NOT t.hidden AND NOT t.done AND t.id<>?
                UNION ALL SELECT t.start,t.end,t.effort FROM planner_tasks t LEFT JOIN events e ON t.event_id=e.id
                    WHERE NOT t.hidden AND NOT t.done AND t.id<>? AND t.start<>''
                    AND (length(t.start)>10 OR t.end<>'')
                    AND (e.relevance IS NULL OR e.relevance<>'others' OR t.project_id IS NOT NULL)
                    AND NOT EXISTS(SELECT 1 FROM planner_blocks b WHERE b.task_id=t.id)""", (key, key)):
                a = datetime.fromisoformat(row["start"])
                b = datetime.fromisoformat(row["end"]) if row["end"] else a + timedelta(minutes=row["effort"])
                occupied.append((a, b))
            spans = timeline_for(task, occupied, datetime.now())
            conn.executemany("INSERT INTO planner_blocks(task_id,ordinal,label,start,end,done) VALUES (?,?,?,?,?,?)",
                             [(key, i, label, a, b, task["done"]) for i, (label, a, b) in enumerate(spans)])
        return {"id": key, "message": "已安排任务阶段。"}

    def save_memo(self, data):
        body = _multiline(data.get("body"), "备忘内容", 1500)
        if not body:
            raise ValueError("请填写备忘内容。")
        pinned = _flag(data, "pinned")
        with self.store._connection(write=True) as conn:
            if data.get("id"):
                key = _key(data)
                if not conn.execute("UPDATE planner_memos SET body=?,pinned=? WHERE id=?",
                                    (body, pinned, key)).rowcount:
                    raise ValueError("备忘已移除。")
            else:
                key = uuid4().hex
                conn.execute("INSERT INTO planner_memos VALUES (?,?,?)", (key, body, pinned))
        return {"id": key}

    def delete_memo(self, data):
        with self.store._connection(write=True) as conn:
            conn.execute("DELETE FROM planner_memos WHERE id=?", (_key(data),))
        return {"message": "备忘已移除。"}
