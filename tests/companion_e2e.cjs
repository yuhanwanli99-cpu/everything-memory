"use strict";
/*
 * Offline Chromium regression. Set NODE_PATH to a directory containing playwright-core and run
 *   node tests/companion_e2e.cjs [1366x820 390x844 320x568]
 * Optional CHROME_PATH. The fake .test origin is always fulfilled in-process. No real browser
 * profile, service, DB, clipboard, credentials, or QQ account is used.
 */
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const {chromium} = require("playwright-core");

const WEB = path.resolve(__dirname, "..", "web");
const CHROME =
  process.env.CHROME_PATH ||
  [
    "C:/Program Files/Google/Chrome/Application/chrome.exe",
    "C:/Program Files (x86)/Google/Chrome/Application/chrome.exe",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/usr/bin/google-chrome",
    "/usr/bin/chromium",
  ].find((file) => fs.existsSync(file));
const ORIGIN = "https://companion.test";
const CODE = "EVQ1-AAAAAA-BBBBBB-CCCCCC-DDDDDD-1QVE";
const QQ = "b".repeat(32),
  OTHER = "c".repeat(32);
const now = (delta = 0) => new Date(Date.now() + delta).toISOString();
const blank = () => ({
  revision: 0,
  thread_id: null,
  confirmed_at: null,
  pending_thread_id: null,
  expires_at: null,
});
const record = (id, text) => ({
  id,
  text,
  version: 2,
  source: "合成测试",
  kind: "plan",
  actor: "owner",
  is_current: true,
  updated_at: now(),
});

