"use strict";

const byId = id => document.getElementById(id);
const qs = selector => document.querySelector(selector);
const pages = {chat: "日常聊天", companion: "陪伴", ask: "记忆问答", library: "记忆库", layers: "三层记忆", plugins: "常用查询", mcp: "MCP 接入"};
const kinds = {fact: "事实", note: "笔记", hypothesis: "假设", decision: "决定", plan: "计划", outcome: "反馈"};
const actors = {owner: "本人", agent: "AI", other: "他人", tool: "工具"};
const LONGHUN_SOURCE = "龙魂共享", LONGHUN_LIMIT = 600;
const QQ_GUEST_TITLE = "待确认的官方 QQ 访客";
const isQQSlot = turn => turn.model === "qq-guest-slot";
const longhunNote = record => record?.source === LONGHUN_SOURCE && record.kind === "note" && record.actor === "owner";
const relations = {
  supports: ["支持", "ok"],
  contradicts: ["反例", "no"],
  uncertain: ["待核实", "unknown"]
};
const session = {
  info: null, page: null, current: null, recent: [], busy: false, answerSeq: 0,
  dialogSeq: 0, librarySeq: 0, offset: 0, limit: 25, config: "mcp"
};
const onVps = () => session.info?.deployment?.kind === "vps";
const serviceHost = () => onVps() ? "服务器" : "本机";
// Only adapt service-generated labels, never stored messages, memory text or MCP configuration.
const serviceLabel = value => onVps() && typeof value === "string"
  ? value.replace(/本机|本地/g, "服务器") : value;
function connectionHint() {
  if (onVps()) return "无法连接服务器。请在 Windows 上运行 Personal.cmd 重新建立 SSH 隧道。";
  return session.info ? "无法连接本机服务。请启动 Everything 后刷新状态。"
    : "无法连接 Everything。请确认服务已启动。若使用服务器个人库，请运行 Personal.cmd 重连。";
}
const sheet = byId("sheet");
const input = byId("question");
const dateFormatter = new Intl.DateTimeFormat("zh-CN", {month: "short", day: "numeric"});
const fullFormatter = new Intl.DateTimeFormat("zh-CN", {year: "numeric", month: "long", day: "numeric", hour: "2-digit", minute: "2-digit"});

function el(tag, cls = "", text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text != null) node.textContent = text;
  return node;
}
function icon(name) {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("aria-hidden", "true");
  const use = document.createElementNS(ns, "use");
  use.setAttribute("href", "#i-" + name);
  svg.append(use);
  return svg;
}
function button(cls, label, fn, glyph) {
  const btn = el("button", cls);
  btn.type = "button";
  if (glyph) btn.append(icon(glyph));
  btn.append(label);
  btn.addEventListener("click", fn);
  return btn;
}
function mark() {
  const img = el("img", "mark");
  img.alt = "";
  img.src = "/brand.svg";
  return img;
}
function date(value, full = false) {
  if (!value) return "";
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? "" : (full ? fullFormatter : dateFormatter).format(d);
}
function truncate(text, limit = 55) {
  const str = String(text ?? "").replace(/\s+/g, " ").trim();
  return str.length > limit ? str.slice(0, limit) + "…" : str;
}
function qqChannel(channel) {
  return channel === "secondary" ? "QQ 小号" : channel === "qq" ? "QQ" : "";
}
function qqPrivate(channel) {
  return channel === "secondary" ? "QQ 小号私聊" : channel === "qq" ? "QQ 私聊" : "";
}
function sourceName(rec) {
  const source = qqPrivate(rec.channel) || qqPrivate(rec.conversation?.channel);
  if (!source) return rec.source;
  return rec.source && rec.source !== source ? source + " · " + rec.source : source;
}
function sourceLabel(rec) {
  return [actors[rec.actor], sourceName(rec), date(rec.updated_at || rec.created_at, true)].filter(Boolean).join(" · ");
}
function has(obj, key) {
  return Object.prototype.hasOwnProperty.call(obj, key);
}
function badge(record, relation = record.relation) {
  const [label, glyph] = has(relations, relation) ? relations[relation] : [kinds[record.kind], "note"];
  const b = el("span", "badge " + (relation || record.kind));
  b.append(icon(glyph), label || "记忆");
  return b;
}
let toastTimer;
function toast(text) {
  const target = byId("toast");
  clearTimeout(toastTimer);
  if (target.parentElement !== (sheet.open ? sheet : document.body)) {
    (sheet.open ? sheet : document.body).append(target);
  }
  target.textContent = text;
  target.hidden = false;
  toastTimer = setTimeout(() => {target.hidden = true;}, 2800);
}
async function copy(text) {
  try {
    await navigator.clipboard.writeText(text);
    toast("已复制到剪贴板");
  } catch {
    const tmp = el("textarea", "clipboard");
    tmp.value = text;
    (sheet.open ? sheet : document.body).append(tmp);
    tmp.select();
    let done = false;
    try { done = document.execCommand("copy"); } catch { /* Clipboard not available. */ }
    tmp.remove();
    toast(done ? "已复制到剪贴板" : "浏览器不允许复制，请手动选择文本");
  }
}
async function api(path, method = "GET", body) {
  // A stalled SSH tunnel must not lock the status poll or cut short model requests.
  const timed = path === "status" || (method === "GET" && /^(companion|layers|topics|history)\b/.test(path));
  const controller = timed && typeof AbortController === "function" ? new AbortController() : null;
  const timeout = controller && setTimeout(() => controller.abort(), 10000);
  let response, data;
  try {
    response = await fetch("/api/" + path, {
      method,
      cache: "no-store",
      ...(controller ? {signal: controller.signal} : {}),
      headers: body ? {"Content-Type": "application/json"} : {},
      body: body ? JSON.stringify(body) : undefined
    });
    data = await response.json().catch(() => null);
    if (controller?.signal.aborted) throw new Error();
  } catch {
    throw new Error(connectionHint());
  } finally {
    if (controller) clearTimeout(timeout);
  }
  if (!response.ok || !data) {
    const detail = data?.detail;
    const error = new Error(typeof detail === "string" ? detail : "请求未完成，请检查输入或刷新重试。");
    error.status = response.status;
    throw error;
  }
  if (response.headers?.get?.("X-Everything-Replica") === "pending") {
    toast("主机已处理，备机尚未确认同步。请先保留原文。");
  }
  return data;
}
function drawer(open) {
  byId("sidebar").classList.toggle("is-open", open);
  qs(".nav-cover").hidden = !open;
  byId("menu-btn").setAttribute("aria-expanded", String(open));
  if (open) {
    byId("sidebar").querySelector("a[aria-current]").focus();
  }
}
function switchPage(name) {
  if (!has(pages, name)) name = "chat";
  drawer(false);
  const changed = session.page !== name;
  if (changed && session.page === "layers") layers.closeMember();
  session.page = name;
  for (const id of Object.keys(pages)) {
    const nav = qs('nav a[href="#' + id + '"]');
    if (id === name) nav.setAttribute("aria-current", "page");
    else nav.removeAttribute("aria-current");
    byId(id).hidden = id !== name;
  }
  byId("page-name").textContent = pages[name];
  document.title = pages[name] + " · Everything";
  qs(".topbar").classList.toggle("chat-header", name === "chat");
  byId("chat-model").hidden = name !== "chat";
  byId("delete-chat").hidden = true;
  byId("new-ask").hidden = name !== "ask";
  byId("create").hidden = name === "plugins" || name === "companion" || name === "layers";
  byId("companion-refresh").hidden = name !== "companion";
  byId("layers-refresh").hidden = name !== "layers";
  byId("plugin-add").hidden = byId("plugin-import").hidden = name !== "plugins";
  byId("chat-recents").hidden = name === "ask";
  byId("ask-recents").hidden = name !== "ask";
  if (name === "chat") chats.enter(changed);
  else chats.markCurrent();
  if (name === "ask") fitInput();
  if (changed && name === "library") refreshLibrary();
  if (changed && name === "layers") layers.refresh();
  if (name === "mcp") showConfig();
  window.workspace?.navigate(name, changed);
}
function goAsk() {
  if (location.hash !== "#ask") location.hash = "ask";
  switchPage("ask");
}
function showConfig() {
  const deployment = session.info?.deployment;
  const ssh = byId("mcp-ssh");
  ssh.hidden = !onVps() || deployment.mcp_transport !== "ssh";
  ssh.textContent = ssh.hidden ? "" : "Windows 客户端通过 ssh.exe 和预先配置的 SSH 别名 " +
    (deployment.mcp_alias || "everything-mcp") + " 直接访问服务器上的同一记忆库。MCP 连接独立于网页隧道。";
  if (!ssh.hidden && deployment.ha) {
    ssh.textContent = "本机启动器会在建立 MCP 连接时选择当前提供服务的服务器。接管后请重新连接已打开的 Agent。";
  }
  byId("probe-title").textContent = onVps() ? "服务器双客户端自测" : "双客户端自测";
  byId("probe-detail").textContent = onVps()
    ? "仅在服务器的临时库验证读写和跨进程检索。请在 Windows 客户端另行验证 SSH 连接。"
    : "在独立临时库里验证写入、跨进程检索和反例回查。";
  const cfg = session.info?.[session.config];
  const toml = session.config === "codex";
  const text = toml ? cfg : JSON.stringify(cfg, null, 2);
  const available = typeof text === "string" && !!text.trim() && !!cfg;
  byId("config-format").textContent = toml ? "TOML" : "JSON";
  byId("mcp-code").textContent = available ? text : session.info ? "服务暂未提供此配置。" : "正在获取配置…";
  qs('[data-action="copy-config"]').disabled = !available;
  for (const btn of document.querySelectorAll("[data-config]")) {
    btn.setAttribute("aria-pressed", String(btn.dataset.config === session.config));
  }
}
byId("run-check").addEventListener("click", async () => {
  const trigger = byId("run-check");
  const box = byId("check-result");
  trigger.disabled = true;
  trigger.textContent = "自测中…";
  box.hidden = false;
  box.replaceChildren(el("p", "", "正在" + serviceHost() + "上依次启动两个 MCP 客户端，通常需要几秒钟。"));
  try {
    const result = await api("mcp-check", "POST", {});
    box.replaceChildren(el("strong", "probe-pass", "读写一致 · " + result.seconds + " 秒"),
      el("p", "", "模拟 QQ 客户端写入的假设 · " + result.claim),
      el("p", "", "只读客户端查到的反例 · " + result.counter));
  } catch (err) {
    box.replaceChildren(el("div", "error", err.message));
  } finally {
    trigger.disabled = false;
    trigger.textContent = "重新自测";
  }
});
function updateCount(total) {
  if (session.info) session.info.count = total;
  byId("library-count").textContent = total;
  window.workspace?.count(total);
}
function updateConnection(info) {
  const name = onVps() ? "服务器个人库" : info.demo ? "本地演示库" : "本地知识库";
  qs(".local strong").textContent = name;
  byId("connection").textContent = onVps() ? "SSH · 已连接" : info.demo ? "含示例数据" : "已连接";
  const ha = info.deployment?.ha;
  if (ha) {
    byId("connection").textContent = ha.role === "promoted" ? "备机已接管"
      : ha.witness === "assisting" ? "电脑辅助续约中"
      : ha.lease_valid && ha.replica_confirmed ? "主机 · 同步正常" : "双机同步待确认";
  }
  qs(".local").classList.add("ready");
  qs(".local").title = [name, info.encoder, info.generator].filter(Boolean).map(serviceLabel).join(" · ");
  if (ha) {
    qs(".local").title += ha.role === "promoted" ? " · 当前仅在备机本地备份"
      : ha.replica_confirmed ? " · 最近一次同步检查距今 " + ha.last_check_seconds + " 秒"
      : " · 无法确认最近的异地副本";
  }
  byId("startup-error").hidden = true;
  window.workspace?.health(info);
}
function applyStatus(info) {
  session.info = info;
  updateCount(info.count);
  updateConnection(info);
  chats.updateModel();
  qq.update(info.qq);
  showConfig();
  return info;
}
async function status() {
  return applyStatus(await api("status"));
}
function showDisconnected(message, retry) {
  const box = byId("startup-error");
  box.hidden = false;
  box.replaceChildren(el("span", "", message), button("text-btn", "重试", retry, "refresh"));
}
function busy(flag) {
  session.busy = flag;
  byId("composer").classList.toggle("busy", flag);
  byId("send").disabled = flag || !input.value.trim();
  byId("response").setAttribute("aria-busy", String(flag));
}
function fitInput() {
  input.style.height = "auto";
  input.style.height = Math.min(input.scrollHeight, 132) + "px";
  byId("send").disabled = session.busy || !input.value.trim();
}
function showRecents() {
  const list = byId("recent");
  list.replaceChildren();
  if (!session.recent.length) list.append(el("p", "", "本次会话暂无提问"));
  for (const entry of session.recent) {
    const btn = button("recent-item", "", () => {
      goAsk();
      if (session.busy) return;
      showAnswer(entry);
    });
    btn.append(el("span", "", entry.query));
    btn.title = entry.query;
    if (entry === session.current) btn.setAttribute("aria-current", "true");
    list.append(btn);
  }
}
function presets(query) {
  const list = byId("presets");
  list.replaceChildren();
  const samples = session.info?.examples || [];
  if (!session.info?.count) return;
  const summary = samples.find(q => q.startsWith("总结")) || "总结我最近的记忆";
  if (!session.info.demo || !samples.length) {
    if (query !== summary) list.append(button("preset", summary, () => ask(summary), "note"));
    return;
  }
  const active = samples.indexOf(query);
  const flip = (active === 0 || active === 1) && samples.length > 1;
  const choices = flip ? [samples[1 - active], samples[2], summary] :
    [...samples.filter((q, index) => index !== 1 && q !== query && q !== summary).slice(0, 2), query === summary ? samples[4] : summary];
  for (const [idx, q] of choices.filter(Boolean).entries()) {
    const reverse = flip && idx === 0;
    const label = reverse ? "换个立场问" : truncate(q, 23);
    const btn = button(reverse ? "preset flip" : "preset", label, () => ask(q), reverse ? "swap" : q === summary ? "note" : null);
    btn.title = q;
    btn.setAttribute("aria-label", reverse ? label + "，" + q : q);
    list.append(btn);
  }
}
function resetThread(focus = true) {
  session.current = null;
  session.answerSeq++;
  busy(false);
  showRecents();
  byId("evidence").hidden = true;
  byId("inline-evidence").hidden = true;
  byId("conversation").classList.add("fresh");
  const area = el("div", "intro");
  const copy = session.info?.count ? "从记忆里找答案" : "记下第一条记忆";
  area.append(mark(), el("h2", "", copy));
  area.append(el("p", "", session.info?.count ?
    "问一件过去的事，或核对一个你正在考虑的想法。" :
    "可以从一句话开始，比如「这周我想试试把会议集中到下午」。"));
  if (!session.info?.count) area.append(button("button accent", "新增记忆", () => edit(), "plus"));
  byId("response").replaceChildren(area);
  input.value = "";
  fitInput();
  presets();
  if (focus) input.focus();
}
function questionHeading(query) {
  const block = el("div", "query-block");
  if (session.info?.demo && session.info?.examples?.includes(query)) {
    const label = el("div", "sample-label", "示例提问");
    block.append(label);
  }
  block.append(el("h2", "", query));
  return block;
}
async function ask(query, save = false, fromInput = false) {
  query = query.trim();
  if (!query || session.busy) return;
  const seq = ++session.answerSeq;
  busy(true);
  session.current = null;
  showRecents();
  byId("conversation").classList.remove("fresh");
  byId("response").replaceChildren(questionHeading(query), el("div", "loader", "正在核对记忆…"));
  byId("inline-evidence").hidden = true;
  byId("evidence").hidden = true;
  byId("presets").replaceChildren();
  qs(".answer-scroll").scrollTop = 0;
  if (fromInput) { input.value = ""; fitInput(); }
  try {
    const response = await api("ask", "POST", {query, save});
    if (seq !== session.answerSeq) return;
    const entry = {...response, query};
    session.recent = [entry, ...session.recent.filter(item => item.query !== query)].slice(0, 24);
    showAnswer(entry);
    if (response.saved_id) {
      status().catch(() => {});
      if (session.page === "library") refreshLibrary();
    }
  } catch (err) {
    if (seq !== session.answerSeq) return;
    byId("response").replaceChildren(questionHeading(query), el("p", "error", err.message),
      button("button", "重新提问", () => ask(query), "refresh"));
    if (fromInput && !input.value) input.value = query;
    fitInput();
    presets(query);
  } finally {
    if (seq === session.answerSeq) busy(false);
  }
}
function lineBlock(title, rows, glyph) {
  const section = el("div", "line-block");
  const label = el("strong");
  label.append(icon(glyph), title);
  const items = el("div");
  for (const row of rows) items.append(el("p", "", row));
  section.append(label, items);
  return section;
}
function showAnswer(result) {
  session.current = result;
  byId("conversation").classList.remove("fresh");
  const response = byId("response");
  const identity = el("div", "identity");
  identity.append(mark(), el("strong", "", "Everything"));
  if (result.mode) identity.append(el("span", "mode", serviceLabel(result.mode)));
  const body = el("section", "answer");
  const [heading, ...lines] = result.answer.trim().split(/\n+/);
  if (heading.length < 58) body.append(el("h3", "", heading));
  else lines.unshift(heading);
  lines.forEach(line => body.append(el("p", "", line)));
  const context = el("div", "context");
  if (result.gaps?.length) context.append(lineBlock("还缺什么", result.gaps, "search"));
  if (result.next_step) context.append(lineBlock("下一步", [result.next_step], "light"));
  const tools = el("div", "answer-tools");
  const copyText = [result.answer, ...(result.gaps || []), result.next_step].filter(Boolean).join("\n\n");
  const copyBtn = button("icon-btn", "", () => copy(copyText), "copy");
  copyBtn.title = "复制回答";
  copyBtn.setAttribute("aria-label", copyBtn.title);
  const refresh = button("icon-btn", "", () => ask(result.query), "refresh");
  refresh.title = "重新检索";
  refresh.setAttribute("aria-label", refresh.title);
  tools.append(copyBtn, refresh);
  if (result.saved_id) {
    tools.append(button("text-btn", result.mode === "本地记忆" ? "查看记忆" : "提问已保存", () => detail(result.saved_id), "tick"));
  }
  response.replaceChildren(questionHeading(result.query), identity, body, context, tools);
  showEvidence(result);
  showRecents();
  presets(result.query);
  qs(".answer-scroll").scrollTop = 0;
}
function reference(rec, relation) {
  const card = button("reference", "", () => detail(rec.id));
  const head = el("div", "ref-head");
  head.append(badge(rec, relation), icon("goto"));
  const text = el("p", "", rec.excerpt || rec.text);
  const meta = [sourceName(rec), date(rec.updated_at || rec.created_at)].filter(Boolean).join(" · ");
  card.append(head, text, el("small", "", meta));
  card.title = "查看原文和记录详情";
  return card;
}
function showEvidence(data) {
  const refs = [];
  const seen = new Set();
  for (const group of ["evidence", "supports", "contradicts", "uncertain"]) {
    for (const r of data[group] || []) {
      if (seen.has(r.id)) continue;
      seen.add(r.id);
      refs.push([r, group === "evidence" ? r.relation : group]);
    }
  }
  const target = refs.find(([record]) => !record.target_id)?.[0];
  function refHeader() {
    const top = el("div", "ref-title");
    top.append(icon("library"), el("h3", "", "相关记忆"), el("span", "", refs.length));
    return top;
  }
  for (const mode of ["evidence", "inline-evidence"]) {
    const pane = byId(mode);
    pane.replaceChildren();
    pane.hidden = refs.length === 0;
    if (!refs.length) continue;
    const list = el("div", "ref-list");
    for (const [rec, relation] of refs) list.append(reference(rec, relation));
    if (mode === "evidence") {
      pane.append(refHeader(), list);
    } else {
      const details = el("details");
      const summary = el("summary");
      summary.append(refHeader(), icon("down"));
      details.append(summary, list);
      pane.append(details);
    }
    if (target) pane.append(button("button add-result", "补充实际结果", () => feedback(target), "plus"));
  }
}

