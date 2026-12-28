"use strict";
// NODE_PATH should include playwright-core. Every HTTP request is handled by this fixture.
// node tests/topics_e2e.cjs [1366x820 390x844 320x568]
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const {chromium} = require("playwright-core");
const WEB = path.resolve(__dirname, "../web");
const CHROME = process.env.CHROME_PATH || [
  "C:/Program Files/Google/Chrome/Application/chrome.exe",
  "C:/Program Files (x86)/Google/Chrome/Application/chrome.exe",
  "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", "/usr/bin/google-chrome", "/usr/bin/chromium"
].find(file => fs.existsSync(file));
const ORIGIN = "https://topics.test";
const now = new Date().toISOString();
const key = {account: "a".repeat(64), group: "b".repeat(64), official: false};
const social = {kind: "group", ...key, id: 18, speaker: "c".repeat(64), quote: "引用", text: "摘录", created_at: now};
const first = {id: 3, member: 1, text: "茶会改周五？\n<img src=x onerror=alert(1)>", created_at: now, full: true};
const second = {...first, id: 6, member: 2, text: "周五可以。"};
const topic = {kind: "topic", ...key, id: 10, title: "茶会时间", summary: "两人讨论茶会是否改在周五。",
  first_at: now, last_at: now, created_at: now, member_count: 2, source_count: 2};
const relation = {...topic, kind: "relation", id: 12, title: "活动分工", official: true,
  summary: "成员 1 和成员 2 可能共同筹办活动。"};

