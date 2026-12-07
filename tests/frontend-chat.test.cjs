const { test } = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { resolve } = require("node:path");
const vm = require("node:vm");

// Lightweight browser surface for testing the actual app handlers without a live account.
function node(tag = "div") {
  const classes = new Set();
  const result = {
    tagName: tag.toUpperCase(),
    children: [],
    value: "", style: {}, dataset: {}, scrollHeight: 34, scrollTop: 0, clientHeight: 200,
    classList: {
      add: value => classes.add(value), remove: value => classes.delete(value),
      contains: value => classes.has(value),
      toggle(value, enabled) { enabled ??= !classes.has(value); if (enabled) classes.add(value); else classes.delete(value); return enabled; },
    },
    append(...children) { this.children.push(...children); },
    replaceChildren(...children) { this.children = children; },
    querySelector(selector) { return descendants(this).find(child => child.classList?.contains(selector.slice(1))) || null; },
    remove() {}, focus() {}, click() {},
    showModal() { this.open = true; }, close() { this.open = false; },
    setAttribute() {}, addEventListener() {},
  };
  Object.defineProperty(result, "className", {
    get: () => [...classes].join(" "),
    set(value) { classes.clear(); value.split(/\s+/).filter(Boolean).forEach(name => classes.add(name)); },
  });
  return result;
}

function descendants(root) { return (root.children || []).flatMap(child => typeof child === "object" ? [child, ...descendants(child)] : []); }

async function app() {
  const elements = new Map();
  const get = id => { if (!elements.has(id)) elements.set(id, { ...node(), id }); return elements.get(id); };
  const nav = ["files", "reminders", "settings"].map(name => { const button = node(); button.dataset.view = name; return button; });
  const requests = [];
  let created = 0;
  const savedConversations = new Map();
  const uploadedFiles = new Map();
  let history = [];
  const context = vm.createContext({
    document: { getElementById: get, createElement: node, createElementNS: (_, tag) => node(tag),
      createTextNode: text => text,
      querySelectorAll: selector => selector === "[data-view]" ? nav
        : selector === ".conversation-row" ? descendants(get("conversations")).filter(child => child.classList?.contains("conversation-row"))
        : selector === ".view" ? ["chat", "files", "reminders", "settings"].map(name => get("view-" + name)) : [],
      querySelector: () => null, addEventListener() {} },
    matchMedia: () => ({ matches: false, addEventListener() {} }),
    localStorage: { getItem() { return null; } },
    FormData: class { constructor() { this.items = new Map(); } append(key, value) { this.items.set(key, value); } }, setInterval() {}, setTimeout() {}, clearTimeout() {}, console,
    fetch: async (url, options) => {
      const method = options.method;
      requests.push({ url, method });
      if (url === "/api/v1/me") return { ok: false, status: 401, json: async () => ({}) };
      let data;
      if (url === "/api/v1/conversations" && method === "POST") {
        data = { id: "chat-" + ++created, title: JSON.parse(options.body).title, created_at: 1700000000, pinned: false };
        savedConversations.set(data.id, { ...data });
        history = [];
      } else if (method === "PATCH" && url.endsWith("/pin")) {
        const id = url.split("/").at(-2);
        const pinned = JSON.parse(options.body).pinned;
        data = { ...savedConversations.get(id), pinned, pinned_at: pinned ? 1700000001 : null };
        savedConversations.set(id, { ...data });
      } else if (method === "POST" && url.endsWith("/messages")) {
        const payload = JSON.parse(options.body);
        history = [{ role: "user", content: payload.message, attachments: (payload.file_ids || []).map(id => uploadedFiles.get(id)) }];
        data = { task_id: "task-1", status: "queued" };
      } else if (method === "POST" && url === "/api/v1/files") {
        const file = options.body.items.get("file");
        data = { id: "file-" + (uploadedFiles.size + 1), name: file.name, size: file.size };
        uploadedFiles.set(data.id, data);
      } else if (method === "GET" && url.endsWith("/messages")) data = history;
      else if (["/api/v1/files", "/api/v1/reminders", "/api/v1/notifications"].includes(url)) data = [];
      else if (url === "/api/v1/integrations") data = { google: { configured: false, connected: false }, external_calendar: { configured: false } };
      else throw new Error("Unexpected request: " + method + " " + url);
      return { ok: true, status: 200, json: async () => data };
    },
  });
  vm.runInContext(readFileSync(resolve(__dirname, "../api/static/app.js"), "utf8"), context);
  await new Promise(resolve => setImmediate(resolve)); // Initial signed-out bootstrap.
  const state = vm.runInContext("state", context);
  state.user = { timezone: "Europe/Moscow" };
  requests.length = 0;
  const clickNew = () => get("new-chat").onclick({ preventDefault() {}, currentTarget: { tagName: "BUTTON" } });
  const clickNav = name => nav.find(button => button.dataset.view === name).onclick({ preventDefault() {}, currentTarget: { tagName: "BUTTON" } });
  const rows = () => descendants(get("conversations")).filter(child => child.classList?.contains("conversation-row"));
  const call = (name, ...args) => { context.testArgs = args; return vm.runInContext(`${name}(...testArgs)`, context); };
  return { get, state, requests, clickNew, clickNav, nav, rows, call };
}