let searchTimer;
async function refreshLibrary(offset = 0) {
  clearTimeout(searchTimer);
  const seq = ++session.librarySeq;
  const q = byId("library-query").value.trim();
  const kind = byId("kind-filter").value;
  const params = new URLSearchParams({limit: session.limit, offset});
  if (q) params.set("q", q);
  if (kind) params.set("kind", kind);
  const list = byId("records");
  byId("library-result").textContent = "正在读取…";
  byId("pagination").replaceChildren();
  list.replaceChildren();
  try {
    const {items, total} = await api("memories?" + params);
    if (seq !== session.librarySeq) return;
    session.offset = offset;
    if (!q && !kind) updateCount(total);
    byId("library-result").textContent = (q ? "找到 " : "共 ") + total + " 条记忆";
    if (!items.length) {
      list.append(el("p", "empty", q || kind ? "没有找到匹配的记忆，换个关键词或类型试试。" : "还没有记忆，试试新增一条。"));
    }
    for (const item of items) {
      const row = button("record-row", "", () => detail(item.id));
      const block = el("div");
      const head = el("div", "record-meta");
      head.append(badge(item), el("span", "", sourceName(item)), el("span", "", actors[item.actor]));
      if (longhunNote(item)) head.append(el("span", "", "#" + item.id));
      if (item.version > 1) head.append(el("span", "", "v" + item.version));
      if (item.is_current === false) head.append(el("span", "outdated", "历史反馈"));
      block.append(head, el("p", "", item.excerpt || item.text));
      row.append(block, el("time", "", date(item.updated_at)), icon("right"));
      list.append(row);
    }
    if (total > session.limit || offset) {
      const prev = button("button", "上一页", () => refreshLibrary(Math.max(0, offset - session.limit)));
      const next = button("button", "下一页", () => refreshLibrary(offset + session.limit));
      prev.disabled = offset === 0;
      next.disabled = offset + items.length >= total;
      byId("pagination").append(prev, el("span", "", offset / session.limit + 1), next);
    }
    byId("library").scrollTop = 0;
  } catch (err) {
    if (seq !== session.librarySeq) return;
    byId("library-result").textContent = "读取失败";
    list.append(el("p", "error", err.message));
  }
}
function dialog(title, nodes, actions = []) {
  byId("sheet-title").textContent = title;
  byId("sheet-body").replaceChildren(...nodes);
  byId("sheet-body").scrollTop = 0;
  byId("sheet-footer").replaceChildren(...actions);
  byId("sheet-error").hidden = true;
  if (!sheet.open) sheet.showModal();
  return ++session.dialogSeq;
}
function dialogError(err) {
  byId("sheet-error").textContent = err.message;
  byId("sheet-error").hidden = false;
}
function currentText(record) {
  if (!record?.conversation || record.version !== 1) return record?.text;
  const head = "用户原话「" + record.conversation.quote + "」\nAI 摘要（待核实） ";
  return record.text.startsWith(head) ? record.text.slice(head.length) : record.text;
}
function longhunInfo(record) {
  const block = el("section", "longhun-info");
  const row = el("div", "record-meta");
  row.append(el("strong", "", "龙魂共享笔记 #" + record.id + " · v" + record.version));
  if (onVps() && session.info?.demo === false) {
    row.append(button("text-btn", "复制编号", () => copy(String(record.id)), "copy"));
  }
  block.append(row, el("p", "hint", onVps() && session.info?.demo === false
    ? "在龙魂「记忆与黑话」里选定会话，输入编号并再次批准。群回复可能让全群看到内容。"
    : "这个编号仅属于当前库。龙魂只读取 Personal.cmd 连接的服务器个人库，请勿跨库使用编号。"));
  block.append(el("p", "hint", "更正或删除会使原绑定失效。更正后需重新绑定，删除后需另建笔记。"));
  return block;
}
function longhunReceipt(record) {
  dialog("笔记已保存", [longhunInfo(record)], [button("button accent", "完成", () => sheet.close())]);
}
async function detail(id) {
  const seq = dialog("记忆详情", [el("p", "loader", "正在读取…")]);
  try {
    const data = await api("memories/" + id);
    if (seq !== session.dialogSeq || !sheet.open) return;
    const r = data.record;
    const meta = el("div", "record-meta");
    meta.append(badge(r), el("span", "", "#" + id), el("span", "", "v" + r.version));
    if (r.is_current === false) meta.append(el("span", "outdated", "属于旧版本，仅供回顾"));
    const nodes = [meta, el("small", "source", sourceLabel(r))];
    if (longhunNote(r)) nodes.push(longhunInfo(r));
    if (r.conversation) {
      const origin = r.conversation;
      nodes.push(el("h3", "section-label", r.version > 1 ? "更正前的聊天原话" : "聊天原话"), el("p", "quote", origin.quote),
        button("text-btn go-parent", (qqChannel(origin.channel) ? "查看 " + qqChannel(origin.channel) + " 原对话" : "查看原对话") + " · " + date(origin.created_at, true), () => {
          sheet.close();
          chats.open(origin.thread_id, origin.turn_id, origin.channel);
        }, "goto"));
    }
    if (r.conversation) {
      nodes.push(el("h3", "section-label", r.version > 1 ? "更正后的记忆" : "AI 摘要（待核实）"));
    } else if (r.summary) {
      nodes.push(el("h3", "section-label", "原文摘录"), el("p", "quote", r.summary), el("h3", "section-label", "完整原文"));
    }
    nodes.push(el("p", "original", currentText(r)));
    if (r.reason) nodes.push(el("small", "source", "更新说明 · " + r.reason));
    if (r.target_id) nodes.push(button("text-btn go-parent", "查看关联记忆 #" + r.target_id + "（反馈对应 v" + r.target_version + "）", () => detail(r.target_id), "goto"));
    const outcomes = Object.keys(relations).flatMap(key => data[key] || []);
    if (outcomes.length) {
      nodes.push(el("h3", "section-label", "实际反馈 · " + outcomes.length));
      for (const out of outcomes) {
        const ref = button("outcome-row", "", () => detail(out.id));
        ref.append(badge(out), el("span", "", truncate(out.text, 92)), icon("right"));
        nodes.push(ref);
      }
    }
    if (r.history?.length) {
      const history = el("details", "history");
      const summary = el("summary");
      summary.append(icon("history"), "历史版本 · " + r.history.length, icon("down"));
      history.append(summary);
      for (const old of r.history) {
        history.append(el("small", "source", "v" + old.version + " · " + date(old.updated_at, true)), el("p", "old-text", old.text));
      }
      nodes.push(history);
    }
    const actions = [button("text-btn danger", "忘记", () => previewForget(r), "trash"),
      button("button" + (r.target_id ? " accent" : ""), "更正", () => edit(r), "pen")];
    if (!r.target_id) actions.push(button("button accent", "补充结果", () => feedback(r), "plus"));
    dialog("记忆详情", nodes, actions);
  } catch (err) {
    if (seq === session.dialogSeq) dialog("无法读取", [el("p", "error", err.message)]);
  }
}
function field(form, name, title, config = {}) {
  const label = el("label", "field", title);
  const control = el(config.options ? "select" : config.multiline ? "textarea" : "input");
  control.name = name;
  if (config.options) {
    for (const [k, v] of Object.entries(config.options)) {
      control.add(new Option(v, k));
    }
  } else {
    control.placeholder = config.placeholder || "";
    control.maxLength = config.max || (config.multiline ? 100000 : 120);
  }
  control.value = config.value ?? "";
  control.required = !config.optional;
  label.append(control);
  form.append(label);
  return control;
}
async function mutate(fn, message) {
  if (session.saving) return;
  session.saving = true;
  sheet.classList.add("saving");
  try {
    const saved = await fn();
    if (typeof message === "function") message(saved);
    else sheet.close();
    session.recent = [];
    session.current = null;
    ++session.answerSeq;
    busy(false);
    showRecents();
    byId("response").replaceChildren();
    byId("inline-evidence").replaceChildren();
    byId("evidence").replaceChildren();
    if (typeof message !== "function") toast(message);
    if (session.page === "library") refreshLibrary();
    else byId("records").replaceChildren();
    if (session.page === "companion") window.workspace?.companion.refresh();
    if (session.page === "layers") layers.refresh();
    await status().catch(() => {});
    if (!session.busy && !session.current) {
      const draft = input.value;
      resetThread(false);
      input.value = draft;
      fitInput();
    }
    chats.refreshCurrent();
  } catch (err) {
    dialogError(err);
  } finally {
    session.saving = false;
    sheet.classList.remove("saving");
  }
}
function entryDialog(title, form, back, label, submit) {
  form.id = "entry-form";
  const cancel = button("button", "取消", back);
  const save = el("button", "button accent", label);
  save.type = "submit";
  save.setAttribute("form", form.id);
  form.addEventListener("submit", event => {
    event.preventDefault();
    const payload = Object.fromEntries(new FormData(form));
    for (const key of Object.keys(payload)) payload[key] = payload[key].trim();
    if (!payload.text) return dialogError(new Error("请输入具体内容。"));
    submit(payload);
  });
  dialog(title, [form], [cancel, save]);
  form.querySelector("textarea").focus();
  return save;
}
function longhunControls(form, record, save) {
  if (record && (record.source !== LONGHUN_SOURCE || record.actor !== "owner" || record.target_id)) return;
  const {text, kind, source, actor} = form.elements;
  const hint = el("p", "hint");
  hint.id = "longhun-hint";
  hint.setAttribute("role", "status");
  let preset, previous;
  function update() {
    const marked = (record?.source ?? source.value.trim()) === LONGHUN_SOURCE;
    const ready = marked && kind.value === "note" && (record?.actor ?? actor.value) === "owner";
    if (preset) preset.textContent = ready && previous ? "撤销龙魂预设" : "准备龙魂共享笔记";
    // Match the QQ host's UTF-16 check without maxlength, which would truncate a paste.
    const count = text.value.length;
    save.disabled = ready && count > LONGHUN_LIMIT;
    hint.hidden = !marked;
    hint.textContent = !ready ? "仅本人笔记可在龙魂中绑定。当前按普通记忆保存。"
      : count + " / " + LONGHUN_LIMIT + "（UTF-16） · " + (save.disabled
        ? "超出上限，正文已保留，请缩短后再保存。"
        : "保存只写入当前库。须在龙魂按编号再次批准，群回复可能公开内容。");
    hint.className = save.disabled ? "error" : "hint";
  }
  const block = el("div", "longhun-preset");
  if (!record) {
    preset = button("text-btn", "准备龙魂共享笔记", () => {
      if (previous && source.value.trim() === LONGHUN_SOURCE && kind.value === "note" && actor.value === "owner") {
        [source.value, kind.value, actor.value] = previous;
        previous = null;
      } else {
        previous = [source.value, kind.value, actor.value];
        source.value = LONGHUN_SOURCE;
        kind.value = "note";
        actor.value = "owner";
      }
      update();
    }, "note");
    block.append(preset);
  }
  block.append(hint);
  form.append(block);
  form.addEventListener("input", update);
  form.addEventListener("change", update);
  update();
}
function edit(record) {
  const form = el("form");
  field(form, "text", "内容", {multiline: true, value: currentText(record), placeholder: "记下一件事、一个想法或决定…"});
  if (!record?.target_id) {
    const fields = el("div", "fields");
    const options = {...kinds};
    delete options.outcome;
    if (record?.actor === "agent") delete options.fact;
    field(fields, "kind", "类型", {options, value: record?.kind || "note"});
    if (!record) field(fields, "actor", "说话人", {options: actors, value: "owner"});
    form.append(fields);
  }
  if (record) {
    field(form, "reason", "更正原因（选填）", {placeholder: "如口误、计划变动", max: 256, optional: true});
    form.append(el("p", "hint", "原文会保留在历史版本中，旧版的关联反馈不会用来判断新版。"));
  } else {
    field(form, "source", "来源", {value: "手动记录", placeholder: "个人笔记、聊天、工作复盘等", max: 128});
  }
  const save = entryDialog(record ? "更正记忆" : "新增记忆", form,
    () => record ? detail(record.id) : sheet.close(), record ? "保存更正" : "保存记忆", payload => {
      const shared = longhunNote({...record, ...payload});
      if (shared && form.elements.text.value.length > LONGHUN_LIMIT) return dialogError(new Error("龙魂共享笔记最多 600 个 UTF-16 单元。"));
      if (record) {
        payload.reason ||= "更正";
        payload.expected_version = record.version;
        mutate(() => api("memories/" + record.id, "PATCH", payload), shared ? longhunReceipt : "已保存更正");
      } else {
        if (!payload.source) return dialogError(new Error("请填写记忆来源。"));
        mutate(() => api("memories", "POST", payload), shared ? longhunReceipt : "已存入记忆库");
      }
    });
  longhunControls(form, record, save);
}
function feedback(r) {
  const form = el("form");
  form.append(el("p", "quote", truncate(r.text, 135)));
  const group = el("fieldset", "choices");
  group.append(el("legend", "", "实际结果与这条记忆的关系"));
  for (const [value, [label, glyph]] of Object.entries(relations)) {
    const choice = el("label", value);
    const radio = el("input");
    Object.assign(radio, {type: "radio", name: "relation", value, checked: value === "uncertain"});
    choice.append(radio, icon(glyph), label);
    group.append(choice);
  }
  form.append(group);
  field(form, "text", "实际结果", {multiline: true, placeholder: "发生了什么？记录观察到的结果。"});
  entryDialog("补充实际结果", form, () => detail(r.id), "保存结果", payload =>
    mutate(() => api("memories/" + r.id + "/outcomes", "POST", {...payload, expected_version:r.version}), "实际结果已关联到记忆"));
}
async function previewForget(r) {
  const seq = dialog("忘记这条记忆？", [el("div", "loader", "正在检查关联内容…")]);
  const path = "memories/" + r.id + "/forget";
  try {
    const {ids, versions} = await api(path, "POST", {confirm: false});
    if (versions[0] !== r.version) throw new Error("记忆已变化，请重新打开记录后再预览。");
    if (seq !== session.dialogSeq || !sheet.open) return;
    const preview = el("p", "warning", (r.conversation
      ? "将删除该条共享记忆，原聊天保留。删除整段聊天可同时移除该会话的记忆。"
      : "将删除这条记忆及其历史版本。") +
      (ids.length > 1 ? "同时删除 " + (ids.length - 1) + " 条关联记录。" : "") + "此操作无法撤销。");
    const apply = button("button destructive", "确认忘记", () =>
      mutate(() => api(path, "POST", {confirm: true, expected_ids: ids, expected_versions: versions}), "已删除 " + ids.length + " 条记录"));
    dialog("忘记这条记忆？", [el("p", "quote", truncate(r.text, 180)), preview],
      [button("button", "取消", () => detail(r.id)), apply]);
  } catch (err) {
    if (seq === session.dialogSeq) dialog("无法预览", [el("p", "error", err.message)]);
  }
}
// Keep in-flight requests and drafts attached to their conversation, including
// when another thread is selected. Only persisted chats enter the sidebar.
const chats = (() => {
  const composer = byId("chat-composer");
  const message = byId("message");
  const remember = byId("remember");
  try {
    if (localStorage.getItem("everything.autoRemember") === "off") remember.checked = false;
  } catch { /* The switch still works when local storage is blocked. */ }
  const log = byId("chat-messages");
  const scroll = byId("chat-scroll");
  const threads = new Map();
  const path = t => "chats/" + encodeURIComponent(t.id);
  const pending = turn => ["pending", "processing"].includes(turn.summary_status);
  const create = id => ({id, turns: [], draft: "", seq: 0, retries: new Set(), readFailures: 0, polls: 0});
  let active = create(null);
  let unsent = null;
  let historySeq = 0;
  let historyKey = "";

  function controls() {
    const t = active;
    const channel = qqChannel(t.channel);
    const readOnly = !!channel;
    byId("qq-thread").hidden = !readOnly;
    byId("qq-thread-official").hidden = t.channel !== "qq";
    byId("qq-thread-secondary").hidden = t.channel !== "secondary";
    byId("chat-dock").hidden = readOnly;
    message.disabled = readOnly;
    composer.classList.toggle("busy", !!t.sending);
    byId("chat-send").disabled = !!(readOnly || t.loading || t.error || t.sending ||
      !message.value.trim() || !session.info?.chat?.ready);
    const count = byId("message-count");
    count.hidden = message.value.length < 2500;
    count.textContent = message.value.length + " / 3000";
    if (session.page !== "chat") return;
    byId("page-name").textContent = readOnly ? channel + " · " + (t.title || "私聊") : t.title || pages.chat;
    byId("delete-chat").hidden = !t.id || !!t.loading || !!t.error;
    byId("delete-chat").disabled = !!t.sending || !!t.retries.size;
  }
  function fit() {
    message.style.height = "auto";
    message.style.height = Math.min(message.scrollHeight, 132) + "px";
    controls();
  }
  function modelInfo(info) {
    info ||= {};
    const provider = /^opencode[ _-]?go$/i.test(info.provider) ? "OpenCode Go" : serviceLabel(info.provider);
    const summary = info.summary_model || (info.local && info.model) || "摘要模型未配置";
    return {
      chat: [info.model, provider].filter(Boolean).join(" · ") || "聊天模型未配置",
      summary,
      summaryLabel: [summary, serviceLabel(info.summary_provider)].filter(Boolean).join(" · "),
      summaryReady: info.summary_ready ?? (info.local && info.ready),
      scope: info.local ? "聊天模型在" + serviceHost() + "运行。" :
        "新消息、近期对话上下文和相关记忆会发送至 " + (provider || "远程聊天模型") + "。"
    };
  }
  function updateModel() {
    const info = session.info?.chat;
    const models = modelInfo(info);
    const host = serviceHost();
    function setModelBadge(id, label, title, ready) {
      const btn = byId(id);
      btn.title = title + (ready ? " · 已就绪" : " · 未就绪");
      btn.setAttribute("aria-label", btn.title);
      btn.querySelector("span").textContent = label;
      btn.classList.toggle("ready", !!ready);
    }
    setModelBadge("chat-model", models.chat, "聊天模型 · " + models.chat, info?.ready);
    setModelBadge("summary-model", host + " · " + models.summary, host + "摘要 · " + models.summaryLabel, models.summaryReady);
    byId("remember-label").title = host + "只提炼你的发言。关闭后仍保留" + host + "聊天记录，聊天模型仍会使用近期上下文和相关记忆。";
    const alerts = [];
    if (!info?.ready) alerts.push("聊天模型未就绪。" + (serviceLabel(info?.detail) || "请检查模型配置。"));
    if (!models.summaryReady) {
      alerts.push(host + "摘要模型未就绪。" +
        (remember.checked ? "新消息将排队等待，模型就绪后自动提炼。" : "自动提炼已关闭。") +
        (serviceLabel(info?.summary_detail) || ""));
    }
    byId("chat-unavailable").hidden = !alerts.length;
    qs("#chat-unavailable span").textContent = alerts.join("\n");
    byId("chat-privacy").textContent = models.scope + "\n" + (remember.checked
      ? "聊天保存在" + host + "。只提炼你的发言，MCP 可读取入库的摘要和原话。"
      : "自动提炼已关闭，聊天记录仍保存在" + host + "。");
    controls();
  }
  async function checkModel() {
    const btn = byId("check-model");
    btn.disabled = true;
    try {
      const info = await status();
      if (info.chat?.ready && modelInfo(info.chat).summaryReady) toast("聊天和" + serviceHost() + "摘要模型均已就绪");
      if (active.turns.some(pending) && !active.loading && !active.sending && !active.retries.size) {
        active.polls = 0;
        read(active);
      }
    } catch (err) { toast(err.message); }
    finally { btn.disabled = false; }
  }
  byId("check-model").addEventListener("click", checkModel);
  function describeModels() {
    const info = session.info?.chat;
    const models = modelInfo(info);
    const host = serviceHost();
    dialog("模型与记忆", [
      el("strong", "", "聊天模型 · " + (info?.ready ? "已就绪" : "未就绪")),
      el("p", "quote", models.chat),
      el("p", "source", serviceLabel(info?.detail)),
      el("p", "", models.scope + "关闭自动提炼后，聊天记录仍保存在" + host + "，聊天模型仍会使用近期上下文和相关记忆。"),
      el("h3", "section-label", host + "摘要 · " + (models.summaryReady ? "已就绪" : "未就绪")),
      el("p", "quote", models.summaryLabel),
      el("p", "source", serviceLabel(info?.summary_detail)),
      el("p", "", "自动提炼只在" + host + "处理你的新发言。助手的回复不会作为你的个人记忆入库。已接入的 MCP 客户端可以读取摘要和对应的整条用户原话。")
    ], [button("button", "重新检查", () => { sheet.close(); checkModel(); }, "refresh"),
        button("button accent", "知道了", () => sheet.close())]);
  }
  for (const id of ["chat-model", "summary-model"]) byId(id).addEventListener("click", describeModels);

  function markCurrent() {
    for (const item of byId("chat-list").children) {
      if (session.page === "chat" && item.dataset.id === active.id) item.setAttribute("aria-current", "true");
      else item.removeAttribute("aria-current");
    }
  }
  async function refreshHistory(background = false) {
    const seq = ++historySeq;
    const list = byId("chat-list");
    try {
      const history = await api("chats");
      if (seq !== historySeq) return;
      // The backend counts the identity slot for revision checks. Exclude it only in display labels.
      const items = history.items.map(item => item.channel === "qq" && item.title === QQ_GUEST_TITLE
        ? {...item, title: item.turn_count > 1 ? "官方 QQ 私聊" : item.title, guestSlot: true} : item);
      qq.history(items);
      window.workspace?.history(items);
      if (background && qqChannel(active.channel) && !active.loading && !active.retries.size) {
        const current = items.find(entry => entry.id === active.id);
        const changed = current && (current.turn_count !== active.turns.length || current.updated_at !== active.updatedAt);
        if (changed || (!current && !active.error)) read(active, !!active.error);
      }
      const key = JSON.stringify(items);
      if (background && key === historyKey) return;
      historyKey = key;
      list.replaceChildren();
      if (!items.length) list.append(el("p", "", "还没有对话"));
      for (const entry of items) {
        const btn = button("recent-item", "", () => open(entry.id, null, entry.channel));
        btn.dataset.id = entry.id;
        const count = entry.guestSlot ? Math.max(0, entry.turn_count - 1) : entry.turn_count;
        btn.title = [entry.title, count + " 轮", date(entry.updated_at, true)].join(" · ");
        const channel = qqChannel(entry.channel);
        if (channel) {
          btn.append(el("span", "qq-tag", channel));
          btn.title = qqPrivate(entry.channel) + " · " + btn.title;
        }
        btn.append(el("span", "", entry.title));
        list.append(btn);
      }
      markCurrent();
    } catch (err) {
      if (seq === historySeq && !background) {
        historyKey = "";
        list.replaceChildren(el("p", "", err.message));
      }
    }
  }

  // Only the app chooses element names. Model output always becomes text, never HTML or URLs.
  function inlineText(parent, text, bold = true) {
    const tokens = bold ? /\x60([^\x60]+)\x60|\*\*(.+?)\*\*/g : /\x60([^\x60]+)\x60/g;
    let cursor = 0;
    for (const token of text.matchAll(tokens)) {
      if (token.index > cursor) parent.append(text.slice(cursor, token.index));
      if (token[1] !== undefined) parent.append(el("code", "", token[1]));
      else {
        const strong = el("strong");
        inlineText(strong, token[2], false);
        parent.append(strong);
      }
      cursor = token.index + token[0].length;
    }
    if (cursor < text.length) parent.append(text.slice(cursor));
  }
  function answer(text) {
    const body = el("div", "answer");
    const lines = text.replace(/\r\n?/g, "\n").split("\n");
    let paragraph, list, kind, item;
    for (let i = 0; i < lines.length; i++) {
      const line = lines[i].trim();
      if (!line) {
        paragraph = item = null;
        continue;
      }
      const fence = /^(\x60{3,}|~{3,})[^\x60~]*$/.exec(line);
      if (fence) {
        const start = ++i;
        while (i < lines.length) {
          const end = lines[i].trim();
          if (end.startsWith(fence[1]) && /^(\x60+|~+)$/.test(end)) break;
          i++;
        }
        const block = el("pre");
        block.append(el("code", "", lines.slice(start, i).join("\n")));
        body.append(block);
        paragraph = list = null;
        continue;
      }
      const heading = /^#{1,6}\s+(.+)$/.exec(line);
      if (heading) {
        const title = el("h3");
        inlineText(title, heading[1]);
        body.append(title);
        paragraph = list = null;
        continue;
      }
      const bullet = /^(?:[-+*•]\s+|(\d{1,6})(?:[.)]\s+|、\s*))(.+)$/.exec(line);
      if (bullet) {
        const type = bullet[1] ? "ol" : "ul";
        if (!list || kind !== type) {
          kind = type;
          list = el(type);
          if (type === "ol") list.start = Number(bullet[1]);
          body.append(list);
        }
        paragraph = null;
        item = el("li");
        inlineText(item, bullet[2]);
        list.append(item);
        continue;
      }
      if (list && item && /^(?:  |\t)/.test(lines[i])) {
        item.append("\n");
        inlineText(item, line);
        continue;
      }
      list = null;
      if (!paragraph) {
        paragraph = el("p");
        body.append(paragraph);
      } else {
        paragraph.append("\n");
      }
      inlineText(paragraph, line);
    }
    return body;
  }
  const isReceipt = turn => turn.id != null && turn.model === "本地收件";
  function meta(t, turn) {
    const tools = el("div", "chat-meta");
    tools.id = "chat-meta-" + turn.id;
    const refs = Array.isArray(turn.refs) ? turn.refs.filter(id => Number.isSafeInteger(id) && id > 0) : [];
    if (refs.length) {
      const row = el("div", "chat-refs");
      row.append(el("span", "", "参考记忆"));
      for (const id of new Set(refs)) {
        const link = button("chat-ref", "#" + id, () => detail(id));
        link.setAttribute("aria-label", "查看参考记忆 #" + id);
        row.append(link);
      }
      tools.append(row);
    }
    const copyBtn = button("icon-btn", "", () => copy(isReceipt(turn) ? turn.user : turn.assistant), "copy");
    copyBtn.title = isReceipt(turn) ? "复制 QQ 消息" : "复制回复";
    copyBtn.setAttribute("aria-label", copyBtn.title);
    tools.append(copyBtn);
    if (turn.model === "本地插件") {
      tools.append(el("span", "chat-state", serviceHost() + "只读查询 · 未发送给模型，未提炼"));
    } else if (t.syncError && pending(turn)) {
      const error = el("div", "chat-failure");
      error.append(el("p", "", "未能更新提炼进度。" + t.syncError),
        button("text-btn", "重新读取", () => read(t, true), "refresh"));
      tools.append(error);
    } else if (t.retries.has(turn.id) || pending(turn)) {
      const label = turn.summary_status === "pending" ? "已排队，等待" + serviceHost() + "提炼…" : "正在" + serviceHost() + "提炼记忆…";
      tools.append(el("span", "loader", label));
    } else if (turn.summary_status === "failed") {
      const error = el("div", "chat-failure");
      const retryBtn = button("text-btn", "重新提炼", () => retry(t, turn), "refresh");
      error.append(el("p", "", serviceLabel(turn.error) || "提炼记忆失败"), retryBtn);
      tools.append(error);
    } else if (turn.memory_id) {
      const details = el("details", "chat-memory");
      const heading = el("summary");
      heading.append(icon("library"), el("span", "", "已存入记忆 #" + turn.memory_id),
        el("small", "", turn.summary), icon("down"));
      const body = el("div", "chat-memory-body");
      if (turn.summary) body.append(el("p", "", turn.summary));
      if (turn.quote) body.append(el("blockquote", "", "原话 · " + turn.quote));
      body.append(button("text-btn", "查看记忆详情", () => detail(turn.memory_id), "goto"));
      details.append(heading, body);
      tools.append(details);
    } else {
      const labels = {disabled: "本轮未开启提炼", skipped: "本轮没有新增记忆", done: "这条记忆已移除"};
      tools.append(el("span", "chat-state", labels[turn.summary_status] || "未提炼记忆"));
    }
    return tools;
  }
  function article(t, turn) {
    const node = el("article", "chat-turn");
    const user = el("p", "chat-user", turn.user);
    if (turn.id != null) node.id = "chat-turn-" + turn.id;
    if (isReceipt(turn)) {
      node.classList.add("chat-inbox");
      user.setAttribute("aria-label", "QQ 私聊消息");
      const receipt = el("div", "chat-receipt");
      receipt.append(icon("ok"), "QQ 私聊 · " + serviceHost() + "已收到");
      if (turn.created_at) receipt.append(el("time", "", date(turn.created_at, true)));
      node.append(receipt, user, meta(t, turn));
      return node;
    }
    const channel = qqChannel(turn.channel);
    user.setAttribute("aria-label", channel ? qqPrivate(turn.channel) + "消息" : "我");
    node.append(user);
    const heading = el("div", "identity");
    heading.append(mark(), el("strong", "", "Everything"));
    if (channel) heading.append(el("span", "qq-tag", channel));
    if (turn.model) heading.append(el("span", "mode", turn.model === "本地插件" ? "历史查询" : turn.model));
    if (turn.created_at) heading.append(el("time", "", date(turn.created_at, true)));
    node.append(heading);
    if (turn.id == null) node.append(el("span", "loader", "正在思考…"));
    else {
      const view = turn.model === "本地插件" ? el("div", "answer plugin-answer", turn.assistant) : answer(turn.assistant);
      node.append(view, meta(t, turn));
    }
    return node;
  }
  function render(t, end = false, jump) {
    if (active !== t) return;
    const top = scroll.scrollTop;
    const turns = t.channel === "qq" ? t.turns.filter(turn => !isQQSlot(turn)) : t.turns;
    const empty = !t.loading && !t.error && !turns.length && !t.sending && !t.failed;
    const emptyQQ = empty && t.channel === "qq";
    byId("chat").classList.toggle("is-empty", empty && !emptyQQ);
    const expanded = new Set(Array.from(log.querySelectorAll("details[open]"), item => item.parentElement.id));
    log.replaceChildren();
    if (t.loading) log.append(el("p", "loader", "正在读取聊天记录…"));
    else if (t.error) {
      const error = el("div", "chat-load-error");
      error.append(el("p", "error", t.error), button("button", "重新读取", () => read(t, true), "refresh"));
      log.append(error);
    } else if (emptyQQ) {
      const row = el("div", "chat-load-error qq-empty");
      row.append(el("strong", "", "暂无已保存的对话"),
        el("p", "", "访客私聊只保留用于身份确认的会话条目。访客对话内容不会保存，也不会写入个人记忆。"));
      if (window.workspace?.companion) row.append(button("button", "前往跨端身份",
        () => window.workspace.companion.openIdentity(t.id), "shield"));
      log.append(row);
    } else {
      for (const turn of turns) log.append(article(t, turn));
      if (t.sending) log.append(article(t, {user: t.sending.message, model: session.info.chat.model}));
      if (t.failed) {
        const box = el("div", "chat-turn");
        const row = el("div", "chat-failure");
        const sendAgain = button("text-btn", "重新发送", () => send(t.failed.request.message), "refresh");
        row.append(el("p", "", t.failed.error), sendAgain);
        box.append(el("p", "chat-user", t.failed.request.message), row);
        log.append(box);
      }
      for (const id of expanded) {
        const item = byId(id)?.querySelector("details");
        if (item) item.open = true;
      }
    }
    fit();
    const target = jump && byId("chat-turn-" + jump);
    if (target) {
      target.classList.add("linked");
      target.tabIndex = -1;
      target.focus({preventScroll: true});
      target.scrollIntoView({block: "center"});
    } else scroll.scrollTop = end ? scroll.scrollHeight : top;
  }

  function afterSummary() {
    status().catch(() => {});
    if (session.page === "library") refreshLibrary(session.offset);
  }
  function schedule(t) {
    clearTimeout(t.timer);
    if (t.turns.some(pending) && !t.sending && !t.retries.size && !t.syncError) {
      // The local worker keeps jobs even when its model is offline.
      const backoff = Math.min(5, Math.floor(t.polls++ / 8));
      const delay = session.info?.chat?.summary_ready === false ? 60000 : Math.min(60000, 2000 * 2 ** backoff);
      t.timer = setTimeout(() => read(t), delay);
    }
  }
  async function read(t, initial = false, jump) {
    if (!t.id || t.sending || t.retries.size) return render(t, true, jump);
    clearTimeout(t.timer);
    const seq = ++t.seq;
    if (initial) {
      t.loading = true;
      t.polls = 0;
      t.readFailures = 0;
      t.syncError = "";
      render(t);
    }
    try {
      const data = await api(path(t));
      if (seq !== t.seq) return;
      const old = t.turns;
      t.loading = false;
      t.error = "";
      t.readFailures = 0;
      t.syncError = "";
      t.title = data.title;
      t.updatedAt = data.updated_at;
      t.turns = data.turns;
      if (qqChannel(data.channel)) t.channel = data.channel;
      else if (qqChannel(t.turns[0]?.channel)) t.channel = t.turns[0].channel;
      if (t.channel === "qq" && t.turns.length > 1 && isQQSlot(t.turns[0])) t.title = "官方 QQ 私聊";
      if (old.some((turn, i) => pending(turn) && t.turns[i] && !pending(t.turns[i]))) afterSummary();
      if (initial || old.length !== t.turns.length || old.some((v, i) => v.id !== t.turns[i].id)) {
        const nearEnd = scroll.scrollHeight - scroll.scrollTop - scroll.clientHeight < 48;
        render(t, initial || nearEnd, jump);
      } else if (active === t) {
        // Replace just the status row so polling does not interrupt reading.
        const atEnd = scroll.scrollHeight - scroll.scrollTop - scroll.clientHeight < 24;
        for (const [i, turn] of t.turns.entries()) {
          const prev = old[i];
          if (prev.summary_status === turn.summary_status && prev.memory_id === turn.memory_id &&
              prev.summary === turn.summary && prev.quote === turn.quote &&
              String(prev.refs || []) === String(turn.refs || [])) continue;
          byId("chat-meta-" + turn.id)?.replaceWith(meta(t, turn));
        }
        if (atEnd) scroll.scrollTop = scroll.scrollHeight;
        controls();
      }
    } catch (err) {
      if (seq !== t.seq) return;
      if (initial || err.status === 404) {
        t.loading = false;
        t.error = err.message;
        render(t);
        return;
      }
      if (++t.readFailures >= 3) {
        t.syncError = err.message;
        render(t);
        return;
      }
    }
    schedule(t);
  }
  function open(id = null, jump, channel) {
    active.draft = message.value;
    if (!active.id && !active.sending && id) unsent = active;
    active = id ? threads.get(id) || create(id) : unsent || create(null);
    if (qqChannel(channel)) active.channel = channel;
    if (!id) unsent = null;
    if (id) threads.set(id, active);
    message.value = active.draft;
    if (location.hash !== "#chat") location.hash = "chat";
    switchPage("chat");
    if (id) read(active, true, jump);
    else {
      render(active);
      message.focus();
    }
  }
  async function retry(t, turn) {
    if (t.retries.has(turn.id)) return;
    clearTimeout(t.timer);
    ++t.seq;
    t.polls = 0;
    t.readFailures = 0;
    t.syncError = "";
    t.retries.add(turn.id);
    render(t);
    try {
      const result = await api("turns/" + turn.id + "/retry", "POST", {});
      t.turns = t.turns.map(v => v.id === turn.id ? result : v);
      if (!pending(result)) afterSummary();
    } catch (err) { toast(err.message); }
    finally {
      t.retries.delete(turn.id);
      render(t);
      schedule(t);
    }
  }

  function requestId() {
    if (crypto.randomUUID) return crypto.randomUUID();
    // randomUUID is limited to secure contexts on some mobile browsers.
    const bytes = crypto.getRandomValues(new Uint8Array(16));
    bytes[6] = (bytes[6] & 15) | 64;
    bytes[8] = (bytes[8] & 63) | 128;
    const hex = Array.from(bytes, n => n.toString(16).padStart(2, "0")).join("");
    return hex.replace(/^(.{8})(.{4})(.{4})(.{4})(.+)$/, "$1-$2-$3-$4-$5");
  }
  async function send(text = message.value.trim()) {
    const t = active;
    if (qqChannel(t.channel) || !text || !session.info?.chat?.ready || t.loading || t.error || t.sending) return;
    const previous = t.failed?.request;
    const reuse = previous?.message === text && previous.remember === remember.checked;
    const request = {
      thread_id: t.id, message: text, request_id: reuse ? previous.request_id : requestId(),
      remember: remember.checked, use_go: session.info.chat.local === false
    };
    ++t.seq;
    clearTimeout(t.timer);
    t.polls = 0;
    t.readFailures = 0;
    t.syncError = "";
    t.sending = request;
    t.failed = null;
    if (message.value.trim() === request.message) message.value = "";
    render(t, true);
    try {
      const turn = await api("chat", "POST", request);
      t.id = turn.thread_id;
      threads.set(t.id, t);
      t.title ||= truncate(turn.user, 32);
      if (!t.turns.some(v => v.id === turn.id)) t.turns.push(turn);
      refreshHistory();
      if (turn.memory_id) afterSummary();
    } catch (err) {
      t.failed = {request, error: err.message};
      if (active === t) {
        if (!message.value) message.value = request.message;
      } else {
        t.draft ||= request.message;
        if (!t.id) unsent = t;
        toast("另一段对话发送失败，" + err.message);
      }
    } finally {
      t.sending = null;
      render(t, true);
      schedule(t);
    }
  }

  async function forget() {
    const t = active;
    if (!t.id || t.sending || t.retries.size) return;
    const seq = dialog("删除这段对话？", [el("div", "loader", "正在检查关联记忆…")]);
    const url = path(t) + "/forget";
    try {
      const {turn_count, ids, versions} = await api(url, "POST", {confirm: false});
      if (seq !== session.dialogSeq || !sheet.open) return;
      const hasSlot = t.channel === "qq" && t.turns.some(isQQSlot);
      const count = hasSlot ? turn_count - 1 : turn_count;
      const warning = hasSlot && !count ? "将永久删除用于身份确认的会话条目。此操作无法撤销。" :
        "将永久删除 " + count + " 轮聊天和 " + ids.length + " 条关联记忆（含反馈）。此操作无法撤销。";
      const nodes = [el("p", "quote", t.title), el("p", "warning", warning)];
      if (t.channel === "qq") nodes.push(el("p", "source",
        "删除后，该会话的身份确认将失效。仅删除" + serviceHost() + "记录。QQ 中的聊天记录不会随之删除。"));
      if (t.channel === "secondary") nodes.push(el("p", "source",
        "仅删除" + serviceHost() + "记录。QQ 小号的身份确认和 QQ 中的聊天记录将保留。"));
      if (ids.length) nodes.push(el("p", "source", "涉及记忆 #" + ids.join("、#")));
      const apply = button("button destructive", "确认删除", () => mutate(async () => {
        const result = await api(url, "POST", {confirm: true, expected_ids: ids, expected_versions: versions, expected_count: turn_count});
        if (!result.deleted) throw new Error("对话已变更，请关闭窗口后重新预览。");
        ++t.seq;
        clearTimeout(t.timer);
        threads.delete(t.id);
        if (active === t) {
          active = create(null);
          message.value = "";
          render(active);
        }
        refreshHistory();
      }, "已删除对话和关联记忆"));
      dialog("删除这段对话？", nodes, [button("button", "取消", () => sheet.close()), apply]);
    } catch (err) {
      if (seq === session.dialogSeq && sheet.open) dialog("无法预览", [el("p", "error", err.message)]);
    }
  }
  byId("delete-chat").addEventListener("click", forget);
  byId("refresh-chats").addEventListener("click", () => refreshHistory());
  remember.addEventListener("change", () => {
    try {
      localStorage.setItem("everything.autoRemember", remember.checked ? "on" : "off");
    } catch { /* Only the browser preference is optional. */ }
    updateModel();
    toast(remember.checked ? "已开启" + serviceHost() + "自动提炼" : "已关闭自动提炼，聊天记录仍会保存在" + serviceHost());
  });
  message.addEventListener("input", () => {
    active.suggestedDraft = "";
    fit();
  });
  message.addEventListener("keydown", event => {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing && event.keyCode !== 229) {
      event.preventDefault();
      composer.requestSubmit();
    }
  });
  composer.addEventListener("submit", event => {
    event.preventDefault();
    send();
  });
  for (const btn of document.querySelectorAll("#chat-prompts [data-prompt]")) {
    btn.addEventListener("click", () => {
      if (!message.value.trim() || message.value === active.suggestedDraft) {
        message.value = active.suggestedDraft = btn.dataset.prompt;
      } else toast("已保留草稿。清空输入框后可以换个话题。");
      fit();
      message.focus();
    });
  }
  return {
    open, updateModel, refreshHistory, markCurrent,
    refreshCurrent() {
      if (active.id && !active.loading) read(active, !!active.error || !!active.syncError);
    },
    enter(changed) {
      fit();
      markCurrent();
      if (changed) scroll.scrollTop = scroll.scrollHeight;
    }
  };
})();