async function exercise(browser, width, height) {
  const mobile = width <= 600;
  const context = await browser.newContext({viewport: {width, height}, hasTouch: mobile, isMobile: mobile,
    colorScheme: width === 390 ? "dark" : "light", serviceWorkers: "block"});
  context.setDefaultTimeout(5000);
  const errors = [], posts = [], reads = [], originalQueries = [];
  const memberReads = [], memberAction = "查看此人在本群的发言";
  let memberFault = null, memberGate = null;
  let ready = true, detailError = true, postError = false;
  const secondary = {available: true, paired: false, pending: false, owner_tail: "0234", groups: 3, candidate: "", candidate_at: ""};
  let supported = true;
  const candidate = "f".repeat(32);
  const stats = {waiting: 2, processing: 1, failed: 1, done: 50, originals: 51};
  let topics = [relation, topic];
  let sources = Array.from({length: 51}, (_, i) => ({...key, ...first, id: 51 - i, text: "记录第" + (51 - i) + "条"}));
  sources[1].group = "d".repeat(64); // Member 1 may recur in another group or on another page.
  sources[2].full = false;
  await context.route("**/*", async route => {
    const req = route.request(), url = new URL(req.url()), p = url.pathname, params = url.searchParams;
    const json = data => route.fulfill({json: data});
    try {
      assert.equal(url.origin, ORIGIN);
      if (p === "/api/secondary") {
        if (!supported) return route.fulfill({status: 404, json: {detail: "not available"}});
        if (req.method() === "POST") {
          const b = req.postDataJSON();
          posts.push(b);
          assert.deepEqual(b, secondary.paired ? {action: "revoke", confirm: true} : {action: "approve", candidate, confirm: true});
          Object.assign(secondary, {pending: false, paired: !secondary.paired, candidate: ""});
        }
        return json(secondary);
      }
      if (req.method() === "POST") {
        assert.equal(p, "/api/topics");
        const b = req.postDataJSON();
        posts.push(b);
        if (postError) return route.fulfill({status: 409, json: {detail: "请刷新后重试。"}});
        if (b.action === "flush") stats.waiting = 0;
        else if (b.action === "retry") stats.failed = 0;
        else if (b.action === "delete") topics = topics.filter(t => t.id !== b.id);
        else if (b.action === "forget_source") sources = sources.filter(t => t.id !== b.id);
        else assert.fail("unexpected write");
        return json({ok: true, count: 1});
      }
      assert.equal(req.method(), "GET");
      if (p === "/api/history") return route.fulfill({status: 404, json: {detail: "not available"}});
      if (p === "/api/status") return json({count: 1, chat: {ready: true, model: "offline", local: true},
        qq: {state: "connected", mode: "open", bot_name: "离线测试机器人"}});
      if (p === "/api/chats") return json({items: []});
      if (p === "/api/layers") return json({groups: [key], social: [social, {...social, id: 19, text: "旧记录"}],
        personal: [], persona: []});
      if (p.startsWith("/api/topics")) reads.push(p);
      if (p === "/api/topics") {
        const kind = params.get("kind");
        assert(["all", "topic", "relation"].includes(kind));
        return json({stats, ready, items: topics.filter(t => (kind === "all" || t.kind === kind)
          && t.title.includes(params.get("q")))});
      }
      if (p === "/api/topics/10") {
        if (detailError) return route.fulfill({status: 503, json: {detail: "临时不可用。"}});
        return json({item: topic, sources: [first, second]});
      }
      if (p === "/api/topics/source/18") return json({source: first});
      if (p === "/api/topics/source/19") return json({source: {...first, member: null, full: false, text: "旧摘录"}});
      if (/^\/api\/topics\/originals\/by-source\/\d+$/.test(p)) {
        const id = Number(p.split("/").at(-1)), q = params.get("q") || "", before = params.get("before");
        assert([...params.keys()].every(k => ["q", "before"].includes(k)));
        assert.doesNotMatch(req.url(), /[a-f0-9]{64}/);
        memberReads.push({id, q, before});
        const gate = memberGate;
        memberGate = null;
        if (gate) await gate;
        if (typeof memberFault === "number") return route.fulfill({status: memberFault, json: {detail: "示例错误"}});
        const rows = id === second.id ? [...Array.from({length: 51}, (_, i) => ({
          ...second, id: 151 - i, text: "示例发言第" + (51 - i) + "条", full: i !== 1
        })), second] : [id === first.id ? first : {...first, id, text: "独立出处"}];
        const filtered = rows.filter(r => r.text.includes(q) && (!before || r.id < Number(before)));
        return json({source_id: memberFault === "mismatch" ? id + 1 : id,
          items: filtered.slice(0, 50), has_more: filtered.length > 50});
      }
      if (p === "/api/topics/originals") {
        originalQueries.push({q: params.get("q"), before: params.get("before")});
        const before = Number(params.get("before")) || Infinity;
        const items = sources.filter(s => s.id < before && s.text.includes(params.get("q")));
        return json({items: items.slice(0, 50), has_more: items.length > 50});
      }
      const file = p === "/" ? "index.html" : p.slice(1);
      assert(["index.html", "style.css", "workspace.css", "brand.svg", "scene.svg", "app.js", "workspace.js"].includes(file), p);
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
  const button = (name, scope = $("#layers")) => press(scope.getByRole("button", {name, exact: true}));
  const modal = name => button(name, $("#sheet"));
  const memberQuery = $(".ly-member-query"), memberList = $(".ly-member-results");
  const memberMatch = text => memberList.getByText(text, {exact: true}).waitFor();
  const row = text => $(".ly-item").filter({hasText: text});
  const tab = key => press($('[data-layer="' + key + '"]'));
  const check = async body => {
    await $("#layers-content:not([inert])").waitFor();
    assert.deepEqual(posts.at(-1), body);
    assert.deepEqual(errors, []);
  };
  const layout = async () => {
    assert.deepEqual(await page.evaluate(() => Array.from(document.querySelectorAll(
      "#layers,#layers-tabs,#topics-kinds,#layers-content,.ly-item,.ly-evidence,.ly-message,.ly-actions,.ly-pager,#sheet[open],#sheet-body,.qq-secondary,.qq-owner-actions"))
      .filter(el => el.scrollWidth > el.clientWidth + 2 || el.getBoundingClientRect().right > innerWidth + 2)
      .map(el => el.id || el.className)), []);
    assert.doesNotMatch(await $("#layers").innerHTML() + await $("#sheet").innerHTML(), /[a-f0-9]{64}/);
    assert.equal(await $("#layers img").count(), 0);
    assert.deepEqual(errors, []);
  };
  try {
    await page.goto(ORIGIN + "/#layers");
    await $(".ly-empty").waitFor();
    await tab("social");
    assert.equal(reads.length, 0);
    await button("查看原文", row("旧记录"));
    await row("无完整原文").waitFor();
    await button("查看原文", row("摘录").first());
    await row("茶会改周五").waitFor();
    assert.equal(await $("#layers").getByText(memberAction).count(), 0);
    await layout();
    await $("#layers-query").fill("个人关键词");
    await tab("topics");
    await row("活动分工").waitFor();
    assert.equal(await $("#layers-query").inputValue(), "");
    assert.match(await row("活动分工").innerText(), /待核实/);
    assert.match(await row("活动分工").innerText(), /官方 QQ 群 @/);
    assert.equal(reads.filter(p => p === "/api/topics/10").length, 0);
    await button("查看 2 条原文", row("茶会时间"));
    await $(".ly-evidence").filter({hasText: "临时不可用"}).waitFor();
    detailError = false;
    await button("重试", $(".ly-evidence").filter({hasText: "临时不可用"}));
    await $(".ly-message").nth(1).waitFor();
    assert.equal(await $(".ly-evidence blockquote").first().innerText(), first.text);
    assert.match(await row("茶会时间").innerText(), /归纳内成员 2/);
    assert.match(await row("茶会时间").locator(".ly-evidence").innerText(), /同号可能是不同人/);
    await layout();
    assert.equal(memberReads.length, 0);
    await button(memberAction, $(".ly-evidence .ly-message").nth(1));
    await memberMatch("示例发言第51条");
    assert.deepEqual(memberReads.at(-1), {id: 6, q: "", before: null});
    assert.match(await memberList.innerText(), /旧摘录 · 无完整原文/);
    assert.doesNotMatch(await memberList.innerText(), /删除|成员|查看此人/);
    await layout();
    await memberQuery.fill("示例发言");
    await memberMatch("示例发言第51条");
    await modal("更早记录");
    await memberMatch("示例发言第1条");
    assert.deepEqual(memberReads.at(-1), {id: 6, q: "示例发言", before: "102"});
    await modal("刷新");
    await memberMatch("示例发言第1条");
    assert.equal(await memberQuery.inputValue(), "示例发言");
    await modal("较新记录");
    await memberMatch("示例发言第51条");
    await page.evaluate(() => {
      const old = document.querySelector(".ly-member-results .ly-pager button:last-child");
      const field = document.querySelector(".ly-member-query");
      field.value = "周五";
      field.dispatchEvent(new Event("input", {bubbles: true}));
      old.click();
    });
    await memberMatch(second.text);
    await memberMatch("所选原文");
    assert.deepEqual(memberReads.at(-1), {id: 6, q: "周五", before: null});
    for (const [fault, message] of [["mismatch", "无法核对"], [400, "无法查证"], [404, "原文已删除"]]) {
      memberFault = fault;
      await modal("刷新");
      await $("#sheet [role=status]").filter({hasText: message}).waitFor();
      assert.equal(await memberList.locator("blockquote").count(), 0);
      assert.equal(originalQueries.length, 0);
    }
    memberFault = null;
    // A delayed response from the first source must not replace a different dialog.
    let release;
    memberGate = new Promise(resolve => { release = resolve; });
    const delayed = r => r.url().includes("/by-source/6?");
    const started = page.waitForRequest(delayed), finished = page.waitForResponse(delayed);
    await modal("刷新");
    await started;
    await modal("返回原文");
    await button(memberAction, $(".ly-evidence .ly-message").first());
    await memberMatch(first.text);
    release();
    await finished;
    await layout();
    assert.equal(await memberList.locator("blockquote").innerText(), first.text);
    assert.equal(await memberList.locator("img").count(), 0);
    await page.keyboard.press("Escape");
    await $("#sheet").waitFor({state: "hidden"});
    assert.equal(await $(".ly-evidence .ly-message").count(), 2);
    await button("删除原文", $(".ly-message").nth(1));
    assert.match(await $("#sheet-body").innerText(), /所有归纳/);
    await modal("取消");
    await button("收起原文");
    assert.equal(await $(".ly-message").count(), 0);
    assert.equal(posts.length, 0);
    await button("重试失败项");
    await check({action: "retry"});
    await button("立即归纳");
    await modal("确认归纳");
    await check({action: "flush"});
    await button("人物关系");
    await row("活动分工").waitFor();
    assert.equal(await $(".ly-topic").count(), 1);
    await button("话题");
    await row("茶会时间").waitFor();
    await $("#layers-query").fill("找不到的话题");
    await $(".ly-empty").waitFor();
    await $("#layers-query").fill("茶会");
    await button("删除归纳");
    await layout();
    postError = true;
    await modal("确认删除归纳");
    await $("#sheet-error").waitFor();
    postError = false;
    await modal("确认删除归纳");
    await check({action: "delete", id: 10, confirm: true});
    await button("原文");
    await $(".ly-empty").waitFor();
    await $("#layers-query").fill("");
    await $(".ly-pager").waitFor();
    assert.match(await $("#layers-content").innerText(), /翻页、搜索或刷新后会重新编号/);
    assert.equal(await row("记录第49条").getByText(memberAction).count(), 0);
    for (const n of [51, 50, 6]) assert.match(await row("记录第" + n + "条").innerText(), /本页同群成员 1/);
    await layout();
    await button("更早记录");
    await row("记录第1条").waitFor();
    assert.match(await row("记录第1条").innerText(), /本页同群成员 1/);
    assert.equal(await row("记录第51条").count(), 0);
    await button("较新记录");
    await row("记录第51条").waitFor();
    // Force input and a stale click in one event loop turn, before the debounce can finish.
    const blocked = await page.evaluate(() => {
      const older = document.querySelector(".ly-pager button:last-child");
      const query = document.getElementById("layers-query");
      query.value = "第38条";
      query.dispatchEvent(new Event("input", {bubbles: true}));
      const disabled = older.disabled || !older.isConnected;
      older.click();
      return disabled;
    });
    assert.equal(blocked, true);
    await row("记录第51条").waitFor({state: "detached"});
    await row("记录第38条").waitFor();
    assert.deepEqual(originalQueries.filter(q => q.q === "第38条"), [{q: "第38条", before: null}]);
    const priorPosts = posts.length;
    await button(memberAction, row("记录第38条"));
    await memberMatch("独立出处");
    assert.deepEqual(memberReads.at(-1), {id: 38, q: "", before: null});
    await memberQuery.fill("不存在");
    await $("#sheet [role=status]").filter({hasText: "没有匹配"}).waitFor();
    await modal("返回原文");
    assert.equal(await $("#layers-query").inputValue(), "第38条");
    await button(memberAction, row("记录第38条"));
    await memberMatch("独立出处");
    await page.evaluate(() => { location.hash = "chat"; });
    await $("#sheet").waitFor({state: "hidden"});
    await page.evaluate(() => { location.hash = "layers"; });
    await row("记录第38条").waitFor();
    assert.equal(await memberList.count(), 0);
    assert.equal(await $("#layers-query").inputValue(), "第38条");
    assert.equal(posts.length, priorPosts);
    await button("删除原文");
    await modal("确认删除原文");
    await check({action: "forget_source", id: 38, confirm: true});
    ready = false;
    await button("全部归纳");
    await $(".ly-unavailable").waitFor();
    await tab("social");
    await row("旧记录").waitFor();
    assert.equal(await $("#layers-query").inputValue(), "个人关键词");
    await layout();
    const writes = posts.length;
    const secondaryText = text => $(".qq-secondary").getByText(text, {exact: false});
    await page.goto(ORIGIN + "/#qq");
    await secondaryText("等待主号私聊").waitFor();
    await $("#sheet").getByText("离线测试机器人", {exact: true}).waitFor();
    await secondaryText("获准的 3 个群").waitFor();
    Object.assign(secondary, {pending: true, candidate, candidate_at: now});
    await modal("刷新状态");
    await modal("核对主号");
    assert.match(await $(".qq-secondary").innerText(), /尾号 0234.*发来私聊/);
    assert(!(await $("#sheet").innerHTML()).includes(candidate));
    await layout();
    await modal("取消");
    assert.equal(posts.length, writes);
    await modal("核对主号");
    await modal("确认授权主号");
    await secondaryText("主号已确认").waitFor();
    await modal("撤销主号授权");
    assert.equal(posts.length, writes + 1);
    await modal("确认撤销");
    await secondaryText("等待主号私聊").waitFor();
    assert.equal(posts.length, writes + 2);
    secondary.available = false;
    await modal("刷新状态");
    await secondaryText("尚未配置").waitFor();
    supported = false;
    await modal("刷新状态");
    await $(".qq-secondary").waitFor({state: "hidden"});
    await $("#sheet").getByText("离线测试机器人", {exact: true}).waitFor();
    await layout();
    console.log("OK topics " + width + "x" + height + ", " + posts.length + " isolated writes");
  } catch (e) {
    console.error({width, height, errors, reads, posts});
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