test("completed requests hide their status while running requests and failures remain visible", async () => {
  const ui = await app();
  ui.state.tasks = [{ status: "completed" }];
  ui.call("renderTasks");
  assert.equal(ui.get("task-status").hidden, true);
  assert.equal(ui.get("task-status").children.length, 0);
  ui.state.tasks = [{ status: "running" }];
  ui.call("renderTasks");
  assert.equal(ui.get("task-status").hidden, false);
  assert.ok(ui.get("task-status").children.some(child => child.textContent === "Отменить"));
  ui.state.tasks = [{ status: "failed", error: "Нет связи" }];
  ui.call("renderTasks");
  assert.equal(ui.get("task-status").hidden, false);
  assert.ok(ui.get("task-status").children.some(child => child.textContent === "Нет связи"));
});

test("an uploaded file appears in the composer and stays in history after a file-only send", async () => {
  const ui = await app();
  ui.get("chat-upload").onclick();
  ui.get("file-input").files = [{ name: "plain.txt", size: 67 }];
  await ui.get("file-input").onchange({ preventDefault() {} });
  assert.equal(ui.get("composer-attachments").hidden, false);
  assert.equal(ui.get("send").disabled, false);
  assert.ok(descendants(ui.get("composer-attachments")).some(el => el.textContent === "plain.txt"));
  await ui.get("message-form").onsubmit({ preventDefault() {} });
  assert.equal(ui.get("composer-attachments").hidden, true);
  assert.equal(ui.get("send").disabled, true);
  assert.ok(descendants(ui.get("messages")).some(el => el.classList?.contains("message-attachments")));
  assert.ok(descendants(ui.get("messages")).some(el => el.textContent === "plain.txt"));
});

test("removing an attachment clears the draft without deleting the uploaded workspace file", async () => {
  const ui = await app();
  ui.get("chat-upload").onclick();
  ui.get("file-input").files = [{ name: "notes.txt", size: 10 }];
  await ui.get("file-input").onchange({ preventDefault() {} });
  const remove = descendants(ui.get("composer-attachments")).find(el => el.classList?.contains("attachment-remove"));
  remove.onclick();
  assert.equal(ui.get("composer-attachments").hidden, true);
  assert.equal(ui.get("send").disabled, true);
  assert.equal(ui.requests.filter(r => r.method === "DELETE").length, 0);
});

test("chats follow last message time within pinned and recent groups", async () => {
  const ui = await app();
  ui.state.conversations = [
    { id: "old-active", title: "Старый, но активный", created_at: 1700000000, last_message_at: "2026-12-07T12:00:00Z" },
    { id: "new-idle", title: "Новый без сообщений", created_at: 1700001000 },
    { id: "pin-active", title: "Активный закреплённый", pinned: true, pinned_at: 1, last_message_at: "2026-12-07T10:00:00Z" },
    { id: "pin-idle", title: "Ранее закреплённый", pinned: true, pinned_at: 2, last_message_at: 1700002000 },
  ];
  ui.call("renderConversations");
  assert.deepEqual(ui.rows().map(row => row.dataset.conversationId), ["pin-active", "pin-idle", "old-active", "new-idle"]);
});

test("repeated New chat opens a draft without creating records or erasing its text", async () => {
  const ui = await app();
  ui.state.conversation = "existing-chat";
  ui.state.tasks = [{ status: "queued" }];
  await ui.clickNew();
  ui.get("message").value = "Ещё не отправленный текст";
  await ui.clickNew();
  await ui.clickNew();
  assert.equal(ui.state.conversation, null);
  assert.equal(ui.get("page-title").textContent, "Новый чат");
  assert.equal(ui.state.tasks.length, 0);
  assert.equal(ui.get("message").value, "Ещё не отправленный текст");
  assert.equal(ui.requests.length, 0);
  assert.equal(ui.get("view-chat").classList.contains("chat-empty"), true);
});

test("the first message creates one chat; later New chat clicks create no empty chats", async () => {
  const ui = await app();
  await ui.clickNew();
  ui.get("message").value = "Первое сообщение";
  await ui.get("message-form").onsubmit({ preventDefault() {}, submitter: ui.get("send") });
  assert.equal(ui.requests.filter(r => r.method === "POST" && r.url === "/api/v1/conversations").length, 1);
  assert.equal(ui.requests.filter(r => r.method === "POST" && r.url.endsWith("/messages")).length, 1);
  assert.equal(ui.state.conversations.length, 1);
  assert.equal(ui.state.conversation, "chat-1");
  assert.equal(ui.get("page-title").textContent, "Первое сообщение");
  await ui.clickNew();
  await ui.clickNew();
  assert.equal(ui.requests.filter(r => r.method === "POST" && r.url === "/api/v1/conversations").length, 1);
  assert.equal(ui.state.conversation, null);
  assert.equal(ui.get("page-title").textContent, "Новый чат");
  assert.equal(ui.state.conversations.length, 1);
});