// Pairing material lives only in the open dialog. Status polling is read-only.
const qq = (() => {
  const labels = {
    unconfigured: "未配置", offline: "离线", connecting: "连接中", pairing: "待配对",
    connected: "已连接", error: "异常", unknown: "未知", unavailable: "状态未知", checking: "查询中"
  };
  let info = {state: "checking"};
  let chat;
  let qqThreads;
  let panel = null;
  let timer, refreshing = false;
  const isOpen = () => panel && sheet.open && panel.seq === session.dialogSeq;
  const pairing = () => info.mode !== "open" && info.state === "pairing" && !info.paired;

  function clearCommand() {
    if (!panel) return;
    clearTimeout(panel.expiryTimer);
    panel.command = "";
    panel.expires = 0;
    const code = byId("qq-command");
    if (code) code.textContent = "";
  }
  function expire() {
    if (!isOpen()) return;
    clearCommand();
    panel.error = "绑定码已过期，请重新生成。";
    paint(true);
  }
  function copyCommand() {
    if (!isOpen() || !pairing() || !panel.command) return;
    if (Date.now() >= panel.expires) return expire();
    copy(panel.command);
  }
  async function generate() {
    if (!isOpen() || !pairing() || panel.busy) return;
    const current = panel;
    const revision = panel.revision;
    current.busy = true;
    current.error = "";
    paint(true);
    try {
      const result = await api("qq/pairing", "POST", {});
      if (!isOpen() || panel !== current || revision !== panel.revision || !pairing()) return;
      const expires = Date.parse(result.expires_at);
      if (!/^绑定 [A-Z0-9]{5}-[A-Z0-9]{5}$/i.test(result.command) || !(expires > Date.now())) {
        throw new Error();
      }
      clearCommand();
      current.command = result.command;
      current.expires = expires;
      current.restarted = false;
      current.expiryTimer = setTimeout(expire, expires - Date.now());
    } catch {
      if (current.revision === revision) current.error = "未能获取绑定码，请刷新状态后重试。";
    } finally {
      if (current.revision === revision) {
        current.busy = false;
        if (current === panel && isOpen()) paint(true);
      }
    }
  }
  function receivedTime(value) {
    const stamp = Date.parse(value);
    return Number.isFinite(stamp) ? new Date(stamp).toLocaleString("zh-CN", {
      month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false
    }) : "";
  }
  function threadLink(id) {
    return button("text-btn", "查看 QQ 对话", () => {
      sheet.close();
      chats.open(id, null, "qq");
    }, "goto");
  }
  function qqHint(text) {
    if (typeof text !== "string" || (onVps() && /(?:QQ|Personal)\.cmd/i.test(text))) return "";
    if (info.mode === "open" && /绑定|配对/.test(text)) return "";
    return serviceLabel(text);
  }
  // Keep the secondary account's authorization separate from the official bot's login.
  function secondaryPanel() {
    const root = el("div", "qq-secondary"), section = el("section", "qq-panel");
    const official = el("h3", "qq-official");
    root.hidden = true;
    root.append(section, official);
    let state, checking = false, busy = false, revision = 0, unsupported = false;
    const active = () => isOpen() && panel.secondary.root === root;
    function render(next, error = "") {
      state = next;
      root.hidden = false;
      official.textContent = next?.available ? "官方机器人 · 备用" : "官方机器人";
      if (!next?.available) {
        section.replaceChildren(el("p", "qq-stat", error || "QQ 小号尚未配置。"));
        return;
      }
      const {paired, pending, owner_tail, candidate_at, groups} = next;
      const tail = /^\d{4}$/.test(owner_tail) ? "尾号 " + owner_tail : "";
      const stamp = receivedTime(candidate_at);
      const valid = pending && tail && stamp && typeof next.candidate === "string" && next.candidate.length > 0;
      const heading = el("div", "qq-status");
      const badge = el("span", "qq-state", paired ? "主号已确认" : pending ? "待确认" : "等待主号私聊");
      badge.dataset.state = "pairing";
      heading.append(el("strong", "", "QQ 小号 · 优先"), badge);
      const owner = tail ? "主号（" + tail + "）" : "主号";
      const hint = paired ? owner + "通过小号私聊与网页共享个人记忆。" :
        valid ? owner + "于 " + stamp + " 发来私聊。请核对尾号和首次收件时间。" :
        "请用" + owner + "私聊小号，发一条普通文字，再回这里刷新状态并确认。";
      section.replaceChildren(heading, el("p", "", hint));
      if (paired || valid) {
        const controls = el("div", "qq-owner-actions");
        if (checking) {
          const warning = paired ? "撤销后，主号将无法通过小号访问个人记忆。已有记忆和官方机器人设置保留。" :
            "确认后，该主号可以通过小号私聊读写你的个人记忆。请确认这条私聊由你发出。";
          const confirm = button("button " + (paired ? "destructive" : "accent"),
            busy ? "正在保存…" : paired ? "确认撤销" : "确认授权主号", () => save(next));
          const cancel = button("button", "取消", () => { checking = false; render(next); });
          confirm.disabled = cancel.disabled = busy;
          controls.append(el("p", "", warning), cancel, confirm);
        } else {
          controls.append(button(paired ? "text-btn" : "button accent", paired ? "撤销主号授权" : "核对主号", () => {
            checking = true;
            render(next);
          }));
        }
        section.append(controls);
      }
      if (error) section.append(el("p", "error", error));
      const rules = el("div", "qq-events");
      const model = chat?.local === false && chat.provider ? "（" + chat.provider + "）" : "";
      rules.append(el("p", "", (paired ? "其他好友" : "确认前，主号和其他好友都") + "按访客聊天，不读写个人记忆。"),
        el("p", "", "小号接收已加入各群的合规新文字，交由本地小模型归纳。仅在获准的 " + groups + " 个群里回应真实 @，回复时不读取个人记忆。"),
        el("p", "", "需要回复的提问会交给主聊模型" + model + "。"),
        el("p", "qq-diagnostic", "小号已配置。此页仅显示官方机器人的连接状态，小号在线情况请在 QQ 中核实。"));
      section.append(rules);
    }
    async function save(shown) {
      if (!active() || busy || !checking || shown !== state) return;
      ++revision;
      busy = true;
      render(shown);
      const body = shown.paired ? {action: "revoke", confirm: true}
        : {action: "approve", candidate: shown.candidate, confirm: true};
      try {
        const next = await api("secondary", "POST", body);
        if (!active()) return;
        checking = false;
        render(next);
        toast(shown.paired ? "已撤销主号授权" : "已授权主号共享个人记忆");
      } catch {
        if (!active()) return;
        checking = false;
        render(null, "无法确认小号授权状态，请刷新后重新核对。");
      } finally {
        busy = false;
      }
    }
    async function read() {
      if (!active() || busy || unsupported) return;
      const id = ++revision;
      try {
        const next = await api("secondary");
        if (!active() || id !== revision || JSON.stringify(next) === JSON.stringify(state)) return;
        checking = false;
        render(next);
      } catch (err) {
        if (!active() || id !== revision) return;
        checking = false;
        if (err.status === 404 || err.status === 405) root.hidden = unsupported = true;
        else if (state !== undefined) render(null, "暂时无法读取 QQ 小号状态，请刷新重试。");
      }
    }
    return {root, read};
  }
  function showOpenMode(nodes, threadId) {
    const detail = qqHint(info.detail);
    const diagnostic = qqHint(info.pair_hint);
    if (detail) nodes.push(el("p", "", detail));
    const lead = info.state === "connected" ? "在 QQ 私聊里直接发送普通文字即可。"
      : "连接后，在 QQ 私聊里直接发送普通文字即可。";
    nodes.push(el("p", "", lead + "消息放行范围由 QQ 平台管理。"),
      el("p", "qq-scope", typeof info.scope_detail === "string" && info.scope_detail ||
        "未确认的私聊按访客单轮对话，不读写个人记忆。只有在「陪伴 → 跨端身份」确认的本人可与网页共享个人记忆。"));
    const events = el("div", "qq-events");
    events.setAttribute("role", "status");
    for (const [label, value] of [
      ["最近文字私聊", info.last_private_at],
      ["最近接收", info.last_received_at],
      ["最近回复", info.last_replied_at]
    ]) {
      const row = el("div", "qq-event");
      row.append(el("span", "", label), el("time", "", receivedTime(value) || "暂无"));
      events.append(row);
    }
    if (diagnostic) events.append(el("p", "qq-diagnostic", diagnostic));
    nodes.push(events);
    if (threadId) nodes.push(threadLink(threadId));
    const privacy = el("div", "qq-privacy");
    const scope = chat?.local === false
      ? "提问会发送至 " + (chat.provider || "远程聊天模型") + "。只有本人的私聊会附带近期对话和相关记忆。"
      : chat?.local ? "聊天回复由" + serviceHost() + "模型生成。" : "";
    privacy.append(el("p", "", "访客首次私聊只保留待确认的会话条目，不保存对话内容。已有会话可直接在「陪伴 → 跨端身份」中选择。"));
    if (onVps()) {
      privacy.append(el("p", "", "QQ 私聊由服务器收发。" + scope +
        "本人会话的记忆在服务器上提炼，入库后可由 MCP 检索。网页提炼开关不影响 QQ。"),
        el("p", "", info.state === "connected"
          ? "机器人运行在服务器上，关闭网页或断开 SSH 隧道不影响 QQ 收发。"
          : "请在服务器上检查 QQ 机器人配置和运行状态。"));
    } else {
      if (chat?.local === false) privacy.append(el("p", "", scope + "本机自动提炼本人的私聊发言，入库后可由 MCP 检索。"));
      privacy.append(el("p", "", "在电脑上运行 QQ.cmd 可配置和管理机器人连接。"));
    }
    if (window.workspace?.companion) {
      nodes.push(button("text-btn", "确认本人会话", () => {
        sheet.close();
        window.workspace.companion.openIdentity();
      }, "shield"));
    }
    panel.body.replaceChildren(...nodes, privacy);
  }
  function paint(force = false) {
    if (!isOpen()) return;
    const state = info.state;
    const threadId = !qqThreads || qqThreads.includes(info.thread_id) ? info.thread_id : qqThreads[0];
    const key = JSON.stringify([info, chat?.local, chat?.provider, threadId, onVps()]);
    if (panel.key === key && !force) return;
    panel.key = key;
    const title = el("div", "qq-status");
    const label = el("span", "qq-state", labels[state]);
    label.dataset.state = state;
    title.append(label);
    const name = (info.mode === "open" || ["pairing", "connected"].includes(state)) && info.bot_name;
    if (name) title.append(el("strong", "", name));
    if (info.mode !== "open" && info.paired) title.append(el("span", "qq-stat", "账号已配对"));
    const nodes = [title];
    if (state === "checking") {
      panel.body.replaceChildren(el("p", "loader", "正在读取连接状态…"));
      return;
    }
    if (state === "unavailable") {
      panel.body.replaceChildren(title, el("p", "", connectionHint()));
      return;
    }
    if (onVps() && state === "unknown") {
      panel.body.replaceChildren(title, el("p", "", "服务器暂未提供 QQ 状态。请在服务器上检查 QQ 机器人服务。"));
      return;
    }
    if (!onVps() && (state === "unknown" || (state === "unconfigured" && (session.info?.demo || /Personal\.cmd/i.test(info.detail))))) {
      const link = el("a", "button accent", "打开个人库");
      link.href = "http://127.0.0.1:18428/#qq";
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      link.append(icon("goto"));
      panel.body.replaceChildren(title,
        el("p", "", "当前服务不支持 QQ 接入。请先在电脑上运行 Personal.cmd，再打开默认个人库。"),
        link, el("p", "source", "演示库和个人库独立保存。"));
      return;
    }
    if (info.mode === "open") return showOpenMode(nodes, threadId);
    const detail = qqHint(info.detail);
    if (detail && state !== "unconfigured" && !pairing()) nodes.push(el("p", "", detail));
    if (pairing()) {
      const received = receivedTime(info.last_private_at);
      const notice = el("div", "qq-pair-help");
      notice.id = "qq-pair-help";
      notice.setAttribute("role", "status");
      if (panel.restarted || received || info.pair_hint) {
        notice.classList.add("attention");
        notice.append(el("strong", "", panel.restarted
          ? "服务已重新启动，旧绑定码已失效。请重新生成绑定码。"
          : "请先完成配对，机器人才能回复普通聊天。"));
      }
      if (received) {
        notice.append(el("p", "", "最近收到文字私聊 · " + received));
      } else if (has(info, "last_private_at")) {
        notice.append(el("p", "", "本次连接尚未收到文字私聊。"));
      } else if (detail) notice.append(el("p", "", detail));
      if (qqHint(info.pair_hint)) notice.append(el("p", "", qqHint(info.pair_hint)));
      nodes.push(notice);
      nodes.push(el("p", "", "用自己的手机 QQ 私聊" + (name ? "「" + name + "」" : "这个官方机器人") +
        "，发送完整的绑定内容（含“绑定”二字）。请勿转发或发到群里。"));
      if (panel.command) {
        const row = el("div", "qq-code-row");
        const code = el("code", "", panel.command);
        code.id = "qq-command";
        const copyBtn = button("button accent", "复制绑定码", copyCommand, "copy");
        copyBtn.id = "qq-copy";
        row.append(code, copyBtn);
        const until = new Date(panel.expires).toLocaleTimeString("zh-CN", {hour12: false});
        nodes.push(row, el("p", "source", "等待配对 · " + until + " 前有效。未确认时，可在有效期内重新发送同一条绑定消息。"));
      } else {
        const create = button("button accent", panel.busy ? "正在生成…" : "生成绑定码", generate, "pair");
        create.id = "qq-pair";
        create.disabled = !!panel.busy;
        nodes.push(create, el("p", "source", "一次性绑定码，10 分钟内有效。配对成功后这里会自动更新。"));
      }
      if (panel.error) nodes.push(el("p", "error", panel.error));
    } else if (state === "unconfigured") {
      nodes.push(el("p", "", onVps() ? "请在服务器上配置并启动 QQ 官方机器人。"
        : "在电脑上运行 QQ.cmd，按提示配置并启动官方机器人。连接成功后可以用手机 QQ 直接私聊。"));
    } else {
      const times = [];
      if (info.last_received_at) times.push("最近收到 · " + date(info.last_received_at, true));
      if (info.last_replied_at) times.push("最近回复 · " + date(info.last_replied_at, true));
      if (times.length) nodes.push(el("div", "qq-stat", times.join("\n")));
      if (threadId) nodes.push(threadLink(threadId));
      const tip = state === "connected" ? "打开手机 QQ 私聊机器人即可。"
        : state === "connecting" ? "连接成功后，这里的状态会自动更新。" : "";
      nodes.push(el("p", "", tip + (onVps() ? "请在服务器上管理机器人连接和配对。" : "在电脑上运行 QQ.cmd 可管理连接和配对。")));
    }
    const privacy = el("div", "qq-privacy");
    const scope = chat?.local === false
      ? "新消息、近期上下文和相关记忆会发送至 " + (chat.provider || "远程聊天模型") + "。"
      : chat?.local ? "聊天回复由" + serviceHost() + "模型生成。" : "发送前请核对聊天模型和数据范围。";
    privacy.append(el("p", "", "配对后，机器人会回复本人发来的单聊文本。QQ 和网页共用" + serviceHost() + "记忆库。" + scope),
      el("p", "", serviceHost() + "保留聊天记录，默认从你的 QQ 发言中提炼记忆，跳过寒暄和明确要求不记的内容。网页提炼开关不影响 QQ。MCP 客户端可读取已入库的摘要和原话。"));
    panel.body.replaceChildren(...nodes, privacy);
  }
  function schedule() {
    clearTimeout(timer);
    if (document.hidden || (!isOpen() && info.state === "unknown")) return;
    const monitoring = isOpen() && (pairing() || (info.mode === "open" && info.state === "connected"));
    const wait = monitoring ? 2000 : info.state === "connecting" ? 5000
      : isOpen() || ["connected", "pairing"].includes(info.state) ? 12000 : 60000;
    timer = setTimeout(refresh, wait);
  }
  function update(next, currentChat = session.info?.chat) {
    chat = currentChat;
    const previousBot = info.bot_name;
    info = next && has(labels, next.state) ? next : {state: "unknown"};
    if (info.state === "pairing" && info.mode === "open") info = {...info, state: "connecting"};
    else if (info.state === "pairing" && info.paired) info = {...info, state: "connected"};
    for (const id of ["qq-state", "qq-mobile-state", "qq-thread-state"]) {
      const tag = byId(id);
      tag.dataset.state = info.state;
      tag.textContent = labels[info.state];
      tag.title = "官方机器人" + labels[info.state];
    }
    // Retain only the opaque session marker across a brief connection loss.
    const restarted = panel && pairing() && panel.pairSession !== undefined &&
      panel.pairSession !== (info.pair_session || "");
    if (panel && pairing()) panel.pairSession = info.pair_session || "";
    if (panel && (!pairing() || info.bot_name !== previousBot || restarted)) {
      clearCommand();
      panel.revision++;
      panel.restarted = restarted;
      panel.busy = false;
      panel.error = "";
    }
    paint();
    if (isOpen()) panel.secondary.read();
    schedule();
  }
  async function refresh() {
    if (refreshing || document.hidden) return;
    refreshing = true;
    const reconnect = info.state === "unavailable" || !session.info;
    try {
      if (reconnect) await status();
      else {
        // Do not replace the current chat model or touch the user's draft in the background.
        const data = await api("status");
        if (data.deployment?.kind !== session.info.deployment?.kind) applyStatus(data);
        else {
          updateCount(data.count);
          session.info.qq = data.qq;
          session.info.deployment = data.deployment;
          updateConnection(data);
          update(data.qq, data.chat);
        }
      }
      if (reconnect || info.thread_id || info.state === "connected") chats.refreshHistory(true);
    } catch {
      qs(".local").classList.remove("ready");
      byId("connection").textContent = "连接失败";
      window.workspace?.health(null);
      if (onVps()) showDisconnected(connectionHint(), refresh);
      update({state: "unavailable"});
    } finally {
      refreshing = false;
      schedule();
    }
  }
  function open() {
    drawer(false);
    if (isOpen()) return;
    const body = el("div", "qq-panel"), secondary = secondaryPanel();
    const seq = dialog("QQ 共享记忆", [secondary.root, body], [
      button("button", "刷新状态", refresh, "refresh"),
      button("button accent", "关闭", () => sheet.close())
    ]);
    panel = {body, secondary, seq, revision: 0, pairSession: pairing() ? info.pair_session || "" : undefined};
    paint();
    if (session.info || info.state === "unavailable") refresh();
  }
  sheet.addEventListener("close", () => {
    if (!panel) return;
    clearCommand();
    panel = null;
    if (location.hash === "#qq") history.replaceState(null, "", "#chat");
    schedule();
  });
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) clearTimeout(timer);
    else {
      if (panel?.expires && Date.now() >= panel.expires) expire();
      if (isOpen() || info.state !== "unknown") refresh();
    }
  });
  return {
    open, update, isOpen,
    history(items) {
      qqThreads = items.filter(entry => entry.channel === "qq").map(entry => entry.id);
      paint();
    }
  };
})();

