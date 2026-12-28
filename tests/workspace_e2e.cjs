"use strict";
/*
 * Desktop and mobile regression against a new, disposable local app. No target URL is accepted.
 * From the repository root, with the project's .venv and a user-provided playwright-core:
 *   $env:NODE_PATH = "C:\path\to\node_modules"
 *   node tests/workspace_e2e.cjs
 *   node tests/workspace_e2e.cjs 320x568 1366x820
 *   node tests/workspace_e2e.cjs --measure 390x320
 * Optional overrides: CHROME_PATH, WORKSPACE_PYTHON. This script never installs packages.
 */
const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {randomBytes} = require("node:crypto");
const fs = require("node:fs");
const http = require("node:http");
const path = require("node:path");
const readline = require("node:readline");
const {chromium} = require("playwright-core");

const ROOT = path.resolve(__dirname, "..");
const PYTHON =
  process.env.WORKSPACE_PYTHON ||
  path.join(ROOT, ".venv", process.platform === "win32" ? "Scripts/python.exe" : "bin/python");
const CHROME =
  process.env.CHROME_PATH ||
  [
    "C:/Program Files/Google/Chrome/Application/chrome.exe",
    "C:/Program Files (x86)/Google/Chrome/Application/chrome.exe",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/usr/bin/google-chrome",
    "/usr/bin/chromium",
  ].find((file) => fs.existsSync(file));
const FIXTURE = "everything-workspace-synthetic-v1";
const HEADER = "x-everything-workspace-fixture";
let ORIGIN, marker;
const url = (route) => ORIGIN + route;
function local(u) {
  const parsed = new URL(u);
  return parsed.origin === ORIGIN && parsed.protocol === "http:" && !parsed.username && !parsed.password;
}

