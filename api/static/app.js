"use strict";
const $ = id => document.getElementById(id);
const state = { user: null, conversation: null, conversations: [], tasks: [], view: "chat", sidebarSelection: "chat", register: false, polling: false, editReminder: null };
const statuses = { queued: "В очереди", running: "Выполняется", completed: "Готово", failed: "Ошибка", cancelled: "Отменено" };
let toastTimer;
function toast(message) { $("toast").textContent = message; $("toast").hidden = false; clearTimeout(toastTimer); toastTimer = setTimeout(() => $("toast").hidden = true, 6000); }
function element(tag, text, className) { const el = document.createElement(tag); if (text !== undefined) el.textContent = text; if (className) el.className = className; return el; }
function icon(name) { const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg"); svg.classList.add("icon"); svg.setAttribute("aria-hidden", "true"); const use = document.createElementNS("http://www.w3.org/2000/svg", "use"); use.setAttribute("href", "/assets/icons.svg#" + name); svg.append(use); return svg; }
const mobileLayout = matchMedia("(max-width: 800px)");
function syncSidebar() {
  const open = $("workspace").classList.contains("sidebar-open");
  const collapsed = $("workspace").classList.contains("sidebar-collapsed");
  $("sidebar").inert = mobileLayout.matches && !open;
  $("sidebar-backdrop").hidden = !mobileLayout.matches || !open;
  $("mobile-menu").setAttribute("aria-expanded", String(open));
  $("sidebar-toggle").setAttribute("aria-expanded", String(mobileLayout.matches ? open : !collapsed));
  $("sidebar-toggle").setAttribute("aria-label", mobileLayout.matches ? "Закрыть меню" : collapsed ? "Развернуть меню" : "Свернуть меню");
}
function closeSidebar() { $("workspace").classList.remove("sidebar-open"); syncSidebar(); }
$("sidebar-toggle").onclick = () => {
  if (mobileLayout.matches) { closeSidebar(); $("mobile-menu").focus(); return; }
  const collapsed = $("workspace").classList.toggle("sidebar-collapsed");
  try { localStorage.setItem("nemo-sidebar-collapsed", String(collapsed)); } catch (_) { /* Optional display preference. */ }
  syncSidebar();
};
$("mobile-menu").onclick = () => { $("workspace").classList.add("sidebar-open"); syncSidebar(); $("sidebar-toggle").focus(); };
$("sidebar-backdrop").onclick = () => { closeSidebar(); $("mobile-menu").focus(); };
mobileLayout.addEventListener("change", () => { closeSidebar(); });
document.addEventListener("keydown", event => {
  if (document.querySelector("dialog[open], .conversation-menu:popover-open")) return;
  if (event.key === "Escape" && $("workspace").classList.contains("sidebar-open")) { closeSidebar(); $("mobile-menu").focus(); }
  if (event.key === "Tab" && mobileLayout.matches && $("workspace").classList.contains("sidebar-open")) {
    const controls = [...$("sidebar").querySelectorAll("a,button,input")].filter(el => !el.disabled && el.getClientRects().length);
    if (event.shiftKey && document.activeElement === controls[0]) { event.preventDefault(); controls.at(-1).focus(); }
    else if (!event.shiftKey && document.activeElement === controls.at(-1)) { event.preventDefault(); controls[0].focus(); }
  }
});
try { $("workspace").classList.toggle("sidebar-collapsed", localStorage.getItem("nemo-sidebar-collapsed") === "true"); } catch (_) { /* Use the default layout. */ }
syncSidebar();
async function api(path, { method = "GET", body } = {}) {
  const headers = { "X-Nemo-Client": "1" };
  if (body && !(body instanceof FormData)) { headers["Content-Type"] = "application/json"; body = JSON.stringify(body); }
  const response = await fetch("/api/v1" + path, { method, headers, body, credentials: "same-origin" });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    if (response.status === 401 && state.user) showAuth();
    throw new Error(data.error?.message || "Не удалось выполнить запрос");
  }
  return data;
}
function handle(fn) { return async event => { event?.preventDefault(); const button = event?.submitter || (event?.currentTarget?.tagName === "BUTTON" ? event.currentTarget : null); if (button) button.disabled = true; try { await fn(event); } catch (error) { toast(error.message); } finally { if (button) button.disabled = false; } }; }
function showAuth() { state.user = null; state.conversation = null; state.tasks = []; $("workspace").hidden = true; $("auth").hidden = false; $("password").value = ""; }
async function start(user) {
  state.user = user; $("auth").hidden = true; $("workspace").hidden = false;
  $("account-name").textContent = user.username; $("avatar").textContent = user.username[0].toUpperCase();
  $("timezone").value = user.timezone;
  const health = await api("/health"); $("dev-banner").hidden = health.execution !== "local-without-worker";
  state.conversations = await api("/conversations"); renderConversations();
  if (state.conversations.length) await openConversation(state.conversations[state.conversations.length - 1].id);
  else renderMessages([]);
  const calendarResult = new URLSearchParams(location.search).get("calendar");
  if (calendarResult) { toast(calendarResult === "connected" ? "Календарь подключён" : "Подключение отменено"); history.replaceState(null, "", "/"); }
}
$("auth-toggle").onclick = () => {
  state.register = !state.register;
  $("auth-title").textContent = state.register ? "Начнём знакомство" : "С возвращением";
  $("auth-caption").textContent = state.register ? "Создайте аккаунт в nemo." : "Войдите, чтобы продолжить свои чаты.";
  $("auth-submit").textContent = state.register ? "Создать аккаунт" : "Войти";
  $("auth-toggle").textContent = state.register ? "Уже есть аккаунт? Войти" : "Нет аккаунта? Зарегистрироваться";
  $("password").autocomplete = state.register ? "new-password" : "current-password"; $("auth-error").textContent = "";
};
$("auth-form").onsubmit = handle(async () => {
  $("auth-error").textContent = "";
  try { const user = await api("/auth/" + (state.register ? "register" : "login"), { method: "POST", body: { username: $("username").value.trim(), password: $("password").value } }); $("password").value = ""; await start(user); }
  catch (error) { if (state.user) toast(error.message); else $("auth-error").textContent = error.message; }
});
$("logout").onclick = handle(async () => { await api("/auth/logout", { method: "POST" }); showAuth(); });
$("settings-logout").onclick = $("logout").onclick;
function updatePageTitle() {
  const conversation = state.conversations.find(c => c.id === state.conversation);
  const title = state.view === "chat" ? (conversation?.title || "Новый чат")
    : { files: "Файлы", reminders: "Напоминания", settings: "Настройки" }[state.view];
  $("page-title").textContent = title;
  $("page-title").title = title;
}
function syncNavigationSelection() {
  document.querySelectorAll("[data-view]").forEach(button => {
    const active = button.dataset.view === state.sidebarSelection;
    button.classList.toggle("active", active);
    button.setAttribute("aria-current", active ? "page" : "false");
  });
  document.querySelectorAll(".conversation-row").forEach(row => {
    const active = state.sidebarSelection === "conversation" && row.dataset.conversationId === state.conversation;
    row.classList.toggle("selected", active);
    row.querySelector(".conversation-open")?.setAttribute("aria-current", active ? "page" : "false");
  });
}
function orderedConversations() {
  return [...state.conversations].reverse().sort((a, b) => Number(Boolean(b.pinned)) - Number(Boolean(a.pinned))
    || (a.pinned && b.pinned ? (b.pinned_at || 0) - (a.pinned_at || 0) : 0));
}
function renderConversations() {
  updatePageTitle();
  syncNavigationSelection();
  const container = $("conversations"); container.replaceChildren();
  const conversations = orderedConversations();
  if (!conversations.length) { container.append(element("p", "Здесь будут ваши чаты", "empty")); return; }
  let lastGroup;
  for (const conversation of conversations) {
    const group = conversation.pinned ? "Закреплённые" : "Недавние";
    if (group !== lastGroup) { container.append(element("h3", group, "history-group")); lastGroup = group; }
    const active = state.sidebarSelection === "conversation" && conversation.id === state.conversation;
    const row = element("div", undefined, "conversation-row" + (active ? " selected" : ""));
    row.dataset.conversationId = conversation.id;
    const button = element("button", undefined, "conversation-open");
    button.append(element("span", conversation.title, "conversation-title"));
    button.title = conversation.title; button.setAttribute("aria-current", active ? "page" : "false");
    button.onclick = handle(() => openConversation(conversation.id));
    const pin = element("button", undefined, "conversation-pin" + (conversation.pinned ? " pinned" : ""));
    pin.id = "conversation-pin-" + conversation.id;
    pin.append(icon("pin"));
    pin.title = conversation.pinned ? "Открепить чат" : "Закрепить чат";
    pin.setAttribute("aria-label", `${pin.title} «${conversation.title}»`);
    pin.setAttribute("aria-pressed", String(Boolean(conversation.pinned)));
    pin.onclick = handle(async () => {
      const updated = await api(`/conversations/${conversation.id}/pin`, { method: "PATCH", body: { pinned: !conversation.pinned } });
      state.conversations = state.conversations.map(c => c.id === conversation.id ? { ...c, ...updated } : c);
      renderConversations(); renderSearchResults();
      document.getElementById(pin.id)?.focus();
      toast(updated.pinned ? "Чат закреплён" : "Чат откреплён");
    });
    const actions = element("button", undefined, "conversation-actions");
    actions.append(icon("more"));
    actions.id = "conversation-actions-" + conversation.id;
    actions.setAttribute("aria-label", `Действия с чатом «${conversation.title}»`);
    actions.title = "Действия с чатом";
    const menu = element("div", undefined, "conversation-menu");
    menu.id = "conversation-menu-" + conversation.id;
    menu.setAttribute("popover", "auto"); menu.setAttribute("role", "group"); menu.setAttribute("aria-label", "Действия с чатом");
    actions.setAttribute("popovertarget", menu.id);
    menu.addEventListener("beforetoggle", event => {
      if (event.newState !== "open") return;
      const rect = actions.getBoundingClientRect();
      const sidebarRight = $("sidebar").getBoundingClientRect().right;
      menu.style.left = Math.max(8, Math.min(sidebarRight + 8, innerWidth - 200)) + "px";
      menu.style.top = Math.max(8, Math.min(rect.top, innerHeight - 112)) + "px";
    });
    const rename = element("button", "Переименовать");
    const remove = element("button", "Удалить чат", "delete-action");
    rename.onclick = () => renameConversationInline(conversation, row, button, actions, menu);
    remove.onclick = () => openDeleteConversation(conversation, menu);
    menu.append(rename, remove); row.append(button, pin, actions, menu); container.append(row);
  }
}
function renderSearchResults() {
  $("chat-search-clear").hidden = $("conversation-search").value.length === 0;
  const query = $("conversation-search").value.trim().toLocaleLowerCase("ru-RU");
  const conversations = orderedConversations().filter(c => c.title.toLocaleLowerCase("ru-RU").includes(query));
  const container = $("chat-search-results"); container.replaceChildren();
  if (!conversations.length) { container.append(element("p", query ? "Чаты не найдены" : "Пока нет чатов", "empty")); return; }
  let lastGroup;
  for (const conversation of conversations) {
    const group = conversation.pinned ? "Закреплённые" : "Недавние чаты";
    if (group !== lastGroup) { container.append(element("h3", group, "history-group")); lastGroup = group; }
    const button = element("button", undefined, "search-result");
    button.append(icon("chat"), element("span", conversation.title, "conversation-title"));
    button.title = conversation.title;
    button.onclick = handle(async () => { $("chat-search-dialog").close(); await openConversation(conversation.id); });
    container.append(button);
  }
}
$("chat-search").onclick = () => {
  $("conversation-search").value = ""; renderSearchResults();
  $("chat-search-dialog").showModal(); $("conversation-search").focus();
};
$("chat-search-close").onclick = () => $("chat-search-dialog").close();
$("chat-search-clear").onclick = () => {
  $("conversation-search").value = ""; renderSearchResults(); $("conversation-search").focus();
};
$("chat-search-dialog").addEventListener("close", () => {
  if (mobileLayout.matches && !$("workspace").classList.contains("sidebar-open")) $("mobile-menu").focus();
  else $("chat-search").focus();
});
$("chat-search-form").onsubmit = event => { event.preventDefault(); $("chat-search-results").querySelector(".search-result")?.click(); };
let conversationAction = null;
function renameConversationInline(conversation, row, button, actions, menu) {
  menu.hidePopover();
  const form = element("form", undefined, "conversation-rename");
  const input = element("input");
  input.value = conversation.title; input.maxLength = 120; input.required = true;
  input.setAttribute("aria-label", "Новое название чата");
  input.title = "Enter — сохранить, Escape — отменить";
  form.append(input); button.replaceWith(form); actions.hidden = true;
  row.classList.add("editing");
  let finished = false, saving = false;
  function finish(focus) {
    finished = true; form.replaceWith(button); actions.hidden = false; row.classList.remove("editing");
    if (focus && button.isConnected) button.focus();
  }
  async function save(focus) {
    if (finished || saving) return;
    const title = input.value.trim();
    if (!title) {
      if (focus) { input.setCustomValidity("Введите название чата"); input.reportValidity(); }
      else { finish(false); toast("Пустое название не сохранено"); }
      return;
    }
    if (title === conversation.title) { finish(focus); return; }
    saving = true; input.readOnly = true; form.setAttribute("aria-busy", "true");
    try {
      const updated = await api(`/conversations/${conversation.id}`, { method: "PATCH", body: { title } });
      conversation.title = updated.title;
      state.conversations = state.conversations.map(c => c.id === conversation.id ? { ...c, title: updated.title } : c);
      updatePageTitle();
      button.querySelector(".conversation-title").textContent = updated.title;
      button.title = updated.title;
      actions.setAttribute("aria-label", `Действия с чатом «${updated.title}»`);
      const pin = row.querySelector(".conversation-pin");
      pin?.setAttribute("aria-label", `${pin.title} «${updated.title}»`);
      finish(focus);
      renderSearchResults();
      toast("Чат переименован");
    } catch (error) {
      saving = false; input.readOnly = false; form.removeAttribute("aria-busy");
      toast(error.message);
      if (focus && input.isConnected) input.focus();
    }
  }
  form.onsubmit = event => { event.preventDefault(); save(true); };
  input.oninput = () => input.setCustomValidity("");
  input.onkeydown = event => {
    if (event.key === "Escape") { event.preventDefault(); event.stopPropagation(); if (!saving) finish(true); }
    // Let Enter submit the inline form, without invoking any chat shortcuts.
    if (event.key === "Enter") event.stopPropagation();
  };
  input.onblur = () => save(false);
  input.focus(); input.select();
}
function openDeleteConversation(conversation, menu) {
  menu.hidePopover();
  conversationAction = { id: conversation.id };
  $("conversation-dialog-description").textContent = `Чат «${conversation.title}» исчезнет из истории. Его выполняющиеся задачи будут отменены.`;
  $("conversation-action-error").textContent = "";
  $("conversation-dialog").showModal();
  $("conversation-action-cancel").focus();
}
$("conversation-action-cancel").onclick = () => $("conversation-dialog").close();
$("conversation-dialog").addEventListener("close", () => {
  const target = document.getElementById("conversation-actions-" + conversationAction?.id);
  conversationAction = null;
  if (mobileLayout.matches && !$("workspace").classList.contains("sidebar-open")) $("mobile-menu").focus();
  else (target || $("new-chat")).focus();
});
$("conversation-action-form").onsubmit = handle(async () => {
  const action = conversationAction;
  if (!action) return;
  $("conversation-action-error").textContent = "";
  try {
    await api(`/conversations/${action.id}`, { method: "DELETE" });
    state.conversations = state.conversations.filter(c => c.id !== action.id);
    if (state.conversation === action.id) {
      state.conversation = null; state.tasks = []; renderMessages([]); renderTasks(); await showView("chat");
    }
    toast("Чат удалён");
    renderConversations(); renderSearchResults(); $("conversation-dialog").close();
  } catch (error) { $("conversation-action-error").textContent = error.message; }
});
$("conversation-search").oninput = renderSearchResults;
async function newConversation(title = "Новый чат") {
  const conversation = await api("/conversations", { method: "POST", body: { title } });
  state.conversations.push(conversation); await openConversation(conversation.id); return conversation.id;
}
$("new-chat").onclick = handle(async () => {
  if (state.conversation !== null) {
    state.conversation = null; state.tasks = [];
    $("message").value = ""; resizeComposer();
    renderMessages([]); renderTasks(); renderConversations();
  }
  await showView("chat");
  $("message").focus();
});
async function openConversation(id) {
  state.conversation = id; state.tasks = []; renderTasks(); renderConversations();
  await showView("chat", "conversation"); await loadMessages(id);
}
function renderMessages(messages) {
  const container = $("messages");
  const welcome = $("welcome");
  const visibleMessages = messages.filter(message => message.role !== "system");
  $("view-chat").classList.toggle("chat-empty", visibleMessages.length === 0);
  if (welcome) welcome.remove();
  container.replaceChildren();
  if (!visibleMessages.length) { if (welcome) container.append(welcome); else container.append(state.welcome); }
  else for (const message of visibleMessages) {
    const article = element("article", undefined, "message " + (message.role === "user" ? "user" : message.role === "tool" ? "tool" : "assistant"));
    article.append(element("span", message.role === "user" ? "ВЫ" : message.role === "tool" ? "ИНСТРУМЕНТ" : "NEMO", "message-label"));
    article.append(document.createTextNode(message.content || "")); container.append(article);
  }
  container.scrollTop = container.scrollHeight;
}
state.welcome = $("welcome");
async function loadMessages(id) {
  const messages = await api(`/conversations/${id}/messages`);
  if (state.conversation !== id) return;
  const atBottom = $("messages").scrollHeight - $("messages").scrollTop - $("messages").clientHeight < 120;
  const scroll = $("messages").scrollTop;
  renderMessages(messages);
  if (!atBottom) $("messages").scrollTop = scroll;
  const ids = [...new Set(messages.map(m => m.task_id).filter(Boolean))].slice(-20);
  const tasks = await Promise.all(ids.map(taskId => api(`/tasks/${taskId}`)));
  if (state.conversation !== id) return;
  state.tasks = tasks; renderTasks();
}
function renderTasks() {
  const container = $("task-status"); container.replaceChildren(); container.hidden = !state.tasks.length;
  const task = state.tasks.findLast(t => ["queued", "running"].includes(t.status)) || state.tasks[state.tasks.length - 1];
  if (!task) return;
  container.append(element("span", (statuses[task.status] || task.status) + (task.execution_available === false && task.status === "queued" ? " · ожидает подключения сервиса агента" : "")));
  if (["queued", "running"].includes(task.status)) { const button = element("button", "Отменить"); button.onclick = handle(async () => { await api(`/tasks/${task.task_id}/cancel`, { method: "POST" }); await loadMessages(state.conversation); }); container.append(button); }
  if (task.status === "failed") container.append(element("span", typeof task.error === "string" ? task.error : "Не удалось выполнить задачу"));
}
let sendingMessage = false;
function syncSendButton() {
  $("send").disabled = sendingMessage || !$("message").value.trim();
  $("send").setAttribute("aria-busy", String(sendingMessage));
}
$("message-form").onsubmit = async event => {
  event.preventDefault();
  const original = $("message").value;
  const text = original.trim();
  if (!text || sendingMessage) { syncSendButton(); return; }
  sendingMessage = true; syncSendButton();
  try {
    if (!state.conversation) await newConversation(text.slice(0, 60));
    const id = state.conversation;
    await api(`/conversations/${id}/messages`, { method: "POST", body: { message: text } });
    if (state.conversation === id) {
      if ($("message").value === original) $("message").value = "";
      resizeComposer(); await loadMessages(id);
      if (state.conversation === id && state.view === "chat") $("message").focus();
    }
  } catch (error) { toast(error.message); }
  finally { sendingMessage = false; syncSendButton(); }
};
function resizeComposer() { $("message").style.height = "auto"; $("message").style.height = Math.min($("message").scrollHeight, 200) + "px"; syncSendButton(); }
$("message").oninput = resizeComposer;
syncSendButton();
$("message").onkeydown = event => { if (event.key === "Enter" && !event.shiftKey && !event.isComposing) { event.preventDefault(); if (!$("send").disabled) $("message-form").requestSubmit($("send")); } };
async function showView(name, selection = name) {
  state.view = name;
  state.sidebarSelection = selection;
  if (mobileLayout.matches) closeSidebar();
  document.querySelectorAll(".view").forEach(view => view.hidden = view.id !== "view-" + name);
  syncNavigationSelection();
  updatePageTitle();
  if (name === "files") await loadFiles();
  if (name === "reminders") await loadReminders();
  if (name === "settings") await loadSettings();
}
document.querySelectorAll("[data-view]").forEach(button => button.onclick = handle(() => showView(button.dataset.view)));
function empty(container, text) { container.replaceChildren(element("p", text, "empty")); }
function record(title, detail) { const row = element("div", undefined, "record"); const content = element("div"); content.append(element("strong", title), element("small", detail)); row.append(content); return row; }
function formatTime(value, zone = state.user?.timezone) { return new Date(typeof value === "number" ? value * 1000 : value).toLocaleString("ru-RU", { timeZone: zone, dateStyle: "medium", timeStyle: "short" }); }
async function loadFiles() {
  const files = await api("/files"); const container = $("file-list"); container.replaceChildren();
  if (!files.length) empty(container, "Пока нет файлов. Загрузите первый документ.");
  for (const file of files) container.append(record(file.name, `${(file.size / 1024).toFixed(1)} КБ · в вашем пространстве`));
}
$("upload").onclick = $("chat-upload").onclick = () => $("file-input").click();
$("file-input").onchange = handle(async () => {
  const file = $("file-input").files[0]; if (!file) return;
  try { if (file.size > 10 * 1024 * 1024) throw new Error("Максимальный размер файла — 10 МБ"); const form = new FormData(); form.append("file", file); await api("/files", { method: "POST", body: form }); toast(`Файл «${file.name}» загружен`); if (state.view === "files") await loadFiles(); }
  finally { $("file-input").value = ""; }
});
async function loadReminders() {
  $("reminder-tz").textContent = `Часовой пояс: ${state.user.timezone}. Введите дату и время в этом поясе.`;
  const [reminders, notifications] = await Promise.all([api("/reminders"), api("/notifications")]);
  const container = $("reminder-list"); container.replaceChildren();
  const active = reminders.filter(r => r.status === "active");
  if (!active.length) empty(container, "Ничего не запланировано.");
  for (const reminder of active) {
    const row = record(reminder.text, formatTime(reminder.due_at, reminder.timezone) + " · " + ({ none: "Один раз", daily: "Каждый день", weekly: "Каждую неделю" }[reminder.recurrence]));
    const actions = element("div"); const edit = element("button", "Изменить");
    edit.onclick = () => { state.editReminder = reminder.id; $("reminder-text").value = reminder.text; $("recurrence").value = reminder.recurrence; $("reminder-date").value = localInput(reminder.due_at, state.user.timezone); $("reminder-form").querySelector("button").textContent = "Сохранить изменения"; $("reminder-text").focus(); };
    const cancel = element("button", "Отменить"); cancel.onclick = handle(async () => { await api(`/reminders/${reminder.id}`, { method: "DELETE" }); await loadReminders(); });
    actions.append(edit, cancel); row.append(actions); container.append(row);
  }
  const notices = $("notification-list"); notices.replaceChildren();
  if (!notifications.length) empty(notices, "Здесь будут сработавшие напоминания.");
  for (const notification of notifications) notices.append(record(notification.text, formatTime(notification.due_at)));
}
function localInput(value, zone) { const parts = new Intl.DateTimeFormat("sv-SE", { timeZone: zone, year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hourCycle: "h23" }).format(new Date(value)); return parts.replace(" ", "T"); }
function zonedDate(value, zone) {
  const target = new Date(value + "Z"); let result = target;
  for (let i = 0; i < 3; i++) { const shown = new Date(localInput(result.toISOString(), zone) + "Z"); result = new Date(result.getTime() + target.getTime() - shown.getTime()); }
  if (localInput(result.toISOString(), zone) !== value) throw new Error("Это локальное время недоступно из-за перевода часов. Выберите другое.");
  return result.toISOString();
}
$("reminder-form").onsubmit = handle(async () => {
  const path = state.editReminder ? `/reminders/${state.editReminder}` : "/reminders";
  await api(path, { method: state.editReminder ? "PATCH" : "POST", body: { text: $("reminder-text").value, due_at: zonedDate($("reminder-date").value, state.user.timezone), timezone: state.user.timezone, recurrence: $("recurrence").value } });
  state.editReminder = null; $("reminder-form").reset(); $("reminder-form").querySelector("button").textContent = "Создать напоминание"; toast("Напоминание сохранено"); await loadReminders();
});
$("timezone-form").onsubmit = handle(async () => { state.user = await api("/me", { method: "PATCH", body: { timezone: $("timezone").value.trim() } }); toast("Часовой пояс сохранён"); });
$("pair").onclick = handle(async () => { const result = await api("/auth/cli/pair-code", { method: "POST" }); $("pair-output").textContent = result.code; $("pair-output").hidden = false; });
$("revoke-cli").onclick = handle(async () => { await api("/auth/cli/sessions", { method: "DELETE" }); toast("CLI-сессии отключены"); });
async function loadSettings() {
  const integrations = await api("/integrations");
  $("google-status").textContent = integrations.google.connected ? "Календарь подключён" : integrations.google.configured ? "Календарь не подключён" : "Администратор ещё не настроил подключение Google Calendar";
  $("google-connect").hidden = integrations.google.connected; $("google-connect").disabled = !integrations.google.configured;
  $("google-disconnect").hidden = !integrations.google.connected;
  $("external-load").disabled = !integrations.external_calendar.configured;
  if (!integrations.external_calendar.configured) empty($("external-events"), "Источник расписания ещё не настроен.");
}
$("google-connect").onclick = handle(async () => { const result = await api("/integrations/google/connect", { method: "POST" }); const target = new URL(result.url); if (target.origin !== "https://accounts.google.com") throw new Error("Некорректный адрес подключения"); location.assign(target.href); });
$("google-disconnect").onclick = handle(async () => { await api("/integrations/google", { method: "DELETE" }); toast("Календарь отключён"); await loadSettings(); });
$("external-load").onclick = handle(async () => { const data = await api("/external-calendar/events"); const container = $("external-events"); container.replaceChildren(); if (!data.events.length) empty(container, "Событий нет."); for (const event of data.events) container.append(record(event.title, [event.starts_at, event.location].filter(Boolean).join(" · "))); });
setInterval(async () => {
  if (!state.user || document.hidden || state.polling) return;
  state.polling = true;
  try { if (state.view === "chat" && state.conversation) await loadMessages(state.conversation); if (state.view === "reminders") await loadReminders(); }
  catch (error) { /* Network errors are surfaced by user actions; polling resumes automatically. */ }
  finally { state.polling = false; }
}, 5000);
(async () => { try { await start(await api("/me")); } catch (error) { if (state.user) toast(error.message); else showAuth(); } })();
