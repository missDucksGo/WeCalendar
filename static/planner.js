"use strict";
(() => {
    const today = () => dayKey(new Date());
    const data = () => currentState?.planner || { tasks: [], projects: [], memos: [] };
    const projectOf = id => data().projects.find(p => p.id === id);
    const taskOf = id => data().tasks.find(t => t.id === id);
    const weekdays = ["周日", "周一", "周二", "周三", "周四", "周五", "周六"];
    let date = today();
    let monthShown = date.slice(0, 7) + "-01";
    let mode = window.matchMedia("(max-width: 600px)").matches ? "day" : "week";
    let active = "dashboard";
    let projectFilter = "all";
    let projectView = "timeline";
    let status = "all";
    let saving = false;
    let detailId = "";
    const dialog = byId("editor");
    const body = byId("dialog-content");

    function button(text, cls, action, label) {
        const b = element("button", cls, text);
        b.type = "button";
        if (label) {
            b.setAttribute("aria-label", label);
            b.title = label;
        }
        b.addEventListener("click", action);
        return b;
    }

    function addDays(key, n) {
        const d = fromDay(key);
        d.setDate(d.getDate() + n);
        return dayKey(d);
    }

    function shortDay(key) {
        const d = fromDay(key);
        return (d.getMonth() + 1) + "月" + d.getDate() + "日";
    }

    function deadlineText(value) {
        return shortDay(value) + (value.length > 10 ? " " + value.slice(11, 16) : "");
    }

    function dayCount(a, b) {
        return Math.round((fromDay(a) - fromDay(b)) / 86400000);
    }

    function monday(key) { return addDays(key, -(fromDay(key).getDay() + 6) % 7); }

    function projectColor(task) {
        return projectOf(task.project_id)?.color || (task.group_name ? groupColor(task.group_name) : "slate");
    }

    function projectName(task) { return projectOf(task.project_id)?.name || "未分组"; }

    function dot(color) { return element("span", "project-dot group-color-" + color); }

    function pickDate(key, dayMode = false) {
        date = key;
        monthShown = key.slice(0, 7) + "-01";
        if (dayMode)
            mode = "day";
        render();
    }

    function chip(text, color) {
        const span = element("span", "project-chip group-color-" + color);
        span.append(dot(color), document.createTextNode(text));
        return span;
    }

    function rangeText(start, end) {
        if (!start)
            return "待安排";
        const day = shortDay(start.slice(0, 10));
        if (start.length === 10) {
            const through = end && addDays(end, -1);
            return day + (through && through !== start ? " – " + shortDay(through) : "") + " · 全天";
        }
        return day + " " + start.slice(11, 16) + (end ? " – " +
            (end.slice(0, 10) === start.slice(0, 10) ? "" : shortDay(end.slice(0, 10)) + " ") + end.slice(11, 16) : "");
    }

    function entries() {
        const result = [];
        for (const t of data().tasks) {
            if (t.blocks.length) {
                for (const b of t.blocks)
                    result.push({ task: t, start: b.start, end: b.end, label: b.label, done: b.done });
            }
            else if (t.start)
                result.push({ task: t, start: t.start, end: t.end || defaultEnd(t.start, t.effort), label: "", done: t.done });
            if (t.due)
                result.push({ task: t, start: t.due.slice(0, 10), end: "",
                    label: (t.due.length > 10 ? t.due.slice(11, 16) + " " : "") + "截止", done: t.done });
        }
        return result;
    }

    function defaultEnd(start, minutes = 30) {
        if (start.length === 10)
            return addDays(start, 1);
        const end = new Date(new Date(start).getTime() + minutes * 60000);
        return dayKey(end) + "T" + pad(end.getHours()) + ":" + pad(end.getMinutes());
    }

    function onDay(e, key) {
        const end = e.end || defaultEnd(e.start);
        return e.start.slice(0, 10) <= key && end > (e.start.length === 10 ? key : key + "T00:00");
    }

    function renderMini(all) {
        byId("mini-title").textContent = fromDay(monthShown).toLocaleDateString("zh-CN", { year: "numeric", month: "long" });
        const first = monday(monthShown);
        const end = fromDay(monthShown);
        end.setMonth(end.getMonth() + 1, 0);
        const count = Math.ceil((dayCount(dayKey(end), first) + 1) / 7) * 7;
        const days = document.createDocumentFragment();
        for (let i = 0; i < count; i++) {
            const key = addDays(first, i);
            const btn = button(String(fromDay(key).getDate()), "mini-day", () => pickDate(key, true), dayLabel(key));
            btn.classList.toggle("outside", key.slice(0, 7) !== monthShown.slice(0, 7));
            btn.classList.toggle("is-today", key === today());
            btn.setAttribute("aria-pressed", String(key === date));
            if (all.some(e => onDay(e, key)))
                btn.classList.add("has-items");
            days.append(btn);
        }
        byId("mini-days").replaceChildren(days);
    }

    function renderSide() {
        const due = data().tasks.filter(t => t.due && !t.done).sort((a, b) => a.due.localeCompare(b.due));
        const list = due.map(t => {
            const n = dayCount(t.due, today());
            const b = button("", "due-card " + (n < 1 ? "urgent" : n < 3 ? "soon" : "later"), () => openTask(t.id));
            const number = element("span", "due-number");
            number.append(element("strong", "", String(Math.abs(n))), element("small", "", n < 0 ? "天逾期" : "天"));
            const copy = element("span", "due-copy");
            copy.append(element("strong", "", t.title), element("small", "", deadlineText(t.due) + " · " + projectName(t)));
            b.append(number, copy);
            return b;
        });
        byId("due-list").replaceChildren(...(list.length ? list : [button("暂无截止事项", "side-empty", () => editTask(null, { due: date }))]));
        const memos = data().memos.map(m => {
            const b = button("", "memo-card", () => editMemo(m));
            if (m.pinned)
                b.append(element("small", "memo-pin", "已置顶"));
            b.append(element("span", "", m.body));
            return b;
        });
        byId("memo-list").replaceChildren(...(memos.length ? memos : [button("＋  写一条备忘", "memo-card blank", () => editMemo())]));
    }

    function dayIntervals(timed, key) {
        const minute = s => Number(s.slice(11, 13)) * 60 + Number(s.slice(14, 16));
        const rows = timed.filter(e => onDay(e, key)).map(e => {
            const end = e.end || defaultEnd(e.start);
            return { e, a: e.start.slice(0, 10) < key ? 0 : minute(e.start), b: end.slice(0, 10) > key ? 1440 : minute(end) };
        }).sort((a, b) => a.a - b.a || b.b - a.b);
        let cluster = [], ends = [], until = 0;
        function finish() { for (const row of cluster)
            row.lanes = ends.length; cluster = []; ends = []; }
        for (const row of rows) {
            if (row.a >= until)
                finish();
            let lane = ends.findIndex(v => v <= row.a);
            if (lane < 0)
                lane = ends.length;
            ends[lane] = row.b;
            row.lane = lane;
            cluster.push(row);
            until = Math.max(...ends);
        }
        finish();
        return rows;
    }

    function calendarCard(row, first, hours) {
        const { e, a, b, lane, lanes } = row;
        const name = (e.label ? e.label + " · " : "") + e.task.title;
        const t = button("", "time-card group-color-" + projectColor(e.task), () => openTask(e.task.id), name + "，" + rangeText(e.start, e.end));
        t.classList.toggle("completed", e.done);
        t.classList.toggle("brief", b - a < 40);
        t.style.top = ((a / 60 - first) / hours * 100) + "%";
        t.style.height = "calc(" + ((b - a) / 60 / hours * 100) + "% - 1px)";
        t.style.left = "calc(" + (lane / lanes * 100) + "% + 3px)";
        t.style.width = "calc(" + (100 / lanes) + "% - 6px)";
        t.append(element("strong", "", name), element("small", "", e.start.slice(11, 16) + " – " + (e.end || defaultEnd(e.start)).slice(11, 16)));
        return t;
    }

    function renderCalendar(all) {
        const host = byId(active === "schedule" ? "full-calendar" : "overview-calendar");
        const panel = element("section", "time-panel panel");
        const toolbar = element("div", "time-toolbar");
        const week = mode === "week";
        const firstDay = week ? monday(date) : date;
        const after = addDays(firstDay, week ? 7 : 1);
        const lastDay = addDays(after, -1);
        const now = today();
        const heading = element("div", "time-heading");
        const kicker = week ? (monday(now) === firstDay ? "本周日程" : "周日程") : (date === now ? "今日日程" : "当日日程");
        heading.append(element("span", "time-kicker", kicker), element("h2", "", week ? shortDay(firstDay) + " – " +
            (firstDay.slice(0, 7) === lastDay.slice(0, 7) ? fromDay(lastDay).getDate() + "日" : shortDay(lastDay)) : dayLabel(date)));
        const nav = element("div", "calendar-controls");
        nav.append(button("‹", "icon-button", () => pickDate(addDays(date, week ? -7 : -1)), week ? "上一周" : "前一天"), button("今天", "today-button", () => pickDate(today())), button("›", "icon-button", () => pickDate(addDays(date, week ? 7 : 1)), week ? "下一周" : "后一天"));
        const toggle = element("div", "segmented");
        for (const [key, label] of [["day", "日"], ["week", "周"]]) {
            const b = button(label, "", () => { mode = key; render(); }, label + "视图");
            b.setAttribute("aria-pressed", String(mode === key));
            toggle.append(b);
        }
        toolbar.append(heading, nav, toggle);
        panel.append(toolbar);
        const visible = all.filter(e => e.start.slice(0, 10) < after &&
            (e.end || defaultEnd(e.start)) > (e.start.length === 10 ? firstDay : firstDay + "T00:00"));
        let columns;
        if (week)
            columns = Array.from({ length: 7 }, (_, i) => ({ key: addDays(firstDay, i) }));
        else {
            const ids = new Set(visible.map(e => e.task.project_id));
            const projects = data().projects.filter(p => ids.has(p.id));
            columns = projects.map(p => ({ key: date, project: p.id, name: p.name, color: p.color }));
            if (ids.has(null) || !columns.length)
                columns.push({ key: date, project: null, name: "未分组", color: "slate" });
        }
        const scroll = element("div", "time-scroll");
        const grid = element("div", "time-grid " + (week ? "week-grid" : "day-grid"));
        grid.style.setProperty("--columns", String(columns.length));
        if (!week && columns.length > 3)
            grid.style.minWidth = (columns.length * 145 + 52) + "px";
        const scoped = col => visible.filter(e => week || e.task.project_id === col.project);
        const timed = columns.map(col => dayIntervals(scoped(col).filter(e => e.start.length > 10), col.key));
        const allDay = columns.map(col => scoped(col).filter(e => e.start.length === 10 && onDay(e, col.key)));
        let min = 8, max = 18;
        for (const rows of timed)
            for (const r of rows) {
                min = Math.min(min, Math.floor(r.a / 60));
                max = Math.max(max, Math.ceil(r.b / 60));
            }
        const hours = max - min;
        const axisHead = element("span", "axis-head", week ? "时间" : "项目");
        grid.append(axisHead);
        for (const col of columns) {
            let head;
            if (week) {
                head = button("", "day-head", () => pickDate(col.key, true), dayLabel(col.key) + "，打开日视图");
                head.append(element("span", "", weekdays[fromDay(col.key).getDay()]), element("strong", "", fromDay(col.key).getDate()));
                if (col.key === now)
                    head.classList.add("current-day");
            }
            else {
                head = element("div", "day-head project-head");
                head.append(dot(col.color), element("strong", "", col.name));
            }
            grid.append(head);
        }
        if (allDay.some(items => items.length)) {
            grid.append(element("span", "axis-head all-day-label", "全天"));
            for (const items of allDay) {
                const box = element("div", "all-day-cell");
                for (const e of items)
                    box.append(button((e.label ? e.label + " · " : "") + e.task.title, "all-day-chip group-color-" + projectColor(e.task) + (e.done ? " completed" : ""), () => openTask(e.task.id)));
                grid.append(box);
            }
        }
        const axis = element("div", "hour-axis");
        for (let h = min; h < max; h++)
            axis.append(element("span", "hour-label", pad(h) + ":00"));
        grid.append(axis);
        columns.forEach((col, i) => {
            const lane = element("div", "day-lane");
            if (week && col.key === now)
                lane.classList.add("today-lane");
            for (let h = min; h < max; h++)
                lane.append(button("", "hour-slot", () => editTask(null, { start: col.key + "T" + pad(h) + ":00", project_id: col.project }), dayLabel(col.key) + " " + pad(h) + ":00 新建任务"));
            timed[i].forEach(row => lane.append(calendarCard(row, min, hours)));
            if (col.key === now) {
                const line = element("span", "now-line");
                line.dataset.firstHour = min;
                line.dataset.hours = hours;
                line.title = "当前时间";
                lane.append(line);
            }
            grid.append(lane);
        });
        scroll.append(grid);
        if (!visible.length) {
            const blank = element("div", "calendar-empty");
            const picture = element("span", "empty-calendar");
            picture.setAttribute("aria-hidden", "true");
            picture.append(element("i", ""), element("i", ""), element("i", ""));
            blank.append(picture, element("strong", "", week ? "这周还没有日程" : "这天还没有日程"), button("＋ 添加任务", "empty-action", () => editTask(null, { start: date })));
            scroll.append(blank);
        }
        panel.append(scroll);
        const footer = element("div", "time-footer");
        const unique = new Map(visible.map(e => [e.task.id, e.task]));
        const legend = new Map();
        for (const t of unique.values())
            legend.set(projectName(t), projectColor(t));
        for (const [name, color] of legend)
            footer.append(chip(name, color));
        footer.append(element("span", "time-total", unique.size + " 项任务"));
        panel.append(footer);
        host.replaceChildren(panel);
        updateNow();
    }

    function updateNow() {
        const clock = new Date();
        const hour = clock.getHours() + clock.getMinutes() / 60;
        for (const line of document.querySelectorAll(".now-line")) {
            const position = (hour - Number(line.dataset.firstHour)) / Number(line.dataset.hours);
            line.hidden = position < 0 || position >= 1;
            line.style.top = (position * 100) + "%";
        }
    }

    // Compare local calendar fields on a uniform axis. UTC here avoids DST moving a date column.
    const hour = 3600000, day = 24 * hour;
    const axisTime = value => Date.parse(value.slice(0, 10) + "T" + (value.slice(11, 16) || "00:00") + ":00Z");

    function projectTaskSpan(task) {
        const spans = [];
        if (task.blocks.length) {
            for (const block of task.blocks) spans.push([axisTime(block.start), axisTime(block.end)]);
        } else if (task.start) {
            const start = axisTime(task.start);
            const end = task.end ? axisTime(task.end) : start + (task.start.length === 10 ? day : 0);
            spans.push([start, end]);
        }
        const due = task.due ? axisTime(task.due) : null;
        const times = spans.flat();
        if (due !== null) times.push(due);
        return { task, spans, due, first: Math.min(...times), last: Math.max(...times) };
    }

    function renderProjectTimeline(list, tasks) {
        const rows = tasks.map(projectTaskSpan).sort((a, b) => a.first - b.first || a.task.title.localeCompare(b.task.title));
        const dated = rows.filter(row => Number.isFinite(row.first));
        if (dated.length) {
            const first = dated[0].first;
            const last = dated.reduce((end, row) => Math.max(end, row.last), first);
            const duration = last - first;
            const steps = [hour, 3 * hour, 6 * hour, day, 2 * day, 7 * day, 14 * day, 30 * day, 90 * day, 365 * day];
            const timed = dated.some(({ task }) => task.blocks.length || [task.start, task.end, task.due].some(v => v && v.length > 10));
            const step = steps.find(value => (timed || value >= day) && value * 7 >= duration) || Math.ceil(duration / (7 * 365 * day)) * 365 * day;
            const start = Math.floor(first / step) * step;
            const columns = Math.max(3, Math.ceil((last - start) / step) + 1);
            const position = value => (value - start) / (columns * step) * 100 + "%";
            const instant = value => new Date(value).toISOString();
            const range = element("p", "gantt-range", instant(first).slice(0, 10) + " — " + instant(last).slice(0, 10));
            const scroll = element("div", "gantt-scroll");
            scroll.setAttribute("role", "region");
            scroll.setAttribute("aria-label", "项目横向时间轴");
            scroll.tabIndex = 0;
            const chart = element("div", "gantt-chart");
            chart.style.setProperty("--ticks", columns);
            const head = element("div", "gantt-row gantt-head");
            const ticks = element("div", "gantt-ticks");
            for (let i = 0; i < columns; i++) {
                const stamp = instant(start + i * step);
                const label = step < day ? (stamp.slice(11, 16) === "00:00" ? stamp.slice(5, 10) : stamp.slice(11, 16))
                    : (step >= 90 * day ? stamp.slice(0, 7) : stamp.slice(5, 10));
                ticks.append(element("span", "", label));
            }
            head.append(element("strong", "gantt-name", "任务"), ticks);
            chart.append(head);
            for (const { task, spans, due } of dated) {
                const schedule = task.blocks.length ? task.blocks[0].start.replace("T", " ") + " 至 " + task.blocks[task.blocks.length - 1].end.replace("T", " ")
                    : (task.start ? rangeText(task.start, task.end) : "");
                const detail = [schedule, task.due && "截止 " + deadlineText(task.due)].filter(Boolean).join(" · ");
                const row = button("", "gantt-row group-color-" + projectColor(task), () => openTask(task.id), task.title + " · " + detail);
                const name = element("span", "gantt-name");
                name.append(element("strong", task.done ? "struck" : "", task.title), element("small", "", detail));
                const track = element("span", "gantt-track");
                for (const [a, b] of spans) {
                    const bar = element("span", a === b ? "gantt-point" : "gantt-bar");
                    bar.style.left = position(a);
                    if (b > a) bar.style.width = (b - a) / (columns * step) * 100 + "%";
                    track.append(bar);
                }
                if (due !== null) {
                    const marker = element("span", "gantt-due");
                    marker.style.left = position(due);
                    track.append(marker);
                }
                row.append(name, track);
                const entry = element("div", "gantt-entry");
                entry.append(row, deleteTaskButton(task));
                chart.append(entry);
            }
            scroll.append(chart);
            list.append(range, scroll);
            if (dated.some(row => row.due !== null)) list.append(element("small", "gantt-key", "◆ 截止日期"));
        }
        const pending = rows.filter(row => !Number.isFinite(row.first));
        if (pending.length) {
            list.append(element("h3", "task-group", "待排期 · " + pending.length));
            for (const { task } of pending) {
                const row = element("div", "unscheduled-row");
                row.append(button(task.title + "　＋ 安排日期", "gantt-unscheduled", () => editTask(task)), deleteTaskButton(task));
                list.append(row);
            }
        }
    }

    function renderProjects() {
        const { projects, tasks } = data();
        if (!["all", "inbox"].includes(projectFilter) && !projectOf(projectFilter))
            projectFilter = "all";
        const picked = projectOf(projectFilter);
        const index = byId("project-index");
        index.replaceChildren();
        function indexRow(id, name, color, count) {
            const b = button("", "index-row", () => { projectFilter = id; status = "all"; render(); });
            b.setAttribute("aria-pressed", String(projectFilter === id));
            b.append(dot(color), element("strong", "", name), element("small", "", count));
            index.append(b);
        }
        indexRow("all", "全部任务", "teal", tasks.length);
        indexRow("inbox", "未分组", "slate", tasks.filter(t => !t.project_id).length);
        for (const p of projects)
            indexRow(p.id, p.name, p.color, tasks.filter(t => t.project_id === p.id).length);
        byId("board-title").textContent = picked?.name || (projectFilter === "all" ? "全部任务" : "未分组");
        byId("board-description").textContent = picked?.description || "";
        byId("edit-project").hidden = !picked;
        byId("project-views").hidden = !picked;
        byId("view-project-timeline").setAttribute("aria-pressed", String(projectView === "timeline"));
        byId("view-project-list").setAttribute("aria-pressed", String(projectView === "list"));
        const scoped = tasks.filter(t => projectFilter === "all" || (t.project_id || "inbox") === projectFilter);
        const filters = byId("task-filters");
        filters.replaceChildren();
        for (const [k, label] of [["all", "全部"], ["open", "待完成"], ["done", "已完成"]]) {
            const count = scoped.filter(t => k === "all" || t.done === (k === "done")).length;
            const b = button(label + " " + count, "", () => { status = k; render(); });
            b.setAttribute("aria-pressed", String(status === k));
            filters.append(b);
        }
        const shown = scoped.filter(t => status === "all" || t.done === (status === "done")).sort((a, b) => Number(a.done) - Number(b.done) || (a.due || a.start || "9999").localeCompare(b.due || b.start || "9999"));
        const list = byId("project-tasks");
        list.replaceChildren();
        if (picked && projectView === "timeline" && shown.length) {
            renderProjectTimeline(list, shown);
            return;
        }
        const groups = new Map();
        for (const t of shown) {
            const group = (projectFilter === "all" ? projectName(t) : "") + (t.section ? (projectFilter === "all" ? " / " : "") + t.section : "");
            if (!groups.has(group))
                groups.set(group, []);
            groups.get(group).push(t);
        }
        for (const [name, items] of groups) {
            if (name)
                list.append(element("h3", "task-group", name));
            for (const t of items) {
                const row = element("div", "task-row group-color-" + projectColor(t));
                const done = button(t.done ? "✓" : "", "task-check", () => mutate("/api/task/done", { id: t.id, done: !t.done }), t.done ? "标为待完成" : "完成 " + t.title);
                done.setAttribute("aria-pressed", String(t.done));
                const open = button("", "task-link", () => openTask(t.id));
                const summary = [t.start ? rangeText(t.start, t.end) : "", t.due ? "截止 " + deadlineText(t.due) : "", t.group_name ? "微信 · " + t.group_name : ""].filter(Boolean);
                open.append(element("strong", t.done ? "struck" : "", t.title), element("small", "", summary.join("  ·  ") || "待安排"));
                const timeline = button(t.blocks.length ? "查看阶段" : "安排阶段", "row-timeline", () => t.blocks.length ? openTask(t.id) : generate(t.id));
                row.append(done, open, timeline, deleteTaskButton(t));
                list.append(row);
            }
        }
        if (!shown.length) {
            const blank = element("div", "board-empty");
            blank.append(element("strong", "", status === "done" ? "还没有已完成的任务" : "这里还没有任务"), button("＋ 新建任务", "empty-action", () => editTask()));
            list.append(blank);
        }
    }

    function render() {
        const { tasks, projects } = data();
        const total = projects.length + " 个项目 · " + tasks.filter(t => !t.done).length + " 项待完成";
        byId("workspace-date").textContent = fromDay(today()).toLocaleDateString("zh-CN", { year: "numeric", month: "long", day: "numeric", weekday: "long" });
        byId("overview-counts").textContent = total;
        byId("project-counts").textContent = total;
        byId("schedule-summary").textContent = mode === "week" ? "按星期查看项目安排" : "按项目查看当天安排";
        if (active === "dashboard" || active === "schedule") {
            const all = entries();
            if (active === "dashboard") {
                renderMini(all);
                renderSide();
            }
            renderCalendar(all);
        }
        if (active === "projects")
            renderProjects();
    }

    function openDialog(title, cls = "") {
        detailId = "";
        byId("dialog-title").textContent = title;
        body.replaceChildren();
        dialog.className = cls;
        byId("dialog-error").hidden = true;
        if (!dialog.open)
            dialog.showModal();
    }

    function dialogError(msg) {
        byId("dialog-error").textContent = msg;
        byId("dialog-error").hidden = !msg;
    }

    async function mutate(url, payload, after) {
        if (saving)
            return;
        saving = true;
        dialogError("");
        dialog.setAttribute("aria-busy", "true");
        try {
            const response = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
            const result = await response.json();
            if (!response.ok || result.error)
                throw Error(result.error || "操作未完成。");
            await refresh();
            if (failedConnection) {
                dialog.close();
                notice("保存已提交，工作台会在重新连接后刷新。", true);
                return;
            }
            if (after)
                after(result);
            else if (detailId && dialog.open)
                openTask(detailId);
        }
        catch (err) {
            const msg = err.message || "无法连接本机服务。";
            if (dialog.open)
                dialogError(msg);
            else
                notice(msg, true);
        }
        finally {
            saving = false;
            dialog.removeAttribute("aria-busy");
        }
    }

    function generate(id) { return mutate("/api/task/timeline", { id }, () => openTask(id)); }

    function field(label, type = "text", value = "", options = {}) {
        const wrap = element("label", "editor-field", label);
        const input = element(type === "textarea" ? "textarea" : type === "select" ? "select" : "input");
        if (input.tagName === "INPUT")
            input.type = type;
        if (options.required)
            input.required = true;
        if (options.maxLength)
            input.maxLength = options.maxLength;
        if (options.placeholder)
            input.placeholder = options.placeholder;
        input.value = value || "";
        wrap.append(input);
        return { wrap, input };
    }

    function pair(...fields) {
        const el = element("div", "editor-pair");
        el.append(...fields.map(f => f.wrap));
        return el;
    }

    function formActions(form, label, submit, remove) {
        const foot = element("div", "dialog-actions");
        if (remove)
            foot.append(button("删除", "delete-link", remove));
        foot.append(button("取消", "light", () => dialog.close()));
        const b = element("button", "primary", label);
        b.type = "submit";
        foot.append(b);
        form.append(foot);
        form.addEventListener("submit", e => { e.preventDefault(); submit(); });
        body.append(form);
    }

    function confirmRemove(question, url, id, success) {
        openDialog("确认删除");
        body.append(element("p", "remove-copy", question));
        const foot = element("div", "dialog-actions");
        foot.append(button("返回", "light", success.back), button("确认删除", "danger", () => mutate(url, { id }, () => {
            dialog.close();
            if (success.done)
                success.done();
        })));
        body.append(foot);
    }

    function removeTask(task, back = () => dialog.close()) {
        const note = task.group_name ? "微信收件箱会保留原始提取记录。" : "";
        confirmRemove("删除「" + task.title + "」及其阶段安排？" + note, "/api/task/delete", task.id, { back });
    }

    function deleteTaskButton(task, label = "删除") {
        return button(label, "quick-delete", () => removeTask(task), "删除任务「" + task.title + "」");
    }

    function editProject(p) {
        openDialog(p ? "编辑项目" : "新建项目");
        const form = element("form", "editor-form");
        const name = field("项目名称", "text", p?.name, { required: true, maxLength: 100, placeholder: "例如，毕业论文" });
        const desc = field("项目说明", "textarea", p?.description, { maxLength: 2000, placeholder: "这个项目要完成什么？" });
        let color = p?.color || GROUP_COLORS.find(c => !data().projects.some(item => item.color === c)) || GROUP_COLORS[0];
        const palette = element("fieldset", "project-palette");
        palette.append(element("legend", "", "项目颜色"));
        for (const c of GROUP_COLORS) {
            const b = button("", "color-choice group-color-" + c, () => {
                color = c;
                for (const child of palette.querySelectorAll("button"))
                    child.setAttribute("aria-pressed", String(child === b));
            }, COLOR_LABELS[c]);
            b.setAttribute("aria-pressed", String(c === color));
            palette.append(b);
        }
        form.append(name.wrap, desc.wrap, palette);
        formActions(form, p ? "保存项目" : "创建项目", () => mutate("/api/project/save", { id: p?.id, name: name.input.value, description: desc.input.value, color }, r => {
            projectFilter = r.id;
            status = "all";
            dialog.close();
            render();
        }), p ? () => confirmRemove("删除此项目后，其中的任务会移到未分组。", "/api/project/delete", p.id, { back: () => editProject(p), done: () => { projectFilter = "all"; render(); } }) : null);
        name.input.focus();
    }

    function editTask(t = null, defaults = {}) {
        openDialog(t ? "编辑任务" : "新建任务");
        const form = element("form", "editor-form");
        const name = field("任务名称", "text", t?.title || defaults.title, { required: true, maxLength: 200, placeholder: "要做什么？" });
        const proj = field("所属项目", "select");
        proj.input.append(new Option("未分组", ""), ...data().projects.map(p => new Option(p.name, p.id)));
        proj.input.value = t ? t.project_id || "" : (defaults.project_id ?? (active === "projects" && projectOf(projectFilter) ? projectFilter : ""));
        const section = field("子项目", "text", t?.section, { maxLength: 100, placeholder: "可选" });
        const suggestions = element("datalist");
        suggestions.id = "section-names";
        section.input.setAttribute("list", suggestions.id);
        function sectionOptions() {
            section.input.disabled = !proj.input.value;
            const names = new Set(data().tasks.filter(item => item.project_id === proj.input.value && item.section).map(item => item.section));
            suggestions.replaceChildren(...Array.from(names, s => new Option(s, s)));
        }
        proj.input.addEventListener("change", () => { section.input.value = ""; sectionOptions(); });
        sectionOptions();
        const start = t?.start ?? defaults.start ?? "";
        const end = t?.end || "";
        const startDay = field("开始日期", "date", start.slice(0, 10));
        const startTime = field("开始时间", "time", start.slice(11, 16));
        const endDay = field("结束日期", "date", end.length === 10 ? addDays(end, -1) : end.slice(0, 10));
        const endTime = field("结束时间", "time", end.slice(11, 16));
        const deadline = t?.due || defaults.due || "";
        const due = field("截止日期", "date", deadline.slice(0, 10));
        const dueTime = field("截止时刻", "time", deadline.slice(11, 16));
        const effort = field("预计用时（分钟）", "number", String(t?.effort || 60), { required: true });
        effort.input.min = "1";
        effort.input.max = "10080";
        effort.input.step = "1";
        let useWindowLength = !t;
        effort.input.addEventListener("input", () => { useWindowLength = false; });
        for (const input of [startDay.input, startTime.input, endDay.input, endTime.input])
            input.addEventListener("change", () => {
                if (!useWindowLength || !startDay.input.value || !startTime.input.value || !endTime.input.value)
                    return;
                const a = new Date(startDay.input.value + "T" + startTime.input.value);
                const b = new Date((endDay.input.value || startDay.input.value) + "T" + endTime.input.value);
                const minutes = Math.round((b - a) / 60000);
                if (minutes > 0 && minutes <= 1440)
                    effort.input.value = minutes;
            });
        const notes = field("备注", "textarea", t?.notes || defaults.notes, { maxLength: 3000, placeholder: "可选" });
        form.append(name.wrap, pair(proj, section), suggestions, pair(startDay, startTime), pair(endDay, endTime), pair(due, dueTime), effort.wrap, notes.wrap);
        if (t?.blocks.length)
            form.append(element("p", "field-hint", "修改排期日期、时间或用时后，可重新安排任务阶段。"));
        formActions(form, t ? "保存修改" : "创建任务", () => {
            const a = startDay.input.value, at = startTime.input.value, b = endDay.input.value, bt = endTime.input.value;
            if (!a && (at || b || bt)) {
                dialogError("请先选择开始日期。");
                return;
            }
            if (dueTime.input.value && !due.input.value) {
                dialogError("请选择截止日期。");
                return;
            }
            if ((bt && !at) || (at && b && !bt)) {
                dialogError("请补全开始和结束时刻，或留空时刻以安排全天任务。");
                return;
            }
            const begin = a && (at ? a + "T" + at : a);
            const finish = bt ? (b || a) + "T" + bt : b ? addDays(b, 1) : "";
            mutate("/api/task/save", { id: t?.id, title: name.input.value, project_id: proj.input.value, section: section.input.value,
                notes: notes.input.value, start: begin, end: finish, due: due.input.value + (dueTime.input.value ? "T" + dueTime.input.value : ""),
                effort: Number(effort.input.value) }, r => openTask(r.id));
        }, t ? () => removeTask(t, () => editTask(t)) : null);
        name.input.focus();
    }

    function openTask(id) {
        const t = taskOf(id);
        if (!t)
            return;
        openDialog(t.title, "task-detail");
        detailId = id;
        const meta = element("div", "detail-chips");
        meta.append(chip(projectName(t), projectColor(t)));
        if (t.section)
            meta.append(element("span", "section-tag", t.section));
        if (t.group_name)
            meta.append(element("span", "section-tag", "微信 · " + t.group_name));
        if (t.group_name && RELEVANCE_LABELS[t.relevance])
            meta.append(relevanceBadge(t.relevance));
        const info = element("dl", "task-facts");
        for (const [k, v] of [["日程", rangeText(t.start, t.end)], ["预计用时", t.effort + " 分钟"], ["截止日期", t.due && deadlineText(t.due)]]) {
            if (!v)
                continue;
            const row = element("div", "");
            row.append(element("dt", "", k), element("dd", "", v));
            info.append(row);
        }
        body.append(meta, info);
        if (t.notes)
            body.append(element("p", "detail-notes", t.notes));
        const timeline = element("section", "task-timeline");
        const heading = element("div", "timeline-heading");
        heading.append(element("h3", "", "任务阶段"));
        if (t.blocks.length)
            heading.append(element("small", "", t.blocks.filter(b => b.done).length + " / " + t.blocks.length + " 已完成"));
        timeline.append(heading);
        if (t.blocks.length) {
            const ol = element("ol", "phase-list");
            for (const b of t.blocks) {
                const li = element("li", "group-color-" + projectColor(t));
                const check = button(b.done ? "✓" : "", "task-check", () => mutate("/api/task/done", { id: t.id, ordinal: b.ordinal, done: !b.done }), b.label + "完成状态");
                check.setAttribute("aria-pressed", String(b.done));
                const text = element("div", "");
                text.append(element("strong", b.done ? "struck" : "", b.label), element("small", "", rangeText(b.start, b.end)));
                li.append(check, text);
                ol.append(li);
            }
            timeline.append(ol, button("在日历中查看", "text-button", () => {
                dialog.close();
                pickDate(t.blocks[0].start.slice(0, 10));
                location.hash = "schedule";
            }));
        }
        else {
            timeline.append(element("p", "field-hint", "按预计用时分配准备、执行和收尾阶段，自动避开已安排的时段。"), button("安排任务阶段", "generate-button", () => generate(t.id)));
        }
        const foot = element("div", "dialog-actions");
        foot.append(button("编辑任务", "light", () => editTask(t)), button(t.done ? "重新打开任务" : "标为已完成", "primary", () => mutate("/api/task/done", { id: t.id, done: !t.done })));
        body.append(timeline, foot);
    }

    function editMemo(m = null) {
        openDialog(m ? "编辑备忘" : "添加备忘");
        const form = element("form", "editor-form");
        const content = field("备忘内容", "textarea", m?.body, { required: true, maxLength: 1500, placeholder: "记下想法或提醒…" });
        const pin = element("label", "pin-check");
        const check = element("input");
        check.type = "checkbox";
        check.checked = !!m?.pinned;
        pin.append(check, document.createTextNode("置顶这条备忘"));
        form.append(content.wrap, pin);
        formActions(form, "保存备忘", () => mutate("/api/memo/save", { id: m?.id, body: content.input.value, pinned: check.checked }, () => dialog.close()), m ? () => confirmRemove("删除这条备忘？", "/api/memo/delete", m.id, { back: () => editMemo(m) }) : null);
        content.input.focus();
    }
    for (const b of document.querySelectorAll("[data-new-task]"))
        b.addEventListener("click", () => editTask());
    byId("add-project").addEventListener("click", () => editProject());
    for (const view of ["timeline", "list"]) {
        byId("view-project-" + view).addEventListener("click", () => { projectView = view; renderProjects(); });
    }
    byId("edit-project").addEventListener("click", () => editProject(projectOf(projectFilter)));
    byId("add-memo").addEventListener("click", () => editMemo());
    byId("add-due").addEventListener("click", () => editTask(null, { due: date }));
    for (const [id, n] of [["mini-prev", -1], ["mini-next", 1]])
        byId(id).addEventListener("click", () => {
            const d = fromDay(monthShown);
            d.setMonth(d.getMonth() + n);
            monthShown = dayKey(d);
            renderMini(entries());
        });
    byId("dialog-close").addEventListener("click", () => dialog.close());
    dialog.addEventListener("close", () => { detailId = ""; dialogError(""); });
    window.wePlanner = { show(view) { active = view; render(); }, refresh: render, openTask, deleteTaskButton,
        draft(title, group) { editTask(null, { title, project_id: groupProject(group), notes: "来源微信群 · " + group }); } };
    window.setInterval(updateNow, 60000);
    showView();
})();
