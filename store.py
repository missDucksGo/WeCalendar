"""Private SQLite storage for settings, notification retries and calendar events."""

import hashlib
import json
import os
import sqlite3
import time
import unicodedata
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path


GROUP_COLORS = ("emerald", "ocean", "amber", "berry", "plum", "coral", "teal", "slate")
RELEVANCE_VALUES = ("mine", "maybe", "others")
_DEFAULT = {
    "groups": [], "provider": "deepseek", "model": "deepseek-flash", "calendar": "",
    "group_colors": {}, "user_profile": {"names": "", "roles": ""},
}
_LEASE_SECONDS = 300
_EVENT_FIELDS = 'id, title, start, "end", all_day, group_name, calendar, sync, error, undated, relevance, relevance_reason'


def _name(value, label, limit, allow_empty=False):
    if not isinstance(value, str):
        raise ValueError(f"{label}须为文本。")
    value = value.strip()
    if not value and not allow_empty:
        raise ValueError(f"请填写{label}。")
    if len(value) > limit or any(unicodedata.category(c) in ("Cc", "Cs") for c in value):
        raise ValueError(f"{label}最多允许 {limit} 个字符，且须为单行文本。")
    return value


def _multiline(value, label, limit):
    if not isinstance(value, str):
        raise ValueError(f"{label}须为文本。")
    value = value.strip()
    if len(value) > limit or any(unicodedata.category(c) in ("Cc", "Cs") and c not in ("\n", "\r", "\t") for c in value):
        raise ValueError(f"{label}最多允许 {limit} 个字符。")
    return value


def _settings(value):
    if not isinstance(value, dict) or not isinstance(value.get("groups"), list):
        raise ValueError("请把关注的群名填写为列表。")
    groups = value["groups"]
    if len(groups) > 100:
        raise ValueError("最多可选择 100 个群。")
    groups = list(dict.fromkeys(_name(name, "群名", 128) for name in groups))
    provider, model, calendar = (value.get(k) for k in ("provider", "model", "calendar"))
    if provider not in ("ollama", "deepseek"):
        raise ValueError("模型服务支持 Ollama 和 DeepSeek。")
    raw_colors = value.get("group_colors")
    if raw_colors is None:
        raw_colors = {}
    elif not isinstance(raw_colors, dict):
        raise ValueError("群聊颜色设置格式无效。")
    used = {raw_colors[g] for g in groups if raw_colors.get(g) in GROUP_COLORS}
    group_colors = {}
    fallback_index = 0
    for group in groups:
        chosen = raw_colors.get(group)
        if chosen in GROUP_COLORS:
            group_colors[group] = chosen
        else:
            available = next((color for color in GROUP_COLORS if color not in used), None)
            if available is None:
                available = GROUP_COLORS[fallback_index % len(GROUP_COLORS)]
                fallback_index += 1
            group_colors[group] = available
            used.add(available)
    raw_profile = value.get("user_profile")
    if raw_profile is None:
        raw_profile = {}
    elif not isinstance(raw_profile, dict):
        raise ValueError("个人角色设置格式无效。")
    profile = {
        "names": _name(raw_profile.get("names", ""), "我的称呼", 256, allow_empty=True),
        "roles": _multiline(raw_profile.get("roles", ""), "我的角色分工", 500),
    }
    return {
        "groups": groups, "provider": provider, "model": _name(model, "模型名称", 256),
        "calendar": _name(calendar, "日历名称", 256, allow_empty=True),
        "group_colors": group_colors, "user_profile": profile,
    }


def _as_event(row):
    if row is None:
        return None
    event = dict(row)
    event["all_day"] = bool(event["all_day"])
    if "undated" in event:
        event["undated"] = bool(event["undated"])
    if "relevance" in event and event["relevance"] not in RELEVANCE_VALUES:
        event["relevance"] = "mine"
    return event


def _when(text, all_day):
    if not isinstance(text, str) or (len(text) == 10) != all_day:
        raise ValueError("任务日期格式错误。")
    if all_day:
        return date.fromisoformat(text).isoformat()
    value = datetime.fromisoformat(text)
    if value.tzinfo is not None:
        raise ValueError("事件时间须使用日历所在时区的本地时间。")
    return value.isoformat(timespec="seconds")


