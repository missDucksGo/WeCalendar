"""Local-only dashboard and background notification collector for macOS."""
import argparse
from collections import Counter
import fcntl
import json
import os
import platform
from pathlib import Path
import re
import secrets
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit
import webbrowser

from calendar_writer import CalendarError, upsert_event
from extractor import ExtractionError, check_model, extract_tasks
from history_dates import all_messages, parse_date_range
from planner import Planner
from store import Store, history_source_id
from wechat_transcript import parse_wechat_transcript
from transcript_context import deadline_names_task, deadline_reply

ROOT = Path(__file__).resolve().parent
HISTORY_SOURCES = ("mac_history_common.swift", "mac_history.swift")
OCR_SOURCES = ("mac_history_common.swift", "mac_ocr_scan.swift", "mac_ocr_layout.swift", "mac_ocr_capture.swift")
SOURCE_ERRORS = {
    "accessibility_denied": "请在系统设置 → 隐私与安全性 → 辅助功能中允许启动日历的应用（WeCalendar 或终端），按系统提示重新打开后再检测。",
    "notification_center_unavailable": "暂时无法连接 Mac 通知中心。请在已登录的桌面会话中使用。",
    "read_failed": "本次未能读取通知横幅。请检查辅助功能权限和系统版本。",
    "wechat_not_running": "请在这台 Mac 上运行微信并保持登录。",
    "ambiguous_source": "发现多个可能名为微信的应用或实例。请只保留当前要监听的微信实例。",
    "window_unavailable": "未找到微信窗口。请打开目标群的聊天后再读取。",
    "history_checkpoint_changed": "微信显示的消息位置与上一批不一致，已暂停自动翻页。可以从当前群窗口继续。",
    "history_window_changed": "补读期间目标群窗口已关闭或更换。请重新打开该群，再开始补读。",
    "chat_mismatch": "打开的聊天与所选群名未能匹配。请核对群名并保持目标聊天打开。",
    "ambiguous_chat": "有多个聊天与所选群名匹配。请只保留一个目标聊天窗口，或在微信中区分同名群。",
    "chat_controls_unavailable": "已找到目标群窗口。微信只向 macOS 提供了窗口按钮，无法通过辅助功能补读正文。可在群里复制消息，再点「粘贴群消息」。",
    "message_list_unavailable": "在已打开的微信窗口中未能识别消息列表。可以打开目标群重试，也可复制正文后点「粘贴群消息」。",
    "invalid_request": "群名或起始日期无效。",
    "screen_recording_denied": "本机 OCR 需要截取微信窗口。请在「系统设置 → 隐私与安全性 → 屏幕与系统音频录制」中允许启动日历的应用（WeCalendar 或终端），按系统提示重新打开后再点补读。",
    "ocr_window_unverified": "无法确认所选群的窗口。请让目标群的聊天和标题可见，并核对完整群名。如果主窗口标题仍无法识别，可以单独打开这个群再试。",
    "ocr_window_missing": "没有找到当前桌面上可识别的目标聊天窗口。请展开目标群，再点「检查群窗口」。",
    "ocr_group_header_unverified": "找到了微信窗口，但标题不足以确认是这个群。请核对群名，或打开该群的独立窗口，再点「检查群窗口」。",
    "ocr_scroll_window_unverified": "已找到群聊画面，但还没配对到能接收翻页的微信窗口。请让目标群窗口展开并保持稳定，再检查一次。",
    "ocr_window_changed": "补读期间目标窗口已关闭、切换或刷新。请保持目标群打开，再重新补读。",
    "ocr_window_resized": "微信窗口大小在读取时发生变化。请等窗口稳定后再补读。",
    "ocr_capture_failed": "暂时无法截取微信窗口。请展开目标群窗口，确认桌面已解锁后重试。",
    "ocr_recognition_failed": "Apple Vision 本次未能识别图像，请重新读取。",
    "ocr_layout_unavailable": "未能区分聊天内容和输入框。请放大微信聊天窗口后重试。",
    "ocr_os_unsupported": "这个微信窗口需要本机 OCR，支持 macOS 14 及以上。当前也可以复制正文后点「粘贴群消息」。",
}


class SourceError(RuntimeError):
    def __init__(self, status, fallback):
        super().__init__(SOURCE_ERRORS.get(status, fallback) if status != "read_failed" else fallback)
        self.status = status