function fixture() {
  const records = [record(1, "我的妹妹叫小雨。"), record(2, "明天要面试。"), record(3, "记得带相机去海边。")];
  const chats = [
    {id: "a".repeat(32), channel: "web", title: "普通网页对话"},
    {id: QQ, channel: "qq", title: "本人测试私聊"},
    {id: OTHER, channel: "qq", title: "待确认的官方 QQ 访客"},
  ].map((chat) => ({...chat, updated_at: now(), turn_count: 1}));
  const care = {
    enabled: true,
    qq_ready: false,
    qq_push: false,
    items: [
      {
        id: 1,
        revision: 1,
        subject: "面试",
        source_id: 2,
        source: records[1].text,
        question: "面试进行得怎么样？",
        state: "pending",
        inbox_only: true,
        due_at: now(-60000),
        asked_at: null,
        delivery: null,
      },
    ],
  };
  const snapshot = {
    revision: 12,
    people: [
      {id: 0, name: "我", aliases: []},
      {id: 1, name: "同名", aliases: ["甲"]},
      {id: 2, name: "同名", aliases: ["乙"]},
    ],
    relations: [],
    identity: blank(),
    care,
    suggestions: [
      {
        subject_id: 0,
        name: "小雨",
        relation: "妹妹",
        record_id: 1,
        version: 2,
        quote: "我的妹妹叫小雨。<img src=invalid>",
      },
    ],
  };
  const calls = [];
  let bad = false;
  function mutate(key, data) {
    const state = snapshot.identity;
    calls.push({key, data});
    if (key.startsWith("identity/") || key === "care/qq") assert.equal(data.revision, state.revision);
    switch (key) {
      case "care/setting":
        care.enabled = data.enabled;
        break;
      case "care/qq":
        assert(care.enabled && state.thread_id);
        care.qq_push = data.enabled;
        break;
      case "care/add": {
        assert.equal(data.expected_version, 2);
        care.items.push({
          id: 2,
          revision: 1,
          subject: data.subject,
          source_id: data.record_id,
          source: records[data.record_id - 1].text,
          state: "pending",
          due_at: now(data.days * 86400000),
          delivery: null,
        });
        break;
      }
      case "care/update": {
        const item = care.items.find((row) => row.id === data.id);
        ++item.revision;
        item.state = {done: "done", dismiss: "dismissed", snooze: "snoozed", reopen: "pending"}[data.action];
        item.inbox_only = false;
        item.due_at = now(data.days ? data.days * 86400000 : -1000);
        break;
      }
      case "person": {
        const person = {id: data.person_id ?? snapshot.people.length, name: data.name, aliases: data.aliases};
        if (data.person_id)
          Object.assign(
            snapshot.people.find((p) => p.id === data.person_id),
            person,
          );
        else snapshot.people.push(person);
        return {ok: true, item: person};
      }
      case "person/remove":
        assert.notEqual(data.id, 0);
        snapshot.people = snapshot.people.filter((p) => p.id !== data.id);
        snapshot.relations = snapshot.relations.filter(
          (r) => r.subject_id !== data.id && r.object_id !== data.id,
        );
        break;
      case "relation":
        assert.equal(data.expected_version, 2);
        assert.notEqual(data.subject_id, data.object_id);
        snapshot.relations = snapshot.relations.filter((r) => r.id !== data.replace_id);
        snapshot.relations.push({...data, id: 7, version: 2, active: true});
        break;
      case "relation/remove":
        snapshot.relations = snapshot.relations.filter((r) => r.id !== data.id);
        break;
      case "identity/begin":
        assert([QQ, OTHER].includes(data.thread_id));
        Object.assign(state, {
          revision: state.revision + 1,
          pending_thread_id: data.thread_id,
          expires_at: now(300000),
        });
        return {ok: true, ...state, code: CODE};
      case "identity/revoke":
        snapshot.identity = {...blank(), revision: state.revision + 1};
        care.qq_push = false;
        break;
      default:
        throw new Error("Unexpected mutation " + key);
    }
    return {ok: true};
  }
  async function reply(route) {
    const req = route.request();
    const u = new URL(req.url());
    assert.equal(u.origin, ORIGIN);
    assert(!req.url().includes(CODE));
    assert(!req.postData()?.includes(CODE));
    const p = u.pathname;
    if (req.method() === "POST") {
      assert(p.startsWith("/api/companion/"));
      const key = p.slice("/api/companion/".length);
      const data = req.postDataJSON();
      const edit = key === "person" && data.person_id != null;
      if ((edit || ["person/remove", "relation/remove"].includes(key)) && data.revision !== snapshot.revision) {
        calls.push({key, data});
        return route.fulfill({status: 409, json: {detail: "人物或关系已变化，请刷新后重新确认。"}});
      }
      if (key === "care/update" && data.revision !== care.items.find((row) => row.id === data.id).revision) {
        calls.push({key, data});
        return route.fulfill({status: 409, json: {detail: "关怀待办已变化，请刷新后重新确认。"}});
      }
      if (["person", "relation", "person/remove", "relation/remove"].includes(key)) ++snapshot.revision;
      return route.fulfill({json: mutate(key, data)});
    }
    assert.equal(req.method(), "GET");
    const file = p === "/" ? "index.html" : p.slice(1);
    if (
      [
        "index.html",
        "style.css",
        "workspace.css",
        "brand.svg",
        "scene.svg",
        "app.js",
        "workspace.js",
      ].includes(file)
    )
      return route.fulfill({path: path.join(WEB, file)});
    if (p === "/api/status")
      return route.fulfill({
        json: {
          count: 3,
          care_due: care.enabled ? 1 : 0,
          chat: {model: "Synthetic", provider: "offline", local: true, ready: true, summary_ready: true},
          qq: {state: "connected", mode: "open", bot_name: "测试机器人"},
        },
      });
    if (p === "/api/chats") return route.fulfill({json: {items: chats}});
    if (p === "/api/chats/" + OTHER) {
      const item = chats.find((c) => c.id === OTHER);
      const slot = {id: 85, user: item.title, assistant: "未保留访客聊天内容。", channel: "qq",
        model: "qq-guest-slot", created_at: item.updated_at, summary_status: "disabled"};
      return route.fulfill({json: {...item, turns: [slot]}});
    }
    if (p === "/api/companion") {
      if (bad) {
        bad = false;
        return route.fulfill({status: 503, json: {detail: "模拟短暂断开"}});
      }
      const view = u.searchParams.get("care_view");
      assert(["live", "closed"].includes(view));
      const groups = {live: [], closed: []};
      for (const row of care.items)
        groups[["done", "dismissed"].includes(row.state) ? "closed" : "live"].push(row);
      groups.live.sort((a, b) => Date.parse(a.due_at) - Date.parse(b.due_at) || a.id - b.id);
      groups.closed.sort((a, b) => b.id - a.id);
      const counts = {live: groups.live.length, closed: groups.closed.length};
      const limit = 25;
      const last = Math.max(0, Math.floor((counts[view] - 1) / limit) * limit);
      const offset = Math.min(Number(u.searchParams.get("care_offset")), last);
      const items = groups[view].slice(offset, offset + limit);
      return route.fulfill({json: {...snapshot, care: {...care, view, counts, offset, limit, items}}});
    }
    if (p === "/api/companion/identity") return route.fulfill({json: snapshot.identity});
    if (p === "/api/memories")
      return route.fulfill({
        json: {items: records.filter((r) => r.text.includes(u.searchParams.get("q") || ""))},
      });
    if (/^\/api\/memories\/[123]$/.test(p))
      return route.fulfill({json: {record: records[Number(p.at(-1)) - 1]}});
    throw new Error("Unexpected GET " + p);
  }
  return {
    reply,
    snapshot,
    calls,
    failOnce() {
      bad = true;
    },
    confirm() {
      const id = snapshot.identity;
      if (id.thread_id !== id.pending_thread_id) care.qq_push = false;
      snapshot.identity = {
        ...blank(),
        revision: id.revision + 1,
        thread_id: id.pending_thread_id,
        confirmed_at: now(),
      };
    },
  };
}

