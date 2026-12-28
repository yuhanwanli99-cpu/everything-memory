"use strict";
// NODE_PATH should contain playwright-core. No live service, browser profile or credentials.
// node tests/layers_e2e.cjs [1366x820 390x844 320x568]
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const {chromium} = require("playwright-core");
const WEB = path.resolve(__dirname, "../web");
const CHROME = process.env.CHROME_PATH || [
  "C:/Program Files/Google/Chrome/Application/chrome.exe",
  "C:/Program Files (x86)/Google/Chrome/Application/chrome.exe",
  "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", "/usr/bin/google-chrome", "/usr/bin/chromium"
].find(p => fs.existsSync(p));
const ORIGIN = "https://layers.test";
const now = new Date().toISOString();
const account = "a".repeat(64), group = "b".repeat(64), speaker = "c".repeat(64);
const key = {account, group};
const official = {account: "d".repeat(64), group};
const quote = "读书会周六在东门集合。<img src=x onerror=alert(1)>";
const record = {id: 4, version: 2, kind: "note", actor: "owner", text: "我喜欢先说结论。", source: "网页对话原话", created_at: now};

function fixture() {
  const base = {latest: now, received: 2, failed: 0, queued: 0, done: 1, enabled: 1};
  const candidate = {...record, kind: "candidate", scope: "personal"};
  const excerpt = {...key, speaker, id: 1, kind: "group", text: "读书会周六在东门集合。", quote, created_at: now};
  return {
    personal: [record],
    social: [
      excerpt, {...excerpt, ...official, id: 2, text: "体育馆的地址有变。", quote: "体育馆的地址有变。"},
      {id: 3, kind: "relation", record_id: 4, text: "甲的同事是乙", source: "已确认人物关系", created_at: now}
    ],
    persona: [candidate, {...candidate, id: 5, text: "用短句"}],
    official_available: true, official_enabled: false,
    groups: [{...base, ...key, official: 0}, {...base, ...official, official: 1}],
    queue: {pending: 1, processing: 0, failed: 1, skipped: 0, done: 2}
  };
}

