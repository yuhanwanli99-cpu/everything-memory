// Offline UI checks: node --test tests/test_qq_ui.cjs
const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const {join} = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const web = file => readFileSync(join(__dirname, "..", "web", file), "utf8");
const script = new vm.Script(web("app.js"));
const flush = () => new Promise(resolve => setImmediate(resolve));
const sample = "绑定 DEMO1-TEST2";

// Only the DOM operations used by this view. No browser profile, storage or network.
class Element {
  children = [];
  dataset = {};
  style = {};
  listeners = {};
  selectors = new Map();
  value = "";
  scrollTop = 0;
  scrollHeight = 100;
  clientHeight = 100;
  classList = {toggle() {}, add() {}, remove() {}};
  constructor(tag) { this.tag = tag; }
  set textContent(value) { this.replaceChildren(String(value)); }
  get textContent() { return this.children.map(item => item.textContent ?? item).join(""); }
  append(...children) {
    for (const child of children) {
      if (child instanceof Element) child.parentElement = this;
      this.children.push(child);
    }
  }
  replaceChildren(...children) { this.children = []; this.append(...children); }
  find(test) {
    if (test(this)) return this;
    for (const child of this.children) {
      if (child instanceof Element) {
        const found = child.find(test);
        if (found) return found;
      }
    }
  }
  querySelector(selector) {
    if (!this.selectors.has(selector)) this.selectors.set(selector, new Element());
    return this.selectors.get(selector);
  }
  querySelectorAll() { return []; }
  setAttribute(key, value) { this[key] = value; }
  removeAttribute(key) { delete this[key]; }
  addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
  emit(type = "click", target = this) {
    for (const fn of this.listeners[type] || []) fn({target, preventDefault() {}});
  }
  showModal() { this.open = true; }
  close() { this.open = false; this.emit("close"); }
  focus() {}
  scrollIntoView() {}
}

async function setup(state = "pairing", hash = "#qq", {demo = false, detail = "", mode = "chat", status = {}} = {}) {
  const nodes = Array.from(web("index.html").matchAll(/\bid="([^"]+)"/g), ([, id]) => [id, new Element()]);
  const ids = Object.fromEntries(nodes);
  ids.remember.checked = true;
  const document = new Element();
  document.body = new Element();
  const prompts = Array.from(web("index.html").matchAll(/data-prompt="([^"]+)"/g), ([, prompt]) => {
    const btn = new Element("button");
    btn.dataset.prompt = prompt;
    return btn;
  });
  document.querySelectorAll = selector => selector === "#chat-prompts [data-prompt]" ? prompts : [];
  const body = ids["sheet-body"];
  const messages = ids["chat-messages"];
  document.getElementById = id => ids[id] || body.find(e => e.id === id) || messages.find(e => e.id === id);
  document.createElement = tag => new Element(tag);
  document.createElementNS = (_, tag) => new Element(tag);
  const location = {hash};
  const calls = [], clipboard = [], storage = [], turns = [];
  const qq = {state, mode, bot_name: "测试机器人", paired: state === "connected", detail,
    pair_session: "session-a", last_private_at: "", pair_hint: ""};
  const service = {offline: false, signals: []};
  const timeouts = new Map();
  let now = Date.UTC(2030, 0, 1);
  const fetch = async (path, {method, body, signal}) => {
    calls.push({path, method, body});
    if (signal) service.signals.push({path, signal});
    if (service.offline) throw new Error("offline");
    if (path === "/api/status" && service.stalled) {
      const waitForAbort = () => new Promise((_, reject) => {
        signal.addEventListener("abort", () => reject(signal.reason), {once: true});
      });
      return service.stalled === "body" ? {ok: true, json: waitForAbort} : waitForAbort();
    }
    const reply = value => ({ok: true, json: async () => structuredClone(value)});
    if (path === "/api/status") return reply({
      qq: state === "legacy" ? undefined : qq, demo, count: 1,
      chat: {model: "test", provider: "OpenCode Go", local: false, ready: true, summary_ready: true},
      ...status
    });
    if (path === "/api/qq/pairing") {
      await service.delay;
      return reply({command: sample, expires_at: new Date(now + 600000).toISOString()});
    }
    if (path === "/api/chat" && method === "POST") {
      const data = JSON.parse(body);
      return reply({id: 9, thread_id: "new-web-chat", user: data.message, assistant: "合成聊天回复",
        model: "test", created_at: new Date(now).toISOString(), summary_status: data.remember ? "pending" : "disabled"});
    }
    const chat = {channel: turns[0]?.channel || "qq", id: "demo-thread", title: "手机消息", turn_count: turns.length};
    if (path === "/api/chats") return reply({items: turns.length ? [chat] : []});
    if (path === "/api/chats/demo-thread") return reply({...chat, turns});
    if (path === "/api/memories/19") return reply({
      record: {id: 19, version: 1, actor: "agent", kind: "note", source: "对话摘要", text: "回顾",
        conversation: {channel: chat.channel, quote: "合成消息", thread_id: chat.id, turn_id: 1}}
    });
    throw new Error("Unexpected fetch");
  };
  const advance = async ms => {
    now += ms;
    for (const [fn, at] of [...timeouts]) {
      if (at <= now && timeouts.delete(fn)) fn();
    }
    await flush();
  };
  script.runInNewContext({
    document, window: new Element(), location, fetch, AbortController,
    history: {replaceState: (_, __, hash) => { location.hash = hash; }},
    Date: class extends Date { static now() { return now; } },
    setTimeout: (fn, ms) => { timeouts.set(fn, now + ms); return fn; },
    clearTimeout: fn => timeouts.delete(fn),
    navigator: {clipboard: {writeText: async text => clipboard.push(text)}},
    localStorage: {getItem: () => null, setItem: (key, text) => storage.push([key, text])},
    crypto: {randomUUID: () => "unexpected-message"}
  });
  await flush();
  const click = dataset => document.emit("click", {
    dataset, closest(selector) { return selector === "nav" ? null : this; }
  });
  const action = name => click({action: name});
  return {document, calls, ids, prompts, body, messages, node: document.getElementById, location, service, qq, turns, advance, action,
    config: name => click({config: name}), clipboard, storage, posts: () => calls.filter(call => call.method === "POST")};
}

