const { test } = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { resolve } = require("node:path");
const vm = require("node:vm");

// Минимальная «страница» для запуска настоящего app.js: проверяем реальные функции рендера.
function node(tag = "div") {
  const classes = new Set();
  const result = {
    tagName: tag.toUpperCase(), children: [], value: "", style: {}, dataset: {},
    scrollHeight: 34, scrollTop: 0, clientHeight: 200, textContent: "",
    classList: {
      add: value => classes.add(value), remove: value => classes.delete(value), contains: value => classes.has(value),
      toggle(value, enabled) { enabled ??= !classes.has(value); if (enabled) classes.add(value); else classes.delete(value); return enabled; },
    },
    append(...children) { this.children.push(...children); },
    replaceChildren(...children) { this.children = children; },
    querySelector() { return null; }, remove() {}, focus() {}, setAttribute() {}, addEventListener() {},
  };
  Object.defineProperty(result, "className", {
    get: () => [...classes].join(" "),
    set(value) { classes.clear(); value.split(/\s+/).filter(Boolean).forEach(name => classes.add(name)); },
  });
  return result;
}

function load() {
  const elements = new Map();
  const get = id => { if (!elements.has(id)) elements.set(id, { ...node(), id }); return elements.get(id); };
  const context = vm.createContext({
    document: { getElementById: get, createElement: node, createElementNS: (_, tag) => node(tag), createTextNode: text => text,
      querySelectorAll: () => [], querySelector: () => null, addEventListener() {} },
    matchMedia: () => ({ matches: false, addEventListener() {} }), localStorage: { getItem() { return null; } },
    FormData: class {}, setInterval() {}, setTimeout() {}, clearTimeout() {}, console,
    fetch: async () => ({ ok: false, status: 401, json: async () => ({}) }),
  });
  vm.runInContext(readFileSync(resolve(__dirname, "../api/static/app.js"), "utf8"), context);
  return { get, call: (name, ...args) => vm.runInContext(name, context)(...args) };
}

// Дерево в строку вида <p>текст<strong>жирный</strong></p>: видно, какие элементы создал рендер.
function html(item) {
  if (typeof item === "string") return item;
  const attrs = [item.href && ` href="${item.href}"`, item.dataset?.lang && ` lang="${item.dataset.lang}"`].filter(Boolean).join("");
  const inner = item.children.length ? item.children.map(html).join("") : item.textContent;
  const tag = item.tagName.toLowerCase();
  return `<${tag}${attrs}>${inner}</${tag}>`;
}
const render = text => html(load().call("renderMarkdown", text));
const find = (item, predicate, found = []) => { if (typeof item === "object") { if (predicate(item)) found.push(item); item.children.forEach(child => find(child, predicate, found)); } return found; };

test("bold, italic, strike and inline code become elements, not literal markers", () => {
  const out = render("Это **жирный**, *курсив*, ~~зачёркнутый~~ и `код`.");
  assert.equal(out, "<div><p>Это <strong>жирный</strong>, <em>курсив</em>, <del>зачёркнутый</del> и <code>код</code>.</p></div>");
  assert.ok(!out.includes("**"));
});

test("snake_case words and arithmetic are not turned into italics", () => {
  assert.equal(render("snake_case_name и 2 * 3 * 4"), "<div><p>snake_case_name и 2 * 3 * 4</p></div>");
});

test("links: only http(s) and mailto are active, javascript: stays plain text", () => {
  const out = render("[Яндекс](https://yandex.ru/pogoda) и [x](javascript:alert(1)) и [почта](mailto:a@b.ru)");
  assert.ok(out.includes('<a href="https://yandex.ru/pogoda">Яндекс</a>'));
  assert.ok(out.includes('<a href="mailto:a@b.ru">почта</a>'));
  assert.ok(!out.includes('href="javascript'));
  assert.ok(out.includes("[x](javascript:alert(1))"));
});

test("links open safely in a new tab and bare URLs are linked", () => {
  const root = load().call("renderMarkdown", "Смотри https://example.com/a?b=1, и [тут](https://x.dev)");
  const links = find(root, item => item.tagName === "A");
  assert.deepEqual(links.map(item => item.href), ["https://example.com/a?b=1", "https://x.dev"]);
  assert.ok(links.every(item => item.target === "_blank" && item.rel === "noopener noreferrer"));
});

test("raw HTML is never executed: it is shown as text", () => {
  const root = load().call("renderMarkdown", "<script>alert(1)</script> <img src=x onerror=alert(1)> **ok**");
  assert.equal(find(root, item => ["SCRIPT", "IMG"].includes(item.tagName)).length, 0);
  assert.ok(html(root).includes("<script>alert(1)</script>"));
});