class NoticeSource:
    def __init__(self, directory):
        self.directory = directory
        self.build_lock = threading.Lock()

    def _run_helper(self, source_names, binary_name, args, timeout, fallback):
        binary = self.directory / binary_name
        sources = [ROOT / name for name in source_names]
        newest = max(source.stat().st_mtime_ns for source in sources)
        if not binary.exists() or binary.stat().st_mtime_ns < newest:
            with self.build_lock, tempfile.TemporaryDirectory(dir=self.directory) as temp:
                if not binary.exists() or binary.stat().st_mtime_ns < newest:
                    try:
                        built = Path(temp) / binary_name
                        flags = ["-O"] if source_names == OCR_SOURCES else []
                        subprocess.run(["/usr/bin/swiftc", *flags, *map(str, sources), "-o", str(built)],
                                       check=True, capture_output=True, timeout=120)
                        os.replace(built, binary)
                    except (subprocess.SubprocessError, OSError) as exc:
                        raise RuntimeError("无法编译微信读取器。请安装 Xcode 命令行工具（xcode-select --install）后重试。") from exc
        try:
            proc = subprocess.run([str(binary), *args], capture_output=True, check=True, timeout=timeout)
            data = json.loads(proc.stdout)
            if data["status"] != "ok":
                raise SourceError(data["status"], fallback)
            return data
        except (subprocess.SubprocessError, KeyError, TypeError, ValueError, OSError) as exc:
            raise RuntimeError(fallback) from exc

    def sample(self, groups):
        if not groups:
            raise ValueError("请先在设置中保存至少一个群的完整名称。")
        return self._run_helper(("mac_source.swift",), "wechat-notification-reader", groups, 6,
                                SOURCE_ERRORS["read_failed"])

    def _ocr(self, args, timeout):
        if sys.platform == "darwin" and int(platform.mac_ver()[0].split(".")[0]) < 14:
            raise SourceError("ocr_os_unsupported", "")
        return self._run_helper(OCR_SOURCES, "wechat-ocr-reader", args, timeout,
                                "本次未能完成本机 OCR，请保持目标群窗口展开后重试。")

    def check_window(self, group):
        return self._ocr([group, "--check-window"], 35)["reason"]

    def read_history(self, group, since, from_current, *, reader=None, checkpoint=None):
        args = [group, since.isoformat() if since is not None else "--all"]
        if from_current:
            args.append("current")
        if checkpoint is not None:
            args.append(checkpoint)
        if reader == "ocr":
            return dict(self._ocr(args, 210), reader="ocr")
        try:
            data = self._run_helper(HISTORY_SOURCES, "wechat-history-reader", args, 90, "本次未能读取微信聊天记录。")
            if reader == "accessibility" or data["rows"] or not data["partial"] or data.get("stop_reason") == "batch_limit":
                return dict(data, reader="accessibility")
        except SourceError as exc:
            if reader is not None or exc.status not in {"window_unavailable", "chat_controls_unavailable", "message_list_unavailable", "chat_mismatch"}:
                raise
        data = self._ocr(args, 210)
        return dict(data, reader="ocr")


def message_datetime(stamp):
    try:
        if not isinstance(stamp, str) or "T" not in stamp:
            raise ValueError
        return datetime.fromisoformat(stamp).astimezone()
    except (ValueError, OverflowError, OSError) as exc:
        raise ValueError("请填写原消息的发送日期和时间。") from exc


def _sent_day(stamp):
    if isinstance(stamp, datetime):
        return stamp.date()
    if isinstance(stamp, date):
        return stamp
    return None


@dataclass
class HistoryPreview:
    token: str
    group: str
    since: date
    config: dict
    texts: dict