async function exercise(browser, width, height) {
  const mobile = width <= 600;
  const context = await browser.newContext({viewport: {width, height}, hasTouch: mobile,
    isMobile: mobile, colorScheme: width === 390 ? "dark" : "light", serviceWorkers: "block"});
  context.setDefaultTimeout(5000);
  const errors = [], posts = [], data = fixture();
  let failRead = false, failWrite = false;
  await context.route("**/*", async route => {
    const req = route.request(), url = new URL(req.url()), pathname = url.pathname;
    try {
      assert.equal(url.origin, ORIGIN);
      if (req.method() === "POST") {
        assert.equal(pathname, "/api/layers");
        const p = req.postDataJSON();
        posts.push(p);
        if (failWrite) return route.fulfill({status: 409, json: {detail: "请核对来源。"}});
        if (p.action === "official") data.official_enabled = p.enabled;
        if (p.action === "switch") data.groups.find(g => g.account === p.account && g.group === p.group).enabled = Number(p.enabled);
        if (p.action === "forget_group") data.social = data.social.filter(s => s.id !== p.id);
        if (p.action === "forget_scope") {
          data.social = data.social.filter(s => s.account !== p.account);
          data.groups.find(g => g.account === p.account).enabled = 0;
        }
        if (p.action === "add") data.persona.push({...p, kind: "style", id: 100 + posts.length, source: "手动设定", created_at: now});
        if (["confirm", "dismiss", "delete"].includes(p.action)) data.persona = data.persona.filter(item => item.id !== p.id);
        if (p.action === "retry") data.queue.failed = 0;
        return route.fulfill({json: {ok: true, retried: 1}});
      }
      assert.equal(req.method(), "GET");
      if (pathname === "/api/status") return route.fulfill({json: {count: 1, chat: {ready: true, model: "offline", local: true},
        qq: {state: "connected", mode: "open", bot_name: "测试机器人"}}});
      if (pathname === "/api/chats") return route.fulfill({json: {items: []}});
      if (pathname === "/api/memories/4") return route.fulfill({json: {record}});
      if (pathname === "/api/layers") {
        if (failRead) return route.fulfill({status: 503, json: {detail: "暂时不可用。"}});
        const q = url.searchParams.get("q") || "";
        const filtered = {...data};
        for (const layer of ["personal", "social", "persona"]) filtered[layer] = data[layer].filter(r => r.text.includes(q));
        return route.fulfill({json: filtered});
      }
      const file = pathname === "/" ? "index.html" : pathname.slice(1);
      assert(["index.html", "style.css", "workspace.css", "brand.svg", "scene.svg", "app.js", "workspace.js"].includes(file), pathname);
      return route.fulfill({path: path.join(WEB, file)});
    } catch (e) {
      errors.push(e.message);
      await route.abort().catch(() => {});
    }
  });
  const page = await context.newPage();
  page.on("pageerror", e => errors.push(e.message));
  const $ = selector => page.locator(selector);
  const press = node => mobile ? node.tap() : node.click();
  const button = (name, root = $("#layers-content")) => press(root.getByRole("button", {name, exact: true}));
  const modal = name => button(name, $("#sheet"));
  const tab = key => press($('[data-layer="' + key + '"]'));
  const row = (text, index = 0) => $(".ly-item").filter({hasText: text}).nth(index);
  const wait = () => $("#layers-content:not([inert])").waitFor();
  const check = async body => {
    await wait();
    assert.deepEqual(posts.at(-1), body);
    assert.deepEqual(errors, []);
  };
  const layout = async () => {
    const failures = await page.evaluate(() => {
      const notes = [], limit = document.documentElement.clientWidth;
      for (const item of document.querySelectorAll("body,#layers,#layers-tabs,#layers-content,.ly-item,.ly-actions,.ly-style-form,#sheet[open],#sheet-body,#sheet-footer")) {
        const r = item.getBoundingClientRect();
        if (r.width && (r.left < -2 || r.right > limit + 2 || item.scrollWidth > item.clientWidth + 2)) {
          notes.push([item.id || item.className, r.right, item.scrollWidth - item.clientWidth]);
        }
      }
      return notes;
    });
    assert.deepEqual(failures, []);
    assert.doesNotMatch(await $("#layers").innerHTML() + await $("#sheet").innerHTML(), /[a-f0-9]{64}/);
    assert.deepEqual(errors, []);
  };
  async function add(target, text) {
    await layout();
    await $('#sheet [name="style"]').fill(text);
    await modal("保存风格");
    await check({action: "add", ...target, text});
  }
  try {
    await page.goto(ORIGIN + "/#layers");
    await row("我喜欢").waitFor();
    await layout();
    assert.equal(await $('nav a[href="#layers"]').getAttribute("aria-current"), "page");
    await button("查看来源");
    await $("#sheet .original").waitFor();
    await press($('#sheet [data-action="close-sheet"]'));
    await $("#layers-query").fill("读书会");
    await $(".ly-empty").waitFor();
    await tab("social");
    assert.equal(await $(".ly-item").count(), 1);
    await press($(".ly-source summary"));
    assert.equal(await $("blockquote").innerText(), quote);
    assert.equal(await $("blockquote img").count(), 0);
    await $("#layers-query").fill("");
    await row("已确认人物关系").waitFor();
    assert.match(await row("体育馆").innerText(), /官方 QQ 群 @/);
    await layout();
    await button("添加本群风格", row("读书会"));
    await add({scope: "group", ...key}, "指定本群风格");
    await button("添加成员风格", row("读书会"));
    await add({scope: "speaker", ...key, speaker}, "指定成员风格");
    await button("清除这条", row("体育馆"));
    await modal("确认清除");
    await check({action: "forget_group", id: 2});
    await tab("persona");
    await layout();
    await button("确认为主人偏好", row("我喜欢"));
    await check({action: "confirm", id: 4, version: 2});
    await button("忽略", row("用短句"));
    await check({action: "dismiss", id: 5, version: 2});
    await button("添加风格");
    await add({scope: "personal"}, "主人的交流风格");
    const id = data.persona.at(-1).id;
    await button("删除风格", row("主人的交流风格"));
    failWrite = true;
    await modal("确认删除");
    await $("#sheet-error").waitFor();
    assert.equal(await $("#sheet-error").innerText(), "请核对来源。");
    failWrite = false;
    await modal("确认删除");
    await check({action: "delete", id});
    await tab("intake");
    await $("#layers-status").waitFor({state: "hidden"});
    await layout();
    await button("开启群 @ 收件");
    await modal("确认开启");
    await check({action: "official", enabled: true});
    await button("关闭群 @ 收件");
    await check({action: "official", enabled: false});
    await button("重试失败任务");
    await check({action: "retry"});
    assert(await $("#layers-content").getByText("重试失败任务").isDisabled());
    for (const enabled of [false, true]) {
      await button(enabled ? "恢复本群" : "暂停本群", row("龙魂群聊"));
      await check({action: "switch", ...key, enabled});
    }
    await button("清空并暂停", row("龙魂群聊"));
    await layout();
    assert.match(await $("#sheet-body").innerText(), /无法撤销/);
    await modal("取消");
    assert.equal(posts.at(-1).action, "switch");
    await button("清空并暂停", row("龙魂群聊"));
    await modal("确认清空并暂停");
    await check({action: "forget_scope", ...key, confirm: true});
    failRead = true;
    await press($("#layers-refresh"));
    await $("#layers-status button").waitFor();
    failRead = false;
    data.official_available = false;
    await press($("#layers-status button"));
    await $(".ly-stats").waitFor();
    assert(await $("#layers-content").getByText("开启群 @ 收件").isDisabled());
    await layout();
    console.log("OK layers " + width + "x" + height + ", " + posts.length + " isolated writes");
  } catch (e) {
    console.error({width, height, errors, posts: posts.map(p => p.action)});
    throw e;
  } finally {
    await context.close();
  }
}
(async () => {
  const browser = await chromium.launch({executablePath: CHROME, headless: true,
    args: ["--disable-background-networking", "--disable-sync"]});
  try {
    const sizes = process.argv.length > 2 ? process.argv.slice(2) : ["1366x820", "390x844", "320x568"];
    for (const size of sizes) await exercise(browser, ...size.split("x").map(Number));
  } finally {
    await browser.close();
  }
})().catch(e => {console.error(e); process.exitCode = 1;});