def _store_events(conn, group, events, calendar):
    if not isinstance(group, str) or not group.strip() or not isinstance(calendar, str):
        raise ValueError("任务需要有效的群名和日历名称。")
    ids = []
    for item in events:
        title = item.get("title")
        if not isinstance(title, str) or not title.strip() or type(item.get("all_day")) is not bool:
            raise ValueError("任务需要有效的标题与全天标志。")
        title = " ".join(title.split())
        undated = bool(item.get("undated", False))
        relevance = item.get("relevance") if item.get("relevance") in RELEVANCE_VALUES else "mine"
        reason_raw = item.get("relevance_reason")
        relevance_reason = " ".join(reason_raw.split())[:80] if isinstance(reason_raw, str) else ""
        all_day = True if undated else item["all_day"]
        start = _when(item.get("start"), all_day)
        end = None if undated else (_when(item["end"], all_day) if item.get("end") is not None else None)
        if end is not None and end <= start:
            raise ValueError("任务结束时间须晚于开始时间。")
        target_calendar = "" if (undated or relevance == "others") else calendar
        canonical_title = unicodedata.normalize("NFKC", title).casefold()
        identity_parts = [group, canonical_title, start, "undated"] if undated else [group, canonical_title, start]
        identity = json.dumps(identity_parts, ensure_ascii=False)
        uid = hashlib.sha256(identity.encode("utf-8")).hexdigest()
        existing = conn.execute("SELECT calendar, relevance, relevance_reason FROM events WHERE id=?", (uid,)).fetchone()
        if existing is None:
            conn.execute(f"INSERT INTO events ({_EVENT_FIELDS}) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                         (uid, title, start, end, all_day, group, target_calendar,
                          "pending" if target_calendar else "local", "", int(undated),
                          relevance, relevance_reason))
        else:
            if not existing["calendar"] and target_calendar:
                conn.execute("UPDATE events SET calendar=?, sync='pending' WHERE id=?", (target_calendar, uid))
            elif existing["calendar"] != target_calendar:
                # This capture cannot move or retry an event belonging to another calendar.
                continue
            if (existing["relevance"] != relevance
                    or (relevance_reason and existing["relevance_reason"] != relevance_reason)):
                conn.execute("UPDATE events SET relevance=?, relevance_reason=? WHERE id=?",
                             (relevance, relevance_reason or existing["relevance_reason"], uid))
        if uid not in ids:
            ids.append(uid)
    return ids


def _retry_delay(attempts):
    return min(300, 5 * (2 ** min(attempts, 6)))


def history_source_id(group, text, sent_at, config, occurrence=0):
    """Name a visible bubble without storing its text after AI processing.

    The first copy with a full timestamp uses the same ID as earlier manual
    imports. A divider can cover several identical bubbles, so the caller
    supplies the copy's zero-based occurrence among otherwise identical rows.
    """
    if isinstance(sent_at, datetime):
        stamp = sent_at.astimezone().isoformat(timespec="seconds")
    else:
        stamp = sent_at.isoformat() if sent_at is not None else None
    identity = [group, text, stamp, config["provider"], config["model"], config["calendar"]]
    profile = config.get("user_profile") or {}
    if profile.get("names") or profile.get("roles"):
        identity.append([profile.get("names", ""), profile.get("roles", "")])
    if occurrence:
        identity.append(occurrence)
    encoded = json.dumps(identity, ensure_ascii=False).encode("utf-8")
    return "history:" + hashlib.sha256(encoded).hexdigest()