test("selecting a section clears chat highlighting; opening a chat clears section highlighting", async () => {
  const ui = await app();
  ui.get("message").value = "Мой чат";
  await ui.get("message-form").onsubmit({ preventDefault() {}, submitter: ui.get("send") });
  assert.equal(ui.rows().filter(row => row.classList.contains("selected")).length, 1);
  assert.equal(ui.nav.filter(button => button.classList.contains("active")).length, 0);
  for (const name of ["files", "reminders", "settings"]) {
    await ui.clickNav(name);
    assert.deepEqual(ui.nav.filter(button => button.classList.contains("active")).map(button => button.dataset.view), [name]);
    assert.equal(ui.rows().filter(row => row.classList.contains("selected")).length, 0);
    assert.equal(ui.state.conversation, "chat-1");
  }
  await ui.rows()[0].querySelector(".conversation-open").onclick({ preventDefault() {}, currentTarget: { tagName: "BUTTON" } });
  assert.equal(ui.rows().filter(row => row.classList.contains("selected")).length, 1);
  assert.equal(ui.nav.filter(button => button.classList.contains("active")).length, 0);
});

test("pin button groups chats above recent chats, and modal search opens a matching chat", async () => {
  const ui = await app();
  ui.get("message").value = "Первое сообщение";
  await ui.get("message-form").onsubmit({ preventDefault() {}, submitter: ui.get("send") });
  await ui.clickNew();
  ui.get("message").value = "Другая тема";
  await ui.get("message-form").onsubmit({ preventDefault() {}, submitter: ui.get("send") });
  const pin = ui.rows().find(row => row.dataset.conversationId === "chat-1").querySelector(".conversation-pin");
  await pin.onclick({ preventDefault() {}, currentTarget: pin });
  assert.deepEqual(ui.rows().map(row => row.dataset.conversationId), ["chat-1", "chat-2"]);
  assert.deepEqual(ui.get("conversations").children.filter(child => child.tagName === "H3").map(child => child.textContent), ["Закреплённые", "Недавние"]);
  assert.equal(ui.rows()[0].querySelector(".conversation-pin").classList.contains("pinned"), true);

  ui.get("chat-search").onclick();
  assert.equal(ui.get("chat-search-dialog").open, true);
  ui.get("conversation-search").value = "ПЕРВОЕ";
  ui.get("conversation-search").oninput();
  const results = ui.get("chat-search-results").children.filter(child => child.classList.contains("search-result"));
  assert.equal(results.length, 1);
  assert.equal(ui.rows().length, 2); // Searching does not hide chats in the sidebar.
  await results[0].onclick({ preventDefault() {}, currentTarget: results[0] });
  assert.equal(ui.get("chat-search-dialog").open, false);
  assert.equal(ui.state.conversation, "chat-1");
  assert.equal(ui.get("page-title").textContent, "Первое сообщение");

  const unpin = ui.rows()[0].querySelector(".conversation-pin");
  await unpin.onclick({ preventDefault() {}, currentTarget: unpin });
  assert.deepEqual(ui.rows().map(row => row.dataset.conversationId), ["chat-2", "chat-1"]);
  assert.deepEqual(ui.get("conversations").children.filter(child => child.tagName === "H3").map(child => child.textContent), ["Недавние"]);
});

test("send stays disabled for whitespace and during submission, preserving the next typed message", async () => {
  const ui = await app();
  const submit = () => ui.get("message-form").onsubmit({ preventDefault() {}, submitter: ui.get("send") });
  assert.equal(ui.get("send").disabled, true);
  ui.get("message").value = "  \n ";
  ui.get("message").oninput();
  assert.equal(ui.get("send").disabled, true);
  await submit();
  assert.equal(ui.requests.length, 0);

  ui.get("message").value = "Первое";
  ui.get("message").oninput();
  assert.equal(ui.get("send").disabled, false);
  const pending = submit();
  assert.equal(ui.get("send").disabled, true);
  ui.get("message").value = "Следующее";
  ui.get("message").oninput();
  assert.equal(ui.get("send").disabled, true);
  await submit(); // Duplicate submission while the first request is in flight.
  await pending;
  assert.equal(ui.get("message").value, "Следующее");
  assert.equal(ui.get("send").disabled, false);
  assert.equal(ui.requests.filter(r => r.method === "POST" && r.url.endsWith("/messages")).length, 1);
  await submit();
  assert.equal(ui.get("message").value, "");
  assert.equal(ui.get("send").disabled, true);
});

test("Clear resets the search text without closing the search dialog", async () => {
  const ui = await app();
  ui.get("chat-search").onclick();
  assert.equal(ui.get("chat-search-clear").hidden, true);
  ui.get("conversation-search").value = "название";
  ui.get("conversation-search").oninput();
  assert.equal(ui.get("chat-search-clear").hidden, false);
  ui.get("chat-search-clear").onclick();
  assert.equal(ui.get("conversation-search").value, "");
  assert.equal(ui.get("chat-search-clear").hidden, true);
  assert.equal(ui.get("chat-search-dialog").open, true);
});