// This management view combines three projections. Never use it as group chat context.
const layers = (() => {
  const search = byId("layers-query"), results = byId("layers-content"), note = byId("layers-status");
  const filters = byId("topics-kinds"), memoryHint = search.placeholder;
  const topicPages = [];
  const receiptTime = new Intl.DateTimeFormat("zh-CN", {year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false});
  const titles = {
    personal: ["个人记忆", "你的记录与对话原话。可打开来源核对或更正。", "还没有本人的记忆。"],
    social: ["社交记忆", "已确认的人物关系、他人记录和待核实的群聊摘录。群聊按账号、群和成员区分。", "暂无人物关系或群聊摘录。"],
    persona: ["人格记忆", "交流风格按范围生效。来自个人记忆的候选偏好需要你确认。", "暂无交流风格或待确认的偏好。"]
  };
  let view = "personal", data = null, timer, seq = 0, saving = false;
  let topicKind = "all", otherQuery = "";

  const short = id => id.slice(0, 8);
  const groupKey = ({account, group}) => ({account, group});
  const same = (a, b) => a.account === b.account && a.group === b.group;
  const groupLabel = row => "群 " + short(row.group) + " · 账号 " + short(row.account);
  const scopeLabel = row => row.scope === "personal" ? "主人" :
    groupLabel(row) + (row.speaker ? " · 成员 " + short(row.speaker) : " · 全群");
  const channel = official => official ? "官方 QQ 群 @" : "小号或龙魂群聊";
  const origin = row => channel(data.groups.find(g => same(g, row))?.official);
  const cancel = () => button("button", "取消", () => {if (!saving) sheet.close();});

  async function change(body, message, modal = false, endpoint = "layers") {
    if (saving || session.saving) return;
    saving = true;
    const dialogId = session.dialogSeq;
    if (modal) {
      session.saving = true;
      sheet.classList.add("saving");
    }
    results.inert = true;
    try {
      const response = await api(endpoint, "POST", body);
      if (modal && dialogId === session.dialogSeq) sheet.close();
      toast(typeof message === "function" ? message(response) : message);
      if (endpoint === "history") historyPanel.update(response);
      else await refresh();
    } catch (err) {
      if (endpoint === "history") historyPanel.read();
      if (modal && sheet.open && dialogId === session.dialogSeq) dialogError(err);
      else toast(err.message);
    } finally {
      results.inert = false;
      saving = false;
      if (modal) {
        sheet.classList.remove("saving");
        session.saving = false;
      }
    }
  }
  function confirmChange(title, warning, label, body, done, destructive = true, endpoint = "layers") {
    dialog(title, [el("p", "ly-warning", warning)], [
      cancel(),
      button("button " + (destructive ? "destructive" : "accent"), label, () => change(body, done, true, endpoint))
    ]);
  }
  // Poll only the import status. An open citation or a search stays in place.
  const historyPanel = (() => {
    const root = byId("group-history"), actions = byId("history-actions");
    const phase = byId("history-phase"), bar = byId("history-progress"), hold = byId("history-hold");
    const phases = {
      waiting: "等待扫描", running: "扫描中", complete: "扫描完成",
      partial: "部分完成", error: "扫描失败", paused: "已暂停", held: "暂缓扫描"
    };
    const commands = {
      pause: ["暂停拉取", "只暂停历史扫描。实时收件、聊天和已入库消息的本地处理将继续。", "已暂停历史拉取"],
      resume: ["继续拉取", "继续读取小号可见的群历史，跳过已收录的消息。不会回复历史消息。", "已恢复历史拉取"],
      rescan: ["重新扫描", "从最新消息开始，向前扫描各群可见的历史。已有资料会保留，重复消息会跳过。不会回复历史消息。", "已请求重新扫描"]
    };
    let poll, revision = 0, actionKey = "";
    const active = () => view === "topics" && session.page === "layers" && !document.hidden;
    const known = value => Number.isSafeInteger(value) && value >= 0;
    const count = value => known(value) ? value.toLocaleString("zh-CN") : "—";
    const localDate = {timeZone: "Asia/Shanghai", year: "numeric", month: "2-digit", day: "2-digit"};
    const day = new Intl.DateTimeFormat("zh-CN", localDate);
    const clock = new Intl.DateTimeFormat("zh-CN", {...localDate, hour: "2-digit", minute: "2-digit",
      second: "2-digit", hourCycle: "h23"});
    function optional(id, text) {
      const target = byId(id);
      target.hidden = !text;
      if (target.textContent !== text) target.textContent = text;
    }
    // The retained inventory and its original timestamps survive a scan counter reset.
    function coverage(info) {
      const saved = known(info.history_originals) && info.history_originals > 0;
      byId("history-stock").hidden = !saved;
      byId("history-saved").textContent = "库中已有 " + count(info.history_originals) + " 条原文" +
        (known(info.history_groups) ? " · " + count(info.history_groups) + " 个群" : "");
      byId("history-no-notes").hidden = info.history_topics !== 0 || info.history_relations !== 0;
      const first = Date.parse(info.history_first_at), last = Date.parse(info.history_last_at);
      const dated = saved && Number.isFinite(first) && Number.isFinite(last) && first <= last;
      function interval(formatter) {
        const start = formatter.format(first), end = formatter.format(last);
        return start === end ? start : start + " 至 " + end;
      }
      optional("history-days", dated ? interval(day) + "（北京时间）" : "");
      optional("history-range", dated ? "原文发言时间（北京时间）" + interval(clock) : "");
      optional("history-live", known(info.history_live) ?
        "与实时收件重合 " + count(info.history_live) + " 条，已去重" : "");
      const counts = [
        ["参与多条归纳", info.history_checked], ["单条选摘入库", info.history_single],
        ["待选摘或处理中", info.history_review], ["选摘失败", info.history_review_failed]
      ].filter(([, value]) => known(value));
      byId("history-analysis").hidden = !counts.length;
      byId("history-analysis-counts").textContent = counts.map(([label, value]) =>
        label + " " + count(value) + " 条").join(" · ");
    }
    function stop() {
      clearTimeout(poll);
      ++revision;
    }
    function hide() {
      stop();
      root.hidden = true;
    }
    function update(info) {
      stop();
      if (!active() || !info || !has(phases, info.phase) || typeof info.enabled !== "boolean" ||
          !Number.isSafeInteger(info.run_id) || info.run_id < 0) return hide();
      const reason = typeof info.hold === "string" ? info.hold.trim() : "";
      const state = !info.enabled ? "paused" : reason || info.phase === "paused" ? "held" : info.phase;
      const commandList = state === "paused" ? ["resume"] : ["held", "running"].includes(state) ? ["pause"] :
        state === "waiting" ? ["pause", "rescan"] : ["rescan"];
      const key = info.run_id + "/" + commandList.join("/");
      if (key !== actionKey) {
        actionKey = key;
        actions.replaceChildren(...commandList.map(action => {
          const [label, warning, done] = commands[action];
          return button("text-btn", label, () => {
            if (saving || session.saving) return;
            confirmChange(label + "群聊历史？", warning, "确认" + label,
              {action, run_id: info.run_id, confirm: true}, done, false, "history");
          });
        }));
      }
      root.hidden = byId("history-info").hidden = false;
      const notice = state === "held" && !reason.includes("自动继续")
        ? reason.replace(/([^。！？])$/u, "$1。") + "条件满足后会自动继续。" : reason;
      hold.hidden = !notice;
      if (hold.textContent !== notice) hold.textContent = notice;
      phase.classList.toggle("ly-wait", ["paused", "held", "partial", "error"].includes(state));
      const work = info.history_waiting > 0 ? " · 归纳中" : info.history_review > 0 ? " · 选摘中" : "";
      const status = phases[state] + (state === "complete" ? work : "");
      if (phase.textContent !== status) phase.textContent = status;
      coverage(info);
      bar.hidden = !(info.groups > 0 && Number.isSafeInteger(info.finished));
      if (!bar.hidden) {
        bar.max = info.groups;
        bar.value = info.finished;
      }
      byId("history-groups").textContent = info.groups > 0 ? "已完成 " + count(info.finished) + " / " +
        count(info.groups) + " 个群" : state === "complete" ? "未发现可读的群" : "暂无群列表";
      byId("history-imported").textContent = "本次新增 " + count(info.accepted) + " 条 · 重复 " + count(info.duplicate) + " 条";
      byId("history-scan").textContent = "已扫描 " + count(info.pages) + " 页，共 " + count(info.scanned) +
        " 条。暂停 " + count(info.paused) + " 个群，异常 " + count(info.errors) + " 个群。";
      byId("history-skips").textContent = "已过滤 " + count(info.filtered) + " 条 · 冲突 " + count(info.conflict) +
        " 条 · 已遗忘 " + count(info.forgotten) + " 条";
      byId("history-queue").textContent = "原文 " + count(info.history_originals) + " 条 · 已处理 " +
        count(info.history_processed) + " 条（含跳过）· 待完成 " + count(info.history_waiting) + " 条 · 失败 " +
        count(info.history_failed) + " 条";
      byId("history-notes").textContent = "话题 " + count(info.history_topics) + " 条 · 人物关系线索 " +
        count(info.history_relations) + " 条";
      const stamp = Date.parse(info.updated_at);
      optional("history-updated", Number.isFinite(stamp) ? "扫描更新于 " + clock.format(stamp) + "（北京时间）" : "");
      if (["waiting", "running", "held"].includes(state) || work) poll = setTimeout(read, 10000);
    }
    async function read() {
      stop();
      if (!active()) return;
      const ticket = revision;
      try {
        const info = await api("history");
        if (ticket === revision && active()) update(info);
      } catch (err) {
        if (ticket !== revision || !active()) return;
        if (err.status === 404 || err.status === 405) return hide();
        root.hidden = false;
        byId("history-info").hidden = true;
        phase.textContent = "进度暂不可用";
        phase.classList.add("ly-wait");
        actionKey = "";
        actions.replaceChildren(button("text-btn", "重试读取", read, "refresh"));
      }
    }
    document.addEventListener("visibilitychange", () => document.hidden ? stop() : read());
    return {read, update, hide};
  })();
  function addStyle(initial) {
    // Keep full scoped keys out of DOM attributes, labels and option values.
    const choices = [{scope: "personal"}];
    function include(item) {
      if (!choices.some(c => c.scope === item.scope && same(c, item) && c.speaker === item.speaker)) choices.push(item);
    }
    for (const row of data.groups) {
      if (row.done) include({scope: "group", ...groupKey(row)});
    }
    for (const row of data.social.filter(r => r.kind === "group")) {
      include({scope: "group", ...groupKey(row)});
      include({scope: "speaker", ...groupKey(row), speaker: row.speaker});
    }
    if (initial) include(initial);
    const index = initial ? choices.findIndex(c => c.scope === initial.scope && same(c, initial) && c.speaker === initial.speaker) : 0;
    const form = el("form", "ly-style-form");
    const scope = field(form, "scope", "适用范围", {
      options: choices.map(row => row.scope === "personal" ? "主人" : origin(row) + " · " + scopeLabel(row)),
      value: String(index)
    });
    const explanation = el("p", "hint");
    function describe() {
      const row = choices[scope.selectedIndex];
      explanation.textContent = row.scope === "personal" ? "只用于主人的对话。可从社交记忆的群聊摘录添加指定成员风格。" :
        scopeLabel(row) + "。仅在对应范围内提供给接入的智能体。官方 QQ 群只收件。";
    }
    scope.addEventListener("change", describe);
    describe();
    form.append(explanation);
    const text = field(form, "style", "交流风格", {multiline: true, max: 240, placeholder: "例如，讨论计划时先说结论，再列出下一步。"});
    form.addEventListener("submit", event => {
      event.preventDefault();
      if (!text.value.trim()) return dialogError(new Error("请输入交流风格。"));
      change({action: "add", ...choices[scope.selectedIndex], text: text.value.trim()}, "交流风格已保存", true);
    });
    dialog("添加交流风格", [form], [cancel(), button("button accent", "保存风格", () => form.requestSubmit())]);
  }

  function heading(title, summary, action) {
    const row = el("header", "ly-heading"), intro = el("div");
    intro.append(el("h2", "", title), el("p", "ly-description", summary));
    row.append(intro);
    if (action) row.append(action);
    return row;
  }
  function memoryItem(row) {
    const item = el("article", "ly-item"), meta = el("div", "ly-meta"), actions = el("div", "ly-actions");
    const isGroup = row.kind === "group", candidate = row.kind === "candidate", style = row.kind === "style";
    const label = isGroup ? "待核实" : candidate ? "待确认" : style ? "已生效" :
      row.kind === "relation" ? "人物关系" : row.kind === "other" ? "他人" : kinds[row.kind] || "本人";
    meta.append(el("span", "ly-tag" + (isGroup || candidate ? " ly-wait" : ""), label),
      el("span", "", isGroup ? origin(row) + " · 小模型摘录" : row.source),
      el("time", "", date(row.created_at, true)));
    item.append(meta);
    if (style || isGroup) item.append(el("p", "ly-scope", scopeLabel(row)));
    item.append(el("p", "ly-text", row.text));
    if (isGroup) {
      const source = el("details", "ly-source");
      const [read, panel] = sourceLookup(row);
      source.append(el("summary", "", "查看原文片段"), el("blockquote", "", row.quote));
      item.append(source);
      actions.append(
        read,
        button("text-btn", "添加本群风格", () => addStyle({scope: "group", ...groupKey(row)})),
        button("text-btn", "添加成员风格", () => addStyle({scope: "speaker", ...groupKey(row), speaker: row.speaker})),
        button("text-btn ly-danger", "清除这条", () => confirmChange("清除这条群聊记忆？",
          scopeLabel(row) + " 的这条摘录、对应原文及引用它的归纳将从记忆库删除，无法撤销。QQ 中的消息不受影响。",
          "确认清除", {action: "forget_group", id: row.id}, "已清除这条群聊记忆")));
      item.append(actions, panel);
      return item;
    } else {
      const record = style || row.kind === "relation" ? row.record_id : row.id;
      if (candidate) {
        const ref = {id: row.id, version: row.version};
        actions.append(
          button("button accent", "确认为主人偏好", () => change({action: "confirm", ...ref}, "已确认主人偏好")),
          button("text-btn", "忽略", () => change({action: "dismiss", ...ref}, "已忽略，原记录保留")));
      }
      if (record) actions.append(button("text-btn", "查看来源", () => detail(record)));
      if (style) actions.append(button("text-btn ly-danger", "删除风格", () => confirmChange("删除交流风格？",
        scopeLabel(row) + " 将不再使用这条风格。原始记忆保留。", "确认删除", {action: "delete", id: row.id}, "已删除交流风格")));
    }
    if (actions.childElementCount) item.append(actions);
    return item;
  }
  function received(first, last = first, prefix = "收录于 ") {
    const start = new Date(first), end = new Date(last);
    if (!first || !last || !Number.isFinite(+start) || !Number.isFinite(+end) || start > end) return "时间不详";
    if (+start === +end) return prefix + receiptTime.format(start);
    const range = receiptTime.formatRange ? receiptTime.formatRange(start, end) :
      receiptTime.format(start) + " 至 " + receiptTime.format(end);
    return prefix + range;
  }
  function closeMember() {
    if (sheet.open && sheet.querySelector(".ly-member-query")) sheet.close();
  }
  // Keep the caller's filter, cursor stack and expanded evidence intact. The server
  // resolves identity from one source ID. A visible member number is never a key.
  function memberSources(sourceId, opener) {
    if (saving || sheet.open || !opener.isConnected || session.page !== "layers" || view !== "topics") return;
    const field = el("label", "search"), query = el("input", "ly-member-query");
    query.type = "search";
    query.autocomplete = "off";
    query.maxLength = 1024;
    query.placeholder = "搜索此人在本群的发言";
    query.setAttribute("aria-label", query.placeholder);
    field.append(icon("search"), query);
    const status = el("p", "ly-description"), list = el("div", "ly-member-results");
    status.setAttribute("role", "status");
    const cursors = [];
    let revision = 0, pending;
    const visit = dialog("此人在本群的发言", [field,
      el("p", "ly-description", "仅查所选原文对应的账号和群，只列出这位成员已收录的发言。筛选不影响原列表。"),
      status, list], [
      button("button", "刷新", () => read(), "refresh"),
      button("button accent", "返回原文", () => sheet.close())
    ]);
    function read(debounce = false) {
      clearTimeout(pending);
      const ticket = ++revision;
      const active = () => ticket === revision && visit === session.dialogSeq && sheet.open &&
        opener.isConnected && query.isConnected && session.page === "layers" && view === "topics";
      if (!active()) return;
      list.replaceChildren();
      status.textContent = "正在读取…";
      byId("sheet-body").scrollTop = 0;
      const params = new URLSearchParams();
      if (query.value.trim()) params.set("q", query.value.trim());
      if (cursors.length) params.set("before", cursors.at(-1));
      async function load() {
        if (!active()) return;
        try {
          const args = params.toString();
          const path = "topics/originals/by-source/" + sourceId + (args ? "?" + args : "");
          const result = await api(path);
          if (!active()) return;
          const {items, has_more: earlier} = result;
          if (result.source_id !== sourceId || typeof earlier !== "boolean" || !Array.isArray(items) ||
            items.length > 50 || (earlier && !items.length) || !items.every((row, i) =>
              Number.isSafeInteger(row?.id) && row.id > 0 &&
              row.id < (i ? items[i - 1].id : cursors.at(-1) || Infinity) &&
              typeof row.text === "string" && typeof row.full === "boolean")) {
            status.textContent = "无法核对原文来源，已停止显示。请返回原文重新选择。";
            return;
          }
          status.textContent = items.length ? "" : cursors.length ? "没有更早的记录。" : "没有匹配的发言。";
          for (const row of items) list.append(sourceItem(row, null, sourceId));
          if (!earlier && !cursors.length) return;
          const pager = el("div", "ly-pager");
          function turn(back) {
            if (!active() || !pager.isConnected) return;
            if (back) cursors.pop();
            else cursors.push(items.at(-1).id);
            read();
          }
          const newer = button("button", "较新记录", () => turn(true));
          const older = button("button", "更早记录", () => turn(false));
          newer.disabled = !cursors.length;
          older.disabled = !earlier;
          pager.append(newer, el("span", "", "第 " + (cursors.length + 1) + " 页"), older);
          list.append(pager);
        } catch (err) {
          if (!active()) return;
          status.textContent = err.status === 404 ? "原文已删除或服务暂不支持查证。请返回并刷新列表。" :
            err.status === 400 ? "无法查证这条原文，请检查关键词或返回重新选择。" : "暂时无法读取，请刷新重试。";
        }
      }
      if (debounce) pending = setTimeout(load, 240);
      else load();
    }
    query.addEventListener("input", () => { cursors.length = 0; read(true); });
    read();
  }
  function sourceItem(source, parent, anchor = null) {
    const item = el("article", (parent ? "" : "ly-item ") + "ly-message"), meta = el("div", "ly-meta");
    const interactive = !anchor && parent?.kind !== "group";
    if (anchor === source.id) meta.append(el("strong", "", "所选原文"));
    if (interactive && source.member != null) {
      meta.append(el("strong", "", (parent ? "归纳内成员 " : "本页同群成员 ") + source.member));
    }
    if (!source.full) meta.append(el("span", "ly-tag ly-wait", "旧摘录 · 无完整原文"));
    if (source.history === true) meta.append(el("span", "ly-tag", "历史导入"));
    meta.append(el("time", "", source.original_at ? received(source.original_at, source.original_at, "发言于 ") :
      received(source.created_at)));
    item.append(meta);
    if (!parent && !anchor) item.append(el("p", "ly-scope", channel(source.official) + " · " + groupLabel(source)));
    item.append(el("blockquote", "", source.text));
    if (interactive) {
      const actions = el("div", "ly-actions");
      if (source.full === true && Number.isSafeInteger(source.id) && source.id > 0) {
        actions.append(button("text-btn ly-open-member", "查看此人在本群的发言", e => memberSources(source.id, e.currentTarget)));
      }
      const label = source.full ? "原文" : "旧摘录";
      const details = source.full ? "原文、对应摘录" : "旧摘录";
      actions.append(button("text-btn ly-danger", "删除" + label, () => confirmChange("删除这条" + label + "？",
        groupLabel(parent || source) + " 中的这条" + details + "和引用它的所有归纳都将删除，无法撤销。QQ 中的消息不受影响。",
        "确认删除" + label, {action: "forget_source", id: source.id, confirm: true}, "已清除" + label + "及相关记忆", true, "topics")));
      item.append(actions);
    }
    return item;
  }
  // Social excerpts and multi-message digests use different ID spaces. Read full text only on demand.
  function sourceLookup(row) {
    const single = row.kind === "group", panel = el("div", "ly-evidence");
    const label = single ? "查看原文" : "查看 " + row.source_count + " 条原文";
    let request = 0;
    const toggle = button("text-btn ly-reveal", label, () => {
      panel.hidden = !panel.hidden;
      toggle.setAttribute("aria-expanded", String(!panel.hidden));
      toggle.lastChild.textContent = panel.hidden ? label : "收起原文";
      if (panel.hidden) {
        ++request;
        panel.replaceChildren();
      } else load();
    }, "down");
    panel.hidden = true;
    panel.setAttribute("aria-live", "polite");
    toggle.setAttribute("aria-expanded", "false");
    async function load() {
      const ticket = ++request;
      const active = () => ticket === request && panel.isConnected && session.page === "layers";
      panel.replaceChildren(el("p", "ly-description", "正在读取原文…"));
      try {
        const response = await api((single ? "topics/source/" : "topics/") + row.id);
        if (!active()) return;
        const sources = single ? [response.source] : response.sources;
        panel.replaceChildren();
        if (!single) panel.append(el("p", "ly-description", "成员编号仅用于核对这条归纳。其他归纳和原文列表中的同号可能是不同人。"));
        for (const source of sources) panel.append(sourceItem(source, row));
        if (!sources.length) panel.append(el("p", "ly-description", "已无可用的原文。"));
      } catch (err) {
        if (!active()) return;
        panel.replaceChildren(el("p", "ly-description", err.message), button("text-btn", "重试", load, "refresh"));
      }
    }
    return [toggle, panel];
  }
  function topicItem(row) {
    const item = el("article", "ly-item ly-topic"), meta = el("div", "ly-meta"), actions = el("div", "ly-actions");
    meta.append(el("span", "ly-tag", row.kind === "relation" ? "人物关系" : "话题"),
      el("span", "ly-tag ly-wait", "待核实"), el("time", "", "归纳于 " + date(row.created_at, true)));
    const scope = el("p", "ly-scope");
    scope.append(el("span", "", channel(row.official) + " · " + groupLabel(row)),
      el("time", "", received(row.first_at, row.last_at, "消息时间 ")));
    const [read, panel] = sourceLookup(row);
    actions.append(read, el("span", "ly-meta", row.member_count + " 位成员"),
      button("text-btn ly-danger", "删除归纳", () => confirmChange("删除这条归纳？",
        "仅删除「" + truncate(row.title) + "」。保留原文和单条摘录，删除后无法撤销。",
        "确认删除归纳", {action: "delete", id: row.id, confirm: true}, "已删除归纳，原文保留", true, "topics")));
    item.append(meta, el("h3", "", row.title), el("p", "ly-text", row.summary), scope, actions, panel);
    return item;
  }
  function topicQueue() {
    const controls = el("div", "ly-queue-actions"), {stats, ready} = data;
    const flush = button("button", "立即归纳", () => confirmChange("归纳等待中的群消息？",
      "所有群中符合条件的消息都会排队，每组至少两条同群消息。只在本地处理，不会向群内发送消息。结果取决于原文内容。",
      "确认归纳", {action: "flush"}, r => r.count ? "已提交 " + r.count + " 项，稍后刷新查看" : "暂无可归纳的消息", false, "topics"),
      "play");
    flush.disabled = !ready || !stats.waiting;
    controls.append(flush);
    if (stats.failed) {
      const retry = button("button", "重试失败项", () => change({action: "retry"},
        r => "已重新排队 " + r.count + " 条", false, "topics"), "refresh");
      retry.disabled = !ready;
      controls.append(retry);
    }
    results.append(heading("群聊归纳", "本地小模型按群归纳。成员编号仅在各自的归纳内有效，人物关系请核对原文。", controls),
      queueStats(stats, {waiting: "等待中", processing: "处理中", done: "已归纳", failed: "失败", originals: "来源"}));
    if (!ready) results.append(el("p", "ly-description ly-unavailable", "本地小模型暂不可用，仍可查阅已有归纳和原文。"));
  }
  function renderTopics() {
    const originals = topicKind === "originals";
    if (originals) results.append(heading("群聊原文与旧摘录", "优先显示发言时间，缺失时显示收录时间。成员编号仅在本页同一账号的同一群内有效，与归纳中的编号无关。翻页、搜索或刷新后会重新编号。"));
    else topicQueue();
    for (const row of data.items) results.append(originals ? sourceItem(row) : topicItem(row));
    if (!data.items.length) {
      const empty = topicPages.length ? "没有更早的记录。" : search.value.trim() ? "没有匹配的记录，请更换关键词。" :
        originals ? "还没有保存群聊原文。" : data.stats.originals ?
          "暂无匹配的归纳。可在「原文」中核对已收录的发言，单条选摘请看「社交」。" :
          "暂无匹配的归纳。收到同群多条相关消息后，模型会自动提炼。";
      results.append(el("p", "ly-empty", empty));
    }
    const earlier = data.has_more;
    if (!topicPages.length && !earlier) return;
    const pager = el("div", "ly-pager");
    function turn(back) {
      if (back) topicPages.pop();
      else topicPages.push(data.items.at(-1).id);
      byId("layers").scrollTop = 0;
      data = null;
      render();
      refresh();
    }
    const newer = button("button", "较新记录", () => turn(true));
    const older = button("button", "更早记录", () => turn(false));
    newer.disabled = !topicPages.length;
    older.disabled = !earlier;
    pager.append(newer, el("span", "", "第 " + (topicPages.length + 1) + " 页"), older);
    results.append(pager);
  }
  function groupItem(row) {
    const item = el("article", "ly-item"), meta = el("div", "ly-meta"), actions = el("div", "ly-actions");
    const name = origin(row) + " · " + groupLabel(row);
    const state = !row.enabled ? "已暂停" : row.official && !data.official_enabled ? "总开关已关" : "允许收件";
    meta.append(el("span", "ly-tag" + (state === "允许收件" ? "" : " ly-wait"), state), el("strong", "", name));
    if (row.latest) meta.append(el("time", "", date(row.latest, true)));
    item.append(meta, el("p", "ly-description", "收件 " + row.received + " · 排队及处理中 " + row.queued +
      " · 已入库 " + row.done + " · 失败 " + row.failed));
    const key = groupKey(row);
    actions.append(
      button("text-btn", row.enabled ? "暂停本群" : "恢复本群", () => change(
        {action: "switch", ...key, enabled: !row.enabled}, row.enabled ? "已暂停本群收件" : "已恢复本群权限")),
      button("text-btn ly-danger", "清空并暂停", () => confirmChange("清空并暂停这个群？",
        name + " 的全部群聊摘录、原文、归纳、排队任务、本群及成员风格都将清除，并暂停新收件。操作无法撤销，不影响其他群和 QQ 中的消息。",
        "确认清空并暂停", {action: "forget_scope", ...key, confirm: true}, "该群已清空并暂停")));
    item.append(actions);
    return item;
  }
  function queueStats(queue, labels) {
    const stats = el("div", "queue-stats ly-stats");
    for (const [key, label] of Object.entries(labels)) {
      const cell = el("div", key === "failed" && queue.failed ? "issue" : "");
      cell.append(el("strong", "", queue[key]), el("small", "", label));
      stats.append(cell);
    }
    return stats;
  }
  function renderIntake() {
    const enabled = data.official_enabled, queue = data.queue;
    const toggle = button("button" + (enabled ? "" : " accent"), enabled ? "关闭群 @ 收件" : "开启群 @ 收件", () => {
      if (enabled) return change({action: "official", enabled: false}, "已关闭官方 QQ 群收件");
      confirmChange("开启官方 QQ 群收件？", "接收 QQ 官方转来的群内 @ 机器人纯文字，保留原文，由本地小模型提炼摘录和多条归纳。已暂停的群仍保持暂停。官方机器人不在群内回复。",
        "确认开启", {action: "official", enabled: true}, "已开启官方 QQ 群收件", false);
    });
    toggle.disabled = !data.official_available;
    const state = !data.official_available ? "请先连接官方机器人。" : enabled ? "总开关已开启。" : "总开关已关闭。";
    const retry = button("button", "重试失败任务", () => change({action: "retry"}, r => "已重新排队 " + r.retried + " 条"), "refresh");
    retry.disabled = !queue.failed;
    results.append(heading("官方 QQ 群", state + "官方机器人只接收群内 @ 它的纯文字，不在群内回复。此开关不影响私聊、小号或龙魂。", toggle),
      heading("单条消息摘录", "本地小模型从各渠道的群消息中提炼摘录。查看多条汇总及原文，请切换到「群聊归纳」。", retry));
    const stats = queueStats(queue, {pending: "排队中", processing: "处理中", done: "已入库", skipped: "已跳过", failed: "失败"});
    results.append(stats, heading("按群管理",
      "暂停本群会停止该群收件和小号回复。尚未完成的历史单条选摘会等到恢复本群后再处理，其他已排队任务继续。只暂停历史拉取不影响本地任务。小号仅在获准的群回应真实 @，官方群另受总开关控制。"));
    for (const row of data.groups) results.append(groupItem(row));
    if (!data.groups.length) results.append(el("p", "ly-empty", "首次收到群消息后，可在此管理对应的群。"));
  }
  function render() {
    const intake = view === "intake", topics = view === "topics";
    closeMember();
    if (!topics) historyPanel.hide();
    byId("layers-search").hidden = intake;
    filters.hidden = !topics;
    byId("history-open").hidden = topicKind === "originals";
    search.placeholder = !topics ? memoryHint : topicKind === "originals" ? "搜索群聊原文和旧摘录" : "搜索群聊话题和人物关系";
    search.setAttribute("aria-label", topics ? search.placeholder : "搜索三层记忆");
    for (const filter of filters.querySelectorAll("button")) {
      filter.setAttribute("aria-pressed", String(filter.dataset.kind === topicKind));
    }
    for (const tab of byId("layers-tabs").querySelectorAll("button")) {
      const key = tab.dataset.layer;
      tab.setAttribute("aria-pressed", String(key === view));
      if (titles[key] && !topics) tab.querySelector("span").textContent = data ? data[key].length : "";
    }
    results.replaceChildren();
    if (!data) return;
    if (intake) return renderIntake();
    if (topics) return renderTopics();
    const [title, blurb, empty] = titles[view];
    results.append(heading(title, blurb, view === "persona" ? button("button accent", "添加风格", () => addStyle(), "plus") : null));
    const rows = data[view];
    if (!rows.length) results.append(el("p", "ly-empty", search.value.trim() ? "本层没有匹配的记忆。可切换到其他层或更换关键词。" : empty));
    for (const row of rows) results.append(memoryItem(row));
    if (rows.length >= 30) results.append(el("p", "ly-empty", "当前仅显示前 30 条，可输入关键词缩小范围。"));
  }
  async function refresh() {
    clearTimeout(timer);
    if (session.page !== "layers") return;
    closeMember();
    if (view === "topics") historyPanel.read();
    const visit = ++seq;
    note.textContent = "正在读取…";
    try {
      const query = "q=" + encodeURIComponent(search.value.trim());
      const page = topicPages.length ? "&before=" + topicPages.at(-1) : "";
      const path = topicKind === "originals" ? "topics/originals?" : "topics?kind=" + topicKind + "&";
      const next = await api(view === "topics" ? path + query + page : "layers?" + query);
      if (visit !== seq || session.page !== "layers") return;
      data = next;
      note.textContent = "";
      render();
    } catch (err) {
      if (visit !== seq || session.page !== "layers") return;
      data = null;
      render();
      note.replaceChildren(el("span", "", err.message), button("text-btn", "重试", refresh, "refresh"));
    }
  }
  byId("layers-tabs").addEventListener("click", event => {
    const target = event.target.closest("button[data-layer]");
    if (!target || saving || target.dataset.layer === view) return;
    const changeSource = view === "topics" || target.dataset.layer === "topics";
    if (changeSource) {
      [search.value, otherQuery] = [otherQuery, search.value];
      data = null;
      topicPages.length = 0;
    }
    view = target.dataset.layer;
    render();
    if (!data || view === "intake") refresh();
  });
  function selectTopics(kind) {
    topicKind = kind;
    topicPages.length = 0;
    data = null;
    render();
    refresh();
  }
  filters.addEventListener("click", event => {
    const target = event.target.closest("button[data-kind]");
    if (!target || saving || target.dataset.kind === topicKind) return;
    selectTopics(target.dataset.kind);
  });
  byId("history-originals").addEventListener("click", () => {
    if (saving || view !== "topics") return;
    search.value = "";
    selectTopics("originals");
    filters.querySelector('[data-kind="originals"]').focus();
  });
  byId("layers-refresh").addEventListener("click", refresh);
  search.addEventListener("input", () => {
    clearTimeout(timer);
    // Old cursors belong to the previous query, including during debounce and network latency.
    for (const control of results.querySelectorAll(".ly-pager button, .ly-open-member")) control.disabled = true;
    topicPages.length = 0;
    ++seq;
    timer = setTimeout(refresh, 240);
  });
  return {refresh, closeMember};
})();