async function withFixture(test) {
  const env = {};
  for (const key of ["PATH", "SystemRoot", "WINDIR", "TEMP", "TMP", "TMPDIR", "LANG", "LC_ALL"]) {
    if (process.env[key]) env[key] = process.env[key];
  }
  const child = spawn(PYTHON, ["-IB", "-u", "-X", "utf8", path.join(__dirname, "workspace_fixture.py")], {
    cwd: ROOT,
    env,
    windowsHide: true,
    shell: false,
    stdio: ["pipe", "pipe", "inherit"],
  });
  const exited = new Promise((resolve) => child.once("close", (code) => resolve(code)));
  child.stdin.on("error", () => {}); // Already closed on startup failure.
  const lines = readline.createInterface({input: child.stdout});
  let timeout;
  try {
    const record = await new Promise((resolve, reject) => {
      timeout = setTimeout(() => reject(Error("Fixture did not start")), 20000);
      lines.once("line", resolve);
      child.once("error", reject);
      child.once("exit", () => reject(Error("Fixture exited before announcing its port")));
    });
    clearTimeout(timeout);
    const ready = JSON.parse(record);
    assert.equal(ready.fixture, FIXTURE);
    assert(Number.isInteger(ready.port) && ready.port > 1023 && ready.port <= 65535);
    assert.match(ready.marker, /^[a-f0-9]{48}$/);
    marker = ready.marker;
    ORIGIN = "http://127.0.0.1:" + ready.port;
    await test();
  } finally {
    clearTimeout(timeout);
    lines.close();
    child.stdin.end(); // Python exits its TemporaryDirectory only after the server stops.
    const kill = setTimeout(() => child.kill(), 12000);
    const code = await exited;
    clearTimeout(kill);
    if (code !== 0) throw Error("The temporary app did not exit cleanly");
  }
}
// All writes come through UI controls. The direct client can only inspect the isolated fixture.
async function request(path) {
  assert(["/api/plugins", "/api/status", "/api/chats"].includes(path));
  return new Promise((resolve, reject) => {
    const options = {agent: false, timeout: 5000, headers: {[HEADER]: marker}};
    const req = http.get(url(path), options, (res) => {
      let data = "";
      res
        .setEncoding("utf8")
        .on("data", (part) => (data += part))
        .on("end", () => {
          try {
            assert(res.headers[HEADER] === marker, "Unexpected server");
            assert.equal(res.statusCode, 200);
            resolve(JSON.parse(data));
          } catch (err) {
            reject(err);
          }
        });
    });
    req.on("error", reject).on("timeout", () => req.destroy(new Error("Fixture timed out")));
  });
}
async function state() {
  const info = await request("/api/status");
  assert.equal(info.chat.model, "Synthetic chat");
  assert.equal(info.chat.detail, FIXTURE);
  assert.equal(info.qq.state, "unconfigured");
  assert(info.db.replaceAll("\\", "/").endsWith("/workspace-synthetic.sqlite3"));
  const [listing, chats] = await Promise.all([request("/api/plugins"), request("/api/chats")]);
  return {plugins: listing.items, threads: chats.items, count: info.count};
}
async function run(browser, spec) {
  const [width, height] = spec.split("x").map(Number),
    phone = width <= 760;
  assert(width >= 310 && height >= (process.argv.includes("--measure") ? 240 : 480));
  const before = await state();
  const tag = randomBytes(4).toString("hex");
  const first = "W".repeat(16) + tag,
    edited = "编辑 " + tag,
    imported = "导入 " + tag,
    conflictDraft = "保留草稿 " + tag;
  const names = new Set([first, edited, imported, conflictDraft]);
  const memoryVersions = new Map();
  const noteText = ("读书会 " + tag).padEnd(598, "书") + "🌿";
  const longText = noteText + "尾", correction = "修订后的读书会安排 " + tag;
  let memoryPosts = 0;
  const prompts = [
    "我最近有哪些计划？",
    "帮我回顾一下最近一周的事。",
    "帮我梳理一下最近做过的决定，有哪些值得重新考虑？",
    "有哪些想法还需要核实？",
  ];
  const messages = new Map([
    [prompts[0], true],
    ["/计划", true],
    ["／回顾", false],
  ]);
  const ownPlugin = (p) => !p.builtin && names.has(p.name);
  const ownThread = (c) => messages.has(c.title);
  const noLegacyFields = (obj) => ["command", "web", "qq"].every((key) => !(key in obj));
  assert.deepEqual(before.plugins.map((p) => p.id).sort(), ["pending", "plans", "recent", "search"]);
  assert(before.plugins.every((p) => p.builtin && noLegacyFields(p)));
  const baselinePlugin = new Set(before.plugins.map((p) => p.id));
  const baselineChat = new Set(before.threads.map((c) => c.id));
  assert(!before.plugins.some(ownPlugin) && !before.threads.some(ownThread));
  const pluginIds = new Set(),
    chatIds = new Set(),
    blocked = [],
    errors = [];
  const context = await browser.newContext({
    extraHTTPHeaders: {[HEADER]: marker},
    viewport: {width, height},
    deviceScaleFactor: 1,
    acceptDownloads: true,
    locale: "zh-CN",
    hasTouch: phone,
    isMobile: phone,
    colorScheme: "light",
    serviceWorkers: "block",
  });
  context.on("page", (p) => p.on("pageerror", (e) => errors.push(e.message)));
  context.setDefaultTimeout(6500);
  const page = await context.newPage();
  context.on("response", (res) => {
    if (local(res.url()) && res.headers()[HEADER] !== marker) errors.push("Unexpected HTTP responder");
  });
  if (context.routeWebSocket)
    await context.routeWebSocket("**/*", (ws) => {
      blocked.push("websocket");
      ws.close();
    });
  function allowed(req) {
    if (!local(req.url())) return false;
    const path = new URL(req.url()).pathname;
    if (req.method() === "GET") return true;
    const b = req.postDataJSON() || {};
    if (req.method() === "POST" && path === "/api/memories") {
      memoryPosts++;
      return (b.text === noteText && b.source === "龙魂共享" && b.kind === "note" && b.actor === "owner") ||
        (b.text === longText && b.source === "普通记录" && b.kind === "plan" && b.actor === "other");
    }
    const note = path.match(/^\/api\/memories\/(\d+)(\/forget)?$/);
    if (note && memoryVersions.has(Number(note[1]))) {
      if (note[2]) return req.method() === "POST" && (b.confirm === false ||
        (b.confirm === true && Array.isArray(b.expected_ids) && b.expected_ids.length === 1 &&
          b.expected_ids[0] === Number(note[1]) && Array.isArray(b.expected_versions) &&
          b.expected_versions.length === 1 && b.expected_versions[0] === memoryVersions.get(Number(note[1]))));
      return req.method() === "PATCH" && b.text === correction && b.kind === "note" && b.expected_version === 1;
    }
    if (req.method() === "POST" && path === "/api/plugins") return names.has(b.name) && noLegacyFields(b);
    if (req.method() === "POST" && path === "/api/chat")
      return (
        messages.has(b.message) &&
        b.remember === messages.get(b.message) &&
        b.use_go === true &&
        (b.thread_id === null || chatIds.has(b.thread_id))
      );
    const p = path.match(/^\/api\/plugins\/([a-z0-9]+)(?:\/(preview|delete))?$/);
    if (p) {
      const [, id, op] = p;
      if (op === "preview") return req.method() === "POST";
      if (!pluginIds.has(id) || baselinePlugin.has(id)) return false;
      if (op === "delete") return req.method() === "POST";
      return req.method() === "PATCH" && names.has(b.name) && noLegacyFields(b);
    }
    const c = path.match(/^\/api\/chats\/([a-f0-9-]+)\/forget$/);
    return !!(
      c &&
      req.method() === "POST" &&
      chatIds.has(c[1]) &&
      !baselineChat.has(c[1]) &&
      (b.confirm === false || (b.confirm === true && b.expected_count === 3 &&
        Array.isArray(b.expected_ids) && !b.expected_ids.length &&
        Array.isArray(b.expected_versions) && !b.expected_versions.length))
    );
  }
  await context.route("**/*", async (route) => {
    const req = route.request();
    if (!allowed(req)) {
      blocked.push(local(req.url()) ? new URL(req.url()).pathname : "external");
      return route.abort();
    }
    return route.continue();
  });
  const $ = (s) => page.locator(s);
  const click = (locator) => {
    if (typeof locator === "string") locator = $(locator);
    return phone ? locator.tap() : locator.click();
  };
  const shown = (sel) => $(sel).waitFor({state: "visible"});
  const gone = (sel) => $(sel).waitFor({state: "hidden"});
  const card = (id) => '.plugin-card[data-key="' + id + '"]';
  const field = (k) => $('#sheet [name="' + k + '"]');
  const close = async () => {
    await click('#sheet [data-action="close-sheet"]');
    await gone("#sheet");
  };
  const drawer = async () => {
    if (phone && (await $("#menu-btn").getAttribute("aria-expanded")) !== "true") await click("#menu-btn");
  };
  async function go(pageId) {
    await drawer();
    await click('nav a[href="#' + pageId + '"]');
    await shown("#" + pageId);
  }
  async function action(path, method, perform, status = 200) {
    const [res] = await Promise.all([
      page.waitForResponse((r) => r.url() === url(path) && r.request().method() === method),
      perform(),
    ]);
    assert.equal(res.status(), status, path + " returned " + res.status());
    return await res.json();
  }
  async function layout() {
    const defects = await page.evaluate(() => {
      const out = [];
      const width = document.documentElement.clientWidth;
      if (document.documentElement.scrollWidth > width + 2)
        out.push(["body", document.documentElement.scrollWidth - width]);
      for (const el of document.querySelectorAll(
        "#sheet[open], #sheet-body, #entry-form, .longhun-info, .longhun-preset, .plugin-card, .plugin-form, .plugin-preview, #chat-composer, .topbar, " +
          "#plugin-grid, .plugin-controls, .template-card, #chat-prompts, #chat-prompts .preset, .composer-row",
      )) {
        const r = el.getBoundingClientRect();
        if (r.width === 0) continue;
        if (r.left < -2 || r.right > width + 2 || el.scrollWidth > el.clientWidth + 3)
          out.push([
            el.id || el.className,
            Math.round(r.left),
            Math.round(r.right),
            el.scrollWidth - el.clientWidth,
          ]);
      }
      return out;
    });
    assert.deepEqual(defects, [], "horizontal clipping " + JSON.stringify(defects));
  }
  async function measure() {
    await layout();
    const data = await page.evaluate(() => {
      const box = document.querySelector("#chat-composer").getBoundingClientRect();
      const send = document.querySelector("#chat-send").getBoundingClientRect();
      return {
        viewport: [innerWidth, innerHeight],
        composer: [box.left, box.top, box.right, box.bottom],
        sendVisible: send.bottom <= innerHeight && send.top >= 0,
      };
    });
    console.log(spec, JSON.stringify(data));
    assert(data.sendVisible);
  }
  let current = "";
  const step = (s) => {
    current = s;
    console.log(spec, s);
  };
  async function saveNew(name) {
    let p;
    if (!phone && name === first) {
      // Hold the first submission until both clicks land. It must still produce one request.
      let count = 0,
        release;
      const hold = new Promise((resolve) => {
        release = resolve;
      });
      const gate = async (route) => {
        if (route.request().method() === "POST") {
          count++;
          await hold;
        }
        return route.fallback();
      };
      await page.route(url("/api/plugins"), gate);
      try {
        p = await action("/api/plugins", "POST", async () => {
          try {
            await $("#plugin-save").dblclick();
          } finally {
            release();
          }
        });
      } finally {
        release();
        await page.unroute(url("/api/plugins"), gate);
      }
      assert.equal(count, 1);
    } else p = await action("/api/plugins", "POST", () => click("#plugin-save"));
    assert(ownPlugin(p) && !baselinePlugin.has(p.id));
    pluginIds.add(p.id);
    assert.equal(p.name, name);
    assert(noLegacyFields(p));
    await gone("#sheet");
    await shown(card(p.id));
    return p;
  }
  const configure = (id) => click(card(id) + " .plugin-heading .icon-btn");
  async function erasePlugin(id) {
    await configure(id);
    await click("#sheet .rule-extras .danger");
    const result = await action("/api/plugins/" + id + "/delete", "POST", () =>
      click("#sheet-footer .destructive"),
    );
    assert.equal(result.deleted, true);
    await gone("#sheet");
    await gone(card(id));
  }
  async function send(message) {
    assert.equal(await $("#message").inputValue(), message);
    await shown("#remember-label");
    assert.equal(await $("#remember").isChecked(), messages.get(message));
    const turn = await action("/api/chat", "POST", () =>
      phone ? click("#chat-send") : $("#message").press("Enter"),
    );
    assert.equal(turn.user, message);
    assert(!baselineChat.has(turn.thread_id));
    chatIds.add(turn.thread_id);
    assert.equal(turn.model, "Synthetic chat");
    assert.equal(turn.assistant, "合成聊天回复");
    assert.equal(turn.summary_status, messages.get(message) ? "pending" : "disabled");
    assert(!turn.memory_id);
    await shown("#chat-turn-" + turn.id);
    return turn;
  }
  async function checkLonghunNotes() {
    step("Longhun preset, UTF-16 limit, approval notice and ordinary notes");
    await go("library");
    const save = $("#sheet-footer [type=submit]");
    const preset = $(".longhun-preset button");
    const row = () => $("#records .record-row").filter({hasText:tag});
    const remove = async id => {
      const path = "/api/memories/" + id + "/forget";
      const preview = await action(path, "POST", () => click("#sheet-footer .danger"));
      assert.deepEqual(preview.ids, [id]);
      assert.deepEqual(preview.versions, [memoryVersions.get(id)]);
      await action(path, "POST", () => click("#sheet-footer .destructive"));
      await gone("#sheet");
      await row().waitFor({state:"hidden"});
      memoryVersions.delete(id);
    };
    await click("#create");
    assert.equal(await preset.innerText(), "准备龙魂共享笔记");
    assert.equal(await field("source").inputValue(), "手动记录");
    await field("text").fill(longText);
    await field("source").fill("普通记录");
    await field("actor").selectOption("other");
    await field("kind").selectOption("plan");
    await click(preset);
    assert.equal(await field("text").inputValue(), longText);
    assert.equal(await field("source").inputValue(), "龙魂共享");
    assert.equal(await field("actor").inputValue(), "owner");
    assert.equal(await field("kind").inputValue(), "note");
    assert.match(await $("#longhun-hint").innerText(), /601 \/ 600.*UTF-16/);
    assert(await save.isDisabled());
    await layout();
    await click(preset);
    assert.equal(await field("text").inputValue(), longText);
    assert.equal(await field("source").inputValue(), "普通记录");
    assert.equal(await field("actor").inputValue(), "other");
    assert.equal(await field("kind").inputValue(), "plan");
    assert(await save.isEnabled());
    await click(preset);
    await field("text").fill(noteText);
    assert.match(await $("#longhun-hint").innerText(), /600 \/ 600.*再次批准/);
    assert(await save.isEnabled());
    assert.equal(memoryPosts, 0);
    const note = await action("/api/memories", "POST", () => click(save));
    assert.equal(note.text, noteText);
    assert.equal(memoryPosts, 1);
    memoryVersions.set(note.id, 1);
    await shown(".longhun-info");
    assert((await $(".longhun-info").innerText()).includes("#" + note.id + " · v1"));
    assert.match(await $(".longhun-info").innerText(), /请勿跨库使用编号/);
    await layout();
    await close();
    await click(row());
    await shown(".longhun-info");
    assert.match(await $(".longhun-info").innerText(), /更正或删除.*重新绑定/);
    await click($("#sheet-footer").getByRole("button", {name:"更正"}));
    assert.equal(await preset.count(), 0);
    await field("text").fill(longText);
    assert.equal(await field("text").inputValue(), longText);
    assert(await save.isDisabled());
    await field("text").fill(correction);
    const changed = await action("/api/memories/" + note.id, "PATCH", () => click(save));
    assert.equal(changed.version, 2);
    memoryVersions.set(note.id, changed.version);
    await $(".longhun-info").filter({hasText:"#" + note.id + " · v2"}).waitFor();
    await close();
    await click(row().filter({hasText:correction}));
    await shown(".longhun-info");
    await remove(note.id);
    await click("#create");
    await field("source").fill("普通记录");
    await field("kind").selectOption("plan");
    await field("actor").selectOption("other");
    await field("text").fill(longText);
    const ordinary = await action("/api/memories", "POST", () => click(save));
    assert.equal(ordinary.text, longText);
    assert.equal(memoryPosts, 2);
    memoryVersions.set(ordinary.id, 1);
    await gone("#sheet");
    await click(row());
    await shown("#sheet .original");
    assert.equal(await $(".longhun-info, .longhun-preset").count(), 0);
    await remove(ordinary.id);
  }
  try {
    if (process.argv.includes("--measure")) {
      await page.goto(url("/#chat"), {waitUntil: "domcontentloaded"});
      await shown("#message");
      await $("#message").fill("保留草稿");
      await measure();
      return;
    }
    if (!phone) {
      step("chat starts without a catalog + delayed Ctrl+K results preserve selection");
      let release;
      const hold = new Promise((resolve) => {
        release = resolve;
      });
      let loads = 0;
      const gate = async (route) => {
        loads++;
        await hold;
        return route.fallback();
      };
      await page.route(url("/api/plugins"), gate);
      try {
        await page.goto(url("/#chat"), {waitUntil: "load"});
        await shown("#chat-model.ready");
        assert.equal(loads, 0);
        await Promise.all([page.waitForRequest(url("/api/plugins")), page.keyboard.press("Control+k")]);
        await page.keyboard.press("ArrowDown");
        const selected = await $(".quick-row.chosen").innerText();
        release();
        await $(".quick-row").filter({hasText: "我的计划"}).filter({hasText: "常用查询"}).waitFor();
        assert.equal(await $(".quick-row.chosen").innerText(), selected);
        assert.equal(loads, 1);
        await close();
      } finally {
        release();
        await page.unroute(url("/api/plugins"), gate);
      }
    }
    step("open + dark preference");
    await page.goto(url("/#plugins"), {waitUntil: "domcontentloaded"});
    await shown(card("plans"));
    await layout();
    await drawer();
    await click("#theme");
    await click($("#sheet .appearance").getByRole("button", {name: "深色"}));
    await shown('html[data-theme="dark"]');
    await page.reload({waitUntil: "domcontentloaded"});
    await shown(card("plans"));
    await shown('html[data-theme="dark"]');
    step("built-in filters + search + template drafts");
    assert.equal(await $(".plugin-card").count(), 4);
    assert.equal(await $("#plugins [data-channel], #plugins [role=switch]").count(), 0);
    assert.doesNotMatch(await $("#plugins").innerText(), /插件|命令|斜杠|QQ/);
    await configure("plans");
    assert.deepEqual(await $(".plugin-form [name]").evaluateAll((nodes) => nodes.map((n) => n.name)), [
      "days",
      "limit",
    ]);
    await close();
    await click(card("search") + " .plugin-try");
    await shown("#preview-run");
    assert.equal(await $(".plugin-output .plugin-answer").count(), 0);
    await field("argument").fill("相机");
    const result = await action("/api/plugins/search/preview", "POST", () => click("#preview-run"));
    assert(result.refs.some((ref) => ref.text.includes("相机")));
    await close();
    await click($(".templates .preset").filter({hasText: "近期决定"}));
    assert.equal(await field("name").inputValue(), "近期决定");
    assert.equal(await field("kind").inputValue(), "decision");
    assert.equal(await field("days").inputValue(), "30");
    await close();
    assert.deepEqual(await state(), before);
    step("create + validate");
    await click("#plugin-add");
    await shown("#plugin-save");
    await layout();
    assert.deepEqual(await $(".plugin-form [name]").evaluateAll((nodes) => nodes.map((n) => n.name).sort()), [
      "days",
      "description",
      "kind",
      "limit",
      "name",
      "query",
    ]);
    await field("name").fill(first);
    await field("limit").fill("11");
    await click("#plugin-save");
    assert(await field("limit").evaluate((el) => el.validity.rangeOverflow));
    await field("limit").fill("5");
    await field("description").fill("W".repeat(120));
    await field("kind").selectOption("plan");
    await field("query").fill("相机");
    const created = await saveNew(first);
    await layout();
    assert.equal(created.kind, "plan");
    assert.equal(created.query, "相机");
    let prior = created;
    if (!phone) {
      step("two tabs + stale edit + refresh");
      await configure(created.id);
      await field("name").fill(conflictDraft);
      const second = await context.newPage();
      try {
        await second.goto(url("/#plugins"), {waitUntil: "domcontentloaded"});
        await second.locator(card(created.id) + " .plugin-heading .icon-btn").click();
        await second.locator('#sheet [name="limit"]').fill("3");
        await second.locator("#plugin-save").click();
        await second.locator("#sheet").waitFor({state: "hidden"});
        await second
          .locator(card(created.id) + " .plugin-meta")
          .filter({hasText: "最多 3 条"})
          .waitFor();
      } finally {
        await second.close();
      }
      await page.bringToFront();
      const conflict = await action("/api/plugins/" + created.id, "PATCH", () => click("#plugin-save"), 409);
      assert(conflict.detail.includes("冲突"));
      await shown("#sheet-error");
      assert.equal(await field("name").inputValue(), conflictDraft);
      await $(card(created.id) + " .plugin-meta")
        .filter({hasText: "最多 3 条"})
        .waitFor();
      await close();
      prior = (await state()).plugins.find((p) => p.id === created.id);
      assert.equal(prior.version, 2);
    }
    step("query + filter + edit");
    await $("#plugin-query").fill("相机");
    await click('[data-filter="custom"]');
    assert.equal(await $(".plugin-card").count(), 1);
    await click('[data-filter="builtin"]');
    assert.equal(await $(".plugin-card").count(), 0);
    await click('[data-filter="all"]');
    await configure(created.id);
    assert.equal(await field("query").inputValue(), "相机");
    await field("name").fill(edited);
    await field("query").fill("");
    await field("limit").fill("1");
    const saved = await action("/api/plugins/" + created.id, "PATCH", () => click("#plugin-save"));
    assert.equal(saved.name, edited);
    assert(noLegacyFields(saved));
    assert.equal(saved.version, prior.version + 1);
    assert.equal(saved.limit, 1);
    await gone("#sheet");
    await $("#plugin-query").fill(edited);
    assert.equal(await $(".plugin-card").count(), 1);
    step("preview + refine + open citation");
    const previewPath = "/api/plugins/" + created.id + "/preview";
    const reply = await action(previewPath, "POST", () => click(card(created.id) + " .plugin-try"));
    assert.equal(reply.refs.length, 1);
    await shown("#sheet .plugin-answer");
    await layout();
    await field("argument").fill("相机");
    const refined = await action(previewPath, "POST", () =>
      phone ? click("#preview-run") : field("argument").press("Enter"),
    );
    assert.equal(refined.refs.length, 1);
    assert(refined.refs[0].text.includes("相机"));
    await $("#sheet .plugin-answer").filter({hasText: "相机"}).waitFor();
    await click("#sheet .preview-refs .chat-ref");
    await shown("#sheet .original");
    assert((await $("#sheet .original").innerText()).includes("相机"));
    await close();
    step("export only portable query fields");
    await configure(created.id);
    const [download] = await Promise.all([
      page.waitForEvent("download"),
      click("#sheet .rule-extras .text-btn:not(.danger)"),
    ]);
    const chunks = [];
    for await (const chunk of await download.createReadStream()) chunks.push(chunk);
    await download.delete();
    const buffer = Buffer.concat(chunks),
      exported = JSON.parse(buffer.toString("utf8"));
    assert.deepEqual(
      Object.keys(exported).sort(),
      ["name", "description", "kind", "query", "days", "limit"].sort(),
    );
    assert.equal(exported.name, edited);
    await close();
    step("reject bad file + modern import + legacy import + duplicate name");
    await click("#plugin-import");
    const upload = (data) =>
      $(".rule-picker").setInputFiles({name: "fixture.json", mimeType: "application/json", buffer: data});
    await upload(Buffer.from('{"name":"无效","command":"bad","unknown":true}'));
    await shown("#sheet-error");
    await upload(buffer);
    await shown("#plugin-save");
    assert.equal(await field("name").inputValue(), edited);
    await close();
    await click("#plugin-import");
    await upload(Buffer.from(JSON.stringify({...exported, command: "ignored", web: false, qq: true})));
    await shown("#plugin-save");
    assert.equal(await field("name").inputValue(), edited);
    assert.equal(await $("#sheet [name=command],#sheet [name=web],#sheet [name=qq]").count(), 0);
    await action("/api/plugins", "POST", () => click("#plugin-save"), 409);
    await shown("#sheet-error");
    await field("name").fill(imported);
    const cloned = await saveNew(imported);
    assert.equal(cloned.limit, 1);
    step("quick chooser + local preview");
    if (phone) {
      await drawer();
      await click("#quick-find");
    } else await page.keyboard.press("Control+k");
    await $(".quick-panel input").fill(imported);
    const quickRow = $(".quick-row").filter({hasText: imported}).filter({hasText: "常用查询"});
    await quickRow.waitFor();
    if (phone) await click(quickRow);
    else {
      await page.keyboard.press("ArrowDown");
      await page.keyboard.press("Enter");
    }
    await shown("#sheet .plugin-answer");
    await close();
    const afterQueries = await state();
    assert.deepEqual(afterQueries.threads, before.threads);
    assert.equal(afterQueries.count, before.count);
    step("read historical local query + natural-language draft suggestions");
    await go("chat");
    await drawer();
    await click($(".recent-item").filter({hasText: "/旧查询"}));
    await shown("#chat-messages .plugin-answer");
    assert.equal(await $("#chat-messages .mode").innerText(), "历史查询");
    assert.equal(await $("#chat-messages .plugin-answer").innerText(), "跨版本历史查询示例");
    await click(phone ? "#mobile-chat" : "#new-chat");
    await gone("#chat-messages .chat-turn");
    assert.equal(await $("#chat-plugins, #suggestions, #command-local").count(), 0);
    const topics = $("#chat-prompts [data-prompt]");
    assert.equal(await topics.count(), prompts.length);
    if (height > 510) {
      await shown("#chat-privacy");
      for (const [i, phrase] of prompts.entries()) {
        await click(topics.nth(i));
        assert.equal(await $("#message").inputValue(), phrase);
        await layout();
      }
      await $("#message").fill("我自己的草稿");
      await click(topics.first());
      assert.equal(await $("#message").inputValue(), "我自己的草稿");
      await $("#message").fill("");
      await click(topics.first());
    } else {
      await gone("#chat-prompts");
      await $("#message").fill(prompts[0]);
    }
    assert.deepEqual(await state(), afterQueries);
    step("chat model + queued summary + reopen");
    const firstTurn = await send(prompts[0]);
    await $("#chat-messages .loader").filter({hasText: "已排队"}).waitFor();
    const id = firstTurn.thread_id;
    await click(phone ? "#mobile-chat" : "#new-chat");
    await gone("#chat-messages .chat-turn");
    await drawer();
    await click('.recent-item[data-id="' + id + '"]');
    await shown("#chat-messages .chat-turn");
    step("slash as ordinary text + summary disabled + delete own chat");
    await $("#message").fill("/计划");
    assert.equal(await $("#chat [role=listbox], #chat [aria-activedescendant]").count(), 0);
    const secondTurn = await send("/计划");
    assert.equal(secondTurn.thread_id, id);
    await shown("#chat-messages .chat-turn:nth-child(2)");
    await click("#remember-label");
    await $("#message").fill("／回顾");
    const thirdTurn = await send("／回顾");
    assert.equal(thirdTurn.thread_id, id);
    await $("#chat-turn-" + thirdTurn.id + " .chat-state")
      .filter({hasText: "未开启提炼"})
      .waitFor();
    await click("#remember-label");
    const preview = await action("/api/chats/" + id + "/forget", "POST", () => click("#delete-chat"));
    assert.equal(preview.turn_count, 3);
    assert.deepEqual(preview.ids, []);
    assert.deepEqual(preview.versions, []);
    await shown("#sheet-footer .destructive");
    const erased = await action("/api/chats/" + id + "/forget", "POST", () =>
      click("#sheet-footer .destructive"),
    );
    assert(erased.deleted);
    await gone("#sheet");
    await gone("#chat-messages .chat-turn");
    step("remove both custom queries + system theme");
    await go("plugins");
    await $("#plugin-query").fill(tag);
    await click('[data-filter="all"]');
    await erasePlugin(cloned.id);
    await erasePlugin(created.id);
    await drawer();
    await click("#theme");
    await click($("#sheet .appearance").getByRole("button", {name: "跟随系统"}));
    await shown('html[data-theme="light"]');
    await page.emulateMedia({colorScheme: "dark"});
    await shown('html[data-theme="dark"]');
    step("operations + automatic summary queue + network failure and retry");
    await drawer();
    const diagnostics = await action("/api/operations", "GET", () => click("#system-open"));
    assert.deepEqual(diagnostics.summary, {
      done: 1,
      failed: 1,
      pending: 1,
      processing: 1,
      skipped: 0,
      disabled: 1,
    });
    assert.deepEqual(
      diagnostics.jobs.map((j) => [j.state, j.channel]),
      [
        ["failed", "web"],
        ["processing", "qq"],
        ["pending", "web"],
      ],
    );
    for (const job of diagnostics.jobs) {
      assert.deepEqual(Object.keys(job).sort(), ["channel", "created_at", "id", "state", "thread_id"]);
    }
    assert.equal(diagnostics.backup.scope, "offsite");
    assert(Number.isFinite(Date.parse(diagnostics.backup.at)));
    await shown(".health-panel .queue-stats");
    await layout();
    for (const key of ["done", "failed", "pending", "processing"]) {
      assert.equal(await $(".queue-stats ." + key + " strong").innerText(), "1");
    }
    assert.equal(await $(".health-panel .job-link").count(), 3);
    await $(".health-row.ok").filter({hasText: "异地加密备份"}).waitFor();
    await $(".health-row.ok").filter({hasText: "电脑辅助在线"}).waitFor();
    const refresh = $("#sheet-footer").getByRole("button", {name: "刷新"});
    await page.route(
      url("/api/operations"),
      (route) =>
        route.fulfill({
          status: 503,
          headers: {[HEADER]: marker},
          json: {detail: "Offline drill"},
        }),
      {times: 1},
    );
    await action("/api/operations", "GET", () => click(refresh), 503);
    await $(".health-panel .hint").filter({hasText: "暂时无法读取提炼进度"}).waitFor();
    const again = await action("/api/operations", "GET", () => click(refresh));
    assert.deepEqual(again, diagnostics);
    await shown(".health-panel .queue-stats");
    step("operation links + read-only QQ history");
    await click($(".health-panel .job-link").first());
    await shown("#chat-turn-" + diagnostics.jobs[0].id + " .chat-failure");
    await drawer();
    await click("#system-open");
    await click($(".health-panel .job-link").nth(1));
    await shown("#chat-turn-" + diagnostics.jobs[1].id);
    await shown("#qq-thread");
    await shown("#qq-thread-official");
    await gone("#qq-thread-secondary");
    await gone("#chat-dock");
    assert(await $("#message").isDisabled());
    await checkLonghunNotes();
    step("read-only secondary QQ conversation");
    // Model a secondary conversation in the two read responses only. Keep the
    // original write allowlist and leave the disposable server's QQ setup untouched.
    const secondary = {
      id: randomBytes(16).toString("hex"), channel: "secondary", title: "小号测试聊天",
      updated_at: new Date().toISOString(), turn_count: 1,
    };
    const turn = {
      id: 101, thread_id: secondary.id, channel: "secondary", created_at: secondary.updated_at,
      user: secondary.title, assistant: "合成回复", model: "Synthetic chat", summary_status: "disabled",
    };
    const respond = json => route => route.request().method() === "GET"
      ? route.fulfill({status: 200, headers: {[HEADER]: marker}, json}) : route.fallback();
    await page.route(url("/api/chats"), respond({items: [secondary, ...before.threads]}));
    await page.route(url("/api/chats/" + secondary.id), respond({...secondary, turns: [turn]}));
    await page.reload({waitUntil: "domcontentloaded"});
    await drawer();
    const recent = $('.recent-item[data-id="' + secondary.id + '"]');
    assert.equal(await recent.locator(".qq-tag").innerText(), "QQ 小号");
    await click(recent);
    await shown("#qq-thread-secondary");
    await gone("#qq-thread-official");
    await gone("#chat-dock");
    assert(await $("#message").isDisabled());
    assert.equal(await $("#chat-turn-101 .qq-tag").innerText(), "QQ 小号");
    assert.equal(await $("#chat-turn-101 .chat-user").getAttribute("aria-label"), "QQ 小号私聊消息");
    await layout();
    assert.deepEqual(errors, []);
    assert.deepEqual(blocked, []);
    assert.deepEqual(await state(), before, "UI cleanup must preserve the fixture's initial records");
    step("PASS");
  } catch (e) {
    console.error(
      "FAIL",
      spec,
      current,
      String(e.message).slice(0, 740),
      e.stack
        ?.split("\n")
        .filter((s) => s.includes("workspace_e2e"))
        .slice(0, 2),
      {blocked, errors},
    );
    throw e;
  } finally {
    await context.close();
  }
}

async function main() {
  assert(CHROME, "Set CHROME_PATH to a local Chrome or Chromium executable");
  const sizes = process.argv.slice(2).filter((x) => x !== "--measure");
  if (!sizes.length) sizes.push("1366x820", "390x844");
  for (const spec of sizes) assert.match(spec, /^\d{3,4}x\d{3,4}$/);
  await withFixture(async () => {
    const browser = await chromium.launch({
      executablePath: CHROME,
      headless: true,
      args: [
        "--disable-background-networking",
        "--disable-sync",
        "--no-first-run",
        "--disable-default-apps",
        "--no-proxy-server",
        "--host-resolver-rules=MAP * ~NOTFOUND,EXCLUDE 127.0.0.1",
      ],
    });
    try {
      for (const spec of sizes) await run(browser, spec);
    } finally {
      await browser.close();
    }
  });
  console.log("Stopped the isolated app and removed its temporary storage.");
}
main().catch((err) => {
  console.error(String(err.message).slice(0, 300));
  process.exitCode = 1;
});