test("four editable topics never send automatically or overwrite a personal draft", async () => {
  const ui = await setup("connected", "#chat");
  const input = ui.ids.message;
  assert.equal(ui.prompts.length, 4);
  for (const button of ui.prompts) {
    button.emit();
    assert.equal(input.value, button.dataset.prompt);
    assert.doesNotMatch(input.value, /^[／/]/);
  }
  input.value += " 补充一句";
  input.emit("input");
  ui.prompts[0].emit();
  assert.match(input.value, /补充一句$/);
  assert.deepEqual(ui.posts(), []);
});

test("plain text and slash-prefixed text use the selected model and summary preference", async () => {
  for (const [message, local, remember] of [
    ["我最近有哪些计划？", false, true], ["/计划", false, true],
    ["／回顾", false, false], ["/search 相机", true, true]
  ]) {
    const chat = {model: "test", provider: local ? "offline" : "OpenCode Go", local, ready: true, summary_ready: true};
    const ui = await setup("connected", "#chat", {status: {chat}});
    ui.ids.message.value = message;
    ui.ids.remember.checked = remember;
    ui.ids.message.emit("input");
    assert.equal(ui.ids["chat-send"].disabled, false);
    ui.ids["chat-composer"].emit("submit");
    await flush();
    assert.deepEqual(ui.posts().map(p => p.path), ["/api/chat"]);
    const data = JSON.parse(ui.posts()[0].body);
    assert.equal(data.use_go, !local);
    assert.equal(data.message, message);
    assert.equal(data.remember, remember);
    assert.match(ui.messages.textContent, /合成聊天回复/);
    assert.match(ui.messages.textContent, remember ? /已排队/ : /未开启提炼/);
  }
});

test("slash text cannot bypass an unavailable chat model", async () => {
  const chat = {model: "test", local: false, ready: false, summary_ready: true};
  const ui = await setup("connected", "#chat", {status: {chat}});
  ui.ids.message.value = "/计划";
  ui.ids.message.emit("input");
  assert.equal(ui.ids["chat-send"].disabled, true);
  ui.ids["chat-composer"].emit("submit");
  await flush();
  assert.deepEqual(ui.posts(), []);
  assert.equal(ui.ids.message.value, "/计划");
});

const deployment = {kind: "vps", mcp_transport: "ssh", mcp_alias: "everything-mcp"};

