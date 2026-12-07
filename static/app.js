"use strict";

const byId = (id) => document.getElementById(id);
const element = (name, className, text) => {
  const node = document.createElement(name);
  if (className) node.className = className;
  if (text != null) node.textContent = text;
  return node;
};
const pad = (n) => String(n).padStart(2, "0");
const dayKey = (date) => [date.getFullYear(), pad(date.getMonth() + 1), pad(date.getDate())].join("-");
const fromDay = (key) => new Date(Number(key.slice(0, 4)), Number(key.slice(5, 7)) - 1, Number(key.slice(8, 10)));
const dayLabel = (key) => fromDay(key).toLocaleDateString("zh-CN", { month: "long", day: "numeric", weekday: "short" });
const dateNow = new Date();
let month = new Date(dateNow.getFullYear(), dateNow.getMonth(), 1);
let selectedDay = "";
let filterRelevance = "all";
let filterGroup = "";
let currentState = null;
let settingsDirty = false;
let clearSavedDeepSeekKey = false;
let busy = "";
let failedConnection = false;
let stateRequest = 0;
let stateApplied = 0;
const GROUP_COLORS = ["emerald", "ocean", "amber", "berry", "plum", "coral", "teal", "slate"];
const COLOR_LABELS = {
  emerald: "松绿", ocean: "海蓝", amber: "琥珀", berry: "莓红",
  plum: "丁香紫", coral: "珊瑚橙", teal: "湖青", slate: "岩灰蓝"
};
const RELEVANCE_LABELS = { mine: "需我处理", maybe: "待确认", others: "无需我干" };
const RELEVANCE_SHORT = { mine: "需我干", maybe: "待确认", others: "无需我干" };
const RELEVANCE_RANK = { mine: 0, maybe: 1, others: 2 };
const defaultModels = { ollama: "qwen2.5:7b", deepseek: "deepseek-flash" };
const privacyText = {
  ollama: "识别在本机运行，群消息交给本机 Ollama 处理。",
  deepseek: "云端识别会将所选群的消息正文、发送时间及已填写的个人分工发送给 DeepSeek。"
};

function groupColor(name) {
  const chosen = currentState?.config?.group_colors?.[name];
  if (GROUP_COLORS.includes(chosen)) return chosen;
  let hash = 0;
  for (const ch of String(name || "")) hash = ((hash * 31) + ch.codePointAt(0)) % 997;
  return GROUP_COLORS[Math.abs(hash) % GROUP_COLORS.length];
}

function nextUnusedGroupColor() {
  const used = new Set(Array.from(byId("groups").querySelectorAll(".group-row")).map(row => row.dataset.color));
  return GROUP_COLORS.find(color => !used.has(color)) || GROUP_COLORS[used.size % GROUP_COLORS.length];
}

function relevanceBadge(relevance) {
  const value = RELEVANCE_LABELS[relevance] ? relevance : "mine";
  return element("span", "rel-badge rel-" + value, RELEVANCE_LABELS[value]);
}

function notice(message, error = false) {
  const box = byId("feedback");
  box.hidden = !message;
  box.classList.toggle("problem", error);
  box.textContent = message;
}

