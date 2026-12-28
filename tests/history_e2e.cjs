"use strict";
// node tests/history_e2e.cjs [1366x820 390x844 320x568]
// Use synthetic data only. No network request leaves the Playwright fixture.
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
const ORIGIN = "https://history.test";
const now = "2026-12-01T09:00:00Z";
const key = {account: "a".repeat(64), group: "b".repeat(64), official: false};
const social = {...key, id: 18, kind: "group", speaker: "c".repeat(64), quote: "引用", text: "摘录", created_at: now};
const first = {id: 3, member: 1, text: "茶会改周五？", created_at: now, full: true, history: true,
  original_at: "2024-05-01T01:00:00Z"};
const second = {id: 4, member: 2, text: "周五可以。", created_at: now, full: true, history: false, original_at: null};
const topic = {...key, kind: "topic", id: 10, title: "茶会时间", summary: "两人讨论茶会是否改在周五。",
  first_at: first.original_at, last_at: now, created_at: now, member_count: 2, source_count: 2};

async function exercise(browser, width, height) {
  const mobile = width <= 600;
  const context = await browser.newContext({viewport: {width, height}, hasTouch: mobile, isMobile: mobile,
    colorScheme: width === 390 ? "dark" : "light", serviceWorkers: "block", timezoneId: "America/Los_Angeles"});
  context.setDefaultTimeout(5000);
  const errors = [], posts = [];
  let unavailable = false, historyReads = 0;
  const coverage = {history_first_at: first.original_at, history_last_at: "2026-12-01T16:00:01.000003Z",
    history_groups: 6, history_live: 663, history_checked: 7890, history_single: 103,
    history_review: 11, history_review_failed: 1};
  const state = {enabled: true, run_id: 3, updated_at: now, phase: "running", groups: 8, finished: 3, paused: 0,
    errors: 1, pages: 798, scanned: 12345, accepted: 10324, duplicate: 2000, filtered: 17, conflict: 1, forgotten: 3,
    history_originals: 10987, history_waiting: 655, history_processed: 10330, history_failed: 2,
    history_topics: 360, history_relations: 28, ...coverage};
  await context.route("**/*", async route => {
    const req = route.request(), url = new URL(req.url()), p = url.pathname;
    const json = (data, status = 200) => route.fulfill({json: data, status});
    try {
      assert.equal(url.origin, ORIGIN);
      if (req.method() === "POST") {
        assert.equal(p, "/api/history");
        const body = req.postDataJSON();
        posts.push(body);
        if (body.run_id !== state.run_id) return json({detail: "扫描任务已更新，请刷新后重试。"}, 409);
        assert(["pause", "resume", "rescan"].includes(body.action));
        if (body.action === "rescan") Object.assign(state, {phase: "waiting", run_id: state.run_id + 1,
          updated_at: null, groups: 0, finished: 0, accepted: 0, duplicate: 0});
        state.enabled = body.action !== "pause";
        return json(state);
      }
      assert.equal(req.method(), "GET");
      if (p === "/api/history") {
        historyReads++;
        if (unavailable) return json({detail: "暂不可用。"}, 503);
        return json(state);
      }
      if (p === "/api/status") return json({count: 1, chat: {ready: true, model: "offline", local: true},
        qq: {state: "connected", mode: "open", bot_name: "离线测试机器人"}});
      if (p === "/api/chats") return json({items: []});
      if (p === "/api/layers") return json({groups: [{...key, enabled: true, received: 2, queued: 0, done: 1, failed: 0}],
        social: [social], personal: [], persona: [], queue: {pending: 0, processing: 0, failed: 0, skipped: 1, done: 1}});
      if (p === "/api/topics") return json({items: state.history_topics ? [topic] : [], ready: true,
        stats: {waiting: 2, processing: 1, failed: 1, done: 50, originals: 51}});
      if (p === "/api/topics/10") return json({item: topic, sources: [first, second]});
      if (p === "/api/topics/source/18") return json({source: first});
      if (p === "/api/topics/originals") return json({items: [{...first, ...key}], has_more: false});
      const file = p === "/" ? "index.html" : p.slice(1);
      assert(["index.html", "style.css", "workspace.css", "brand.svg", "scene.svg", "app.js", "workspace.js"].includes(file), p);
      return route.fulfill({path: path.join(WEB, file)});
    } catch (e) {
      errors.push(e.message);
      await route.abort().catch(() => {});
    }
  });
  const page = await context.newPage();
  await page.clock.install({time: new Date(now)});
  page.on("pageerror", e => errors.push(e.message));
  const $ = selector => page.locator(selector);
  const press = node => mobile ? node.tap() : node.click();
  const button = (name, scope = $("#layers")) => press(scope.getByRole("button", {name, exact: true}));
  const modal = name => button(name, $("#sheet"));
  const phase = text => $("#history-phase").filter({hasText: text}).waitFor();
  const refresh = () => page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
  const checkSource = async () => {
    await $(".ly-message").first().waitFor();
    assert.match(await $(".ly-message").first().innerText(), /历史导入\s*发言于 2024/);
  };
  const layout = async () => {
    assert.deepEqual(await page.evaluate(() => Array.from(document.querySelectorAll(
      "#layers,#group-history,#group-history *,.ly-message,.ly-evidence,#sheet[open],#sheet-body"))
      .filter(el => el.clientWidth && (el.scrollWidth > el.clientWidth + 2 || el.getBoundingClientRect().right > innerWidth + 2))
      .map(el => el.id || el.className)), []);
    assert.doesNotMatch(await $("#layers").innerHTML() + await $("#sheet").innerHTML(), /[a-f0-9]{64}/);
    assert.deepEqual(errors, []);
  };
  try {
    await page.goto(ORIGIN + "/#layers");
    await $(".ly-empty").waitFor();
    assert.equal(historyReads, 0);
    await press($('[data-layer="topics"]'));
    await phase("扫描中");
    assert.match(await $("#history-groups").innerText(), /3 \/ 8/);
    assert.match(await $("#history-imported").innerText(), /10,324.*2,000/);
    assert.match(await $("#history-saved").innerText(), /库中已有 10,987 条原文.*6 个群/);
    assert.equal(await $("#history-days").innerText(), "2024/05/01 至 2026/12/02（北京时间）");
    assert(await $("#history-analysis").isHidden());
    assert(await $("#history-no-notes").isHidden());
    assert.equal(await $("#history-progress").evaluate(el => el.value / el.max), 3 / 8);
    await layout();
    await press($("#group-history summary"));
    assert.match(await $("#history-scan").innerText(), /798.*12,345.*异常 1/);
    assert.match(await $("#history-skips").innerText(), /过滤 17.*冲突 1.*遗忘 3/);
    assert.match(await $("#history-queue").innerText(), /10,987.*10,330.*含跳过.*655.*失败 2/);
    assert.match(await $("#history-notes").innerText(), /话题 360.*人物关系线索 28/);
    assert.match(await $("#history-range").textContent(), /北京时间.*2024\/05\/01 09:00:00 至 2026\/12\/02 00:00:01/);
    assert.match(await $("#history-live").innerText(), /实时收件重合 663 条/);
    assert.match(await $("#history-analysis-counts").textContent(), /多条归纳 7,890 条.*选摘入库 103 条.*处理中 11 条.*失败 1 条/);
    await button("查看 2 条原文");
    await checkSource();
    assert.match(await $(".ly-message").nth(1).innerText(), /收录于 2026/);
    await layout();
    await button("暂停拉取");
    assert.match(await $("#sheet-body").innerText(), /实时收件/);
    await modal("取消");
    assert.deepEqual(posts, []);
    await button("暂停拉取");
    await modal("确认暂停拉取");
    await phase("已暂停");
    assert.deepEqual(posts.at(-1), {action: "pause", run_id: 3, confirm: true});
    await button("继续拉取");
    await modal("确认继续拉取");
    await phase("扫描中");
    assert.deepEqual(posts.at(-1), {action: "resume", run_id: 3, confirm: true});
    state.hold = "主备同步正在追赶，暂缓新页 <img src=x>";
    await refresh();
    await phase("暂缓扫描");
    assert.match(await $("#history-hold").innerText(), /暂缓新页 <img src=x>.*自动继续/);
    assert.equal(await $("#history-hold img").count(), 0);
    assert.equal(await $("#history-actions").innerText(), "暂停拉取");
    await layout();
    state.hold = "主备同步正在追赶，暂缓新页，恢复后自动继续。";
    await refresh();
    await $("#history-info").getByText(state.hold, {exact: true}).waitFor();
    state.hold = "";
    state.phase = "complete";
    await refresh();
    await phase("扫描完成 · 归纳中");
    assert(await $("#history-hold").isHidden());
    await checkSource();
    assert(await $("#history-queue").isVisible());
    await button("重新扫描");
    assert.match(await $("#sheet-body").innerText(), /已有资料会保留，重复消息会跳过/);
    await modal("确认重新扫描");
    await phase("等待扫描");
    assert.deepEqual(posts.at(-1), {action: "rescan", run_id: 3, confirm: true});
    assert(await $("#history-progress").isHidden());
    assert.match(await $("#history-imported").innerText(), /本次新增 0 条/);
    assert.match(await $("#history-saved").innerText(), /库中已有 10,987 条原文/);
    assert.equal(await $("#history-updated").textContent(), "");
    await layout();
    await button("重新扫描");
    Object.assign(state, {run_id: 5, phase: "partial"});
    await modal("确认重新扫描");
    await $("#sheet-error").waitFor();
    assert.deepEqual(posts.at(-1), {action: "rescan", run_id: 4, confirm: true});
    await modal("取消");
    await phase("部分完成");
    unavailable = true;
    await refresh();
    await phase("进度暂不可用");
    unavailable = false;
    state.phase = "error";
    await button("重试读取");
    await phase("扫描失败");
    await checkSource();
    // A new backend may still be selecting isolated quotes after all multi-message work is done.
    Object.assign(state, {phase: "complete", groups: 1, finished: 1, duplicate: 2, history_groups: 1,
      history_originals: 2, history_waiting: 0, history_processed: 2, history_failed: 0, history_topics: 0,
      history_relations: 0, history_last_at: first.original_at, history_review: 2, history_checked: 0,
      history_single: 0, history_live: 0, history_review_failed: 0});
    await refresh();
    await phase("扫描完成 · 选摘中");
    assert.equal(await $("#history-days").innerText(), "2024/05/01（北京时间）");
    assert(await $("#history-originals").isVisible());
    const beforePoll = historyReads;
    Object.assign(state, {history_review: 0, history_single: 1});
    await page.clock.fastForward(10001);
    await $("#history-phase").getByText("扫描完成", {exact: true}).waitFor();
    assert(historyReads > beforePoll);
    assert.match(await $("#history-analysis-counts").textContent(), /选摘入库 1 条.*处理中 0 条/);
    await layout();
    // Unknown dates and older servers must not leave previous totals or invalid dates behind.
    Object.assign(state, {phase: "waiting", history_first_at: null, history_last_at: null, history_originals: 0});
    await refresh();
    await phase("等待扫描");
    assert(await $("#history-stock").isHidden());
    assert(await $("#history-range").isHidden());
    for (const field of Object.keys(coverage)) delete state[field];
    Object.assign(state, {phase: "complete", history_originals: 2});
    await refresh();
    await phase("扫描完成");
    assert.equal(await $("#history-saved").innerText(), "库中已有 2 条原文");
    for (const id of ["days", "range", "live", "analysis"]) assert(await $("#history-" + id).isHidden());
    assert.doesNotMatch(await $("#group-history").innerText(), /NaN|undefined|Invalid Date/);
    await $("#layers-query").fill("无匹配结果");
    await $("#layers-content .ly-empty").waitFor();
    await button("核对原文");
    await $(".ly-item.ly-message").waitFor();
    assert.equal(await $("#layers-query").inputValue(), "");
    assert.equal(await $('[data-kind="originals"]').getAttribute("aria-pressed"), "true");
    assert(await $("#history-originals").isHidden());
    await checkSource();
    await press($('[data-layer="social"]'));
    await button("查看原文");
    await checkSource();
    assert(await $("#group-history").isHidden());
    await press($('[data-layer="intake"]'));
    await $("#layers-content").getByText("按群管理", {exact: true}).waitFor();
    assert.match(await $("#layers-content").textContent(), /历史单条选摘会等到恢复本群.*只暂停历史拉取不影响本地任务/);
    assert.equal(posts.length, 4);
    await layout();
    console.log(width + "x" + height + " history controls, progress and citations passed");
  } catch (e) {
    console.error({width, height, errors, posts, historyReads});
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