test("server mode identifies storage, QQ processing, model scope and summary location", async () => {
  const ui = await setup("connected", "#qq", {mode: "open", status: {deployment}});
  ui.qq.scope_detail = "按授权共享 <b>本机</b> 资料。";
  await ui.advance(2000);
  assert.match(ui.document.querySelector(".local strong").textContent, /服务器个人库/);
  assert.match(ui.ids.connection.textContent, /SSH.*已连接/);
  assert.match(ui.body.textContent, /QQ 私聊由服务器收发.*OpenCode Go.*服务器上提炼/);
  assert.match(ui.body.textContent, /断开 SSH 隧道不影响 QQ 收发/);
  assert.doesNotMatch(ui.body.textContent, /QQ\.cmd|配对|绑定/);
  assert.equal(ui.body.find(e => e.className === "qq-scope").textContent, ui.qq.scope_detail);
  assert.match(ui.ids["chat-privacy"].textContent, /聊天保存在服务器/);
  assert.match(ui.ids["summary-model"].title, /服务器摘要/);
  assert.match(ui.ids["remember-label"].title, /服务器聊天记录/);
  ui.ids.sheet.close();
  ui.ids.remember.checked = false;
  ui.ids.remember.emit("change");
  assert.match(ui.ids["chat-privacy"].textContent, /仍保存在服务器/);
  ui.ids["summary-model"].emit();
  assert.match(ui.body.textContent, /服务器处理你的新发言/);
  assert.doesNotMatch(ui.body.textContent, /本机|本地/);
  assert.deepEqual(ui.posts(), []);
});

test("SSH MCP displays and copies each supplied config verbatim, separates the internal test from Windows", async () => {
  const command = ["ssh.exe", "-T", "everything-mcp"];
  const status = {deployment,
    mcp: {mcpServers: {everything: {command: command[0], args: command.slice(1)}}},
    opencode: {mcp: {everything: {type: "local", command}}},
    opencode_v1: {mcp: {everything: {type: "local", command, enabled: true}}},
    codex: '[mcp_servers.everything]\ncommand = "ssh.exe"\nargs = ["-T", "everything-mcp"]\n'
  };
  const ui = await setup("connected", "#mcp", {mode: "open", status});
  assert.equal(ui.ids["mcp-ssh"].hidden, false);
  assert.match(ui.ids["mcp-ssh"].textContent, /ssh\.exe.*everything-mcp.*独立于网页隧道/);
  assert.match(ui.ids["probe-detail"].textContent, /服务器的临时库.*Windows.*SSH/);
  for (const key of ["mcp", "opencode", "opencode_v1", "codex"]) {
    ui.config(key);
    const expected = key === "codex" ? status.codex : JSON.stringify(status[key], null, 2);
    assert.equal(ui.ids["config-format"].textContent, key === "codex" ? "TOML" : "JSON");
    assert.equal(ui.ids["mcp-code"].textContent, expected);
    ui.action("copy-config");
    assert.equal(ui.clipboard.at(-1), expected);
  }
  assert.deepEqual(ui.posts(), []);
});

test("QQ gateway outage and a lost server tunnel give distinct instructions, reconnect preserves drafts", async () => {
  const ui = await setup("offline", "#qq", {mode: "open", status: {deployment}, detail: "在电脑上运行 QQ.cmd。"});
  assert.equal(ui.ids["qq-state"].textContent, "离线");
  assert.match(ui.body.textContent, /服务器上检查 QQ/);
  assert.doesNotMatch(ui.body.textContent, /QQ\.cmd|Personal\.cmd/);
  ui.ids.message.value = "本机草稿";
  ui.ids.message.emit("input");
  ui.service.offline = true;
  await ui.advance(12000);
  assert.match(ui.body.textContent, /Personal\.cmd.*SSH/);
  assert.equal(ui.ids["qq-state"].textContent, "状态未知");
  assert.doesNotMatch(ui.body.textContent, /离线/);
  assert.equal(ui.ids["startup-error"].hidden, false);
  assert.match(ui.ids["startup-error"].textContent, /Personal\.cmd/);
  ui.service.offline = false;
  ui.qq.state = "connected";
  ui.ids["startup-error"].find(e => e.tag === "button").emit();
  await flush();
  assert.equal(ui.ids["startup-error"].hidden, true);
  assert.match(ui.ids.connection.textContent, /已连接/);
  assert.equal(ui.ids.message.value, "本机草稿");
  assert.deepEqual(ui.posts(), []);
});