function showView() {
  const hash = location.hash.slice(1);
  const titles = { dashboard: "日程总览", schedule: "日程日历", projects: "项目与任务", agenda: "微信收件箱",
    history: "补读群聊记录", import: "导入消息", settings: "设置" };
  const active = Object.hasOwn(titles, hash) ? hash : "dashboard";
  for (const view of Object.keys(titles)) byId("view-" + view).hidden = active !== view;
  const section = ["import", "history"].includes(active) ? "agenda" : active;
  for (const link of document.querySelectorAll("nav [data-view]")) {
    if (link.dataset.view === section) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  document.title = titles[active] + " · WeCalendar";
  window.wePlanner?.show(active);
}

function overlaps(event, first, after) {
  const startDay = event.start.slice(0, 10);
  if (startDay >= after) return false;
  if (!event.end) {
    if (!event.all_day && startDay < first) {
      const end = new Date(new Date(event.start).getTime() + 30 * 60000);
      return end > fromDay(first);
    }
    return startDay >= first;
  }
  if (event.all_day) return event.end.slice(0, 10) > first;
  return new Date(event.end) > fromDay(first);
}

function renderFilters(monthEvents, allEvents) {
  const groups = [];
  for (const name of currentState?.config?.groups || []) {
    if (!groups.includes(name)) groups.push(name);
  }
  for (const event of allEvents) {
    if (event.group_name && !groups.includes(event.group_name)) groups.push(event.group_name);
  }
  if (filterGroup && !groups.includes(filterGroup)) filterGroup = "";

  const groupScoped = filterGroup ? monthEvents.filter(event => event.group_name === filterGroup) : monthEvents;
  const counts = { all: groupScoped.length, mine: 0, maybe: 0, others: 0 };
  for (const event of groupScoped) {
    const rel = RELEVANCE_LABELS[event.relevance] ? event.relevance : "mine";
    counts[rel] += 1;
  }

  const relBox = byId("relevance-filters");
  const relFrag = document.createDocumentFragment();
  for (const [key, label] of [["all", "全部"], ["mine", "需我处理"], ["maybe", "待确认"], ["others", "无需我干"]]) {
    const btn = element("button", "filter-pill");
    btn.type = "button";
    btn.setAttribute("aria-pressed", String(filterRelevance === key));
    btn.append(document.createTextNode(label + " "), element("span", "pill-count", counts[key]));
    btn.addEventListener("click", () => {
      filterRelevance = key;
      renderAgenda();
    });
    relFrag.append(btn);
  }
  relBox.replaceChildren(relFrag);

  const groupBox = byId("group-filters");
  groupBox.hidden = !groups.length;
  const groupFrag = document.createDocumentFragment();
  if (groups.length) {
    const allBtn = element("button", "filter-pill", "全部群聊");
    allBtn.type = "button";
    allBtn.setAttribute("aria-pressed", String(!filterGroup));
    allBtn.addEventListener("click", () => {
      filterGroup = "";
      renderAgenda();
    });
    groupFrag.append(allBtn);
    for (const name of groups) {
      const color = groupColor(name);
      const btn = element("button", "filter-pill group-pill group-color-" + color);
      btn.type = "button";
      btn.setAttribute("aria-pressed", String(filterGroup === name));
      btn.append(element("span", "group-dot"), document.createTextNode(name));
      btn.addEventListener("click", () => {
        filterGroup = filterGroup === name ? "" : name;
        renderAgenda();
      });
      groupFrag.append(btn);
    }
  }
  groupBox.replaceChildren(groupFrag);
}

function renderAgenda() {
  const allEvents = (currentState?.events || []).slice().sort((a, b) =>
    a.start.localeCompare(b.start)
    || (RELEVANCE_RANK[a.relevance] ?? 0) - (RELEVANCE_RANK[b.relevance] ?? 0)
    || Number(!!a.undated) - Number(!!b.undated)
    || a.title.localeCompare(b.title, "zh-CN"));
  const year = month.getFullYear();
  const monthIndex = month.getMonth();
  const afterMonth = dayKey(new Date(year, monthIndex + 1, 1));
  const monthEvents = allEvents.filter(event => overlaps(event, dayKey(month), afterMonth));
  renderFilters(monthEvents, allEvents);

  const inMonth = monthEvents.filter(event => {
    const rel = RELEVANCE_LABELS[event.relevance] ? event.relevance : "mine";
    if (filterRelevance !== "all" && rel !== filterRelevance) return false;
    if (filterGroup && event.group_name !== filterGroup) return false;
    return true;
  });

  const today = dayKey(new Date());
  const startOffset = (month.getDay() + 6) % 7;
  const days = new Date(year, monthIndex + 1, 0).getDate();
  const cellCount = Math.ceil((startOffset + days) / 7) * 7;
  const cells = document.createDocumentFragment();
  byId("month-title").textContent = year + "年" + (monthIndex + 1) + "月";
  for (let index = 0; index < cellCount; index += 1) {
    const day = index - startOffset + 1;
    if (day < 1 || day > days) {
      const blank = element("div", "calendar-cell blank");
      blank.setAttribute("aria-hidden", "true");
      cells.append(blank);
      continue;
    }
    const key = dayKey(new Date(year, monthIndex, day));
    const after = dayKey(new Date(year, monthIndex, day + 1));
    const entries = inMonth.filter(event => overlaps(event, key, after));
    const button = element("button", "calendar-cell");
    button.type = "button";
    button.dataset.date = key;
    button.classList.toggle("today", key === today);
    if (key === today) button.setAttribute("aria-current", "date");
    button.setAttribute("aria-pressed", String(key === selectedDay));
    button.setAttribute("aria-label", dayLabel(key) + "，" + entries.length + " 项任务");
    button.append(element("span", "day", day));
    for (const entry of entries.slice(0, 3)) {
      const rel = RELEVANCE_LABELS[entry.relevance] ? entry.relevance : "mine";
      const cls = ["entry-preview", "group-color-" + groupColor(entry.group_name), "rel-" + rel];
      if (entry.undated) cls.push("undated");
      const chip = element("span", cls.join(" "), entry.title);
      chip.title = "[" + entry.group_name + " · " + RELEVANCE_LABELS[rel] + "] " + entry.title;
      button.append(chip);
    }
    if (entries.length > 3) button.append(element("span", "more", "另 " + (entries.length - 3) + " 项"));
    cells.append(button);
  }
  const focused = document.activeElement?.dataset.date;
  byId("calendar-grid").replaceChildren(cells);
  if (focused) byId("calendar-grid").querySelector('[data-date="' + focused + '"]')?.focus({ preventScroll: true });

  let shown = inMonth;
  if (selectedDay) {
    const nextDay = fromDay(selectedDay);
    nextDay.setDate(nextDay.getDate() + 1);
    shown = inMonth.filter(event => overlaps(event, selectedDay, dayKey(nextDay)));
  }
  byId("month-list").hidden = !selectedDay;
  byId("events-title").textContent = selectedDay ? dayLabel(selectedDay) : "本月任务 · " + shown.length;
  const list = document.createDocumentFragment();
  let lastDay = "";
  for (const event of shown) {
    const start = event.start.slice(0, 10);
    if (!selectedDay && lastDay !== start) list.append(element("h3", "list-date", dayLabel(start)));
    lastDay = start;
    const rel = RELEVANCE_LABELS[event.relevance] ? event.relevance : "mine";
    const color = groupColor(event.group_name);
    const row = element("article", "event group-color-" + color + " rel-" + rel);
    const head = element("div", "event-head");
    head.append(element("h3", "", event.title), relevanceBadge(rel));
    row.append(head);
    row.append(element("p", "event-time", formatEventTime(event, !!selectedDay)));
    if (event.relevance_reason) {
      row.append(element("p", "event-reason", "判断：" + event.relevance_reason));
    }
    const sync = { pending: "等待同步", synced: "已同步", error: "同步失败", local: "仅本机" };
    const statusText = event.undated
      ? "仅网页日历"
      : (rel === "others" && !event.calendar ? "仅网页日历（未写入苹果日历）" : (sync[event.sync] || "本机"));
    const destination = event.calendar ? " · " + event.calendar : "";
    const source = element("p", "event-source");
    const chip = element("span", "group-chip group-color-" + color);
    chip.append(element("span", "group-dot"), document.createTextNode(event.group_name));
    source.append(chip, document.createTextNode(statusText + destination));
    row.append(source);
    const switcher = element("div", "event-actions");
    const task = currentState?.planner?.tasks.find(task => task.id === event.id);
    if (task && window.wePlanner) {
      const plan = element("button", "rel-btn", "项目与时间轴");
      plan.type = "button";
      plan.addEventListener("click", () => window.wePlanner?.openTask(event.id));
      switcher.append(plan, window.wePlanner.deleteTaskButton(task, "删除任务"));
    } else if (!task) {
      switcher.append(element("small", "", "已从工作台移除"));
    }
    for (const key of ["mine", "maybe", "others"]) {
      const btn = element("button", "rel-btn", RELEVANCE_SHORT[key]);
      btn.type = "button";
      btn.setAttribute("aria-pressed", String(rel === key));
      btn.disabled = busy || failedConnection || rel === key;
      btn.addEventListener("click", () => postAction("/api/event/relevance", { id: event.id, relevance: key }));
      switcher.append(btn);
    }
    row.append(switcher);
    if (event.sync === "error" || event.sync === "pending") {
      if (event.error) row.append(element("p", "failure", event.error));
      const retry = element("button", "text-button retry", event.sync === "error" ? "重试写入苹果日历" : "立即写入苹果日历");
      retry.type = "button";
      retry.disabled = busy;
      retry.addEventListener("click", () => postAction("/api/retry", { id: event.id }));
      row.append(retry);
    }
    list.append(row);
  }
  if (!shown.length) {
    const filtered = filterRelevance !== "all" || !!filterGroup;
    list.append(element("p", "empty", currentState
      ? (filtered ? "当前筛选条件下没有任务。" : (selectedDay ? "当天没有任务。" : "这个月还没有任务。监听或导入群消息后，识别到的任务会出现在这里。"))
      : "正在加载任务…"));
  }
  byId("event-list").replaceChildren(list);
}

function formatEventTime(event, showFullDate) {
  if (event.undated) return "未注明截止日期 · 按发送日期记录";
  const first = event.start.slice(0, 10);
  if (event.all_day) {
    if (event.end) {
      const last = fromDay(event.end.slice(0, 10));
      last.setDate(last.getDate() - 1);
      if (dayKey(last) > first) return dayLabel(first) + " 至 " + dayLabel(dayKey(last)) + " · 全天";
    }
    return "全天";
  }
  const start = new Date(event.start);
  const end = event.end ? new Date(event.end) : new Date(start.getTime() + 30 * 60000);
  const time = date => pad(date.getHours()) + ":" + pad(date.getMinutes());
  const spansDays = dayKey(start) !== dayKey(end);
  return (showFullDate && spansDays ? dayLabel(first) + " " : "") + time(start) + " – " +
    (spansDays ? dayLabel(dayKey(end)) + " " : "") + time(end);
}

function settingsHints() {
  const provider = byId("provider").value;
  const isDS = provider === "deepseek";
  byId("model").placeholder = defaultModels[provider];
  byId("deepseek-key-group").hidden = !isDS;
  const keyInfo = currentState?.deepseek_key || { configured: false, source: "" };
  const statusEl = byId("deepseek-key-status");
  if (clearSavedDeepSeekKey) {
    statusEl.textContent = "· 保存后将清除本机密钥";
  } else if (keyInfo.source === "saved") {
    statusEl.textContent = "· 已保存在本机";
  } else if (keyInfo.source === "env") {
    statusEl.textContent = "· 来自环境变量 DEEPSEEK_API_KEY";
  } else {
    statusEl.textContent = "· 尚未配置";
  }
  byId("clear-deepseek-key").hidden = clearSavedDeepSeekKey || keyInfo.source !== "saved";
  byId("model-help").textContent = isDS
    ? "在上方填写 DeepSeek API 密钥（或设置 DEEPSEEK_API_KEY 环境变量）。推荐使用 " + defaultModels.deepseek + "。"
    : "安装并启动 Ollama，先用 ollama pull " + defaultModels.ollama + " 下载模型。这里填写已下载的本地模型名。";
  byId("provider-disclosure").textContent = privacyText[provider];
  byId("provider-disclosure").classList.toggle("cloud", isDS);
}

function groupProject(name, config = currentState?.config) {
  const id = config?.group_projects?.[name];
  return typeof id === "string" ? id : "";
}

function fillGroupProjects(select, selected) {
  const projects = currentState?.planner?.projects || [];
  select.replaceChildren(new Option("未分组", ""), ...projects.map(p => new Option(p.name, p.id)));
  select.value = projects.some(p => p.id === selected) ? selected : "";
}

function addGroupRow(name = "", color = "", projectId = "") {
  const chosen = GROUP_COLORS.includes(color) ? color : nextUnusedGroupColor();
  const row = element("div", "group-row");
  row.dataset.color = chosen;
  const input = element("input");
  input.type = "text";
  input.value = name;
  input.required = true;
  input.autocomplete = "off";
  input.placeholder = "输入完整微信群名";
  input.setAttribute("aria-describedby", "group-help");
  const nameField = element("label", "group-name", "微信群名");
  nameField.append(input);
  const project = element("select");
  fillGroupProjects(project, projectId);
  const projectField = element("label", "group-project", "默认项目");
  projectField.append(project);

  const swatches = element("div", "swatch-group");
  swatches.setAttribute("role", "group");
  for (const colorId of GROUP_COLORS) {
    const swatch = element("button", "swatch group-color-" + colorId);
    swatch.type = "button";
    swatch.dataset.color = colorId;
    swatch.title = COLOR_LABELS[colorId];
    swatch.setAttribute("aria-label", COLOR_LABELS[colorId]);
    swatch.setAttribute("aria-pressed", String(colorId === chosen));
    swatch.addEventListener("click", () => {
      row.dataset.color = colorId;
      for (const item of swatches.querySelectorAll(".swatch")) {
        item.setAttribute("aria-pressed", String(item.dataset.color === colorId));
      }
      settingsDirty = true;
    });
    swatches.append(swatch);
  }

  const remove = element("button", "text-button", "移除");
  remove.type = "button";
  function labelControls() {
    const group = input.value.trim() || "新群聊";
    project.setAttribute("aria-label", group + "的默认项目");
    swatches.setAttribute("aria-label", group + "的颜色");
    remove.setAttribute("aria-label", "移除群聊，" + group);
  }
  labelControls();
  input.addEventListener("input", labelControls);
  remove.addEventListener("click", () => {
    const next = row.nextElementSibling || row.previousElementSibling;
    row.remove();
    settingsDirty = true;
    (next?.querySelector("input") || byId("add-group")).focus();
  });
  row.append(nameField, projectField, swatches, remove);
  byId("groups").append(row);
  return input;
}

function renderSettings(config) {
  clearImportResult();
  if (!settingsDirty) {
    byId("groups").replaceChildren();
    config.groups.forEach(name => addGroupRow(name, config.group_colors?.[name], groupProject(name, config)));
    byId("profile-names").value = config.user_profile?.names || "";
    byId("profile-roles").value = config.user_profile?.roles || "";
    byId("provider").value = config.provider;
    byId("model").value = config.model;
    byId("target-calendar").value = config.calendar || "";
    byId("deepseek-api-key").value = "";
    clearSavedDeepSeekKey = false;
    settingsHints();
  }
  byId("history-screen-access").hidden = true;
  for (const picker of [byId("import-group"), byId("history-group")]) {
    const previous = picker.value;
    const options = config.groups.map(group => new Option(group, group));
    if (!options.length) options.push(new Option("尚未配置群聊", ""));
    picker.replaceChildren(...options);
    if (config.groups.includes(previous)) picker.value = previous;
  }
  byId("no-groups").hidden = !!config.groups.length;
  byId("history-no-groups").hidden = !!config.groups.length;
  byId("import-privacy").textContent = privacyText[config.provider] || "";
  byId("import-privacy").classList.toggle("cloud", config.provider === "deepseek");
  const service = config.provider === "deepseek" ? "发送给 DeepSeek 云端模型" : "交给本机 Ollama";
  const target = config.calendar ? "，并同步到苹果日历「" + config.calendar + "」" : "";
  byId("history-destination").textContent = "读到的每条文字消息都会" + service + "判断是否含有任务。有明确日期的任务会保存到本机日历" + target + "。";
  byId("history-destination").classList.toggle("cloud", config.provider === "deepseek");
}

function renderMonitor() {
  if (!currentState) return;
  const { monitor, config, pending } = currentState;
  const active = monitor.state === "running";
  const changing = ["starting", "stopping"].includes(monitor.state);
  const label = { stopped: "已停止", starting: "启动中", running: "监听中", stopping: "停止中" };
  byId("status-dot").classList.toggle("live", active);
  byId("monitor-state").textContent = label[monitor.state] || monitor.state;
  byId("monitor-detail").textContent = monitor.detail || (active ? "正在等候指定群的微信通知。" : "开启后接收新的微信通知。");
  byId("monitor-counts").textContent = config.groups.length + " 个指定群 · 已匹配 " + monitor.matched + " 条通知 · " + pending + " 条消息待处理";
  byId("choose-groups").hidden = !!config.groups.length;
  byId("monitor-toggle").textContent = active || monitor.state === "stopping" ? "停止监听" : "开始监听";
  byId("monitor-toggle").disabled = busy || failedConnection || changing;
  byId("probe").disabled = busy || failedConnection || changing;
  const historyRunning = currentState.history_progress?.running;
  byId("save-config").disabled = busy || failedConnection || historyRunning || monitor.state !== "stopped";
  byId("settings-form").querySelectorAll("fieldset").forEach(field => { field.disabled = !!historyRunning || busy === "/api/config"; });
  byId("add-group").disabled = false;
  byId("test-model").disabled = !!busy || failedConnection || !!historyRunning;
  byId("settings-lock").hidden = monitor.state === "stopped";
  byId("import-submit").disabled = busy || failedConnection || historyRunning || !config.groups.length;
  for (const field of byId("import-form").querySelectorAll("input, select, textarea")) {
    field.disabled = busy === "/api/import";
  }
  renderHistoryState();
  for (const retry of document.querySelectorAll(".retry")) retry.disabled = busy || failedConnection;
  for (const relBtn of document.querySelectorAll(".rel-btn")) {
    relBtn.disabled = !!busy || failedConnection || relBtn.getAttribute("aria-pressed") === "true";
  }
}

async function refresh() {
  const serial = ++stateRequest;
  try {
    const response = await fetch("/api/state", { cache: "no-store" });
    if (!response.ok) throw new Error("无法连接本机服务。");
    const next = await response.json();
    if (serial < stateApplied) return;
    stateApplied = serial;
    const old = currentState;
    const restored = failedConnection;
    currentState = next;
    failedConnection = false;
    if (restored) notice("已重新连接本机服务。");
    const configChanged = !old || JSON.stringify(old.config) !== JSON.stringify(next.config);
    const keyChanged = !old || JSON.stringify(old.deepseek_key) !== JSON.stringify(next.deepseek_key);
    if (configChanged) renderSettings(next.config);
    else if (keyChanged) settingsHints();
    if (old && (!configChanged || settingsDirty) &&
        JSON.stringify(old.planner?.projects) !== JSON.stringify(next.planner?.projects)) {
      for (const select of byId("groups").querySelectorAll("select")) fillGroupProjects(select, select.value);
    }
    const plannerChanged = !old || JSON.stringify(old.planner) !== JSON.stringify(next.planner);
    if (plannerChanged || configChanged || JSON.stringify(old.events) !== JSON.stringify(next.events)) renderAgenda();
    if (plannerChanged || configChanged) window.wePlanner?.refresh();
    renderMonitor();
  } catch {
    if (serial !== stateRequest) return;
    failedConnection = true;
    notice("无法连接本机服务，请确认插件仍在运行。页面会自动重连。", true);
    renderMonitor();
  }
}

async function postAction(url, payload, afterSuccess) {
  if (busy) return;
  busy = url;
  const progress = { "/api/start": "正在启动监听…", "/api/stop": "正在停止监听…",
    "/api/probe": "正在等待目标群的新通知，检测最长 15 秒。", "/api/import": "正在逐条识别消息，请稍候…",
    "/api/config": "正在保存设置…", "/api/retry": "正在重试写入苹果日历…",
    "/api/model/check": "正在验证模型连接…", "/api/event/relevance": "正在更新任务归属…",
    "/api/history/check": "正在检查所选群的窗口和标题…" };
  const historyJob = url === "/api/history/read" || url === "/api/history/retry";
  notice(historyJob ? "" : progress[url] || "正在处理…");
  if (url === "/api/probe") byId("probe").textContent = "等待通知…";
  if (url === "/api/model/check") {
    byId("test-model").textContent = "验证中…";
    const status = byId("model-test-result");
    status.hidden = false;
    status.classList.remove("problem");
    status.textContent = "正在验证模型连接…";
  }
  renderMonitor();
  try {
    const response = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
    const result = await response.json();
    if (!response.ok || result.error) {
      if (url.startsWith("/api/history/") && result.code === "screen_recording_denied") {
        byId("history-screen-access").hidden = false;
      }
      throw new Error(result.error || "本机服务未能完成操作。");
    }
    const feedback = afterSuccess ? afterSuccess(result) : "";
    const message = feedback || result.message || "已完成。";
    if (!historyJob) notice(message, !!result.failed?.length);
    if (url === "/api/model/check") {
      const status = byId("model-test-result");
      status.hidden = false;
      status.classList.remove("problem");
      status.textContent = message;
    }
  } catch (error) {
    const message = error.message || "操作失败，请重试。";
    notice(message, true);
    if (url === "/api/model/check") {
      const status = byId("model-test-result");
      status.hidden = false;
      status.classList.add("problem");
      status.textContent = message;
    }
  } finally {
    busy = "";
    byId("probe").textContent = "检测通知来源";
    byId("test-model").textContent = "测试模型连接";
    await refresh();
    renderMonitor();
  }
}

function renderHistoryState() {
  const { config, history_progress: job, history_pending: pending } = currentState;
  const picker = byId("history-group");
  if (job?.running && config.groups.includes(job.group)) picker.value = job.group;
  const group = picker.value;
  const saved = Number.isInteger(pending?.[group]) ? pending[group] : 0;
  const submitting = busy === "/api/history/read" || busy === "/api/history/retry";
  const disabled = busy || job?.running || failedConnection || !group;
  for (const id of ["history-read", "history-check", "history-continue", "history-retry"]) byId(id).disabled = !!disabled;
  picker.disabled = !!busy || !!job?.running || !group;
  const showingJob = job?.group === group;
  const active = showingJob && job.running;
  const progress = byId("history-progress");
  let status = "";
  if (active && job.stage === "processing") {
    status = "正在识别「" + group + "」的文字消息，已处理 " + job.done + " / " + job.total + " 条。";
  } else if (active && job.stage === "reading") {
    status = "正在「" + group + "」中自动翻页，请暂时松开鼠标。";
    if (job.read_count) status += "已读到 " + job.read_count + " 条文字消息。";
  } else if (submitting || active) {
    status = busy === "/api/history/retry" ? "正在准备待重试的消息…" : "正在准备补读…";
  }
  progress.hidden = !status;
  if (progress.textContent !== status) progress.textContent = status;

  const finished = showingJob && !job.running && ["done", "error"].includes(job.stage);
  const resultPanel = byId("history-result");
  resultPanel.hidden = !!active || !!submitting || (!finished && !saved);
  if (resultPanel.hidden) return;
  byId("history-result-title").textContent = group + (finished ? (job.stage === "error" ? " · 补读中断" : " · 补读结果") : " · 待重试");
  if (finished && job.code === "screen_recording_denied") byId("history-screen-access").hidden = false;
  const counts = [];
  if (finished) {
    if (job.read_count || !job.total) counts.push("读到 " + job.read_count + " 条文字消息");
    counts.push("AI 已处理 " + job.processed + " 条");
    if (job.duplicates) counts.push(job.duplicates + " 条已收录");
    counts.push("识别出 " + job.events + " 项日程");
  }
  if (saved) counts.push(saved + " 条等待重试");
  const countBox = byId("history-counts");
  const summary = counts.join("，") + "。";
  if (countBox.textContent !== summary) countBox.textContent = summary;
  const notes = [];
  if (finished && job.notice) notes.push(job.notice);
  if (finished && job.apple_failed) notes.push(job.apple_failed + " 项日程待同步，可在日历中重试。");
  byId("history-read-note").textContent = notes.join(" ");
  byId("history-agenda").hidden = !finished || !job.events;
  byId("history-continue").hidden = !finished || !job.can_continue || !job.read_count && job.stage === "error";
  byId("history-retry").hidden = !saved;
}

byId("history-group").addEventListener("change", () => {
  byId("history-screen-access").hidden = true;
  renderHistoryState();
});
byId("history-check").addEventListener("click", () => {
  const group = byId("history-group").value;
  byId("history-screen-access").hidden = true;
  if (group) postAction("/api/history/check", { group });
});
byId("history-paste").addEventListener("click", () => {
  const group = byId("history-group").value;
  if (group && group !== byId("import-group").value) {
    byId("import-group").value = group;
    clearImportResult();
  }
});
function readHistory(fromCurrent) {
  const group = byId("history-group").value;
  if (busy || !currentState?.config.groups.includes(group)) return;
  byId("history-screen-access").hidden = true;
  const params = { group };
  if (fromCurrent) params.from_current = true;
  postAction("/api/history/read", params);
}
byId("history-continue").addEventListener("click", () => readHistory(true));
byId("history-read-form").addEventListener("submit", event => {
  event.preventDefault();
  readHistory(false);
});
byId("history-retry").addEventListener("click", () => {
  const group = byId("history-group").value;
  if (Number(currentState?.history_pending?.[group]) > 0) postAction("/api/history/retry", { group });
});

byId("calendar-grid").addEventListener("click", event => {
  const cell = event.target.closest("button[data-date]");
  if (!cell) return;
  selectedDay = cell.dataset.date;
  renderAgenda();
});
for (const [id, delta] of [["previous", -1], ["next", 1]]) {
  byId(id).addEventListener("click", () => {
    month = new Date(month.getFullYear(), month.getMonth() + delta, 1);
    selectedDay = "";
    renderAgenda();
  });
}
byId("go-today").addEventListener("click", () => {
  const today = new Date();
  month = new Date(today.getFullYear(), today.getMonth(), 1);
  selectedDay = dayKey(today);
  renderAgenda();
});
byId("month-list").addEventListener("click", () => {
  selectedDay = "";
  renderAgenda();
});
byId("probe").addEventListener("click", () => postAction("/api/probe", {}));
byId("monitor-toggle").addEventListener("click", () => postAction(currentState.monitor.state === "running" ? "/api/stop" : "/api/start", {}));
byId("settings-form").addEventListener("input", () => { settingsDirty = true; });
byId("add-group").addEventListener("click", () => {
  settingsDirty = true;
  addGroupRow().focus();
});
byId("groups").addEventListener("paste", event => {
  const names = event.clipboardData?.getData("text/plain").split(/\r\n?|\n/).map(s => s.trim()).filter(Boolean);
  if (!event.target.matches("input") || !names || names.length < 2) return;
  event.preventDefault();
  settingsDirty = true;
  if (!event.target.value.trim()) {
    event.target.value = names.shift();
    event.target.dispatchEvent(new Event("input", { bubbles: true }));
  }
  for (const name of names) addGroupRow(name);
});
byId("provider").addEventListener("change", () => {
  settingsDirty = true;
  byId("model").value = byId("provider").value === currentState?.config.provider
    ? currentState.config.model : defaultModels[byId("provider").value];
  settingsHints();
});
byId("deepseek-api-key").addEventListener("input", () => {
  if (byId("deepseek-api-key").value.trim()) clearSavedDeepSeekKey = false;
  settingsHints();
});
byId("clear-deepseek-key").addEventListener("click", () => {
  clearSavedDeepSeekKey = true;
  byId("deepseek-api-key").value = "";
  settingsDirty = true;
  settingsHints();
});
byId("test-model").addEventListener("click", () => {
  const provider = byId("provider").value;
  const model = byId("model").value.trim();
  const status = byId("model-test-result");
  if (!model) {
    status.hidden = false;
    status.classList.add("problem");
    status.textContent = "请先填写模型名称。";
    notice("请先填写模型名称。", true);
    return;
  }
  const payload = { provider, model };
  if (provider === "deepseek") {
    const key = byId("deepseek-api-key").value.trim();
    if (key) payload.deepseek_api_key = key;
    else if (clearSavedDeepSeekKey) payload.clear_deepseek_api_key = true;
  }
  postAction("/api/model/check", payload);
});
byId("settings-form").addEventListener("submit", event => {
  event.preventDefault();
  const groups = [];
  const group_colors = Object.create(null);
  const group_projects = Object.create(null);
  for (const row of byId("groups").querySelectorAll(".group-row")) {
    const input = row.querySelector("input");
    const name = input.value.trim();
    if (!name || groups.includes(name)) {
      notice(name ? "列表中已有「" + name + "」，请移除重复的一行。" : "请填写完整群名，或移除空白的一行。", true);
      input.focus();
      return;
    }
    groups.push(name);
    group_colors[name] = row.dataset.color || nextUnusedGroupColor();
    const project = row.querySelector("select").value;
    if (project) group_projects[name] = project;
  }
  const config = {
    groups, group_colors, group_projects,
    user_profile: {
      names: byId("profile-names").value.trim(),
      roles: byId("profile-roles").value.trim()
    },
    provider: byId("provider").value,
    model: byId("model").value.trim(),
    calendar: byId("target-calendar").value.trim()
  };
  if (!config.model) { notice("请填写模型名称。", true); return; }
  const payload = { ...config };
  const apiKey = byId("deepseek-api-key").value.trim();
  if (clearSavedDeepSeekKey) payload.clear_deepseek_api_key = true;
  else if (apiKey) payload.deepseek_api_key = apiKey;
  postAction("/api/config", payload, () => {
    settingsDirty = false;
    clearSavedDeepSeekKey = false;
    byId("deepseek-api-key").value = "";
    renderSettings(config);
    return "已保存设置（" + groups.length + " 个监听群聊）。";
  });
});
function clearImportResult() {
  for (const name of ["scheduled", "undated", "unresolved"]) {
    byId("import-" + name).hidden = true;
    byId(name + "-list").replaceChildren();
  }
  byId("import-submit").textContent = "提取任务";
}
byId("import-form").addEventListener("input", clearImportResult);
byId("resolve-send-date").addEventListener("click", () => {
  byId("import-date-fields").open = true;
  byId("sent-date").focus();
});
byId("text-file").addEventListener("change", async () => {
  const file = byId("text-file").files[0];
  if (!file) return;
  try {
    byId("message-text").value = await file.text();
    clearImportResult();
    notice("文件已读入，请核对聊天记录后提取任务。");
  } catch { notice("无法读取这个文件，请使用 UTF-8 文本文件或直接粘贴消息。", true); }
  byId("text-file").value = "";
});
byId("import-form").addEventListener("submit", event => {
  event.preventDefault();
  const group = byId("import-group").value;
  const text = byId("message-text").value.trim();
  if (!group || !text) { notice("请选择来源群聊并粘贴聊天记录或消息。", true); return; }
  if (Array.from(text).length > 20000) { notice("每次最多导入 2 万字，请按完整消息分批导入。", true); return; }
  const payload = { group, text };
  const date = byId("sent-date").value;
  const time = byId("sent-time").value;
  if (date) payload.sent_at = time ? date + "T" + time : date;
  clearImportResult();
  postAction("/api/import", payload, result => {
    const makeResultItem = (text, item) => {
      const li = element("li", "", text);
      if (item.relevance && RELEVANCE_LABELS[item.relevance]) {
        li.append(relevanceBadge(item.relevance));
        if (item.relevance_reason) li.append(document.createTextNode("（" + item.relevance_reason + "）"));
      }
      return li;
    };
    const scheduled = result.scheduled || [];
    byId("scheduled-list").replaceChildren(...scheduled.map(event => {
      const day = event.start.slice(0, 10);
      const time = !event.all_day && !event.end ? event.start.slice(11, 16) : formatEventTime(event, false);
      const item = makeResultItem(day + " " + time + " · " + event.title, event);
      if (event.id) {
        const open = element("button", "text-button", "打开任务");
        open.type = "button";
        open.addEventListener("click", () => {
          if (currentState?.planner?.tasks.some(task => task.id === event.id)) window.wePlanner?.openTask(event.id);
          else notice("该任务已从工作台移除。");
        });
        item.append(open);
      }
      return item;
    }));
    byId("import-scheduled").hidden = !scheduled.length;
    const undated = result.undated || [];
    byId("undated-list").replaceChildren(...undated.map((task, index) => {
      const item = makeResultItem(task.title, task);
      const open = element("button", "text-button", "安排任务");
      open.type = "button";
      open.addEventListener("click", () => {
        const id = result.undated_ids?.[index];
        if (!id) window.wePlanner?.draft(task.title, group);
        else if (currentState?.planner?.tasks.some(t => t.id === id)) window.wePlanner?.openTask(id);
        else notice("该任务已从工作台移除。");
      });
      item.append(open);
      return item;
    }));
    byId("import-undated").hidden = !undated.length;
    const unresolved = result.unresolved || [];
    byId("unresolved-list").replaceChildren(...unresolved.map(task =>
      makeResultItem(task.title + (task.when ? "（原文时间“" + task.when + "”）" : ""), task)));
    byId("import-unresolved").hidden = !unresolved.length;
    byId("import-submit").textContent = result.failed?.length ? "重试未完成的消息" : "提取任务";
  });
});
window.addEventListener("hashchange", () => {
  showView();
  window.scrollTo(0, 0);
});
byId("today-date").textContent = dateNow.toLocaleDateString("zh-CN", { month: "long", day: "numeric", weekday: "long" });
showView();
settingsHints();
renderAgenda();
(async function poll() {
  await refresh();
  setTimeout(poll, 3500);
})();