class Store:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            os.fchmod(fd, 0o600)
        finally:
            os.close(fd)
        with self._connection() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS settings (
                    id INTEGER PRIMARY KEY CHECK (id=1), value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS projects (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, description TEXT NOT NULL, color TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS group_projects (
                    group_name TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE);
                CREATE TABLE IF NOT EXISTS secrets (
                    name TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS seen (id TEXT PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS paste_events (
                    source_id TEXT NOT NULL, event_id TEXT NOT NULL,
                    PRIMARY KEY (source_id, event_id));
                CREATE TABLE IF NOT EXISTS inbox (
                    id TEXT PRIMARY KEY, group_name TEXT NOT NULL, text TEXT NOT NULL,
                    sent_at TEXT NOT NULL, provider TEXT NOT NULL, model TEXT NOT NULL,
                    calendar TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
                    available REAL NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS history_inbox (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL UNIQUE,
                    group_name TEXT NOT NULL, text TEXT NOT NULL, sent_at TEXT NOT NULL,
                    provider TEXT NOT NULL, model TEXT NOT NULL, calendar TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS history_by_group ON history_inbox
                    (group_name, provider, model, calendar, seq);
                CREATE TABLE IF NOT EXISTS events (
                    id TEXT PRIMARY KEY, title TEXT NOT NULL, start TEXT NOT NULL, "end" TEXT,
                    all_day INTEGER NOT NULL, group_name TEXT NOT NULL, calendar TEXT NOT NULL,
                    sync TEXT NOT NULL, error TEXT NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0, available REAL NOT NULL DEFAULT 0,
                    undated INTEGER NOT NULL DEFAULT 0,
                    relevance TEXT NOT NULL DEFAULT 'mine',
                    relevance_reason TEXT NOT NULL DEFAULT '');
            """)
            columns = {row["name"] for row in conn.execute("PRAGMA table_info(events)")}
            if "undated" not in columns:
                conn.execute("ALTER TABLE events ADD COLUMN undated INTEGER NOT NULL DEFAULT 0")
            if "relevance" not in columns:
                conn.execute("ALTER TABLE events ADD COLUMN relevance TEXT NOT NULL DEFAULT 'mine'")
            if "relevance_reason" not in columns:
                conn.execute("ALTER TABLE events ADD COLUMN relevance_reason TEXT NOT NULL DEFAULT ''")
            conn.execute("INSERT INTO settings VALUES (1,?) ON CONFLICT(id) DO NOTHING",
                         (json.dumps(_DEFAULT),))

    @contextmanager
    def _connection(self, write=False):
        conn = sqlite3.connect(str(self.path), timeout=15)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA secure_delete=ON")
            if write:
                conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.commit()
        finally:
            # Closing a connection with an open transaction rolls back on errors.
            conn.close()

    def config(self):
        with self._connection() as conn:
            conn.execute("BEGIN")
            config = _settings(json.loads(conn.execute("SELECT value FROM settings WHERE id=1").fetchone()[0]))
            config["group_projects"] = dict(conn.execute("SELECT group_name, project_id FROM group_projects"))
            return config

    def save_config(self, value):
        config = _settings(value)
        with self._connection(write=True) as conn:
            current = dict(conn.execute("SELECT group_name, project_id FROM group_projects"))
            selected = value.get("group_projects", current)
            if not isinstance(selected, dict):
                raise ValueError("群聊的默认项目设置格式无效。")
            mapping = {g: _name(selected[g], "默认项目编号", 100) for g in config["groups"]
                       if selected.get(g) not in (None, "")}
            if mapping != current:
                conn.execute("DELETE FROM group_projects")
                try:
                    conn.executemany("INSERT INTO group_projects (group_name, project_id) VALUES (?, ?)", mapping.items())
                except sqlite3.IntegrityError as exc:
                    raise ValueError("所选的默认项目已移除，请重新选择。") from exc
            conn.execute("UPDATE settings SET value=? WHERE id=1", (json.dumps(config),))
        return {**config, "group_projects": mapping}

    def get_secret(self, name):
        with self._connection() as conn:
            row = conn.execute("SELECT value FROM secrets WHERE name=?", (name,)).fetchone()
            return row["value"] if row else ""

    def set_secret(self, name, value):
        if not isinstance(value, str):
            raise ValueError("密钥须为文本。")
        value = value.strip()
        if value and (len(value) > 512 or not value.isascii() or not value.isprintable()):
            raise ValueError("API 密钥格式无效。")
        with self._connection(write=True) as conn:
            if value:
                conn.execute("INSERT INTO secrets (name, value) VALUES (?, ?) "
                             "ON CONFLICT(name) DO UPDATE SET value=excluded.value", (name, value))
            else:
                conn.execute("DELETE FROM secrets WHERE name=?", (name,))

    def events(self):
        with self._connection() as conn:
            return [_as_event(row) for row in conn.execute(
                f"SELECT {_EVENT_FIELDS} FROM events ORDER BY start, title, id")]

    def get_event(self, event_id):
        with self._connection() as conn:
            return _as_event(conn.execute(
                f"SELECT {_EVENT_FIELDS} FROM events WHERE id=?", (event_id,)).fetchone())

    def has_seen(self, source_id):
        with self._connection() as conn:
            return conn.execute("SELECT 1 FROM seen WHERE id=?", (source_id,)).fetchone() is not None

    def paste_events(self, source_id):
        with self._connection() as conn:
            rows = conn.execute('SELECT id, title, start, "end", all_day, relevance, relevance_reason FROM events '
                                'JOIN paste_events ON events.id=paste_events.event_id '
                                'WHERE source_id=? ORDER BY start, title', (source_id,))
            return [_as_event(row) for row in rows]

    def add_events(self, group, events, calendar, *, source_id=None, link_paste=False):
        with self._connection(write=True) as conn:
            if source_id is not None:
                added = conn.execute("INSERT INTO seen VALUES (?) ON CONFLICT(id) DO NOTHING",
                                     (source_id,)).rowcount
                conn.execute("DELETE FROM history_inbox WHERE id=?", (source_id,))
                if not added:
                    return None
            ids = _store_events(conn, group, events, calendar)
            if link_paste and source_id is not None:
                conn.executemany("INSERT INTO paste_events VALUES (?, ?)", ((source_id, uid) for uid in ids))
            return ids

    def queue_history(self, group, messages, config):
        settings = _settings(config)
        if group not in settings["groups"]:
            raise ValueError("请选择设置中已保存的群。")
        added = 0
        with self._connection(write=True) as conn:
            for message in messages:
                if not message["text"].strip():
                    continue
                uid = message["source_id"]
                added += conn.execute("""
                    INSERT INTO history_inbox (id, group_name, text, sent_at, provider, model, calendar)
                    SELECT ?, ?, ?, ?, ?, ?, ? WHERE NOT EXISTS (SELECT 1 FROM seen WHERE id=?)
                    ON CONFLICT(id) DO NOTHING
                """, (uid, group, message["text"], message["sent_at"], settings["provider"],
                      settings["model"], settings["calendar"], uid)).rowcount
        return added

    def next_history(self, group, config, after=0):
        with self._connection() as conn:
            row = conn.execute("""
                SELECT seq, id, text, sent_at FROM history_inbox
                WHERE group_name=? AND provider=? AND model=? AND calendar=? AND seq>?
                ORDER BY seq LIMIT 1
            """, (group, config["provider"], config["model"], config["calendar"], after)).fetchone()
            return dict(row) if row else None

    def complete_history(self, group, source_id, tasks, config):
        with self._connection(write=True) as conn:
            removed = conn.execute("""
                DELETE FROM history_inbox
                WHERE id=? AND group_name=? AND provider=? AND model=? AND calendar=?
            """, (source_id, group, config["provider"], config["model"], config["calendar"])).rowcount
            if not removed:
                return None
            added = conn.execute("INSERT INTO seen VALUES (?) ON CONFLICT(id) DO NOTHING", (source_id,)).rowcount
            if not added:
                return None
            return _store_events(conn, group, tasks, config["calendar"])

    def history_pending_counts(self, config):
        settings = _settings(config)
        groups = settings["groups"]
        if not groups:
            return {}
        placeholders = ",".join("?" for _ in groups)
        with self._connection() as conn:
            rows = conn.execute(f"""
                SELECT group_name, count(*) FROM history_inbox
                WHERE provider=? AND model=? AND calendar=? AND group_name IN ({placeholders})
                GROUP BY group_name
            """, [settings["provider"], settings["model"], settings["calendar"], *groups])
            return dict(rows)

    def history_pending(self, group, config):
        return self.history_pending_counts(config).get(group, 0)

    def remember(self, notification_id, group, text, observed_iso, config, baseline=False):
        snapshot = _settings(config)
        if group not in snapshot["groups"]:
            return False
        with self._connection(write=True) as conn:
            added = conn.execute("INSERT INTO seen VALUES (?) ON CONFLICT(id) DO NOTHING",
                                 (notification_id,)).rowcount == 1
            if added and not baseline:
                conn.execute("INSERT INTO inbox (id, group_name, text, sent_at, provider, model, calendar) "
                             "VALUES (?,?,?,?,?,?,?)", (notification_id, group, text, observed_iso,
                                                        snapshot["provider"], snapshot["model"], snapshot["calendar"]))
            return added

    def _inbox(self, config, claim):
        settings = _settings(config)
        groups = settings["groups"]
        if not groups:
            return None if claim else 0
        placeholders = ",".join("?" for _ in groups)
        where = f"group_name IN ({placeholders}) AND provider=? AND model=? AND calendar=?"
        args = [*groups, settings["provider"], settings["model"], settings["calendar"]]
        with self._connection(write=claim) as conn:
            if not claim:
                return conn.execute("SELECT count(*) FROM inbox WHERE " + where, args).fetchone()[0]
            now = time.time()
            row = conn.execute('SELECT id,text,group_name AS "group",sent_at FROM inbox WHERE ' + where
                               + " AND available<=? ORDER BY rowid LIMIT 1", [*args, now]).fetchone()
            if row is None:
                return None
            conn.execute("UPDATE inbox SET available=? WHERE id=?", (now + _LEASE_SECONDS, row["id"]))
            return dict(row)

    def next_pending(self, config):
        return self._inbox(config, claim=True)

    def pending(self, config):
        return self._inbox(config, claim=False)

    def finish(self, notification_id, group, events, calendar):
        with self._connection(write=True) as conn:
            found = conn.execute("DELETE FROM inbox WHERE id=? AND group_name=? AND calendar=?",
                                 (notification_id, group, calendar)).rowcount
            if not found:
                return []
            return _store_events(conn, group, events, calendar)

    def fail(self, notification_id):
        with self._connection(write=True) as conn:
            row = conn.execute("SELECT attempts FROM inbox WHERE id=?", (notification_id,)).fetchone()
            if row:
                conn.execute("UPDATE inbox SET attempts=attempts+1, available=? WHERE id=?",
                             (time.time() + _retry_delay(row["attempts"]), notification_id))

    def next_sync(self, calendar, groups):
        if not calendar or not groups:
            return None
        placeholders = ",".join("?" for _ in groups)
        now = time.time()
        with self._connection(write=True) as conn:
            row = conn.execute(f"SELECT {_EVENT_FIELDS} FROM events WHERE calendar=? "
                               f"AND group_name IN ({placeholders}) AND sync IN ('pending','error') "
                               "AND available<=? ORDER BY available,start,id LIMIT 1",
                               [calendar, *groups, now]).fetchone()
            if row is None:
                return None
            conn.execute("UPDATE events SET available=? WHERE id=?", (now + _LEASE_SECONDS, row["id"]))
            return _as_event(row)

    def set_sync(self, event_id, status, error=""):
        if status not in ("pending", "synced", "error", "local"):
            raise ValueError("日历同步状态无效。")
        with self._connection(write=True) as conn:
            row = conn.execute("SELECT calendar, attempts, sync FROM events WHERE id=?", (event_id,)).fetchone()
            if row is None:
                return
            if bool(row["calendar"]) == (status == "local"):
                raise ValueError("任务的同步状态与目标日历不一致。")
            if status == "error":
                if row["sync"] == "synced":
                    return
                conn.execute("UPDATE events SET sync=?, error=?, attempts=attempts+1, available=? WHERE id=?",
                             (status, error, time.time() + _retry_delay(row["attempts"]), event_id))
            else:
                conn.execute("UPDATE events SET sync=?, error='', attempts=0, available=0 WHERE id=?",
                             (status, event_id))

    def set_relevance(self, event_id, relevance, reason=None, calendar=""):
        if relevance not in RELEVANCE_VALUES:
            raise ValueError("任务相关性状态无效。")
        with self._connection(write=True) as conn:
            row = conn.execute(f"SELECT {_EVENT_FIELDS} FROM events WHERE id=?", (event_id,)).fetchone()
            if row is None:
                raise ValueError("找不到这条日程。")
            new_reason = (" ".join(reason.split())[:80] if isinstance(reason, str)
                          else row["relevance_reason"])
            conn.execute("UPDATE events SET relevance=?, relevance_reason=? WHERE id=?",
                         (relevance, new_reason, event_id))
            if relevance != "others" and not row["undated"] and not row["calendar"] and calendar:
                conn.execute("UPDATE events SET calendar=?, sync='pending', error='', attempts=0, available=0 WHERE id=?",
                             (calendar, event_id))
            updated = conn.execute(f"SELECT {_EVENT_FIELDS} FROM events WHERE id=?", (event_id,)).fetchone()
            return _as_event(updated)