test("a stalled status request times out before or after headers and releases polling for recovery", async () => {
  for (const stage of ["headers", "body"]) {
    const ui = await setup("connected", "#qq", {mode: "open", status: {deployment}});
    ui.service.stalled = stage;
    await ui.advance(2000);
    const {signal} = ui.service.signals.at(-1);
    await ui.advance(9999);
    assert.equal(signal.aborted, false);
    await ui.advance(1);
    assert.equal(signal.aborted, true);
    assert.match(ui.ids["startup-error"].textContent, /Personal\.cmd/);
    assert.doesNotMatch(ui.body.textContent, /离线/);
    for (const name of ["qq-state", "qq-mobile-state", "qq-thread-state"]) {
      assert.equal(ui.ids[name].textContent, "状态未知");
    }
    ui.service.stalled = null;
    if (stage === "headers") await ui.advance(12000);
    else {
      ui.ids["startup-error"].find(e => e.tag === "button").emit();
      await flush();
    }
    assert.equal(ui.ids["startup-error"].hidden, true);
    assert.equal(ui.ids["qq-state"].textContent, "已连接");
    assert.ok(ui.calls.some(c => c.path === "/api/chats"));
    assert.ok(ui.service.signals.every(s => s.path === "/api/status"));
    assert.equal(ui.service.signals.filter(s => s.signal.aborted).length, 1);
    assert.deepEqual(ui.posts(), []);
  }
});

test("Windows without deployment metadata retains local labels, QQ management and local client configs", async () => {
  const mcp = {mcpServers: {everything: {command: "python.exe", args: ["-m", "everything"]}}};
  const ui = await setup("connected", "#qq", {mode: "open", status: {mcp}});
  assert.equal(ui.document.querySelector(".local strong").textContent, "本地知识库");
  assert.match(ui.body.textContent, /QQ\.cmd/);
  assert.match(ui.ids["chat-privacy"].textContent, /聊天保存在本机/);
  assert.match(ui.ids["summary-model"].title, /本机摘要/);
  assert.equal(ui.ids["mcp-ssh"].hidden, true);
  assert.equal(ui.ids["mcp-code"].textContent, JSON.stringify(mcp, null, 2));
  assert.doesNotMatch(ui.ids["probe-detail"].textContent, /SSH|服务器/);
  assert.deepEqual(ui.posts(), []);
});

test("open mode shows QQ reach, timestamps, diagnostics and the exact server scope as plain text", async () => {
  const ui = await setup("connected", "#qq", {mode: "open"});
  assert.match(ui.body.textContent, /访客单轮对话.*不读写个人记忆/);
  assert.match(ui.body.textContent, /跨端身份.*确认的本人.*共享个人记忆/);
  assert.match(ui.body.textContent, /只保留待确认的会话条目，不保存对话内容/);
  assert.match(ui.body.textContent, /只有本人的私聊会附带近期对话和相关记忆/);
  assert.doesNotMatch(ui.body.textContent, /都能读取和写入|均可读写|访问范围不变/);
  Object.assign(ui.qq, {
    last_private_at: "2030-01-01T01:02:03Z",
    last_received_at: "2030-01-01T01:02:04Z",
    last_replied_at: "2030-01-01T01:02:05Z",
    scope_detail: "仅确认的本人可读写个人记忆 <img src='invalid'>",
    pair_hint: "收到一条文字私聊。"
  });
  await ui.advance(2000);
  assert.match(ui.body.textContent, /测试机器人/);
  assert.match(ui.body.textContent, /直接发送普通文字/);
  assert.match(ui.body.textContent, /放行范围由 QQ 平台管理/);
  assert.match(ui.body.textContent, /最近文字私聊.*:03.*最近接收.*:04.*最近回复.*:05/);
  assert.match(ui.body.textContent, /收到一条文字私聊/);
  assert.equal(ui.body.find(e => e.className === "qq-scope").textContent, ui.qq.scope_detail);
  assert.equal(ui.body.find(e => e.tag === "img"), undefined);
  assert.doesNotMatch(ui.body.textContent, /配对|绑定|只处理本人|本人发来|命令|斜杠|插件/);
  assert.deepEqual(ui.posts(), []);
});

test("open mode never exposes legacy pairing controls, even while offline or reconnecting", async () => {
  for (const state of ["unconfigured", "offline", "connecting", "error", "pairing", "connected"]) {
    const ui = await setup(state, "#qq", {mode: "open", detail: "旧版等待配对"});
    assert.doesNotMatch(ui.body.textContent + ui.ids["qq-state"].textContent, /配对|绑定/);
    assert.equal(ui.node("qq-pair"), undefined);
    assert.equal(ui.node("qq-command"), undefined);
    ui.service.offline = true;
    await ui.advance(12000);
    assert.doesNotMatch(ui.body.textContent, /配对|绑定/);
    assert.deepEqual(ui.posts(), []);
  }
});