async function initialize() {
  try {
    await status();
    chats.refreshHistory();
    if (!session.current && !session.busy) {
      const draft = input.value;
      resetThread(false);
      input.value = draft;
      fitInput();
    }
  } catch (err) {
    showDisconnected(err.message, initialize);
    byId("connection").textContent = "连接失败";
    qq.update({state: "unavailable"});
    byId("response").replaceChildren();
  }
}
byId("composer").addEventListener("submit", event => {
  event.preventDefault();
  ask(input.value, byId("save-question").checked, true);
});
input.addEventListener("input", fitInput);
byId("save-question").addEventListener("change", event => {
  const enabled = event.target.checked;
  input.placeholder = enabled ? "问个问题，或用「记住……」录入记忆" : "问问你的记忆库…";
  toast(enabled ? "新输入将保存在" + serviceHost() + "，提问不会当成事实。" : "已关闭自动记忆");
});
input.addEventListener("keydown", event => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing && event.keyCode !== 229) {
    event.preventDefault();
    byId("composer").requestSubmit();
  }
});
byId("library-query").addEventListener("input", () => {
  clearTimeout(searchTimer);
  session.librarySeq++;
  searchTimer = setTimeout(() => refreshLibrary(), 200);
});
byId("kind-filter").addEventListener("change", () => refreshLibrary());
sheet.addEventListener("cancel", event => {if (session.saving) event.preventDefault();});
sheet.addEventListener("close", () => {
  if (sheet.open) return;
  session.dialogSeq++;
  byId("sheet-body").replaceChildren();
  byId("sheet-footer").replaceChildren();
});
byId("new-ask").addEventListener("click", () => {
  if (session.busy) return toast("请等待当前检索完成");
  goAsk();
  resetThread();
});
const actions = {
  "open-nav": () => drawer(true), "close-nav": () => drawer(false),
  "qq-settings": qq.open,
  "close-sheet": () => {if (!session.saving) sheet.close();},
  "new-chat": () => chats.open(), "create": () => edit(),
  "copy-config": () => copy(byId("mcp-code").textContent),
  "refresh-library": () => refreshLibrary(),
  "summarize": () => {goAsk(); ask("总结我最近的记忆");}
};
document.addEventListener("click", event => {
  const btn = event.target.closest("button, a");
  if (!btn) return;
  if (btn.closest("nav")) drawer(false);
  if (btn.dataset.action && has(actions, btn.dataset.action)) actions[btn.dataset.action]();
  if (btn.dataset.config) {session.config = btn.dataset.config; showConfig();}
});
document.addEventListener("keydown", event => {
  if (sheet.open) return;
  if (event.key === "Escape") drawer(false);
  if (event.altKey && event.key.toLowerCase() === "n") {
    event.preventDefault();
    chats.open();
  }
});
function route() {
  const name = location.hash.slice(1);
  if (name !== "qq" && qq.isOpen()) sheet.close();
  switchPage(name === "qq" ? "chat" : name);
  if (name === "qq") qq.open();
}
window.addEventListener("hashchange", route);
route();
initialize();