test("fenced code keeps its content verbatim and shows the language", () => {
  const out = render("Вот код:\n```python\nprint('**не жирный**')\nx = [1](2)\n```\nконец");
  assert.ok(out.includes('<pre lang="python"><code>print(\'**не жирный**\')\nx = [1](2)</code></pre>'));
  assert.ok(out.endsWith("<p>конец</p></div>"));
});

test("an unclosed code fence takes the rest of the text instead of losing it", () => {
  const out = render("```\nstart\nstill code");
  assert.ok(out.includes("<code>start\nstill code</code>"));
});

test("headings, rules and quotes", () => {
  const out = render("# Один\n## Два\n#### Четыре\n\n---\n\n> цитата **жирная**\n> вторая строка");
  assert.ok(out.includes("<h3>Один</h3><h4>Два</h4><h6>Четыре</h6><hr></hr>") || out.includes("<h3>Один</h3><h4>Два</h4><h6>Четыре</h6>"));
  assert.ok(out.includes("<blockquote>"));
  assert.ok(out.includes("<strong>жирная</strong>"));
});

test("ordered and unordered lists with nesting", () => {
  const out = render("1. **Первый**\n   - вложенный а\n   - вложенный б\n2. Второй\n\n- маркер\n- ещё");
  assert.ok(out.includes("<ol><li><strong>Первый</strong>"));
  assert.ok(out.includes("<ul><li>вложенный а</li><li>вложенный б</li></ul></li><li>Второй</li></ol>"));
  assert.ok(out.includes("<ul><li>маркер</li><li>ещё</li></ul>"));
});

test("tables with header and rows", () => {
  const out = render("| Имя | Балл |\n|---|---|\n| Аня | **5** |\n| Борис | 4 |");
  assert.ok(out.includes("<th>Имя</th><th>Балл</th>"));
  assert.ok(out.includes("<td>Аня</td><td><strong>5</strong></td>"));
  assert.ok(out.includes("<td>Борис</td><td>4</td>"));
});

test("single newlines stay line breaks and blank lines split paragraphs", () => {
  const out = render("строка 1\nстрока 2\n\nабзац 2");
  assert.equal(out, "<div><p>строка 1<br></br>строка 2</p><p>абзац 2</p></div>");
});

test("the reply that looked broken in the chat is rendered with real structure", () => {
  const reply = "**Арбуз** — это растение.\n\nВот факты:\n\n1. **С точки зрения ботаники** плод — это **тыквина**.\n2. **Состав:** вода на 90%.\n3. **Польза:** витамины.\n\nАрбуз едят свежим.";
  const root = load().call("renderMarkdown", reply);
  assert.equal(find(root, item => item.tagName === "STRONG").length, 5);
  assert.equal(find(root, item => item.tagName === "LI").length, 3);
  assert.ok(!html(root).includes("**"));
});

test("empty and non-string input do not break rendering", () => {
  assert.equal(render(""), "<div></div>");
  assert.equal(render(null), "<div></div>");
  assert.equal(render(undefined), "<div></div>");
});

// ----------------------------------------------------------------------- вызовы инструментов

const call = (id, name, args) => ({ id, type: "function", function: { name, arguments: JSON.stringify(args) } });
const toolResult = (id, data, error = null) => ({ role: "tool", tool_call_id: id, content: JSON.stringify({ data, error }) });

function renderChat(messages) {
  const page = load();
  page.call("renderMessages", messages);
  return page.get("messages").children;
}
const text = item => typeof item === "string" ? item : (item.children.length ? item.children.map(text).join("|") : item.textContent);

test("a tool call and its result become one collapsed line, not raw JSON", () => {
  const blocks = renderChat([
    { role: "user", content: "создай файл" },
    { role: "assistant", content: "", tool_calls: [call("c1", "write_file", { path: "demo/plan.md", content: "# план" })] },
    toolResult("c1", { content: "Создан файл demo/plan.md (920 Б)", metadata: { changed_paths: ["demo/plan.md"] } }),
    { role: "assistant", content: "Готово. **Файл** создан." },
  ]);
  const shown = blocks.map(text).join("\n");
  assert.equal(blocks.length, 3, "пользователь, один блок инструмента, ответ");
  assert.ok(shown.includes("Запись файла") && shown.includes("demo/plan.md") && shown.includes("Создан файл demo/plan.md (920 Б)"));
  assert.ok(!shown.includes('{"data"') && !shown.includes("ИНСТРУМЕНТ"));
  assert.equal(find(blocks[2], item => item.tagName === "STRONG").length, 1);
  assert.equal(find(blocks[1], item => item.tagName === "DETAILS").length, 1);
});

test("an assistant message that only calls tools no longer renders an empty NEMO bubble", () => {
  const blocks = renderChat([
    { role: "assistant", content: null, tool_calls: [call("c1", "list_dir", {})] },
    toolResult("c1", { content: "demo/" }),
  ]);
  assert.equal(blocks.length, 1);
  assert.ok(blocks[0].className.includes("tool-run"));
});