async function run(browser, spec) {
  const [width, height] = spec.split("x").map(Number),
    mobile = width <= 760;
  const test = fixture(),
    errors = [];
  const context = await browser.newContext({
    viewport: {width, height},
    hasTouch: mobile,
    isMobile: mobile,
    locale: "zh-CN",
    serviceWorkers: "block",
    colorScheme: width === 390 ? "dark" : "light",
  });
  context.setDefaultTimeout(5500);
  await context.addInitScript(() => {
    Object.defineProperty(navigator, "clipboard", {
      value: {
        writeText: async (value) => {
          window.copied = value;
        },
      },
    });
  });
  await context.route("**/*", async (route) => {
    try {
      await test.reply(route);
    } catch (e) {
      errors.push(e.message);
      await route.abort().catch(() => {});
    }
  });
  const page = await context.newPage();
  page.on("pageerror", (e) => errors.push(e.message));
  const $ = (selector) => page.locator(selector);
  const press = (selector) => {
    const item = typeof selector === "string" ? $(selector) : selector;
    return mobile ? item.tap() : item.click();
  };
  const button = (name, container = "#companion") =>
    press($(container).getByRole("button", {name, exact: true}));
  const field = (name) => $('#sheet [name="' + name + '"]');
  const shown = (selector) => $(selector).waitFor({state: "visible"});
  const gone = (selector) => $(selector).waitFor({state: "hidden"});
  const close = async () => {
    await press('#sheet [data-action="close-sheet"]');
    await gone("#sheet");
  };
  const tab = async (name) => {
    await press('[data-panel="' + name + '"]');
  };
  const ready = async () => {
    await gone('#companion-content[aria-busy="true"]');
  };
  const refresh = async () => {
    await page.evaluate(() => document.querySelector("#companion-refresh").click());
    await page.waitForFunction(() => !document.querySelector("#companion-refresh").disabled);
  };
  const staleRemoval = async (key, mutate) => {
    const shownRevision = test.snapshot.revision;
    mutate();
    ++test.snapshot.revision;
    // Finish a background refresh while the old confirmation is open.
    await refresh();
    await press("#sheet-footer .destructive");
    await $("#sheet-body").filter({hasText: "刷新后重新确认"}).waitFor();
    await ready();
    assert.equal(test.calls.at(-1).key, key);
    assert.equal(test.calls.at(-1).data.revision, shownRevision);
    assert.equal(await $("#sheet-footer .destructive").count(), 0);
    await close();
  };
  const staleEdit = async (key, shownRevision) => {
    await refresh();
    await press("#cp-submit");
    await $("#sheet-error").filter({hasText: "本次未保存"}).waitFor();
    await ready();
    assert.equal(test.calls.at(-1).key, key);
    assert.equal(test.calls.at(-1).data.revision, shownRevision);
    assert(await $("#cp-submit").isDisabled());
    await close();
  };
  const commit = async () => {
    await press("#cp-submit");
    await gone("#sheet");
    await ready();
  };
  const layout = async () => {
    const issues = await page.evaluate(() => {
      const out = [];
      const width = document.documentElement.clientWidth;
      for (const node of document.querySelectorAll(
        "body,#companion,#companion-tabs,#companion-content,.cp-card,.cp-foot,.cp-tools,.cp-form,.cp-picker,.cp-inline,.cp-token,#sheet[open],#sheet-body,#sheet-footer",
      )) {
        const rect = node.getBoundingClientRect();
        if (!rect.width) continue;
        if (rect.left < -2 || rect.right > width + 2 || node.scrollWidth > node.clientWidth + 3)
          out.push([node.id || node.className, Math.round(rect.right), node.scrollWidth - node.clientWidth]);
      }
      return out;
    });
    assert.deepEqual(issues, []);
  };
  const step = (name) => console.log(spec, name);
  try {
    step("private due badge, care stages, sources and pause");
    await page.goto(ORIGIN + "/#chat");
    await shown("#care-due");
    assert.equal(await $("#care-count").textContent(), "1");
    assert.doesNotMatch(await $("#care-due").textContent(), /面试/);
    await press("#care-due");
    await shown(".care-card");
    assert.match(await $(".care-card").textContent(), /时间不明确，仅网页提示/);
    await layout();
    assert.equal(test.calls.length, 0);
    await press(".care-card .cp-source");
    await shown("#sheet .record-meta");
    assert.match(await $("#sheet").textContent(), /明天要面试/);
    await close();
    await button("推迟");
    await field("days").fill("3");
    await commit();
    assert.equal(test.calls.at(-1).data.days, 3);
    await button("不再问");
    await gone(".care-card");
    await press('[data-view="closed"]');
    await button("恢复跟进");
    await gone(".care-card");
    await press('[data-view="live"]');
    await button("已完成");
    await gone(".care-card");
    await press("#care-toggle");
    await gone("#care-due");
    await $("#care-toggle").filter({hasText: "恢复关怀"}).waitFor();
    await press("#care-toggle");
    await $("#care-toggle").filter({hasText: "暂停关怀"}).waitFor();
    await button("添加待办");
    await field("subject").fill("海边徒步");
    await field("record_id").fill("相机");
    await button("查找", "#sheet");
    await press(".cp-match");
    await shown(".cp-original");
    await layout();
    await commit();
    assert.equal(test.calls.at(-1).data.record_id, 3);
    assert.equal(await $(".care-card h3").textContent(), "海边徒步");
    step("stale snooze, separate care pages and last-row completion");
    await button("推迟");
    const item = test.snapshot.care.items.at(-1);
    const seen = item.revision;
    ++item.revision;
    item.state = "dismissed";
    await staleEdit("care/update", seen);
    assert.equal(item.state, "dismissed");
    for (let id = 3; id <= 28; ++id) {
      test.snapshot.care.items.push({...item, id, state: "pending", due_at: now(id * 60000)});
    }
    await refresh();
    assert.equal(await $(".care-card").count(), 25);
    assert.equal(await $('[data-view="live"]').innerText(), "待跟进 26");
    assert.equal(await $('[data-view="closed"]').innerText(), "已结束 2");
    await layout();
    await button("下一页");
    await shown('.care-card[data-id="28"]');
    assert.equal(await $(".care-card").count(), 1);
    await button("上一页");
    await shown('.care-card[data-id="3"]');
    await button("下一页");
    await shown('.care-card[data-id="28"]');
    await button("已完成");
    await shown('.care-card[data-id="3"]');
    assert.equal(await $(".care-card").count(), 25);
    await gone("#companion .ly-pager");
    await press('[data-view="closed"]');
    await shown('.care-card[data-id="2"]');
    assert.equal(await $(".care-card").count(), 3);
    await layout();
    step("same names, aliases, suggestions, evidence, directed links, edit and remove");
    await tab("people");
    await layout();
    assert.equal(await $(".cp-person").count(), 3);
    await $(".cp-tools input").fill("甲");
    assert.equal(await $(".cp-person").count(), 1);
    await $(".cp-tools input").fill("");
    await press('.cp-person[data-id="0"]');
    assert.equal(await $("#sheet").getByRole("button", {name: "编辑人物"}).count(), 0);
    await close();
    await press('[data-view="suggestions"]');
    assert.equal(await $(".cp-suggestion img").count(), 0);
    await button("核对关系");
    await shown(".cp-evidence .cp-original");
    assert.equal(await field("relation").inputValue(), "妹妹");
    await layout();
    await button("新建人物", "#sheet");
    assert.equal(await field("name").inputValue(), "小雨");
    await field("aliases").fill("雨妹、雨点");
    await press("#cp-submit");
    await shown(".cp-evidence .cp-original");
    assert.equal(await field("object_id").inputValue(), "3");
    await field("valid_from").fill("2026-01-01");
    await field("valid_to").fill("2025-12-01");
    await press("#cp-submit");
    await shown("#sheet-error");
    await field("valid_to").fill("2032-01-01");
    await commit();
    await shown(".cp-edge");
    assert.equal(test.snapshot.relations[0].subject_id, 0);
    assert.equal(test.snapshot.relations[0].object_id, 3);
    assert.deepEqual(test.snapshot.people[3].aliases, ["雨妹", "雨点"]);
    await button("编辑");
    await shown(".cp-evidence .cp-original");
    await field("subject_id").selectOption("1");
    await field("object_id").selectOption("2");
    await field("relation").fill("同事");
    await press(".cp-pair .icon-btn");
    await commit();
    assert.equal(test.calls.at(-1).data.replace_id, 7);
    assert.equal(test.snapshot.relations[0].subject_id, 2);
    assert.equal(test.snapshot.relations[0].object_id, 1);
    await button("撤销");
    await staleRemoval("relation/remove", () => (test.snapshot.people[1].name = "小溪"));
    assert.equal(test.snapshot.relations.length, 1);
    await button("撤销");
    assert.match(await $("#sheet-body").innerText(), /小溪/);
    await press("#sheet-footer .destructive");
    await gone(".cp-edge");
    await press('[data-view="people"]');
    await press('.cp-person[data-id="3"]');
    const shownRevision = test.snapshot.revision;
    const changed = test.snapshot.people.find((person) => person.id === 3);
    changed.aliases.push("新别名");
    ++test.snapshot.revision;
    await refresh();
    await button("编辑人物", "#sheet");
    await field("name").fill("过期编辑");
    await staleEdit("person", shownRevision);
    assert(changed.aliases.includes("新别名"));
    await press('.cp-person[data-id="3"]');
    await button("编辑人物", "#sheet");
    await field("name").fill("小雨本人");
    await commit();
    assert.equal(changed.name, "小雨本人");
    assert(changed.aliases.includes("新别名"));
    await press('.cp-person[data-id="3"]');
    await button("编辑人物", "#sheet");
    await button("移除", "#sheet");
    assert.match(await $("#sheet-body").innerText(), /0 条关系/);
    await staleRemoval("person/remove", () => {
      test.snapshot.relations.push({
        id: 8, subject_id: 0, object_id: 3, relation: "妹妹", record_id: 1, version: 2, active: true,
      });
    });
    assert.equal(test.snapshot.relations.length, 1);
    await press('.cp-person[data-id="3"]');
    await button("编辑人物", "#sheet");
    await button("移除", "#sheet");
    assert.match(await $("#sheet-body").innerText(), /1 条关系/);
    await press("#sheet-footer .destructive");
    await gone('.cp-person[data-id="3"]');
    step("one-time identity, status polling, explicit QQ opt-in, replacement, close and revoke");
    await tab("identity");
    await layout();
    assert.match(await $("#companion-content").innerText(), /未确认的账号按访客单轮对话/);
    assert.doesNotMatch(await $("#companion-content").innerText(), /不改变任何账号|共库访问范围不变/);
    assert.equal(await $("#identity-thread option").count(), 3);
    assert(await $("#identity-begin").isDisabled());
    await $("#identity-thread").selectOption(QQ);
    await press("#identity-begin");
    await shown(".cp-token");
    await layout();
    assert.equal(await $(".cp-token").textContent(), CODE);
    await button("复制确认码", "#sheet");
    assert.equal(await page.evaluate(() => window.copied), CODE);
    assert(
      !(await page.evaluate(
        (code) => JSON.stringify([localStorage, sessionStorage, location.href]).includes(code),
        CODE,
      )),
    );
    if (!mobile) {
      test.snapshot.identity.revision++;
      test.snapshot.identity.attempts_left = 4;
      await $("#sheet [role=status]").filter({hasText: "还可尝试 4 次"}).waitFor();
      assert.equal(await $(".cp-token").textContent(), CODE);
    }
    test.confirm();
    await gone(".cp-token");
    await $("#sheet-title").filter({hasText: "已确认本人会话"}).waitFor();
    assert.match(await $("#sheet-body").innerText(), /已获准与网页共享个人记忆/);
    await close();
    await tab("care");
    await press(".cp-settings summary");
    await button("开启 QQ 推送");
    assert.equal(test.snapshot.care.qq_push, false);
    await button("确认开启", "#sheet");
    await gone("#sheet");
    await ready();
    assert.equal(test.snapshot.care.qq_push, true);
    await button("关闭 QQ 推送");
    await ready();
    assert.equal(test.snapshot.care.qq_push, false);
    await tab("identity");
    await $("#identity-thread").selectOption(OTHER);
    assert.match(await $("#identity-selection").innerText(), /没有保存访客对话/);
    await button("查看会话");
    await shown(".qq-empty");
    assert.match(await $(".qq-empty").innerText(), /不会保存.*不会写入个人记忆/);
    assert.equal(await $("#chat-messages .chat-turn").count(), 0);
    assert.doesNotMatch(await $("#chat-messages").innerText(), /qq-guest-slot|未保留访客聊天内容/);
    await button("前往跨端身份", "#chat");
    await shown("#identity-thread");
    assert.equal(await $("#identity-thread").inputValue(), OTHER);
    assert.equal(test.snapshot.identity.pending_thread_id, null);
    await press("#identity-begin");
    await shown(".cp-token");
    await close();
    assert.equal(test.snapshot.identity.thread_id, QQ);
    assert(!(await page.evaluate((code) => document.body.textContent.includes(code), CODE)));
    await shown(".cp-pending");
    await press("#identity-revoke");
    assert.match(await $("#sheet-body").innerText(), /恢复为访客.*无法再.*读写个人记忆/);
    await press("#sheet-footer .destructive");
    await gone("#identity-revoke");
    assert.equal(test.snapshot.identity.thread_id, null);
    assert.equal(test.snapshot.identity.pending_thread_id, null);
    test.failOnce();
    await press("#companion-refresh");
    await shown("#companion-status .cp-error");
    await button("重试");
    await gone("#companion-status .cp-error");
    assert.deepEqual(errors, []);
    step("PASS");
  } catch (err) {
    if (errors.length) console.error(errors);
    throw err;
  } finally {
    await context.close();
  }
}

async function main() {
  assert(CHROME, "Set CHROME_PATH for your local Chromium installation");
  const sizes = process.argv.slice(2);
  if (!sizes.length) sizes.push("1366x820", "390x844", "320x568");
  const browser = await chromium.launch({
    headless: true,
    executablePath: CHROME,
    args: [
      "--no-proxy-server",
      "--disable-background-networking",
      "--disable-sync",
      "--no-first-run",
      "--host-resolver-rules=MAP * ~NOTFOUND",
    ],
  });
  try {
    for (const size of sizes) {
      assert.match(size, /^\d{3,4}x\d{3,4}$/);
      await run(browser, size);
    }
  } finally {
    await browser.close();
  }
}
main().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