class Manager:
    def __init__(self, store, source):
        self.store = store
        self.planner = Planner(store)
        self.source = source
        self.lock = threading.RLock()
        self.stop_event = threading.Event()
        self.status = "stopped"
        self.detail = "等待开始监听"
        self.matched = 0
        self.manual_busy = False
        self.history_preview = None
        self.history_progress = None

    def _api_key(self, provider):
        if provider != "deepseek":
            return ""
        return self.store.get_secret("deepseek_api_key") or os.environ.get("DEEPSEEK_API_KEY", "").strip()

    def _deepseek_key_info(self):
        saved = bool(self.store.get_secret("deepseek_api_key"))
        env = bool(os.environ.get("DEEPSEEK_API_KEY", "").strip())
        source = "saved" if saved else ("env" if env else "")
        return {"configured": saved or env, "source": source}

    def _check_model(self, config, api_key=None):
        key = api_key if api_key is not None else self._api_key(config["provider"])
        kwargs = {"api_key": key} if key else {}
        check_model(config["model"], config["provider"], **kwargs)

    def _extract_kwargs(self, config, **extra):
        kwargs = dict(extra)
        key = self._api_key(config["provider"])
        if key:
            kwargs["api_key"] = key
        profile = config.get("user_profile") or {}
        if profile.get("names") or profile.get("roles"):
            kwargs["user_profile"] = profile
        return kwargs

    def snapshot(self):
        with self.lock:
            config = self.store.config()
            monitor = {"state": self.status, "detail": self.detail, "matched": self.matched}
            progress = self.history_progress
        return {"config": config, "monitor": monitor, "events": self.store.events(), "planner": self.planner.snapshot(),
                "pending": self.store.pending(config), "history_progress": progress,
                "history_pending": self.store.history_pending_counts(config),
                "deepseek_key": self._deepseek_key_info()}

    def configure(self, data):
        with self.lock:
            if self.status != "stopped" or self.manual_busy:
                raise ValueError("请先停止监听并等待当前处理结束，再更改设置。")
            clear_key = bool(data.get("clear_deepseek_api_key"))
            raw_key = data.get("deepseek_api_key")
            if raw_key is not None and not isinstance(raw_key, str):
                raise ValueError("API 密钥须为文本。")
            if raw_key and raw_key.strip():
                key_value = raw_key.strip()
                if len(key_value) > 512 or not key_value.isascii() or not key_value.isprintable():
                    raise ValueError("API 密钥格式无效。")
            previous = self.store.config()
            saved = self.store.save_config(data)
            if clear_key:
                self.store.set_secret("deepseek_api_key", "")
            elif raw_key and raw_key.strip():
                self.store.set_secret("deepseek_api_key", raw_key.strip())
            if saved != previous:
                self.history_preview = None
                self.history_progress = None
        return "设置已保存。"

    def test_model(self, data):
        provider = data.get("provider")
        model = data.get("model")
        if provider not in ("ollama", "deepseek"):
            raise ValueError("模型服务支持 Ollama 和 DeepSeek。")
        if not isinstance(model, str) or not model.strip():
            raise ValueError("请填写模型名称。")
        raw_key = data.get("deepseek_api_key")
        if raw_key is not None and not isinstance(raw_key, str):
            raise ValueError("API 密钥须为文本。")
        key = None
        if provider == "deepseek":
            if raw_key and raw_key.strip():
                key = raw_key.strip()
            elif data.get("clear_deepseek_api_key"):
                key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
            else:
                key = self._api_key("deepseek")
        self._check_model({"provider": provider, "model": model.strip()}, api_key=key)
        service = "DeepSeek" if provider == "deepseek" else "本机 Ollama"
        return f"{service} 模型「{model.strip()}」连接成功。"

    def update_relevance(self, data):
        event_id = data.get("id")
        relevance = data.get("relevance")
        if not isinstance(event_id, str) or not event_id:
            raise ValueError("缺少日程标识。")
        config = self.store.config()
        event = self.store.set_relevance(event_id, relevance, reason="手动标记", calendar=config["calendar"])
        synced_note = ""
        if event["calendar"] and event["sync"] == "pending":
            if self._sync(event):
                synced_note = "已同步到苹果日历。"
            else:
                synced_note = "苹果日历同步待重试。"
        labels = {"mine": "需我处理", "maybe": "待确认", "others": "无需我干"}
        return f"已标记为「{labels[relevance]}」。{synced_note}"

    def probe(self):
        groups = self.store.config()["groups"]
        deadline = time.monotonic() + 15
        unreadable = False
        while True:
            diagnostics = self.source.sample(groups)["diagnostics"]
            if diagnostics["matched"]:
                return f"检测到 {diagnostics['matched']} 条指定群的文字横幅。检测本身不会提取或保存消息。"
            unreadable |= bool(diagnostics["unreadable"])
            if time.monotonic() >= deadline:
                break
            time.sleep(0.7)
        if unreadable:
            return "能看到横幅，但未能确认群名或正文。请开启微信消息预览并检查通知格式。"
        return "可以访问通知中心，检测期间未发现符合条件的横幅。请核对群名、微信通知和预览。"

    def start(self):
        with self.lock:
            if self.status != "stopped":
                raise ValueError("监听已启动或正在停止。")
            config = self.store.config()
            if not config["groups"]:
                raise ValueError("请先在设置中添加需要监听的群。")
            self.status, self.detail, self.matched = "starting", "正在检查模型与通知权限…", 0
            self.stop_event.clear()
            threading.Thread(target=self._run, args=(config,), daemon=True).start()
        return "正在启动。"

    def stop(self):
        with self.lock:
            if self.status != "stopped":
                self.status, self.detail = "stopping", "正在停止，等待正在处理的任务结束…"
                self.stop_event.set()
        return "已请求停止监听。"

    def _record(self, data, config, baseline=False):
        stamp = datetime.now().astimezone().isoformat(timespec="seconds")
        for item in data["notifications"]:
            if item["group"] in config["groups"]:
                new = self.store.remember(item["id"], item["group"], item["text"], stamp, config, baseline=baseline)
                if new and not baseline:
                    with self.lock:
                        self.matched += 1

    def _run(self, config):
        worker = None
        error = None
        try:
            self._check_model(config)
            if self.stop_event.is_set():
                return
            self._record(self.source.sample(config["groups"]), config, baseline=True)
            with self.lock:
                if self.stop_event.is_set():
                    return
                self.status, self.detail = "running", "正在等待指定群的新通知横幅"
            worker = threading.Thread(target=self._process_queue, args=(config,), daemon=True)
            worker.start()
            failures = 0
            while not self.stop_event.wait(0.8 if not failures else 3):
                try:
                    data = self.source.sample(config["groups"])
                except RuntimeError as exc:
                    failures += 1
                    with self.lock:
                        self.detail = f"{exc} 正在重试通知读取。"
                    continue
                if failures:
                    with self.lock:
                        self.detail = "已重新连上通知中心，正在等待新横幅"
                    failures = 0
                self._record(data, config)
        except (RuntimeError, OSError, ValueError) as exc:
            error = str(exc)
        finally:
            self.stop_event.set()
            if worker is not None:
                worker.join()
            with self.lock:
                self.status, self.detail = "stopped", error or "监听已停止"

    def _store_undated(self, group, tasks, day):
        if not tasks or day is None:
            return []
        events = []
        for task in tasks:
            if isinstance(task, dict) and task.get("title"):
                event = {"title": task["title"], "start": day.isoformat(), "end": None, "all_day": True, "undated": True}
                if task.get("relevance"):
                    event["relevance"] = task["relevance"]
                if task.get("relevance_reason"):
                    event["relevance_reason"] = task["relevance_reason"]
                events.append(event)
        return self.store.add_events(group, events, "") if events else []

    def _undated_links(self, group, tasks, day):
        saved = self._store_undated(group, tasks, day)
        by_title = {self.store.get_event(uid)["title"]: uid for uid in saved}
        return [by_title.get(" ".join(task["title"].split())) for task in tasks]

    def _process_queue(self, config):
        while not self.stop_event.is_set():
            item = self.store.next_pending(config)
            if item:
                try:
                    sent_at = datetime.fromisoformat(item["sent_at"])
                    undated = []
                    tasks = extract_tasks(item["text"], item["group"], sent_at,
                                          config["model"], config["provider"],
                                          **self._extract_kwargs(config, undated=undated))
                    self.store.finish(item["id"], item["group"], tasks, config["calendar"])
                    saved_undated = self._store_undated(item["group"], undated, _sent_day(sent_at))
                    with self.lock:
                        self.detail = f"最近处理于 {datetime.now():%H:%M:%S}，提取 {len(tasks) + len(saved_undated)} 项日程"
                except (ExtractionError, ValueError) as exc:
                    self.store.fail(item["id"])
                    with self.lock:
                        self.detail = f"{exc} 已保留消息，稍后自动重试。"
            if self.stop_event.is_set():
                break
            event = self.store.next_sync(config["calendar"], config["groups"])
            if event:
                self._sync(event)
            if not item and not event:
                self.stop_event.wait(0.4)

    def _sync(self, event):
        try:
            upsert_event(event["calendar"], event["id"], event, event["group_name"])
        except (CalendarError, ValueError, OSError) as exc:
            self.store.set_sync(event["id"], "error", str(exc))
            return False
        self.store.set_sync(event["id"], "synced")
        return True

    def retry(self, data):
        event = self.store.get_event(data.get("id", ""))
        if not event or not event["calendar"] or event["sync"] not in ("pending", "error"):
            raise ValueError("这条日程无需重试。")
        if not self._sync(event):
            raise ValueError(self.store.get_event(event["id"])["error"])
        return "已写入苹果日历。"

    @contextmanager
    def _history_request(self, group, *, clear_preview=False):
        with self.lock:
            config = self.store.config()
            if group not in config["groups"]:
                raise ValueError("请选择已在设置中保存的群聊。")
            if self.manual_busy:
                raise ValueError("上一次手动读取或导入还在进行。")
            self.manual_busy = True
            if clear_preview:
                self.history_preview = None
        try:
            yield config
        finally:
            with self.lock:
                self.manual_busy = False

    def check_window(self, data):
        group = data.get("group")
        with self._history_request(group):
            return self.source.check_window(group)

    def read_history(self, data):
        if "since" not in data:
            return self.start_history_job(data)
        # Older open pages requested a dated preview and require an explicit import.
        group, from_current = data.get("group"), data.get("from_current", False)
        raw_date = data.get("since")
        now = datetime.now().astimezone()
        try:
            since = date.fromisoformat(raw_date)
            if since.isoformat() != raw_date or since > now.date():
                raise ValueError
        except (TypeError, ValueError) as exc:
            raise ValueError("请填写有效的起始日期，最晚可选今天。") from exc
        if type(from_current) is not bool:
            raise ValueError("读取位置无效。")
        with self._history_request(group, clear_preview=True) as config:
            data = self.source.read_history(group, since, from_current)
            if datetime.now().astimezone().date() != now.date():
                raise ValueError("读取期间跨过了午夜，请重新读取以确认日期。")
            ocr = data.get("reader") == "ocr"
            rows, undated = parse_date_range(data["rows"], since, now, include_unconfirmed=ocr)
            messages = [dict(row, id=str(index)) for index, row in enumerate(rows)]
            preview = HistoryPreview(secrets.token_urlsafe(24), group, since, config,
                                     {row["id"]: row["text"] for row in messages})
            with self.lock:
                self.history_preview = preview
            notes = [data["reason"]] if data["reason"] else []
            first_day = min((row["day"] for row in rows if row["day"]), default=None)
            if first_day and data["partial"]:
                notes.append(f"本批可确认的最早消息来自 {first_day}。")
            if undated:
                if ocr:
                    notes.append(f"{undated} 条消息的发送日期待核对。请在微信中核实后再选入。")
                else:
                    notes.append(f"另有 {undated} 条无法判定所属日期，已从预览中跳过。")
            return {"group": group, "since": since.isoformat(), "token": preview.token, "messages": messages,
                    "reader": data.get("reader", "accessibility"),
                    "partial": data["partial"], "can_continue": data["can_continue"], "notice": " ".join(notes)}

    def start_history_job(self, data, *, retry=False):
        group, from_current = data.get("group"), data.get("from_current", False)
        if type(from_current) is not bool:
            raise ValueError("读取位置无效。")
        with self.lock:
            config = self.store.config()
            if group not in config["groups"]:
                raise ValueError("请选择已保存的群。")
            if self.manual_busy:
                if (self.history_progress or {}).get("running") and self.history_progress["group"] == group:
                    return self.history_progress
                raise ValueError("请等待当前读取或导入完成。")
            progress = dict(group=group, running=True, stage="processing" if retry else "reading",
                            done=0, total=0, read_count=0, processed=0, duplicates=0, events=0,
                            failed=0, apple_failed=0, notice="", can_continue=False, partial=False, reader="")
            self.manual_busy = True
            self.history_preview = None
            self.history_progress = progress.copy()
            try:
                threading.Thread(target=self._run_history_job, args=(config, progress, from_current, retry),
                                 name="wechat-history", daemon=True).start()
            except RuntimeError:
                self.manual_busy = False
                self.history_progress = None
                raise
            return self.history_progress

    def _publish_history(self, progress):
        with self.lock:
            self.history_progress = progress.copy()

    def _capture_history(self, config, progress, from_current):
        group = progress["group"]
        occurrences = Counter()
        checkpoints = set()
        checkpoint = reader = None
        while True:
            observed = datetime.now().astimezone()
            batch = self.source.read_history(group, None, from_current, reader=reader, checkpoint=checkpoint)
            reader = progress["reader"] = batch["reader"]
            entries = []
            for text, stamp in reversed(list(all_messages(batch["rows"], observed))):
                identity = history_source_id(group, text, stamp, config)
                order = occurrences[identity]
                occurrences[identity] += 1
                entries.append({"text": text, "sent_at": stamp.isoformat() if stamp else "",
                                "source_id": history_source_id(group, text, stamp, config, order) if order else identity})
            added = self.store.queue_history(group, entries, config)
            progress["read_count"] += len(entries)
            progress["duplicates"] += len(entries) - added
            progress["can_continue"] = batch.get("can_continue", False)
            if batch.get("stop_reason") != "batch_limit":
                progress.update(partial=bool(progress["notice"] or batch["partial"]),
                                notice=progress["notice"] + batch.get("reason", ""))
                return
            coverage = batch.get("coverage_note", "")
            if coverage and coverage not in progress["notice"]:
                progress["notice"] += coverage
            checkpoint = batch.get("checkpoint")
            if not isinstance(checkpoint, str) or not checkpoint or checkpoint in checkpoints:
                progress.update(partial=True, notice="微信未能确认下一批的翻页位置，可从当前群窗口继续。")
                return
            checkpoints.add(checkpoint)
            from_current = True
            self._publish_history(progress)

    def _process_history(self, config, progress):
        group = progress["group"]
        total = self.store.history_pending(group, config)
        progress.update(stage="processing", total=total)
        self._publish_history(progress)
        if not total:
            return
        self._check_model(config)
        after = 0
        last_error = ""
        while True:
            item = self.store.next_history(group, config, after=after)
            if item is None:
                break
            after = item["seq"]
            try:
                raw = item["sent_at"]
                stamp = message_datetime(raw) if "T" in raw else (date.fromisoformat(raw) if raw else None)
                undated = []
                tasks = extract_tasks(item["text"], group, stamp, config["model"], config["provider"],
                                      **self._extract_kwargs(config, undated=undated))
                ids = self.store.complete_history(group, item["id"], tasks, config)
                undated_ids = self._store_undated(group, undated, _sent_day(stamp)) if ids is not None else []
                progress["processed"] += 1
                progress["events"] += len(ids or []) + len(undated_ids)
                for uid in ids or []:
                    event = self.store.get_event(uid)
                    if event["calendar"] and event["sync"] in ("pending", "error"):
                        progress["apple_failed"] += int(not self._sync(event))
            except (RuntimeError, OSError, ValueError, sqlite3.Error) as exc:
                last_error = str(exc)
            progress["done"] += 1
            self._publish_history(progress)
        if last_error:
            progress["notice"] += " " + last_error

    def _run_history_job(self, config, progress, from_current, retry):
        try:
            if not retry:
                try:
                    self._capture_history(config, progress, from_current)
                except (RuntimeError, ValueError, OSError, sqlite3.Error) as exc:
                    progress.update(partial=True, can_continue=True, notice=progress["notice"] + str(exc))
                    if isinstance(exc, SourceError):
                        progress["code"] = exc.status
                    if not progress["read_count"] and not self.store.history_pending(progress["group"], config):
                        raise
            self._process_history(config, progress)
            progress["stage"] = "done"
        except Exception as exc:
            if str(exc) not in progress["notice"]:
                progress["notice"] += " " + str(exc)
            progress["stage"] = "error"
        finally:
            try:
                progress["failed"] = self.store.history_pending(progress["group"], config)
            finally:
                with self.lock:
                    progress["running"] = False
                    self.history_progress = progress.copy()
                    self.manual_busy = False

    def _import_text(self, group, text, sent_at, config, source_id=None, *, unresolved=None, undated=None,
                     reply_event=None):
        if source_id and self.store.has_seen(source_id):
            saved = self.store.paste_events(source_id) if undated is not None else []
            return saved, 0, True
        options = {"unresolved": unresolved}
        if undated is not None:
            options["undated"] = undated
        tasks = extract_tasks(text, group, sent_at, config["model"], config["provider"],
                              **self._extract_kwargs(config, **options))
        if reply_event:
            tasks = [reply_event]
            if undated is not None:
                undated.clear()
        # A second submission must still be able to show or resolve outstanding
        # tasks. Dated events in the same message retain their own stable IDs.
        if unresolved or undated:
            source_id = None
        ids = self.store.add_events(group, tasks, config["calendar"], source_id=source_id, link_paste=undated is not None)
        if ids is None:
            return [], 0, True
        failed = 0
        scheduled = []
        for uid in ids:
            event = self.store.get_event(uid)
            scheduled.append({key: event[key] for key in ("id", "title", "start", "end", "all_day", "relevance", "relevance_reason")})
            if event["calendar"] and event["calendar"] == config["calendar"] and event["sync"] in ("pending", "error"):
                failed += not self._sync(event)
        return scheduled, failed, False

    def import_history(self, data):
        with self.lock:
            if self.manual_busy:
                raise ValueError("上一次手动读取或导入还在进行。")
            preview = self.history_preview
            config = self.store.config()
            if not preview or data.get("token") != preview.token or config != preview.config:
                raise ValueError("这批预览已失效，请重新读取所选群。")
            group, messages = preview.group, preview.texts
            items = data.get("items")
            if not isinstance(items, list) or not 1 <= len(items) <= len(messages):
                raise ValueError("请勾选预览中要处理的消息。")
            selected = {}
            now = datetime.now().astimezone()
            for item in items:
                key = item.get("id") if isinstance(item, dict) else None
                if not isinstance(key, str) or key not in messages or key in selected:
                    raise ValueError("所选消息与当前预览不一致，请重新选择。")
                stamp = message_datetime(item.get("sent_at"))
                if stamp.date() < preview.since or stamp > now:
                    raise ValueError("消息发送时间须在所选起始日期与当前时间之间。")
                selected[key] = stamp
            self.manual_busy = True
            self.history_progress = {"done": 0, "total": len(items)}
        done = tasks = duplicates = apple_failed = 0
        detail = ""
        try:
            for key, stamp in selected.items():
                text = messages[key]
                # The history UI has no stable WeChat message IDs. Including the
                # reviewed time and destination also allows deliberate corrections.
                try:
                    source_id = history_source_id(group, text, stamp, config)
                    saved, sync_errors, duplicate = self._import_text(group, text, stamp, config, source_id)
                except (OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
                    detail = str(exc)
                    break
                tasks += len(saved)
                apple_failed += sync_errors
                duplicates += int(duplicate)
                done += 1
                del messages[key]
                with self.lock:
                    self.history_progress = {"done": done, "total": len(items)}
            failed = list(selected)[done:]
            result = f"已处理 {done} 条所选消息，识别到 {tasks} 项日程。"
            if duplicates:
                result += f"其中 {duplicates} 条曾按相同设置处理，已跳过。"
            if apple_failed:
                result += f"{apple_failed} 项苹果日历同步待重试，可在日历页操作。"
            if failed:
                result += f"尚有 {len(failed)} 条可重试。{detail}"
            else:
                with self.lock:
                    self.history_preview = None
            return {"message": result, "failed": failed}
        finally:
            with self.lock:
                self.manual_busy = False
                self.history_progress = None

    def manual(self, data):
        group, text = data.get("group"), data.get("text")
        if not isinstance(text, str) or not text.strip() or len(text) > 20000:
            raise ValueError("请粘贴消息正文或微信聊天记录，每次最多 20000 字。")
        raw_stamp = data.get("sent_at")
        sent_at = None
        if isinstance(raw_stamp, str) and len(raw_stamp) == 10:
            try:
                sent_at = date.fromisoformat(raw_stamp)
            except ValueError as exc:
                raise ValueError("请检查补填的发送日期，或将它留空。") from exc
        elif raw_stamp not in ("", None):
            sent_at = message_datetime(raw_stamp)
        with self._history_request(group) as config:
            reference_date = sent_at.date() if isinstance(sent_at, datetime) else sent_at
            records = parse_wechat_transcript(text, reference_date=reference_date)
            if records:
                return self._import_transcript(group, records, config)
            unresolved = [] if sent_at is None else None
            undated = []
            saved, failed, _ = self._import_text(group, text, sent_at, config, unresolved=unresolved, undated=undated)
            undated_day = _sent_day(sent_at)
            undated_links = self._undated_links(group, undated, undated_day)
            count = len(saved)
            if unresolved or undated:
                message = f"已保存 {count} 项日程。"
                if unresolved:
                    message += f"另有 {len(unresolved)} 项任务待确认日期。"
                if undated:
                    suffix = "（已按发送日期记入网页日历）。" if undated_day is not None else "。"
                    message += f"有 {len(undated)} 项任务未注明截止日期{suffix}"
                if failed:
                    message += f"{failed} 项待同步到苹果日历，可在日历页重试。"
                return {"message": message, "unresolved": unresolved or [], "scheduled": saved,
                        "undated": undated, "undated_ids": undated_links}
            if failed:
                return f"识别到 {count} 项，已保存在本地。{failed} 项写入苹果日历失败，可在日程中重试。"
            return {"message": f"识别到 {count} 项日程。", "scheduled": saved} if count else "这条消息中没有识别到日期明确的任务。"

    def _import_transcript(self, group, records, config):
        occurrences = Counter()
        scheduled = {}
        duplicates = sync_failed = media = 0
        failed = []
        unresolved = []
        undated_by_message = {}
        detail = ""
        for index, (text, stamp) in enumerate(records):
            if re.fullmatch(r"\[(?:Sticker|Photo)\](?:\s+Weixin Image_[\w.-]+\.dat)?", text.strip(), re.I):
                media += 1
                continue
            previous = records[index - 1] if index else None
            answer = deadline_reply(previous, records[index])
            if answer:
                text = previous[0] + "\n" + text
            identity = history_source_id(group, text, stamp, config)
            occurrence = occurrences[identity]
            occurrences[identity] += 1
            if occurrence:
                identity = history_source_id(group, text, stamp, config, occurrence)
            pending = [] if stamp is None else None
            undated = []
            # The clipboard analysis also uses conversation context and can
            # report assignments without a date. Older history scans did neither.
            identity = "paste:assignments:" + identity
            try:
                saved, apple_errors, seen = self._import_text(group, text, stamp, config, identity,
                                                             unresolved=pending, undated=undated, reply_event=answer)
            except (RuntimeError, ValueError, OSError, sqlite3.Error) as exc:
                failed = list(range(index + 1, len(records) + 1))
                detail = str(exc)
                break
            scheduled.update((event["id"], event) for event in saved)
            duplicates += int(seen)
            sync_failed += apple_errors
            if pending:
                unresolved.extend(pending)
            if undated:
                undated_by_message[index] = (_sent_day(stamp), undated)
            if answer and index - 2 in undated_by_message:
                # An assignment notice followed directly by a question and its
                # answer can supply the deadline for one of several assignments.
                msg_day, items = undated_by_message[index - 2]
                undated_by_message[index - 2] = (msg_day, [task for task in items
                                                           if not deadline_names_task(answer, task)])
        undated_tasks = []
        undated_links = []
        for msg_day, items in undated_by_message.values():
            undated_links.extend(self._undated_links(group, items, msg_day))
            undated_tasks.extend(items)
        processed = len(records) - len(failed) - duplicates - media
        message = f"共 {len(records)} 条聊天记录，本次处理 {processed} 条文字消息。这段记录中有 {len(scheduled)} 项已识别日程。"
        if media:
            message += f"另有 {media} 条图片或表情占位。"
        if duplicates:
            message += f"已跳过 {duplicates} 条此前处理过的消息。"
        if unresolved:
            message += f"另有 {len(unresolved)} 项任务待确认日期。"
        if undated_tasks:
            suffix = "（有发送日期的已记入网页日历）。" if any(undated_links) else "。"
            message += f"有 {len(undated_tasks)} 项任务未注明截止日期{suffix}"
        if failed:
            message += f"第 {failed[0]} 条起尚有 {len(failed)} 条未处理，可用原文重试。{detail}"
        if sync_failed:
            message += f"{sync_failed} 项待同步到苹果日历，可在日历页重试。"
        return {"message": message, "failed": failed, "scheduled": list(scheduled.values()),
                "unresolved": unresolved, "undated": undated_tasks, "undated_ids": undated_links}


ASSETS = {"/": ("index.html", "text/html"), "/static/style.css": ("style.css", "text/css"),
          "/static/app.js": ("app.js", "text/javascript"), "/static/planner.js": ("planner.js", "text/javascript"),
          "/static/planner.css": ("planner.css", "text/css")}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, status, obj, content_type="application/json"):
        body = obj if isinstance(obj, bytes) else json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'")
        self.end_headers()
        self.wfile.write(body)

    def host_ok(self):
        return self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}"

    def do_GET(self):
        if not self.host_ok():
            return self.reply(403, {"error": "仅支持本机访问。"})
        path = urlsplit(self.path).path
        if path in ASSETS:
            file, mime = ASSETS[path]
            return self.reply(200, (ROOT / "static" / file).read_bytes(), mime)
        if path == "/api/state":
            return self.reply(200, self.server.manager.snapshot())
        return self.reply(404, {"error": "页面不存在。"})

    def do_POST(self):
        if not self.host_ok() or self.headers.get("Origin") != f"http://127.0.0.1:{self.server.server_port}":
            return self.reply(403, {"error": "请求来源不匹配。"})
        if self.headers.get_content_type() != "application/json":
            return self.reply(415, {"error": "仅接受 JSON。"})
        manager = self.server.manager
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 256000:
                raise ValueError("请求长度无效。")
            data = json.loads(self.rfile.read(size))
            if not isinstance(data, dict):
                raise ValueError("请求格式无效。")
            planner = manager.planner
            actions = {"/api/config": manager.configure, "/api/import": manager.manual, "/api/retry": manager.retry,
                       "/api/project/save": planner.save_project, "/api/project/delete": planner.delete_project,
                       "/api/task/save": planner.save_task, "/api/task/delete": planner.delete_task,
                       "/api/task/done": planner.set_done, "/api/task/timeline": planner.generate,
                       "/api/memo/save": planner.save_memo, "/api/memo/delete": planner.delete_memo,
                       "/api/model/check": manager.test_model, "/api/event/relevance": manager.update_relevance,
                       "/api/history/check": manager.check_window, "/api/history/read": manager.read_history,
                       "/api/history/import": manager.import_history,
                       "/api/history/retry": lambda data: manager.start_history_job(data, retry=True),
                       "/api/start": lambda _: manager.start(), "/api/stop": lambda _: manager.stop(),
                       "/api/probe": lambda _: manager.probe()}
            action = actions.get(self.path)
            if action is None:
                return self.reply(404, {"error": "操作不存在。"})
            result = action(data)
        except SourceError as exc:
            return self.reply(400, {"code": exc.status, "error": str(exc)})
        except (ValueError, RuntimeError) as exc:
            return self.reply(400, {"error": str(exc)})
        return self.reply(200, result if isinstance(result, dict) else {"message": result})