test("switching to open mode removes an existing code and disables stale actions", async () => {
  const ui = await setup();
  const generate = ui.node("qq-pair");
  generate.emit();
  await flush();
  const copy = ui.node("qq-copy");
  const code = ui.node("qq-command");
  Object.assign(ui.qq, {mode: "open", state: "connected", paired: true});
  await ui.advance(2000);
  assert.equal(code.textContent, "");
  assert.doesNotMatch(ui.body.textContent, /配对|绑定/);
  copy.emit();
  generate.emit();
  await flush();
  assert.deepEqual(ui.clipboard, []);
  assert.equal(ui.posts().length, 1);
});

test("deep link waits for a click, allows recopy, then clears the command on pairing", async () => {
  const ui = await setup();
  assert.equal(ui.ids.sheet.open, true);
  assert.match(ui.body.textContent, /测试机器人/);
  assert.match(ui.body.textContent, /OpenCode Go/);
  assert.deepEqual(ui.posts(), []);
  ui.node("qq-pair").emit();
  await flush();
  await ui.advance(2000);
  assert.equal(ui.node("qq-command").textContent, sample);
  ui.node("qq-copy").emit();
  ui.node("qq-copy").emit();
  assert.deepEqual(ui.clipboard, [sample, sample]);
  assert.deepEqual(ui.posts(), [{path: "/api/qq/pairing", method: "POST", body: "{}"}]);
  assert.deepEqual(ui.storage, []);
  ui.qq.paired = true;
  ui.qq.state = "connected";
  await ui.advance(2000);
  assert.equal(ui.ids["qq-state"].textContent, "已连接");
  assert.equal(ui.node("qq-command"), undefined);
  ui.ids.sheet.close();
  assert.equal(ui.location.hash, "#chat");
});

test("expiry and closing the dialog discard the command, including late responses", async () => {
  const ui = await setup();
  ui.node("qq-pair").emit();
  await flush();
  await ui.advance(600001);
  assert.equal(ui.node("qq-command"), undefined);
  assert.match(ui.body.textContent, /过期/);
  assert.equal(ui.posts().length, 1);
  let resolve;
  ui.service.delay = new Promise(done => { resolve = done; });
  ui.node("qq-pair").emit();
  ui.ids.sheet.close();
  ui.action("qq-settings");
  resolve();
  await flush();
  assert.equal(ui.node("qq-command"), undefined);
  assert.equal(ui.posts().length, 2);
});

test("private message diagnostics show receipt time and pairing guidance without resending", async () => {
  const ui = await setup();
  assert.match(ui.node("qq-pair-help").textContent, /尚未收到文字私聊/);
  ui.node("qq-pair").emit();
  await flush();
  ui.qq.last_private_at = "2030-01-01T00:01:52Z";
  ui.qq.pair_hint = "请私聊发送完整的绑定内容。";
  await ui.advance(2000);
  const help = ui.node("qq-pair-help");
  assert.match(help.textContent, /请先完成配对/);
  assert.match(help.textContent, /最近收到文字私聊.*:52/);
  assert.match(help.textContent, /请私聊发送完整的绑定内容/);
  assert.equal(ui.node("qq-command").textContent, sample);
  assert.equal(ui.posts().length, 1);
  assert.deepEqual(ui.clipboard, []);
  ui.qq.paired = true;
  await ui.advance(2000);
  assert.equal(ui.node("qq-pair-help"), undefined);
});

test("a service restart clears both active commands and in-flight command requests", async () => {
  const ui = await setup();
  ui.node("qq-pair").emit();
  await flush();
  const oldCode = ui.node("qq-command");
  ui.qq.pair_session = "session-b";
  await ui.advance(2000);
  assert.equal(oldCode.textContent, "");
  assert.equal(ui.node("qq-command"), undefined);
  assert.match(ui.body.textContent, /旧绑定码已失效.*重新生成/);
  assert.doesNotMatch(ui.body.textContent, /session-b/);
  assert.equal(ui.posts().length, 1);
  let finish;
  ui.service.delay = new Promise(done => { finish = done; });
  ui.node("qq-pair").emit();
  ui.qq.pair_session = "session-c";
  await ui.advance(2000);
  finish();
  await flush();
  assert.equal(ui.node("qq-command"), undefined);
  assert.equal(ui.node("qq-pair").disabled, false);
  assert.equal(ui.posts().length, 2);
  assert.deepEqual(ui.storage, []);
});

