"use strict";
const $ = id => document.getElementById(id);
const state = { user: null, conversation: null, conversations: [], tasks: [], view: "chat", sidebarSelection: "chat", register: false, polling: false, editReminder: null };
const attachmentDrafts = new Map();
function attachmentKey() { return state.conversation || "new"; }
function draftAttachments(key = attachmentKey()) {
  if (!attachmentDrafts.has(key)) attachmentDrafts.set(key, []);
  return attachmentDrafts.get(key);
}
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
function showAuth() { state.user = null; state.conversation = null; state.tasks = []; attachmentDrafts.clear(); $("composer-attachments").replaceChildren(); $("composer-attachments").hidden = true; $("workspace").hidden = true; $("auth").hidden = false; $("password").value = ""; }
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
  $("auth-caption").textContent = state.register ? "Создайте аккаунт в Nemo." : "Войдите, чтобы продолжить свои чаты.";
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
function activityTime(value) {
  if (typeof value === "number") return value < 1e12 ? value * 1000 : value;
  return Date.parse(value) || 0;
}
function orderedConversations() {
  return [...state.conversations].reverse().sort((a, b) => Number(Boolean(b.pinned)) - Number(Boolean(a.pinned))
    || activityTime(b.last_message_at || b.created_at) - activityTime(a.last_message_at || a.created_at));
}
async function refreshConversations() {
  if (document.querySelector(".conversation-row.editing, .conversation-menu:popover-open")) return;
  const conversations = await api("/conversations");
  if (JSON.stringify(conversations) !== JSON.stringify(state.conversations)) {
    state.conversations = conversations; renderConversations(); renderSearchResults();
  }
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
  if (state.conversation === null && attachmentDrafts.has("new")) {
    attachmentDrafts.set(conversation.id, attachmentDrafts.get("new")); attachmentDrafts.delete("new");
  }
  state.conversations.push(conversation); await openConversation(conversation.id); return conversation.id;
}
$("new-chat").onclick = handle(async () => {
  if (state.conversation !== null) {
    state.conversation = null; state.tasks = [];
    renderAttachments();
    $("message").value = ""; resizeComposer();
    renderMessages([]); renderTasks(); renderConversations();
  }
  await showView("chat");
  $("message").focus();
});
async function openConversation(id) {
  state.conversation = id; state.tasks = []; renderTasks(); renderConversations();
  renderAttachments();
  await showView("chat", "conversation"); await loadMessages(id);
}
// ---------------------------------------------------------------------------------------------
// Markdown: безопасный рендер ответа ассистента без innerHTML. Весь текст идёт через textContent,
// сырой HTML не исполняется. Ссылки только http(s) и mailto.
const INLINE_MARKUP = /(`+)([\s\S]*?[^`])\1(?!`)|\[([^\]\n]+)\]\((https?:\/\/[^\s)]+|mailto:[^\s)]+)\)|\*\*([^\s*][\s\S]*?[^\s*]|[^\s*])\*\*|(?<![\w*])\*([^\s*][^*\n]*?)\*(?![\w*])|(?<![\w])_([^\s_][^_\n]*?)_(?![\w])|~~([^~\n]+)~~|(https?:\/\/[^\s<>]*[^\s<>.,;:!?)"'«»])/g;
function inlineMarkdown(text, parent, allowLinks = true) {
  let last = 0;
  const add = value => { if (value) parent.append(document.createTextNode(value)); };
  for (const match of text.matchAll(INLINE_MARKUP)) {  // matchAll копирует регулярное выражение: вложенные вызовы не мешают
    add(text.slice(last, match.index)); last = match.index + match[0].length;
    if (match[2] !== undefined) parent.append(element("code", match[2].replace(/^ (.*) $/, "$1")));
    else if (match[3] !== undefined && allowLinks) { const link = element("a"); link.href = match[4]; link.target = "_blank"; link.rel = "noopener noreferrer"; inlineMarkdown(match[3], link, false); parent.append(link); }
    else if (match[3] !== undefined) add(match[0]);
    else if (match[5] !== undefined) { const strong = element("strong"); inlineMarkdown(match[5], strong, allowLinks); parent.append(strong); }
    else if (match[6] !== undefined || match[7] !== undefined) { const em = element("em"); inlineMarkdown(match[6] ?? match[7], em, allowLinks); parent.append(em); }
    else if (match[8] !== undefined) { const del = element("del"); inlineMarkdown(match[8], del, allowLinks); parent.append(del); }
    else if (allowLinks) { const link = element("a", match[9]); link.href = match[9]; link.target = "_blank"; link.rel = "noopener noreferrer"; parent.append(link); }
    else add(match[0]);
  }
  add(text.slice(last));
}
function inlineLines(text, parent) { text.split("\n").forEach((line, index) => { if (index) parent.append(element("br")); inlineMarkdown(line, parent); }); }
const LIST_ITEM = /^(\s*)([-*+]|\d{1,9}[.)])\s+(.*)$/;
const TABLE_SEPARATOR = /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/;
const tableCells = line => line.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map(cell => cell.trim());
function markdownList(lines, start, root) {
  const items = []; let i = start;
  while (i < lines.length) {
    const match = LIST_ITEM.exec(lines[i]);
    if (match) { items.push({ indent: match[1].replace(/\t/g, "    ").length, ordered: /\d/.test(match[2][0]), text: match[3] }); i++; }
    else if (items.length && lines[i].trim() && /^\s{2,}/.test(lines[i])) { items.at(-1).text += "\n" + lines[i].trim(); i++; }
    else if (items.length && !lines[i].trim() && i + 1 < lines.length && LIST_ITEM.test(lines[i + 1])) i++;
    else break;
  }
  const stack = [];
  for (const item of items) {
    while (stack.length > 1 && item.indent < stack.at(-1).indent) stack.pop();
    let top = stack.at(-1), parent = null;
    if (!top) parent = root;
    else if (item.indent > top.indent && top.last) parent = top.last;                       // вложенный список
    else if (item.indent <= top.indent && top.ordered !== item.ordered) { stack.pop(); parent = top.parent; }  // другой вид списка: новый список рядом
    if (parent) { const list = element(item.ordered ? "ol" : "ul"); parent.append(list); top = { indent: item.indent, list, last: null, ordered: item.ordered, parent }; stack.push(top); }
    const li = element("li"); inlineLines(item.text, li); top.list.append(li); top.last = li;
  }
  return i;
}
function renderMarkdown(source) {
  const root = element("div", undefined, "md");
  const lines = String(source ?? "").replace(/\r\n?/g, "\n").split("\n");
  let paragraph = [];
  const flush = () => { if (!paragraph.length) return; const p = element("p"); inlineLines(paragraph.join("\n"), p); root.append(p); paragraph = []; };
  for (let i = 0; i < lines.length;) {
    const line = lines[i]; let match;
    if ((match = /^\s*(`{3,}|~{3,})\s*([\w+#.-]*)\s*$/.exec(line))) {
      flush(); const marker = match[1][0], size = match[1].length, body = [];
      for (i++; i < lines.length; i++) { const close = /^\s*(`{3,}|~{3,})\s*$/.exec(lines[i]); if (close && close[1][0] === marker && close[1].length >= size) break; body.push(lines[i]); }
      i++; const pre = element("pre"), code = element("code", body.join("\n")); if (match[2]) pre.dataset.lang = match[2]; pre.append(code); root.append(pre); continue;
    }
    if (!line.trim()) { flush(); i++; continue; }
    if ((match = /^(#{1,6})\s+(.*?)\s*#*\s*$/.exec(line))) { flush(); const heading = element("h" + Math.min(match[1].length + 2, 6)); inlineMarkdown(match[2], heading); root.append(heading); i++; continue; }
    if (/^\s*([-*_])(\s*\1){2,}\s*$/.test(line)) { flush(); root.append(element("hr")); i++; continue; }
    if (/^\s*>/.test(line)) {
      flush(); const quote = [];
      while (i < lines.length && /^\s*>/.test(lines[i])) quote.push(lines[i++].replace(/^\s*>\s?/, ""));
      const block = element("blockquote"); block.append(renderMarkdown(quote.join("\n"))); root.append(block); continue;
    }
    if (line.includes("|") && i + 1 < lines.length && TABLE_SEPARATOR.test(lines[i + 1]) && lines[i + 1].includes("-")) {
      flush(); const table = element("table"), head = element("tr");
      for (const cell of tableCells(line)) { const th = element("th"); inlineMarkdown(cell, th); head.append(th); }
      const thead = element("thead"); thead.append(head); table.append(thead);
      const tbody = element("tbody"); i += 2;
      while (i < lines.length && lines[i].trim() && lines[i].includes("|")) { const row = element("tr"); for (const cell of tableCells(lines[i++])) { const td = element("td"); inlineMarkdown(cell, td); row.append(td); } tbody.append(row); }
      table.append(tbody); const wrap = element("div", undefined, "md-table"); wrap.append(table); root.append(wrap); continue;
    }
    if (LIST_ITEM.test(line)) { flush(); i = markdownList(lines, i, root); continue; }
    paragraph.push(line); i++;
  }
  flush();
  return root;
}
// ---------------------------------------------------------------------------------------------
// Вызовы инструментов: вместо сырого JSON одна строка на вызов, подробности сворачиваются.
const TOOL_TITLES = { read_file: "Чтение файла", write_file: "Запись файла", edit_file: "Правка файла", list_dir: "Просмотр папки", find_files: "Поиск файлов", search_text: "Поиск текста", load_skill: "Навык", run_shell: "Команда", memory_remember: "Запоминание", reminders_create: "Напоминание", reminders_list: "Список напоминаний", reminders_cancel: "Отмена напоминания", external_calendar_list_events: "Внешний календарь" };
const shorten = (text, size) => { const flat = String(text ?? "").replace(/\s+/g, " ").trim(); return flat.length > size ? flat.slice(0, size - 1) + "…" : flat; };
const clip = (text, size = 6000) => { const value = String(text ?? ""); return value.length > size ? value.slice(0, size) + "\n…[показано " + size + " символов из " + value.length + "]" : value; };
function parseJson(text) { try { return JSON.parse(text); } catch { return undefined; } }
function toolHint(name, args) {
  if (!args || typeof args !== "object") return "";
  const value = args.path ?? args.pattern ?? args.query ?? args.name ?? args.command ?? args.text ?? args.content ?? "";
  return (name === "run_shell" && args.shell === "powershell" ? "PowerShell · " : "") + shorten(typeof value === "string" ? value : JSON.stringify(value), 70);
}
function toolOutcome(content) {
  const payload = parseJson(content);
  if (!payload || typeof payload !== "object" || !("data" in payload || "error" in payload)) return { ok: true, summary: shorten(content, 110), body: clip(content), extra: "" };
  if (payload.error) { const text = `${payload.error.code ?? "error"}: ${payload.error.message ?? ""}`; return { ok: false, summary: shorten(text, 110), body: text, extra: "" }; }
  const data = payload.data;
  if (data && typeof data === "object" && "exit_code" in data) {
    const output = [data.stdout ? clip(data.stdout) : "", data.stderr ? "stderr:\n" + clip(data.stderr, 2000) : ""].filter(Boolean).join("\n");
    const first = String(data.stdout || data.stderr || "").split("\n").find(line => line.trim()) ?? "";
    return { ok: data.exit_code === 0 && !data.timed_out, summary: data.timed_out ? "время вышло" : `код ${data.exit_code}` + (first ? " · " + shorten(first, 80) : ""), body: output || "(нет вывода)", extra: "" };
  }
  if (data && typeof data === "object" && typeof data.content === "string") {
    const first = data.content.split("\n").find(line => line.trim()) ?? "";
    return { ok: true, summary: shorten(first, 110), body: clip(data.content), extra: data.extra_instructions ?? "" };
  }
  return { ok: true, summary: shorten(JSON.stringify(data), 110), body: clip(JSON.stringify(data, null, 2)), extra: "" };
}
function toolSection(label, text) { const section = element("div", undefined, "tool-section"); section.append(element("span", label, "tool-section-label"), element("pre", text)); return section; }
function renderToolCall(call) {
  const details = element("details", undefined, "tool-call");
  const summary = element("summary"); const outcome = call.result === undefined ? undefined : toolOutcome(call.result);
  const status = element("span", outcome === undefined ? "…" : outcome.ok ? "✓" : "!", "tool-status " + (outcome === undefined ? "run" : outcome.ok ? "ok" : "err"));
  summary.append(status, element("strong", TOOL_TITLES[call.name] ?? call.name, "tool-name"));
  const hint = toolHint(call.name, call.arguments); if (hint) summary.append(element("span", hint, "tool-hint"));
  summary.append(element("span", outcome === undefined ? "выполняется" : outcome.summary, "tool-result"));
  details.append(summary);
  const args = call.arguments && Object.keys(call.arguments).length ? (call.name === "run_shell" && typeof call.arguments.command === "string" ? call.arguments.command : clip(JSON.stringify(call.arguments, null, 2), 3000)) : "";
  if (args) details.append(toolSection("Запрос", args));
  if (outcome !== undefined) { details.append(toolSection("Результат", outcome.body)); if (outcome.extra) details.append(toolSection("Инструкции проекта", clip(outcome.extra, 3000))); }
  return details;
}
function toolCallsOf(message) {
  return (message.tool_calls || []).map(call => { const raw = call.function?.arguments; return { id: call.id, name: call.function?.name ?? "tool", arguments: typeof raw === "string" ? parseJson(raw) ?? {} : raw ?? {}, result: undefined }; });
}
function messageBlocks(messages) {
  const blocks = [], byId = new Map(), waiting = [];
  for (const message of messages) {
    if (message.role === "assistant") {
      const calls = toolCallsOf(message);
      if ((message.content || "").trim() || !calls.length) blocks.push({ kind: "assistant", content: message.content || "" });
      if (calls.length) { blocks.push({ kind: "tools", calls }); for (const call of calls) { byId.set(call.id, call); waiting.push(call); } }
    } else if (message.role === "tool") {
      let call = message.tool_call_id ? byId.get(message.tool_call_id) : undefined;
      if (!call) call = waiting.find(item => item.result === undefined);
      if (call) call.result = message.content ?? ""; else blocks.push({ kind: "tools", calls: [{ id: message.id, name: message.name || "tool", arguments: {}, result: message.content ?? "" }] });
    } else blocks.push({ kind: "user", content: message.content || "", attachments: message.attachments || [] });
  }
  return blocks;
}
function renderMessages(messages) {
  const container = $("messages");
  const welcome = $("welcome");
  const visibleMessages = messages.filter(message => message.role !== "system");
  $("view-chat").classList.toggle("chat-empty", visibleMessages.length === 0);
  if (welcome) welcome.remove();
  container.replaceChildren();
  if (!visibleMessages.length) { if (welcome) container.append(welcome); else container.append(state.welcome); }
  else for (const block of messageBlocks(visibleMessages)) {
    if (block.kind === "tools") { const run = element("div", undefined, "tool-run"); block.calls.forEach(call => run.append(renderToolCall(call))); container.append(run); continue; }
    const article = element("article", undefined, "message " + (block.kind === "user" ? "user" : "assistant"));
    article.setAttribute("aria-label", block.kind === "user" ? "Ваше сообщение" : "Ответ ассистента");
    if (block.attachments?.length) {
      article.classList.add("has-attachments");
      const files = element("div", undefined, "message-attachments");
      block.attachments.forEach(file => files.append(attachmentCard(file, null, true))); article.append(files);
    }
    if (block.kind === "assistant") article.append(renderMarkdown(block.content));
    else if (block.content) article.append(block.attachments?.length
      ? element("div", block.content, "user-message-text") : document.createTextNode(block.content));
    container.append(article);
  }
  container.scrollTop = container.scrollHeight;
}
state.welcome = $("welcome");
async function loadMessages(id) {
  const messages = await api(`/conversations/${id}/messages`);
  if (state.conversation !== id) return;
  const conversation = state.conversations.find(chat => chat.id === id);
  const latest = messages.reduce((time, message) => Math.max(time, activityTime(message.created_at)), 0);
  if (conversation && latest > activityTime(conversation.last_message_at || conversation.created_at)) {
    conversation.last_message_at = new Date(latest).toISOString();
    if (!document.querySelector(".conversation-row.editing, .conversation-menu:popover-open")) renderConversations();
    renderSearchResults();
  }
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
  const container = $("task-status"); container.replaceChildren();
  const task = state.tasks.findLast(t => ["queued", "running"].includes(t.status)) || state.tasks[state.tasks.length - 1];
  container.hidden = !task || task.status === "completed";
  if (container.hidden) return;
  container.append(element("span", (statuses[task.status] || task.status) + (task.execution_available === false && task.status === "queued" ? " · ожидает подключения сервиса агента" : "")));
  if (["queued", "running"].includes(task.status)) { const button = element("button", "Отменить"); button.onclick = handle(async () => { await api(`/tasks/${task.task_id}/cancel`, { method: "POST" }); await loadMessages(state.conversation); }); container.append(button); }
  if (task.status === "failed") container.append(element("span", typeof task.error === "string" ? task.error : "Не удалось выполнить задачу"));
}
let sendingMessage = false;
function formatFileSize(size) {
  if (size < 1024) return `${size} Б`;
  return size < 1024 * 1024 ? `${(size / 1024).toFixed(1)} КБ` : `${(size / (1024 * 1024)).toFixed(1)} МБ`;
}
function attachmentCard(file, remove, sent = false) {
  const card = element("div", undefined, "attachment-card" + (file.uploading ? " uploading" : ""));
  const badge = element("span", undefined, "attachment-icon"); badge.append(icon("document"));
  const info = element("div", undefined, "attachment-info");
  const name = element("strong", file.name); name.title = file.name;
  const extension = file.name.includes(".") ? file.name.split(".").pop().toUpperCase().slice(0, 8) : "ФАЙЛ";
  info.append(name, element("small", sent ? "Документ" : file.uploading ? "Загружается…" : `${extension} · ${formatFileSize(file.size)}`));
  card.append(badge, info);
  if (remove) {
    const button = element("button", undefined, "attachment-remove icon-button");
    button.type = "button"; button.title = "Убрать из сообщения";
    button.setAttribute("aria-label", `Убрать файл «${file.name}» из сообщения`);
    button.append(icon("close")); button.onclick = remove; card.append(button);
  }
  return card;
}
function renderAttachments() {
  const container = $("composer-attachments"), files = draftAttachments();
  container.replaceChildren(); container.hidden = files.length === 0;
  for (const file of files) container.append(attachmentCard(file, () => {
    files.splice(files.indexOf(file), 1); renderAttachments();
  }));
  syncSendButton();
}
function syncSendButton() {
  const files = draftAttachments();
  $("send").disabled = sendingMessage || files.some(file => file.uploading) || (!$("message").value.trim() && !files.length);
  $("chat-upload").disabled = sendingMessage;
  $("send").setAttribute("aria-busy", String(sendingMessage));
}
$("message-form").onsubmit = async event => {
  event.preventDefault();
  const original = $("message").value;
  const text = original.trim();
  const attachments = [...draftAttachments()];
  if ((!text && !attachments.length) || attachments.some(file => file.uploading) || sendingMessage) { syncSendButton(); return; }
  sendingMessage = true; syncSendButton();
  try {
    if (!state.conversation) await newConversation(text.slice(0, 60) || attachments[0].name.slice(0, 60));
    const id = state.conversation;
    await api(`/conversations/${id}/messages`, { method: "POST", body: { message: text, file_ids: attachments.map(file => file.id) } });
    attachmentDrafts.set(id, draftAttachments(id).filter(file => !attachments.includes(file)));
    if (state.conversation === id) {
      renderAttachments();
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
let uploadDestination = null;
$("upload").onclick = () => { uploadDestination = null; $("file-input").click(); };
$("chat-upload").onclick = () => { uploadDestination = attachmentKey(); $("file-input").click(); };
$("file-input").onchange = handle(async () => {
  const selected = [...$("file-input").files], destination = uploadDestination;
  const files = destination === null ? null : draftAttachments(destination);
  try {
    for (const file of selected) {
      if (files?.length >= 8) { toast("К сообщению можно прикрепить до 8 файлов"); break; }
      if (file.size > 10 * 1024 * 1024) { toast(`Файл «${file.name}» больше 10 МБ`); continue; }
      const entry = { name: file.name, size: file.size, uploading: true };
      if (files) { files.push(entry); if (attachmentKey() === destination) renderAttachments(); }
      try {
        const form = new FormData(); form.append("file", file);
        const uploaded = await api("/files", { method: "POST", body: form });
        Object.assign(entry, uploaded, { uploading: false });
        const duplicate = files?.find(other => other !== entry && other.id === uploaded.id);
        if (duplicate) files.splice(files.indexOf(duplicate), 1);
        if (!files) toast(`Файл «${file.name}» загружен`);
      } catch (error) {
        if (files?.includes(entry)) files.splice(files.indexOf(entry), 1);
        toast(error.message);
      } finally { if (files && attachmentKey() === destination) renderAttachments(); }
    }
    if (state.view === "files") await loadFiles();
  }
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
  const github = integrations.github;
  $("github-status").textContent = github.connected ? "GitHub подключён: " + github.login : github.configured ? "GitHub не подключён" : "Администратор ещё не настроил хранение токенов";
  $("github-form").hidden = github.connected || !github.configured; $("github-hint").hidden = github.connected || !github.configured;
  $("github-disconnect").hidden = !github.connected;
  $("external-load").disabled = !integrations.external_calendar.configured;
  if (!integrations.external_calendar.configured) empty($("external-events"), "Источник расписания ещё не настроен.");
}
$("google-connect").onclick = handle(async () => { const result = await api("/integrations/google/connect", { method: "POST" }); const target = new URL(result.url); if (target.origin !== "https://accounts.google.com") throw new Error("Некорректный адрес подключения"); location.assign(target.href); });
$("github-form").onsubmit = handle(async (event) => { event.preventDefault(); const input = $("github-token"); try { await api("/integrations/github", { method: "POST", body: { token: input.value.trim() } }); toast("GitHub подключён"); } finally { input.value = ""; } await loadSettings(); });
$("github-disconnect").onclick = handle(async () => { await api("/integrations/github", { method: "DELETE" }); toast("GitHub отключён. Токен можно отозвать и на стороне GitHub"); await loadSettings(); });
$("google-disconnect").onclick = handle(async () => { await api("/integrations/google", { method: "DELETE" }); toast("Календарь отключён"); await loadSettings(); });
$("external-load").onclick = handle(async () => { const data = await api("/external-calendar/events"); const container = $("external-events"); container.replaceChildren(); if (!data.events.length) empty(container, "Событий нет."); for (const event of data.events) container.append(record(event.title, [event.starts_at, event.location].filter(Boolean).join(" · "))); });
setInterval(async () => {
  if (!state.user || document.hidden || state.polling) return;
  state.polling = true;
  try { if (state.view === "chat" && state.conversation) await loadMessages(state.conversation); if (state.view === "reminders") await loadReminders(); await refreshConversations(); }
  catch (error) { /* Network errors are surfaced by user actions; polling resumes automatically. */ }
  finally { state.polling = false; }
}, 5000);
(async () => { try { await start(await api("/me")); } catch (error) { if (state.user) toast(error.message); else showAuth(); } })();