def main():
    parser = argparse.ArgumentParser(description="WeCalendar 项目日程管理")
    parser.add_argument("--data-dir", type=Path, default=Path.home() / "Library/Application Support/WeCalendar")
    parser.add_argument("--port", type=int, default=8767)
    parser.add_argument("--open", action="store_true", help="启动系统浏览器")
    parser.add_argument("--print-url", action="store_true", help="在本机服务就绪时输出网址")
    args = parser.parse_args()
    os.umask(0o077)
    args.data_dir.mkdir(parents=True, exist_ok=True)
    with (args.data_dir / "server.lock").open("a+") as lockfile:
        try:
            fcntl.flock(lockfile, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            lockfile.seek(0)
            port = lockfile.read().strip()
            if port.isdigit():
                url = "http://127.0.0.1:" + port
                print(url if args.print_url else f"本地管理界面已运行 {url}", flush=True)
                if args.open:
                    webbrowser.open(url)
            return
        with ThreadingHTTPServer(("127.0.0.1", args.port), Handler) as server:
            server.manager = Manager(Store(args.data_dir / "calendar.sqlite3"), NoticeSource(args.data_dir))
            lockfile.seek(0)
            lockfile.truncate()
            lockfile.write(str(server.server_port))
            lockfile.flush()
            url = f"http://127.0.0.1:{server.server_port}"
            print(url if args.print_url else f"WeCalendar 已启动  {url}\n保持此终端运行。按 Control-C 退出。", flush=True)
            if args.open:
                webbrowser.open(url)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                server.manager.stop()


if __name__ == "__main__":
    try:
        main()
    except OSError as exc:
        sys.exit(f"本地服务启动失败：{exc}")