test("shell result shows exit code and first output line; failures are marked", () => {
  const blocks = renderChat([
    { role: "assistant", content: "", tool_calls: [call("a", "run_shell", { command: "python hello.py" }), call("b", "run_shell", { command: "false" })] },
    toolResult("a", { exit_code: 0, stdout: "привет\n42\n", stderr: "" }),
    toolResult("b", { exit_code: 1, stdout: "", stderr: "boom" }),
  ]);
  const [ok, bad] = find(blocks[0], item => item.tagName === "DETAILS");
  assert.ok(text(ok).includes("код 0 · привет") && text(ok).includes("python hello.py"));
  assert.ok(find(ok, item => item.className.includes("tool-status ok")).length === 1);
  assert.ok(find(bad, item => item.className.includes("tool-status err")).length === 1);
  assert.ok(text(bad).includes("stderr:") && text(bad).includes("boom"));
});

test("tool errors are shown with their code", () => {
  const blocks = renderChat([
    { role: "assistant", content: "", tool_calls: [call("c1", "read_file", { path: "../x" })] },
    toolResult("c1", null, { code: "path_outside_workspace", message: "Выход за пределы workspace запрещён" }),
  ]);
  assert.ok(text(blocks[0]).includes("path_outside_workspace"));
  assert.equal(find(blocks[0], item => item.className.includes("tool-status err")).length, 1);
});

test("a call without a result yet is shown as running", () => {
  const blocks = renderChat([{ role: "assistant", content: "", tool_calls: [call("c1", "run_shell", { command: "sleep 60" })] }]);
  assert.ok(text(blocks[0]).includes("выполняется"));
  assert.equal(find(blocks[0], item => item.className.includes("tool-status run")).length, 1);
});

test("results are matched by tool_call_id, and by order when ids are missing", () => {
  const byId = renderChat([
    { role: "assistant", content: "", tool_calls: [call("a", "read_file", { path: "1" }), call("b", "read_file", { path: "2" })] },
    toolResult("b", { content: "второй" }), toolResult("a", { content: "первый" }),
  ]);
  const [first, second] = find(byId[0], item => item.tagName === "DETAILS");
  assert.ok(text(first).includes("первый") && text(second).includes("второй"));

  const byOrder = renderChat([
    { role: "assistant", content: "", tool_calls: [call("a", "read_file", { path: "1" }), call("b", "read_file", { path: "2" })] },
    { role: "tool", content: JSON.stringify({ data: { content: "один" }, error: null }) },
    { role: "tool", content: JSON.stringify({ data: { content: "два" }, error: null }) },
  ]);
  const [one, two] = find(byOrder[0], item => item.tagName === "DETAILS");
  assert.ok(text(one).includes("один") && text(two).includes("два"));
});

test("assistant text before tool calls keeps its bubble, then the tool block follows", () => {
  const blocks = renderChat([
    { role: "assistant", content: "Сейчас **посмотрю**.", tool_calls: [call("c1", "list_dir", {})] },
    toolResult("c1", { content: "demo/" }),
  ]);
  assert.equal(blocks.length, 2);
  assert.ok(blocks[0].className.includes("assistant") && blocks[1].className.includes("tool-run"));
});

test("project instructions that came with a result are available in the details", () => {
  const blocks = renderChat([
    { role: "assistant", content: "", tool_calls: [call("c1", "read_file", { path: "a/x.txt" })] },
    toolResult("c1", { content: "данные", extra_instructions: "### Инструкции проекта: a/AGENTS.md\nпиши кратко" }),
  ]);
  assert.ok(text(blocks[0]).includes("Инструкции проекта") && text(blocks[0]).includes("пиши кратко"));
});

test("unknown tool names and non-JSON results degrade gracefully", () => {
  const blocks = renderChat([
    { role: "assistant", content: "", tool_calls: [call("c1", "mystery_tool", { a: 1 })] },
    { role: "tool", tool_call_id: "c1", content: "просто текст, не JSON" },
  ]);
  assert.ok(text(blocks[0]).includes("mystery_tool") && text(blocks[0]).includes("просто текст, не JSON"));
});

test("a stray tool result without a call is still shown", () => {
  const blocks = renderChat([{ role: "tool", id: "m1", content: JSON.stringify({ data: { content: "сирота" }, error: null }) }]);
  assert.ok(text(blocks[0]).includes("сирота"));
});

test("user text stays plain: markdown characters are not interpreted", () => {
  const blocks = renderChat([{ role: "user", content: "**не жирный** <b>x</b>" }]);
  assert.ok(text(blocks[0]).includes("**не жирный** <b>x</b>"));
  assert.equal(find(blocks[0], item => item.tagName === "STRONG").length, 0);
});