test("setup and offline states do not advertise a bot or generate a command", async () => {
  const ui = await setup("unconfigured");
  assert.match(ui.body.textContent, /QQ\.cmd/);
  assert.doesNotMatch(ui.body.textContent, /测试机器人/);
  ui.service.offline = true;
  await ui.advance(12000);
  assert.match(ui.body.textContent, /无法连接本机/);
  ui.service.offline = false;
  ui.qq.state = "offline";
  await ui.advance(12000);
  assert.doesNotMatch(ui.body.textContent, /测试机器人/);
  assert.equal(ui.node("qq-pair"), undefined);
  assert.deepEqual(ui.posts(), []);
});

test("demo, legacy and non-default services link to the personal library without pairing", async () => {
  for (const ui of [
    await setup("unconfigured", "#qq", {demo: true}),
    await setup("legacy"),
    await setup("unconfigured", "#qq", {detail: "请运行 Personal.cmd。"})
  ]) {
    const link = ui.body.find(e => e.tag === "a");
    assert.equal(link.href, "http://127.0.0.1:18428/#qq");
    assert.match(link.rel, /noopener/);
    assert.doesNotMatch(ui.body.textContent, /运行 QQ\.cmd/);
    assert.equal(ui.node("qq-pair"), undefined);
    assert.deepEqual(ui.posts(), []);
  }
});

test("returning from mobile QQ refreshes the pairing status, reloading never restores a command", async () => {
  const ui = await setup("pairing", "#chat");
  assert.match(web("index.html"), /id="qq-mobile"[^>]*data-action="qq-settings"/);
  ui.action("qq-settings");
  await flush();
  ui.node("qq-pair").emit();
  await flush();
  assert.equal(ui.node("qq-command").textContent, sample);
  ui.document.hidden = true;
  ui.document.emit("visibilitychange");
  const before = ui.calls.length;
  ui.qq.paired = true;
  ui.qq.state = "connected";
  await ui.advance(12000);
  assert.equal(ui.calls.length, before);
  ui.document.hidden = false;
  ui.document.emit("visibilitychange");
  await flush();
  assert.equal(ui.node("qq-command"), undefined);
  assert.equal(ui.ids["qq-mobile-state"].textContent, "已连接");
  const reload = await setup();
  assert.equal(reload.node("qq-command"), undefined);
  assert.deepEqual(reload.posts(), []);
});

async function checkIncoming(channel) {
  const ui = await setup("connected", "#chat");
  const {ids, messages} = ui;
  ids.message.value = "网页草稿";
  ids.message.emit("input");
  ui.turns.push({id: 1, channel, user: "合成消息", assistant: "模拟回复", model: "test",
    summary_status: "done", memory_id: 19, summary: "回顾"});
  await ui.advance(12000);
  assert.equal(ids.message.value, "网页草稿");
  const label = channel === "qq" ? /QQ/ : /QQ 小号/;
  assert.match(ids["chat-list"].textContent, label);
  ids["chat-list"].children[0].emit();
  await flush();
  assert.equal(ids["chat-dock"].hidden, true);
  assert.equal(ids["qq-thread"].hidden, false);
  assert.equal(ids["qq-thread-official"].hidden, channel !== "qq");
  assert.equal(ids["qq-thread-secondary"].hidden, channel !== "secondary");
  assert.match(ids["page-name"].textContent, label);
  assert.match(messages.textContent, label);
  assert.equal(ids.message.disabled, true);
  ids.message.value = "不允许从网页续写";
  ids["chat-composer"].emit("submit");
  ui.turns.push({...ui.turns[0], id: 2});
  await ui.advance(12000);
  assert.equal(messages.children.length, 2);
  messages.find(e => e.tag === "button" && e.textContent === "查看记忆详情").emit();
  await flush();
  assert.match(ui.body.textContent, channel === "qq" ? /QQ 私聊/ : /QQ 小号私聊/);
  ids.sheet.close();
  ui.action("new-chat");
  assert.equal(ids.message.disabled, false);
  assert.equal(ids.message.value, "网页草稿");
  assert.deepEqual(ui.posts(), []);
}

for (const channel of ["qq", "secondary"]) {
  test(channel + " threads preserve drafts, show provenance, refresh and block web submissions",
    () => checkIncoming(channel));
}
