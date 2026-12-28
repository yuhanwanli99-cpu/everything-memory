"use strict";
// Set NODE_PATH to a preinstalled playwright-core and run node integrations/longhun_preview.cjs.
// A disposable browser renders only the settings module with an in-process simulated QQ host.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { chromium } = require("playwright-core");
const executablePath = [
  process.env.CHROME_PATH,
  "C:/Program Files/Google/Chrome/Application/chrome.exe",
  "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
  "/usr/bin/chromium", "/usr/bin/google-chrome"
].find(file => file && fs.existsSync(file));
const origin = "https://longhun-preview.test/";
const html = `<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>body{margin:0;background:#fff;color:#202633;font-family:"Microsoft YaHei UI",sans-serif}
@media(prefers-color-scheme:dark){body{background:#191d24;color:#e2e7ef;color-scheme:dark}}</style>
<main></main><script type="module">
import {onSettingWindowCreated} from "./settings.js";
const scopes = [{id:"demo",groupId:"123456",senderLabel:"测试发言者"}];
const notes = [{id:18,version:1},{id:29,version:2}];
const facts = [
  {lane:"fact",key:"读书会",value:"周六上午在图书馆集合，带上本周的阅读笔记。"},
  {lane:"fact",key:"饮品偏好",value:"喜欢无糖乌龙茶。"},
  {lane:"slang",key:"小蓝",value:"读书会的蓝色签到册。"}
];
window.longhunNext = {
  status: async () => ({ok:true, ready:true, ticket:"simulated",accountLabel:"演示账号",
    memory:{available:true,policy:{enabled:true,budgetTokens:8192,modelLimitTokens:8192,
      weights:{recency:4,correction:7,decision:5,task:6}}}}),
  viewMemory: async ({scopeId,archive}) => ({ok:true,view:{scopes,selected:scopeId ? {
    id:scopeId, facts:archive === "auto" ? facts : [{lane:"fact",key:"模拟库存编号",value:"LONG".repeat(65)}],
    pins: notes.slice(), pending:[], episodeCount:2,summaryEntries:1,
    allowedGroups:["123456"],sharedGroups:[]
  } : null}}),
  everythingMemory: async ({action,id}) => {
    if(action==="pin") notes.push({id,version:1});
    if(action==="unpin") notes.splice(notes.findIndex(n=>n.id===id),1);
    return {ok:true,id:id??71,version:1,replica:"confirmed"};
  }
};
onSettingWindowCreated(document.querySelector("main"));
</script></html>`;

async function check(browser, width, theme, output) {
  const ctx = await browser.newContext({ viewport: { width, height: 900 }, colorScheme: theme,
    locale: "zh-CN", serviceWorkers: "block", offline: true });
  const errors = [];
  try {
    await ctx.route("**/*", route => {
      const url = route.request().url();
      if (url === origin) return route.fulfill({ contentType: "text/html; charset=utf-8", body: html });
      if (url === origin + "settings.js") return route.fulfill({ contentType: "application/javascript; charset=utf-8",
        body: fs.readFileSync(path.join(__dirname, "longhun-next/src/settings.js")) });
      errors.push("Unexpected request");
      return route.abort();
    });
    const page = await ctx.newPage();
    page.setDefaultTimeout(5000);
    page.on("pageerror", error => errors.push(error.message));
    await page.goto(origin);
    const at = id => page.locator('[data-id="' + id + '"]');
    await at("memory-tab").click();
    await at("memory-archive").selectOption("auto");
    await at("memory-scope").selectOption("demo");
    await at("everything-id").fill("43");
    await at("everything-rules").locator("summary").click();
    const sharing = at("everything-sharing");
    const measure = async () => {
      const result = await page.evaluate(() => {
        const clipped = [...document.querySelectorAll('[data-id="everything-sharing"] *,dialog,dialog p')].filter(node =>
          node.clientWidth && node.scrollWidth > node.clientWidth + 1);
        return {viewport:innerWidth, document:document.documentElement.scrollWidth,
          overflow:clipped.map(node => node.dataset.id || node.tagName)};
      });
      assert.equal(result.document, result.viewport);
      assert.deepEqual(result.overflow, []);
    };
    await measure();
    assert.equal(await sharing.getByText("存入 Everything", { exact: true }).count(), 2);
    if (output) await sharing.screenshot({ path: path.join(__dirname, "longhun-sharing-" + output + ".png") });
    const dialog = at("consent");
    const confirm = () => dialog.getByRole("button", { name: "确认", exact: true }).click();
    await at("everything-pin").click(); await measure(); await confirm();
    await at("everything-unpin-43").click();
    assert.match(await dialog.innerText(), /#43.*原笔记.*停止本轮/);
    await confirm();
    await at("everything-export-0").click(); await confirm();
    await at("everything-status").getByText(/备机同步已确认/).waitFor();
    await measure();
    await at("memory-archive").selectOption("manual");
    await at("memory-scope").selectOption("demo");
    await sharing.getByText("事实 · 模拟库存编号").waitFor();
    await measure();
    await at("everything-export-0").click();
    await measure();
    const button = await dialog.getByRole("button", { name: "取消", exact: true }).boundingBox();
    assert.ok(button && button.y > 0 && button.y + button.height <= 900);
    await dialog.getByRole("button", { name: "取消", exact: true }).click();
    assert.deepEqual(errors, []);
    console.log(width, theme, "passed", output || "");
  } finally { await ctx.close(); }
}

(async () => {
  const browser = await chromium.launch({ executablePath, headless: true, args: [
    "--disable-background-networking", "--disable-component-update", "--disable-sync",
    "--disable-extensions", "--host-resolver-rules=MAP * ~NOTFOUND"
  ] });
  try {
    await check(browser, 1024, "light", "desktop");
    await check(browser, 390, "dark", "narrow");
    await check(browser, 320, "light");
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
