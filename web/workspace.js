"use strict";

// Everything stays same-origin. Descriptions, queries and results are text, never markup.
window.workspace = (() => {
  const root = document.documentElement;
  const grid = byId("plugin-grid");
  const query = byId("plugin-query");
  const icons = {plans: "plan", recent: "history", search: "search", pending: "unknown"};
  const channels = {web: "网页", qq: "QQ", secondary: "QQ 小号"};
  const filters = [...document.querySelectorAll("#plugin-tabs button")];
  let all = [],
    recent = [],
    currentHealth = session.info,
    filter = "all";
  let loadId = 0,
    loaded = false,
    refreshing = null,
    lastLoad = 0;
  const section = (key, fallback) => {
    try {
      return localStorage.getItem("everything." + key) || fallback;
    } catch {
      return fallback;
    }
  };
  function persist(key, value) {
    try {
      localStorage.setItem("everything." + key, value);
    } catch {
      /* Optional UI preference. */
    }
  }
  const small = matchMedia("(max-width:760px)");
  const dark = matchMedia("(prefers-color-scheme:dark)");
  const appearances = {system: ["跟随系统", "auto"], light: ["浅色", "sun"], dark: ["深色", "moon"]};
  let theme = section("theme", "system");
  if (!has(appearances, theme)) theme = "system";
  function applyTheme() {
    const night = theme === "system" ? dark.matches : theme === "dark";
    root.dataset.theme = night ? "dark" : "light";
    qs('meta[name="theme-color"]').content = night ? "#151e1b" : "#fdfcf9";
    byId("theme").replaceChildren(icon(night ? "moon" : "sun"));
    byId("theme").title = "外观 · " + appearances[theme][0];
  }
  function appearance() {
    const options = el("div", "appearance");
    for (const [id, [name, glyph]] of Object.entries(appearances)) {
      const pick = button(
        "button",
        name,
        () => {
          theme = id;
          persist("theme", id);
          applyTheme();
          sheet.close();
        },
        glyph,
      );
      pick.setAttribute("aria-pressed", String(id === theme));
      options.append(pick);
    }
    dialog("外观设置", [options, el("p", "hint", "外观偏好仅保存在当前浏览器。")]);
  }
  function rail(collapsed) {
    root.classList.toggle("collapsed", collapsed);
    persist("collapsed", collapsed ? "yes" : "no");
  }
  byId("collapse-sidebar").onclick = () => {
    rail(true);
    byId("expand-sidebar").focus();
  };
  byId("expand-sidebar").onclick = () => {
    rail(false);
    byId("collapse-sidebar").focus();
  };
  byId("theme").onclick = appearance;
  byId("quick-find").onclick = quick;
  small.addEventListener("change", () => drawer(false));
  dark.addEventListener("change", applyTheme);
  applyTheme();
  root.classList.toggle("collapsed", section("collapsed", "no") === "yes");

  // These values come from the same health poll as the QQ panel, so a failed
  // tunnel never leaves behind a misleading green indicator.
  let statusPanel,
    diagnostics,
    diagnosticId = 0;
  async function readDiagnostics() {
    const id = ++diagnosticId;
    const target = statusPanel;
    try {
      const result = await api("operations");
      if (id === diagnosticId && statusPanel === target) diagnostics = result;
    } catch {
      if (id === diagnosticId && statusPanel === target) diagnostics = false;
    }
    if (id === diagnosticId && statusPanel === target && sheet.open && target?.isConnected) paintHealth();
  }
  function health(info) {
    currentHealth = info;
    companion.badge(info?.care_due);
    const ha = info?.deployment?.ha;
    const waiting =
      ha &&
      (ha.role === "promoted" || ha.witness === "assisting" || !ha.replica_confirmed || !ha.lease_valid);
    byId("system-open").classList.toggle("attention", !!waiting);
    const label = {online: "电脑辅助仲裁在线", dual: "双机保护", assisting: "电脑正在辅助主机续约"};
    byId("system-open").setAttribute(
      "aria-label",
      ["系统状态", byId("connection").textContent, label[ha?.witness]].filter(Boolean).join("，"),
    );
    if (statusPanel && sheet.open && statusPanel.isConnected) {
      paintHealth();
      if (info) readDiagnostics();
    }
  }
  function paintHealth() {
    const info = currentHealth,
      box = statusPanel;
    box.replaceChildren();
    if (!info) {
      box.append(el("p", "error", connectionHint()));
      return;
    }
    const ha = info.deployment?.ha;
    function row(name, value, level = "ok") {
      const line = el("div", "health-row " + level);
      line.append(el("span", "", name), el("strong", "", value));
      box.append(line);
    }
    row("记忆库", (info.demo ? "演示库" : serviceHost()) + " · " + info.count + " 条记忆");
    if (ha?.role === "promoted") {
      row("当前节点", "备机已接管", "warn");
      box.append(el("p", "notice", "原主机保持隔离。当前仅在接管机本地备份，需重新建立异地副本。"));
    } else if (ha) {
      row("主机运行许可", ha.lease_valid ? "有效" : "已失效", ha.lease_valid ? "ok" : "bad");
      const fine = ha.replica_confirmed;
      row("异地复制", fine ? "已确认 · " + ha.last_check_seconds + " 秒前" : "待确认", fine ? "ok" : "warn");
      const via = {online: "双机保护 · 电脑辅助在线", dual: "双机保护", assisting: "电脑正在辅助续约"};
      row("仲裁", via[ha.witness] || "双机保护", ha.witness === "assisting" ? "warn" : "ok");
      if (ha.witness === "assisting" || !fine) {
        box.append(
          el(
            "p",
            "notice",
            (ha.witness === "assisting" ? "请保持电脑在线。" : "") +
              (fine ? "请检查主备续约链路。" : "请先保留重要原文，待两端恢复通信后检查复制进度。"),
          ),
        );
      } else if (ha.witness === "online") {
        box.append(el("p", "hint", "电脑只交换心跳。主备互通时，电脑离线会自动退回双机模式。"));
      }
    }
    if (diagnostics?.backup) {
      const b = diagnostics.backup;
      const old = !b.at || Date.now() - Date.parse(b.at) > 27 * 3600000;
      row(
        b.scope === "offsite" ? "异地加密备份" : "本地加密备份",
        b.at ? date(b.at, true) : "等待首次确认",
        old ? "warn" : "ok",
      );
      box.append(el("p", "hint", "显示上次交付时间。恢复演练结果可在 TestRecovery.cmd 中核对。"));
    }
    const chat = info.chat || {};
    row("聊天模型", chat.ready ? chat.model : "未就绪", chat.ready ? "ok" : "warn");
    row("自动提炼", chat.summary_ready ? chat.summary_model : "未就绪", chat.summary_ready ? "ok" : "warn");
    row("记忆检索", info.encoder || "待确认", "plain");
    row(
      "QQ 官方机器人",
      info.qq?.state === "connected" ? "已连接" : byId("qq-state").textContent,
      info.qq?.state === "connected" ? "ok" : "plain",
    );
    row("MCP 配置", info.deployment?.mcp_transport === "ssh" ? "SSH · 只读" : "本地 · 只读", "plain");
    if (!diagnostics) {
      box.append(
        el("p", "hint", diagnostics === false ? "暂时无法读取提炼进度，请刷新重试。" : "读取提炼进度…"),
      );
      return;
    }
    const stats = diagnostics.summary;
    const strip = el("div", "queue-stats");
    for (const [key, label] of [
      ["done", "已入库"],
      ["pending", "排队"],
      ["processing", "提炼中"],
      ["failed", "失败"],
    ]) {
      const stat = el("div", key);
      if (key === "failed" && stats.failed) stat.classList.add("issue");
      stat.append(el("strong", "", stats[key]), el("small", "", label));
      strip.append(stat);
    }
    box.append(el("h3", "section-label", "聊天提炼"), strip);
    const names = {pending: "排队中", processing: "正在提炼", failed: "提炼失败"};
    if (diagnostics.jobs.length) {
      box.append(el("p", "hint", "打开原对话可核对进度或重试失败的提炼。最多显示 6 项。"));
      for (const job of diagnostics.jobs) {
        const show = button(
          "job-link",
          "",
          () => {
            sheet.close();
            chats.open(job.thread_id, job.id, job.channel);
          },
          qqChannel(job.channel) ? "pair" : "chat",
        );
        show.append(
          el("span", "", channels[job.channel] + " · " + names[job.state]),
          el("time", "", date(job.created_at, true)),
          icon("right"),
        );
        box.append(show);
      }
    }
  }
  function openHealth() {
    drawer(false);
    statusPanel = el("div", "health-panel");
    diagnostics = null;
    paintHealth();
    const retry = button(
      "button",
      "刷新",
      async () => {
        retry.disabled = true;
        try {
          await status();
        } catch {
          health(null);
        } finally {
          retry.disabled = false;
        }
      },
      "refresh",
    );
    dialog("系统状态", [statusPanel], [retry, button("button accent", "完成", () => sheet.close())]);
    if (currentHealth) readDiagnostics();
  }
  byId("system-open").onclick = openHealth;
  function count(n) {
    byId("chat-subtitle").textContent =
      n > 0
        ? "从 " + Number(n).toLocaleString("zh-CN") + " 条记忆里找线索，或聊点新鲜事。"
        : "从一句近况开始，慢慢积累属于你的记忆。";
  }

  const select = byId("kind-filter");
  const typeButtons = [...select.options].map((option) => {
    const chip = button("", option.value ? option.textContent : "全部", () => {
      select.value = option.value;
      select.dispatchEvent(new Event("change"));
    });
    chip.dataset.kind = option.value;
    return chip;
  });
  function showKind() {
    for (const item of typeButtons)
      item.setAttribute("aria-pressed", String(item.dataset.kind === select.value));
  }
  byId("library-types").replaceChildren(...typeButtons);
  select.addEventListener("change", showKind);
  showKind();

  function goto(page) {
    drawer(false);
    if (location.hash !== "#" + page) location.hash = page;
    else switchPage(page);
  }
  function quick() {
    if (sheet.open) return;
    drawer(false);
    const panel = el("div", "quick-panel");
    const field = el("label", "search");
    const search = el("input");
    search.type = "search";
    search.placeholder = "搜索对话、常用查询或记忆";
    search.setAttribute("aria-label", "查找");
    search.autocomplete = "off";
    search.maxLength = 200;
    field.append(icon("search"), search);
    const rows = el("div", "quick-results");
    const hint = el("div", "hint", "↑ ↓ 选择　 Enter 打开　 Esc 关闭");
    panel.append(field, rows, hint);
    let cursor, choices;
    function focusIndex(index) {
      if (!choices.length) return;
      cursor = (index + choices.length) % choices.length;
      choices.forEach((item, i) => item.classList.toggle("chosen", i === cursor));
      choices[cursor].scrollIntoView({block: "nearest"});
    }
    function fill() {
      const raw = search.value.trim();
      const term = raw.toLocaleLowerCase();
      rows.replaceChildren();
      choices = [];
      const add = (glyph, text, note, run, include = false) => {
        if (!include && !(text + " " + note).toLocaleLowerCase().includes(term)) return;
        const btn = button(
          "quick-row",
          "",
          () => {
            sheet.close();
            run();
          },
          glyph,
        );
        btn.append(el("span", "", text), el("small", "", note));
        choices.push(btn);
        rows.append(btn);
      };
      if (raw)
        add(
          "library",
          "在记忆库搜索「" + truncate(raw, 32) + "」",
          "检索",
          () => {
            byId("library-query").value = raw;
            select.value = "";
            showKind();
            if (session.page === "library") refreshLibrary();
            else goto("library");
          },
          true,
        );
      const pagesList = [
        ["chat", "日常聊天", () => goto("chat")],
        ["heart", "陪伴 · 关怀待办", () => companion.open("care")],
        ["people", "人物关系", () => companion.open("people")],
        ["pair", "跨端身份", () => companion.openIdentity()],
        ["pen", "新对话", () => chats.open()],
        ["search", "记忆问答", () => goto("ask")],
        ["library", "记忆库", () => goto("library")],
        ["plus", "新增记忆", () => edit()],
        ["modules", "常用查询", () => goto("plugins")],
        ["pair", "QQ 共享记忆", () => qq.open()],
        ["plug", "MCP 接入", () => goto("mcp")],
        ["pulse", "系统状态", openHealth],
        ["moon", "外观设置", appearance],
      ];
      for (const [glyph, text, run] of pagesList) add(glyph, text, "操作", run);
      for (const p of all) add(icons[p.id] || "modules", p.name, "常用查询", () => preview(p));
      for (const c of recent)
        add("chat", c.title || "未命名对话", qqChannel(c.channel) || "对话", () =>
          chats.open(c.id, null, c.channel),
        );
      focusIndex(0);
    }
    search.oninput = fill;
    search.onkeydown = (e) => {
      if (e.isComposing || e.keyCode === 229) return;
      if (["ArrowDown", "ArrowUp"].includes(e.key)) {
        e.preventDefault();
        focusIndex(cursor + (e.key === "ArrowDown" ? 1 : -1));
      }
      if (e.key === "Enter") {
        e.preventDefault();
        choices[cursor]?.click();
      }
    };
    dialog("快速查找", [panel]);
    fill();
    search.focus();
    const pending = refreshing || ((!loaded || Date.now() - lastLoad > 30000) && load());
    if (pending) {
      pending.then(() => {
        if (!sheet.open || !panel.isConnected) return;
        // Do not change the intended Enter target while the user is navigating with arrows.
        const target = choices[cursor]?.textContent;
        fill();
        const next = choices.findIndex((item) => item.textContent === target);
        if (next > 0) focusIndex(next);
      });
    }
  }
  document.addEventListener("keydown", (event) => {
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k" && !event.isComposing) {
      event.preventDefault();
      if (!sheet.open) quick();
    }
  });
  // The server is authoritative and uses optimistic revisions. Do not replace
  // a new edit with the result of a slow, older list request.
  const apiFor = (p) => "plugins/" + encodeURIComponent(p.id);
  function load() {
    byId("plugin-refresh").disabled = true;
    refreshing = readCatalog(++loadId);
    return refreshing;
  }
  async function readCatalog(ticket) {
    try {
      const result = await api("plugins");
      if (ticket !== loadId) return;
      all = result.items;
      loaded = true;
      lastLoad = Date.now();
      renderCards();
    } catch (err) {
      if (ticket !== loadId) return;
      byId("plugin-result").textContent = loaded ? "未刷新，以下为上次结果" : "暂时无法读取查询";
      if (!loaded) grid.replaceChildren(el("p", "error", err.message));
      if (session.page === "plugins") toast(err.message);
    } finally {
      if (ticket === loadId) {
        refreshing = null;
        byId("plugin-refresh").disabled = false;
      }
    }
  }
  function card(p) {
    const item = el("article", "plugin-card");
    item.dataset.key = p.id;
    const head = el("div", "plugin-heading");
    const mark = el("div", "plugin-symbol " + (p.builtin ? p.id : "custom"));
    mark.append(icon(icons[p.id] || "leaf"));
    const label = el("div", "plugin-title");
    label.append(el("h3", "", p.name));
    label.append(el("span", "plugin-type", p.builtin ? "内置查询" : "自建查询"));
    const config = button("icon-btn", "", () => editPlugin(p), "filter");
    config.title = "设置 · " + p.name;
    config.setAttribute("aria-label", config.title);
    head.append(mark, label, config);
    item.append(
      head,
      el("p", "description", p.description || (p.query ? "按预设关键词查找" : "按最近更新时间列出记忆")),
    );
    const meta = [p.kind ? kinds[p.kind] : "全部类型", p.days ? "近 " + p.days + " 天" : "全部时间"];
    meta.push("最多 " + p.limit + " 条");
    const foot = el("div", "plugin-controls");
    const run = button("text-btn plugin-try", "查询", () => preview(p), "play");
    run.setAttribute("aria-label", "查询 · " + p.name);
    foot.append(el("span", "plugin-meta", meta.join(" · ")), run);
    item.append(foot);
    return item;
  }
  function renderCards() {
    const q = query.value.trim().normalize("NFKC").toLowerCase();
    const filtered = all.filter(
      (p) =>
        (filter === "all" || (filter === "custom" ? !p.builtin : p.builtin)) &&
        [p.name, p.description, p.query].some((value) => value.normalize("NFKC").toLowerCase().includes(q)),
    );
    filters.forEach((btn) => btn.setAttribute("aria-pressed", String(btn.dataset.filter === filter)));
    const previous = grid.contains(document.activeElement) ? document.activeElement : null;
    const id = previous?.closest(".plugin-card")?.dataset.key;
    const focusSelector = previous?.classList.contains("plugin-try") ? ".plugin-try" : ".icon-btn";
    const position = byId("plugins").scrollTop;
    byId("plugin-result").textContent = filtered.length + " 项查询";
    grid.replaceChildren(...filtered.map(card));
    if (!q && filter !== "builtin" && all.filter((p) => !p.builtin).length < 32) {
      const template = el("article", "template-card");
      const lead = el("div", "template-title");
      lead.append(icon("leaf"), el("h3", "", "从模板开始"));
      template.append(lead, el("p", "", "选择常用的筛选条件，按需调整后保存。"));
      const examples = el("div", "templates");
      for (const [name, kind, days, description] of [
        ["近期决定", "decision", 30, "回顾近 30 天做过的决定。"],
        ["每周笔记", "note", 7, "浏览过去一周更新的笔记。"],
        ["我的假设", "hypothesis", 0, "查看尚需验证的想法和相关反馈。"],
      ]) {
        if (all.some((p) => p.name === name)) continue;
        const rule = {...defaults, name, kind, days, description};
        const pick = button("preset", name, () => editPlugin(null, null, rule));
        pick.title = description;
        examples.append(pick);
      }
      if (!examples.childElementCount)
        examples.append(button("button", "新建查询", () => editPlugin(), "plus"));
      template.append(examples);
      grid.append(template);
    }
    if (!grid.childElementCount) {
      const empty = el("div", "plugin-empty");
      empty.append(icon("modules"), el("p", "", "没有匹配的查询。"));
      empty.append(button("button", "新建查询", () => editPlugin(), "plus"));
      grid.append(empty);
    }
    byId("plugins").scrollTop = position;
    if (id) {
      [...grid.children]
        .find((row) => row.dataset.key === id)
        ?.querySelector(focusSelector)
        ?.focus({preventScroll: true});
    }
  }
  function updateLocal(p, remove = false) {
    loadId++;
    refreshing = null;
    byId("plugin-refresh").disabled = false;
    if (remove) all = all.filter((old) => old.id !== p.id);
    else if (all.some((old) => old.id === p.id)) all = all.map((old) => (old.id === p.id ? p : old));
    else all = [p, ...all];
    renderCards();
    if (!loaded) load();
  }
  function preview(p) {
    const panel = el("form", "plugin-preview");
    const heading = el("div", "preview-heading");
    heading.append(icon(icons[p.id] || "leaf"), el("span", "", p.name));
    panel.append(heading, el("p", "hint", "只查看记忆，不调用聊天模型，也不写入聊天记录。"));
    if (p.query) panel.append(el("p", "hint", "已包含预设检索词「" + p.query + "」。"));
    const arg = field(panel, "argument", p.mode === "search" ? "检索词" : "补充关键词（可选）", {
      max: 500,
      optional: p.mode !== "search",
      placeholder: "输入关键词，按回车查询",
    });
    arg.autocomplete = "off";
    const output = el("div", "plugin-output");
    output.setAttribute("role", "status");
    panel.append(output);
    const run = button("button accent", "查询", () => panel.requestSubmit(), "play");
    run.id = "preview-run";
    const actions = [button("button", "关闭", () => sheet.close()), run];
    const ticket = dialog("查询记忆", [panel], actions);
    panel.onsubmit = async (e) => {
      e.preventDefault();
      if (run.disabled) return;
      const requested = arg.value.trim();
      if (p.mode === "search" && !requested) {
        arg.focus();
        return;
      }
      byId("sheet-error").hidden = true;
      run.disabled = true;
      output.replaceChildren(el("span", "loader", "查询中…"));
      try {
        const data = await api(apiFor(p) + "/preview", "POST", {argument: requested});
        if (ticket !== session.dialogSeq || !sheet.open) return;
        output.replaceChildren(el("p", "plugin-answer", data.answer));
        if (data.refs.length) {
          const refs = el("div", "preview-refs");
          refs.append(el("span", "hint", "查看原记录"));
          for (const ref of data.refs) {
            const btn = button("chat-ref", "#" + ref.id, () => detail(ref.id));
            btn.title = ref.text;
            refs.append(btn);
          }
          output.append(refs);
        }
      } catch (err) {
        if (ticket === session.dialogSeq && sheet.open) {
          output.replaceChildren();
          dialogError(err);
        }
      } finally {
        run.disabled = false;
      }
    };
    if (p.mode === "search") arg.focus();
    if (p.mode !== "search") panel.requestSubmit();
  }
  const types = {
    "": "全部类型",
    fact: "事实",
    plan: "计划",
    hypothesis: "假设",
    decision: "决定",
    note: "笔记",
  };
  const defaults = {
    name: "",
    description: "",
    kind: "",
    query: "",
    days: 0,
    limit: 5,
  };
  function portable(p) {
    return Object.fromEntries(Object.keys(defaults).map((k) => [k, p[k]]));
  }
  function exportRule(p) {
    const blob = new Blob([JSON.stringify(portable(p), null, 2) + "\n"], {type: "application/json"});
    const link = el("a");
    link.href = URL.createObjectURL(blob);
    link.download = "everything-query.json";
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 10000);
  }
  function importRule() {
    const picker = el("input", "rule-picker");
    picker.type = "file";
    picker.accept = ".json,application/json";
    const panel = el("div", "plugin-form");
    panel.append(
      el("p", "", "选择导出的查询规则 JSON 文件，核对后保存。旧版文件只会导入筛选条件、名称和描述。"),
      picker,
    );
    const seq = dialog("导入查询", [panel], [button("button", "取消", () => sheet.close())]);
    picker.onchange = async () => {
      const f = picker.files[0];
      if (!f) return;
      try {
        if (f.size > 16384) throw new Error();
        const raw = JSON.parse((await f.text()).replace(/^\uFEFF/, ""));
        if (seq !== session.dialogSeq || !sheet.open) return;
        if (!raw || Array.isArray(raw) || typeof raw !== "object") throw new Error();
        // Older exports include chat-specific fields. Discard them before validating the query.
        for (const key of ["command", "web", "qq"]) delete raw[key];
        if (
          !raw.name ||
          Object.keys(raw).some((k) => !has(defaults, k) || typeof defaults[k] !== typeof raw[k])
        )
          throw new Error();
        const p = {...defaults, ...raw};
        if (
          !has(types, p.kind) ||
          !Number.isInteger(p.days) ||
          !Number.isInteger(p.limit) ||
          p.days < 0 ||
          p.days > 3650 ||
          p.limit < 1 ||
          p.limit > 10 ||
          p.name.length > 24 ||
          p.description.length > 120 ||
          p.query.length > 120 ||
          !p.name.trim() ||
          [p.name, p.description, p.query].some((str) => /[\u0000-\u001f<>\u2028-\u202e]/.test(str))
        )
          throw new Error();
        editPlugin(null, p);
      } catch {
        if (seq === session.dialogSeq && sheet.open)
          dialogError(new Error("无法读取这条规则，请选择有效的查询 JSON 文件（最多 16 KB）。"));
      } finally {
        picker.value = "";
      }
    };
  }
  async function savePlugin(task, message, onSuccess) {
    if (session.saving) return;
    session.saving = true;
    sheet.classList.add("saving");
    byId("sheet-error").hidden = true;
    try {
      const changed = await task();
      onSuccess(changed);
      sheet.close();
      toast(message);
    } catch (err) {
      dialogError(err);
      if (err.status === 409 || err.status === 404) load();
    } finally {
      session.saving = false;
      sheet.classList.remove("saving");
    }
  }
  function deletePlugin(p) {
    const remove = button("button destructive", "确认删除", () =>
      savePlugin(
        () => api(apiFor(p) + "/delete", "POST", {expected_version: p.version}),
        "已删除查询",
        () => updateLocal(p, true),
      ),
    );
    dialog(
      "删除自建查询？",
      [el("p", "quote", p.name), el("p", "warning", "只删除这条查询规则。已有记忆和历史对话会保留。")],
      [button("button", "取消", () => editPlugin(p)), remove],
    );
  }
  function editPlugin(p = null, imported = null, template = null) {
    const rule = p || imported || template || defaults;
    const form = el("form", "plugin-form");
    form.autocomplete = "off";
    const setup = {};
    if (!p?.builtin) {
      if (imported) form.append(el("p", "notice", "请核对检索词和名称，保存后才会加入常用查询。"));
      setup.name = field(form, "name", "名称", {max: 24, value: rule.name, placeholder: "例：读书笔记"});
      setup.description = field(form, "description", "描述（可选）", {
        value: rule.description,
        optional: true,
        placeholder: "这条查询用来找什么？",
      });
      setup.kind = field(form, "kind", "记忆类型", {value: rule.kind, options: types, optional: true});
      setup.query = field(form, "query", "预设检索词（可选）", {
        value: rule.query,
        optional: true,
        placeholder: "留空时按更新时间排序",
      });
    } else {
      const info = el("div", "preview-heading");
      info.append(icon(icons[p.id] || "leaf"), el("span", "", p.name));
      form.append(info, el("p", "hint", p.description));
    }
    const nums = el("div", "fields");
    form.append(nums);
    for (const [k, label, min, max] of [
      ["days", "最近天数（0 为不限）", 0, 3650],
      ["limit", "最多显示条数", 1, 10],
    ]) {
      const f = field(nums, k, label, {value: rule[k]});
      f.type = "number";
      f.min = min;
      f.max = max;
      f.step = 1;
      f.inputMode = "numeric";
      setup[k] = f;
    }
    const actions = [];
    if (p && !p.builtin) {
      const tools = el("div", "rule-extras");
      const download = button("text-btn", "导出规则", () => exportRule(p), "export");
      download.title = "仅导出已保存的规则，可能含私人检索词";
      tools.append(
        download,
        button("text-btn danger", "删除查询", () => deletePlugin(p), "trash"),
      );
      form.append(tools);
    }
    const submit = button("button accent", p ? "保存设置" : "保存查询", () => form.requestSubmit());
    submit.id = "plugin-save";
    actions.push(
      button("button", "取消", () => sheet.close()),
      submit,
    );
    form.onsubmit = (e) => {
      e.preventDefault();
      const values = {};
      for (const [k, f] of Object.entries(setup)) {
        values[k] = f.type === "number" ? f.valueAsNumber : f.value.trim();
      }
      if (!rule.builtin && !values.name) return dialogError(new Error("请填写查询名称。"));
      if (p) values.expected_version = p.version;
      savePlugin(
        () => api(p ? apiFor(p) : "plugins", p ? "PATCH" : "POST", values),
        p ? "查询设置已保存" : "查询已创建",
        (changed) => {
          if (!p) {
            filter = "all";
            query.value = "";
          }
          updateLocal(changed);
          if (!p) byId("plugins").scrollTop = 0;
        },
      );
    };
    dialog(p ? "查询设置" : imported ? "确认导入" : "新建查询", [form], actions);
  }
  byId("plugin-add").onclick = () => editPlugin();
  byId("plugin-import").onclick = importRule;
  byId("plugin-refresh").onclick = load;
  query.oninput = renderCards;
  filters.forEach((btn) => {
    btn.onclick = () => {
      filter = btn.dataset.filter;
      renderCards();
    };
  });

  const companion = (() => {
    const page = byId("companion");
    const content = byId("companion-content");
    const notice = byId("companion-status");
    const reload = byId("companion-refresh");
    const tabs = [...byId("companion-tabs").querySelectorAll("button")];
    const isHere = () => session.page === "companion";
    let snapshot = null,
      tab = "care",
      peopleFilter = "people",
      peopleTerm = "",
      careView = "live",
      careOffset = 0;
    let loading = false,
      writing = false,
      serial = 0,
      revisionEpoch = 0,
      visit = 0;
    let pollTimer = 0,
      expireTimer = 0,
      tokenPanel = null,
      selectedQQ = "",
      threadsKey = "";
    const close = () => sheet.close();
    const cancel = (fn = close) => button("button", "取消", fn);
    const action = (title, fn, glyph) => button("button accent", title, fn, glyph);
    const danger = (title, fn) => button("text-btn danger", title, fn, "trash");
    const hint = (text) => el("p", "hint", text);
    function row(cls, ...children) {
      const node = el("div", cls);
      node.append(...children);
      return node;
    }
    function heading(title, line, ...actions) {
      const head = el("header", "section-head cp-heading");
      head.append(row("", el("h2", "", title), el("p", "", line)));
      if (actions.length) head.append(row("cp-actions", ...actions));
      return head;
    }
    function markIcon(glyph) {
      return row("cp-icon", icon(glyph));
    }
    function empty(glyph, title, line) {
      return row("cp-empty", markIcon(glyph), el("h3", "", title), hint(line));
    }
    function chips(items, active, choose) {
      const group = el("div", "chip-tabs cp-chips");
      for (const [id, label] of items) {
        const item = button("", label, () => choose(id));
        item.dataset.view = id;
        item.setAttribute("aria-pressed", String(id === active));
        group.append(item);
      }
      return group;
    }
    function badge(n) {
      const count = Number.isSafeInteger(n) && n > 0 ? n : 0;
      const label = count + " 件事待跟进";
      byId("care-count").hidden = byId("care-due").hidden = !count;
      byId("care-count").textContent = count > 99 ? "99+" : count;
      byId("care-count").setAttribute("aria-label", label);
      byId("care-due").querySelector("span").textContent = label;
    }
    function setNotice(text = "", error = false) {
      notice.replaceChildren();
      if (!text) return;
      notice.append(el("span", error ? "cp-error" : "loader", text));
      if (error) notice.append(button("text-btn", "重试", refresh, "refresh"));
    }
    function render() {
      if (!isHere()) return;
      for (const btn of tabs) btn.setAttribute("aria-pressed", String(btn.dataset.panel === tab));
      if (!snapshot) return;
      const top = page.scrollTop;
      const oldDetails = content.querySelector(".cp-settings")?.open;
      content.replaceChildren();
      if (tab === "people") drawPeople();
      else if (tab === "identity") drawIdentity();
      else {
        drawCare();
        if (oldDetails) content.querySelector(".cp-settings").open = true;
      }
      page.scrollTop = top;
    }
    function open(panel) {
      if (tab !== panel) ++visit;
      tab = panel;
      if (!isHere()) return goto("companion");
      render();
      page.scrollTop = 0;
      schedulePoll();
    }
    function navigate(name, changed) {
      if (!changed) return;
      ++visit;
      if (name === "companion") {
        render();
        refresh();
      } else {
        if (tokenPanel) clearCode(true);
        clearTimeout(pollTimer);
        ++serial;
        snapshot = null;
        selectedQQ = "";
        peopleTerm = "";
        content.replaceChildren();
      }
    }
    async function refresh() {
      if (!isHere()) return;
      const ticket = ++serial;
      loading = true;
      reload.disabled = true;
      setNotice(snapshot ? "" : "正在读取…");
      try {
        const query = new URLSearchParams({care_view: careView, care_offset: careOffset});
        const next = await api("companion?" + query);
        if (ticket !== serial || !isHere()) return;
        if (
          !next.identity ||
          !next.care ||
          !Array.isArray(next.care.items) ||
          next.care.view !== careView ||
          !Number.isSafeInteger(next.care.counts?.live) ||
          !Number.isSafeInteger(next.care.counts?.closed) ||
          !Number.isSafeInteger(next.care.offset) ||
          !Number.isSafeInteger(next.care.limit) ||
          next.care.limit < 1 ||
          ![next.people, next.relations, next.suggestions].every(Array.isArray)
        )
          throw new Error("陪伴数据不完整，请刷新后重试。");
        snapshot = next;
        careOffset = next.care.offset;
        ++revisionEpoch;
        reconcileCode();
        setNotice();
        render();
      } catch (err) {
        if (ticket !== serial || !isHere()) return;
        setNotice((snapshot ? "刷新失败，显示上次读取的内容。" : "") + err.message, true);
      } finally {
        if (ticket === serial) {
          loading = false;
          reload.disabled = false;
          schedulePoll();
        }
      }
    }
    // A write belongs to its originating dialog. Never overwrite a later dialog with its response.
    async function save(path, payload, noticeText, next) {
      if (writing || session.saving) return;
      const modal = sheet.open;
      const ticket = session.dialogSeq;
      const origin = visit;
      const current = () =>
        isHere() && origin === visit && ticket === session.dialogSeq && modal === sheet.open;
      writing = true;
      ++serial;
      ++revisionEpoch;
      loading = false;
      reload.disabled = true;
      clearTimeout(pollTimer);
      content.setAttribute("aria-busy", "true");
      if (modal) {
        session.saving = true;
        sheet.classList.add("saving");
        byId("sheet-error").hidden = true;
      }
      try {
        const result = await api("companion/" + path, "POST", payload);
        if (!result.ok) throw new Error("未能保存，请刷新核对。");
        const continueHere = current();
        if (continueHere && modal && !next) sheet.close();
        if (continueHere && noticeText) toast(noticeText);
        if (path === "identity/begin" && continueHere) showCode(payload.thread_id, result);
        if (path === "care/add" && continueHere) {
          careView = "live";
          careOffset = 0;
        }
        await refresh();
        if (next && current() && snapshot) next(result);
        if (path.startsWith("care/") || path.startsWith("identity/")) {
          status().catch(() => {});
        }
      } catch (err) {
        if (current() && modal) {
          if (err.status === 409 && (path === "person/remove" || path === "relation/remove"))
            removalConflict();
          else if (err.status === 409 && (path === "person" || path === "care/update")) {
            dialogError(new Error("内容已变化，本次未保存。请关闭此窗口，核对最新资料后重新编辑。"));
            byId("cp-submit").disabled = true;
          } else dialogError(err);
        } else if (isHere()) setNotice(err.message, true);
        if (err.status === 409 || err.status === 404 || path === "identity/begin") await refresh();
        if (!modal && current() && err.status === 409) toast(err.message);
      } finally {
        if (modal) {
          session.saving = false;
          sheet.classList.remove("saving");
        }
        writing = false;
        content.removeAttribute("aria-busy");
        reload.disabled = false;
        schedulePoll();
      }
    }
    function confirm(title, summary, line, submit, handler, destructive = true) {
      const commit = button("button " + (destructive ? "destructive" : "accent"), submit, handler);
      dialog(title, [el("p", "quote", summary), el("p", "warning", line)], [cancel(), commit]);
    }
    function formDialog(title, form, label, onSubmit, extras = [], back = close) {
      form.autocomplete = "off";
      const submit = action(label, () => form.requestSubmit());
      submit.id = "cp-submit";
      form.onsubmit = (e) => {
        e.preventDefault();
        if (session.saving || submit.disabled) return;
        byId("sheet-error").hidden = true;
        onSubmit();
      };
      dialog(title, [form], [...extras, cancel(back), submit]);
      return submit;
    }
    function number(parent, key, title, value, min, max) {
      const input = field(parent, key, title, {value});
      Object.assign(input, {type: "number", min, max, step: 1, inputMode: "numeric"});
      return input;
    }
    function sourceLink(id, label = "来源记忆") {
      const link = button("text-btn cp-source", label + " #" + id, () => detail(id), "library");
      link.title = "查看记忆 #" + id;
      return link;
    }
    // Choosing evidence is read-only. Save only the version actually shown in the form.
    function evidence(form, initial, expected) {
      const picker = el("div", "cp-picker");
      form.append(picker);
      const rail = row("cp-inline");
      const input = field(rail, "record_id", "依据记忆", {
        max: 120,
        value: initial || "",
        optional: true,
        placeholder: "记忆编号或关键词",
      });
      const view = el("div", "cp-evidence");
      view.setAttribute("role", "status");
      const lookup = button("button", "查找", search, "search");
      rail.append(lookup);
      picker.append(rail, view);
      let selected = null,
        seq = 0;
      function reset() {
        ++seq;
        selected = null;
        view.replaceChildren(hint("输入编号核对原文，或留空查找最近记忆。"));
      }
      input.addEventListener("input", reset);
      input.addEventListener("keydown", (e) => {
        if (e.key === "Enter" && !e.isComposing && e.keyCode !== 229) {
          e.preventDefault();
          search();
        }
      });
      async function search() {
        const term = input.value.trim();
        if (/^#?\d+$/.test(term)) return select(Number(term.replace("#", "")));
        reset();
        const ticket = seq;
        view.replaceChildren(el("span", "loader", "正在查找…"));
        try {
          const params = new URLSearchParams({limit: 5, offset: 0});
          if (term) params.set("q", term);
          const result = await api("memories?" + params);
          if (ticket !== seq || !picker.isConnected) return;
          view.replaceChildren();
          for (const record of result.items) {
            const choice = button("cp-match", "", () => select(record.id));
            choice.append(
              el("strong", "", "#" + record.id),
              el("span", "", truncate(record.excerpt || record.text, 60)),
            );
            view.append(choice);
          }
          if (!result.items.length) view.append(hint("没有相关记忆。换个关键词，或输入记忆编号。"));
        } catch (err) {
          if (ticket === seq) view.replaceChildren(el("p", "cp-error", err.message));
        }
      }
      async function select(id) {
        reset();
        if (!Number.isSafeInteger(id) || id < 1) {
          view.replaceChildren(el("p", "cp-error", "请填写有效的记忆编号。"));
          return;
        }
        input.value = id;
        const ticket = seq;
        view.replaceChildren(el("span", "loader", "正在核对…"));
        try {
          const {record} = await api("memories/" + id);
          if (ticket !== seq || !picker.isConnected) return;
          if (record.id !== id || record.is_current === false)
            throw new Error("这条记忆已过期，请选用当前版本。");
          selected = record;
          const block = el("div", "cp-original");
          block.append(el("strong", "", "记忆 #" + id + " · v" + record.version));
          if (expected && id === initial && expected !== record.version)
            block.append(el("p", "cp-error", "这条依据已修订，请核对新内容。"));
          if (record.conversation?.quote)
            block.append(el("p", "", "原话「" + record.conversation.quote + "」"));
          block.append(el("p", "", currentText(record)));
          view.replaceChildren(block);
          byId("sheet-error").hidden = true;
        } catch (err) {
          if (ticket === seq) view.replaceChildren(el("p", "cp-error", err.message));
        }
      }
      reset();
      if (initial) select(initial);
      return () => {
        if (selected) return selected;
        input.focus();
        search();
        dialogError(new Error("请先核对一条依据记忆，再保存。"));
        return null;
      };
    }

    const stateLabels = {
      pending: "待跟进",
      asked: "已问过",
      done: "已完成",
      dismissed: "不再问",
      snoozed: "已推迟",
    };
    const deliveryLabels = {sent: "已推送 QQ", failed: "QQ 推送失败", attempted: "已尝试推送 QQ"};
    const finished = (item) => ["done", "dismissed"].includes(item.state);
    function careForm(item) {
      const form = el("form", "cp-form");
      if (item) form.append(el("p", "quote", item.subject));
      const subject =
        !item &&
        field(form, "subject", "想跟进的事（可选）", {
          max: 64,
          optional: true,
          placeholder: "留空时根据记忆生成",
        });
      const source = !item && evidence(form);
      const days = number(
        form,
        "days",
        item ? "推迟天数" : "几天后开始跟进",
        item ? 1 : 0,
        item ? 1 : 0,
        365,
      );
      const presets = row("cp-actions");
      for (const n of item ? [1, 3, 7, 30] : [0, 1, 3, 7, 30]) {
        presets.append(
          button("preset", n ? n + " 天" : "今天", () => {
            days.value = n;
            days.focus();
          }),
        );
      }
      form.append(presets, hint("到期后会在网页提示，也可能在合适的对话里问起。不会准时响铃。"));
      formDialog(item ? "推迟关怀" : "新增关怀待办", form, item ? "确认推迟" : "添加待办", () => {
        const n = days.valueAsNumber;
        if (item) return updateCare(item, "snooze", n);
        const record = source();
        if (!record) return;
        save(
          "care/add",
          {
            record_id: record.id,
            expected_version: record.version,
            days: n,
            ...(subject.value.trim() && {subject: subject.value.trim()}),
          },
          "已添加关怀待办",
        );
      });
    }
    function updateCare(item, action, days) {
      const messages = {
        snooze: "已推迟跟进",
        done: "已标为完成",
        dismiss: "已设置不再问",
        reopen: "已恢复跟进",
      };
      save("care/update", {id: item.id, revision: item.revision, action, ...(days && {days})}, messages[action]);
    }
    function careRow(item) {
      const card = el("article", "cp-card care-card");
      card.dataset.id = item.id;
      const due = new Date(item.due_at);
      const asked = item.state === "asked" && item.asked_at;
      const inboxOnly = item.inbox_only && !finished(item);
      const ready = !finished(item) && !asked && !inboxOnly && due <= new Date();
      const status = el(
        "span",
        "cp-pill" + (ready ? " due" : ""),
        ready ? "已到期" : stateLabels[item.state],
      );
      const when = el("time", "", (asked ? "上次问起 " : "跟进时间 ") + date(asked || item.due_at, true));
      const meta = row("cp-meta", status);
      if (!inboxOnly) meta.append(when);
      if (item.automatic) meta.append(el("span", "", "自动整理"));
      if (deliveryLabels[item.delivery])
        meta.append(el("span", item.delivery === "failed" ? "cp-error" : "", deliveryLabels[item.delivery]));
      const title = el("h3", "", item.subject);
      card.append(meta, title);
      if (inboxOnly) card.append(hint("时间不明确，仅网页提示。推迟后可在聊天里跟进。"));
      if (item.question && item.question !== item.subject) card.append(el("p", "cp-question", item.question));
      if (item.source) card.append(el("p", "cp-excerpt", truncate(item.source, 120)));
      const buttons = row("cp-actions");
      if (!finished(item)) {
        buttons.append(
          button("text-btn", "推迟", () => careForm(item), "history"),
          button("text-btn", "不再问", () => updateCare(item, "dismiss"), "no"),
          button("text-btn cp-accent", "已完成", () => updateCare(item, "done"), "tick"),
        );
      } else
        buttons.append(button("text-btn cp-accent", "恢复跟进", () => updateCare(item, "reopen"), "refresh"));
      card.append(row("cp-foot", sourceLink(item.source_id), buttons));
      return card;
    }
    function pushSettings(care, identity) {
      const panel = el("details", "cp-settings");
      const summary = el("summary");
      const linked = !!identity.thread_id;
      const active = care.enabled && linked;
      const state = !care.qq_push ? "未开启" : !active ? "已暂停" : care.qq_ready ? "已开启" : "等待私聊激活";
      summary.append(icon("pair"), el("strong", "", "QQ 主动推送"), el("span", "", state), icon("down"));
      const info = el("div", "cp-setting-body");
      info.append(
        el("p", "", "官方机器人只向已确认的本人私聊推送关怀。每天最多一次，北京时间 09:00 至 21:00，QQ 平台可能拦截。"),
        hint("服务重启后，请先给官方机器人发一条私聊，重新激活收件通道。关闭推送仍可在对话里跟进。"),
      );
      if (!linked)
        info.append(button("text-btn cp-accent", "先确认本人会话", () => open("identity"), "pair"));
      else if (!care.enabled) info.append(hint("恢复关怀后可修改推送设置。"));
      else {
        const toggle = button("button", care.qq_push ? "关闭 QQ 推送" : "开启 QQ 推送", () => {
          const enabled = !care.qq_push;
          const apply = () =>
            save(
              "care/qq",
              {enabled, revision: identity.revision},
              enabled ? "已开启 QQ 推送" : "已关闭 QQ 推送",
            );
          if (!enabled) return apply();
          confirm(
            "向已确认的本人推送 QQ 关怀？",
            threadLabel(identity.thread_id),
            "推送可能包含私人近况，请先核对会话。每天最多一次，北京时间 09:00 至 21:00。",
            "确认开启",
            apply,
            false,
          );
        });
        info.append(toggle);
      }
      panel.append(summary, info);
      return panel;
    }
    async function showCarePage(view, offset = 0) {
      if (writing) return;
      careView = view;
      careOffset = offset;
      await refresh();
      if (isHere() && tab === "care") page.scrollTop = 0;
    }
    function drawCare() {
      const {care, identity} = snapshot;
      const {view, counts, items, limit, offset} = care;
      const total = counts[view];
      content.append(
        heading(
          "想再聊的事",
          "从记忆里选件事，留到下次合适的时候聊。",
          action("添加待办", () => careForm(), "plus"),
        ),
      );
      const note = care.enabled
        ? "到期后会在网页提示，也可能在聊天中问起。" + (!care.qq_push ? "不会主动发 QQ 消息。" : "")
        : "网页和 QQ 都已暂停关怀。已有待办和推送设置都会保留。";
      const toggle = button("button", care.enabled ? "暂停关怀" : "恢复关怀", () =>
        save("care/setting", {enabled: !care.enabled}, care.enabled ? "已暂停两端关怀" : "已恢复两端关怀"),
      );
      toggle.id = "care-toggle";
      const summary = row(
        "cp-banner" + (care.enabled ? "" : " muted"),
        markIcon("leaf"),
        row("cp-copy", el("h3", "", care.enabled ? "关怀已开启" : "关怀已暂停"), hint(note)),
        toggle,
      );
      const settings = row("cp-card cp-preferences", summary, pushSettings(care, identity));
      content.append(
        settings,
        chips(
          [
            ["live", "待跟进 " + counts.live],
            ["closed", "已结束 " + counts.closed],
          ],
          view,
          showCarePage,
        ),
      );
      if (total > limit) {
        const previous = button("button", "上一页", () => showCarePage(view, offset - limit));
        const next = button("button", "下一页", () => showCarePage(view, offset + limit));
        previous.disabled = offset === 0;
        next.disabled = offset + items.length >= total;
        const position = el("span", "", (offset + 1) + "–" + (offset + items.length) + " / " + total);
        position.setAttribute("aria-live", "polite");
        content.append(row("ly-pager cp-actions", previous, position, next));
      }
      if (!items.length) {
        content.append(
          view === "closed"
            ? empty("ok", "还没有结束的待办", "已完成或不再问的内容会留在这里，随时可以恢复。")
            : empty("plan", "暂时没有待跟进的事", "选一条面试计划，三天后再聊聊结果。"),
        );
      } else {
        content.append(row("cp-list", ...items.map(careRow)));
      }
      const privacy = hint("官方机器人只向已确认的本人私聊推送关怀。访客只进行单轮对话，不读取个人记忆。");
      content.append(row("privacy", icon("shield"), privacy));
    }

    const label = (p) => p.name + " · #" + p.id;
    const names = (p) => [p.name, "#" + p.id, ...p.aliases].join(" ");
    const edgesFor = (id) => snapshot.relations.filter((r) => r.subject_id === id || r.object_id === id);
    function personLabel(id) {
      const person = snapshot.people.find((p) => p.id === id);
      return person ? label(person) : "人物 #" + id;
    }
    function sentence(r) {
      return personLabel(r.subject_id) + " 的" + r.relation + "是 " + personLabel(r.object_id);
    }
    function face(p) {
      const avatar = el("span", "cp-avatar cp-tone-" + (p.id % 4), Array.from(p.name)[0]);
      avatar.setAttribute("aria-hidden", "true");
      const title = row("cp-name", el("strong", "", p.name), el("span", "", "#" + p.id));
      const info = p.id === 0 ? "本人" : p.aliases.length ? "也叫 " + p.aliases.join("、") : "暂无别名";
      return row("cp-portrait", avatar, row("cp-copy", title, hint(info)));
    }
    function removalConflict() {
      dialog("未执行移除", [hint("人物或关系已变化，请刷新后重新确认。")], [button("button", "关闭", close)]);
    }
    // An edit form may outlive its list. Freeze the displayed row and revision before asking.
    function removalPreview(rows, id) {
      const item = rows?.find((entry) => entry.id === id);
      const revision = snapshot?.revision;
      if (item && Number.isSafeInteger(revision) && revision >= 0) return {item, payload: {id, revision}};
      removalConflict();
      refresh();
      return null;
    }
    function removePerson(person) {
      const preview = removalPreview(snapshot?.people, person.id);
      if (!preview) return;
      const n = edgesFor(preview.item.id).length;
      confirm(
        "移除人物？",
        label(preview.item),
        "将一并撤销与此人有关的 " + n + " 条关系。原始记忆会保留，人物和关系无法自动恢复。",
        "确认移除",
        () => save("person/remove", preview.payload, "已移除人物和关联关系"),
      );
    }
    function personForm(person, seed = "", after, back = close) {
      const form = el("form", "cp-form");
      const name = field(form, "name", "姓名或称呼", {
        value: person?.name || seed,
        max: 32,
        placeholder: "例如，小雨",
      });
      const aliases = field(form, "aliases", "别名（可选）", {
        multiline: true,
        optional: true,
        max: 420,
        value: person?.aliases.join("、") || "",
        placeholder: "用逗号、顿号或换行分隔",
      });
      form.append(hint("最多 12 个别名，每个最多 32 字。同名人物用编号区分。"));
      const matching = el("p", "cp-error");
      const match = () => {
        const duplicates = snapshot.people.filter(
          (p) => p.id !== person?.id && [p.name, ...p.aliases].includes(name.value.trim()),
        );
        matching.textContent = duplicates.length
          ? "已有同名或同别名人物 " + duplicates.map(label).join("、") + "。请核对是否为不同的人。"
          : "";
        matching.hidden = !matching.textContent;
      };
      form.append(matching);
      if (after) form.append(hint("将先保存人物，再回到关系表单。取消关系不会删除已保存的人物。"));
      match();
      name.oninput = match;
      formDialog(
        person ? "编辑人物 #" + person.id : "添加人物",
        form,
        "保存人物",
        () => {
          const list = aliases.value
            .split(/[,，、\n]+/)
            .map((a) => a.trim())
            .filter(Boolean);
          if (!name.value.trim() || list.length > 12 || list.some((a) => Array.from(a).length > 32))
            return dialogError(new Error("请填写人物名称，别名最多 12 个，每个最多 32 字。"));
          const payload = {name: name.value.trim(), aliases: list};
          if (person) Object.assign(payload, {person_id: person.id, revision: person.revision});
          save("person", payload, person ? "已更新人物" : "已添加人物", after);
        },
        person ? [danger("移除", () => removePerson(person))] : [],
        back,
      );
      name.focus();
    }
    function removeRelation(r) {
      const preview = removalPreview(snapshot?.relations, r.id);
      if (!preview) return;
      confirm(
        "撤销关系？",
        sentence(preview.item),
        "撤销后不再使用这条关系，相关人物和依据记忆都会保留。",
        "确认撤销",
        () => save("relation/remove", preview.payload, "已撤销关系"),
      );
    }
    function relationForm(seed = {}) {
      const form = el("form", "cp-form");
      const options = Object.fromEntries(snapshot.people.map((p) => [p.id, label(p)]));
      const startId = seed.subject_id ?? 0;
      const pair = row("cp-inline cp-pair");
      const subject = field(pair, "subject_id", "谁的", {options, value: startId});
      const swap = button(
        "icon-btn",
        "",
        () => {
          if (object.value === "") return;
          [subject.value, object.value] = [object.value, subject.value];
          update();
        },
        "swap",
      );
      swap.title = "交换两个人物";
      swap.setAttribute("aria-label", swap.title);
      pair.append(swap);
      const object = field(pair, "object_id", "是哪一位", {options, value: seed.object_id ?? ""});
      object.prepend(new Option("请选择人物", ""));
      if (seed.object_id == null) object.value = "";
      const text = el("p", "cp-sentence");
      const newPerson = button(
        "text-btn cp-accent",
        "新建人物",
        () => {
          const source = form.elements.record_id.value.trim();
          const draft = {
            ...seed,
            subject_id: Number(subject.value),
            object_id: object.value === "" ? null : Number(object.value),
            relation: rel.value,
            record_id: /^#?\d+$/.test(source) ? Number(source.replace("#", "")) : null,
            valid_from: start.value,
            valid_to: end.value,
          };
          personForm(
            null,
            seed.name || "",
            (result) => relationForm({...draft, object_id: result.item.id}),
            () => relationForm(draft),
          );
        },
        "plus",
      );
      let suggestion;
      if (seed.name) {
        suggestion = row(
          "cp-original",
          el("strong", "", "待确认的人物 · " + seed.name),
          el("p", "", seed.quote),
        );
        form.append(suggestion);
      }
      form.append(pair, row("cp-between", hint("用编号区分同名人物。"), newPerson));
      const rel = field(form, "relation", "关系称呼", {
        max: 16,
        value: seed.relation || "",
        placeholder: "例如，妹妹、导师、合伙人",
      });
      function update() {
        swap.disabled = object.value === "";
        text.textContent =
          subject.selectedOptions[0]?.textContent +
          " 的" +
          (rel.value.trim() || "〇〇") +
          "是 " +
          (object.value === "" ? "……" : object.selectedOptions[0]?.textContent);
      }
      subject.onchange = object.onchange = rel.oninput = update;
      update();
      form.append(text);
      const source = evidence(form, seed.record_id, seed.version);
      const dates = row("fields cp-dates");
      const start = field(dates, "valid_from", "起始日期（可选）", {
        value: seed.valid_from || "",
        optional: true,
      });
      const end = field(dates, "valid_to", "结束日期（可选）", {value: seed.valid_to || "", optional: true});
      start.type = end.type = "date";
      form.append(dates, hint("日期含首尾，留空则不限。依据须来自本人的有效记忆。"));
      formDialog(
        seed.id ? "编辑关系" : "确认关系",
        form,
        "保存关系",
        () => {
          if (subject.value === object.value) return dialogError(new Error("请选择两个不同的人物。"));
          if (!rel.value.trim()) return dialogError(new Error("请填写关系称呼。"));
          if (start.value && end.value && end.value < start.value)
            return dialogError(new Error("结束日期不能早于起始日期。"));
          const record = source();
          if (!record) return;
          const data = {
            subject_id: Number(subject.value),
            object_id: Number(object.value),
            relation: rel.value.trim(),
            record_id: record.id,
            expected_version: record.version,
            valid_from: start.value || null,
            valid_to: end.value || null,
          };
          if (seed.id) data.replace_id = seed.id;
          peopleFilter = "relations";
          peopleTerm = "";
          save("relation", data, "已保存关系");
        },
        seed.id ? [danger("撤销", () => removeRelation(seed))] : [],
      );
    }
    function relationRow(r) {
      const card = el("article", "cp-card cp-edge");
      card.dataset.id = r.id;
      const title = el("h3", "cp-sentence");
      title.append(
        personLabel(r.subject_id) + " 的",
        el("strong", "", r.relation),
        "是 " + personLabel(r.object_id),
      );
      const status = el("span", "cp-pill" + (r.active ? "" : " neutral"), r.active ? "生效中" : "当前未生效");
      const period =
        r.valid_from || r.valid_to ? (r.valid_from || "不限") + " 至 " + (r.valid_to || "不限") : "不限日期";
      const actions = row(
        "cp-actions",
        button("text-btn", "编辑", () => relationForm(r), "pen"),
        button("text-btn", "撤销", () => removeRelation(r), "no"),
      );
      card.append(
        title,
        row("cp-meta", status, el("span", "", period)),
        row("cp-foot", sourceLink(r.record_id, "依据记忆"), actions),
      );
      return card;
    }
    function showPerson(p) {
      const edges = edgesFor(p.id);
      const list = row("cp-list", ...edges.map(relationRow));
      const actions = [action("新增关系", () => relationForm({subject_id: p.id}), "plus")];
      if (p.id !== 0) actions.unshift(button("button", "编辑人物", () => personForm(p), "pen"));
      dialog("人物详情", [row("cp-form", face(p), hint("关联关系 " + edges.length + " 条"), list)], actions);
    }
    function personCard(person) {
      // Keep the version of the visible row even if a background refresh
      // finishes while its detail dialog or the subsequent edit form is open.
      const shown = {...person, revision: snapshot.revision};
      const card = button("cp-card cp-person", "", () => showPerson(shown));
      card.dataset.id = person.id;
      const edges = edgesFor(person.id);
      const linked = edges.filter((r) => r.active).length;
      card.append(
        face(person),
        row("cp-foot", el("span", "", edges.length + " 条关系 · " + linked + " 条生效中"), icon("right")),
      );
      return card;
    }
    function suggestionRow(item) {
      const card = el("article", "cp-card cp-suggestion");
      const matching = snapshot.people.filter(
        (p) => p.id !== item.subject_id && [p.name, ...p.aliases].includes(item.name),
      );
      const use = button(
        "button",
        "核对关系",
        () => relationForm({...item, object_id: matching.length === 1 ? matching[0].id : null}),
        "pen",
      );
      card.append(
        el("h3", "", personLabel(item.subject_id) + " 的" + item.relation + "是 " + item.name + "？"),
        el("p", "cp-excerpt", item.quote),
        row("cp-foot", sourceLink(item.record_id, "依据记忆"), use),
      );
      return card;
    }
    function drawPeople() {
      const {people, relations, suggestions} = snapshot;
      const input = el("input");
      input.type = "search";
      input.placeholder = "查找姓名、别名或关系";
      input.setAttribute("aria-label", input.placeholder);
      input.value = peopleTerm;
      const search = el("label", "search");
      search.append(icon("search"), input);
      const makePerson = () => {
        peopleFilter = "people";
        peopleTerm = "";
        personForm();
      };
      content.append(
        heading(
          "我身边的人",
          "先核对原话，再确认谁和谁是什么关系。",
          button("button", "添加人物", makePerson, "plus"),
          action("新增关系", () => relationForm(), "pair"),
        ),
      );
      const choose = chips(
        [
          ["people", "人物 " + people.length],
          ["relations", "关系 " + relations.length],
          ["suggestions", "待确认 " + suggestions.length],
        ],
        peopleFilter,
        (view) => {
          peopleFilter = view;
          render();
        },
      );
      const rows = row("cp-list");
      const intro = hint("");
      const matching = new Map(people.map((p) => [p.id, names(p)]));
      function fill() {
        peopleTerm = input.value;
        const normalize = (value) => value.normalize("NFKC").toLocaleLowerCase();
        const term = normalize(peopleTerm.trim());
        const matches = (value) => normalize(value).includes(term);
        const edgeText = (r) =>
          [
            matching.get(r.subject_id),
            r.relation,
            matching.get(r.object_id),
            r.name,
            r.quote,
            "#" + r.record_id,
          ].join(" ");
        let items, renderRow;
        rows.classList.toggle("cp-grid", peopleFilter === "people");
        if (peopleFilter === "people") {
          const linked = new Set(
            relations.filter((r) => matches(r.relation)).flatMap((r) => [r.subject_id, r.object_id]),
          );
          items = people.filter((p) => matches(names(p)) || linked.has(p.id));
          renderRow = personCard;
          intro.textContent = "点击人物可查看关联关系，编辑称呼和别名。同名人物按编号区分。";
        } else if (peopleFilter === "relations") {
          items = relations.filter((r) => matches(edgeText(r)));
          renderRow = relationRow;
          intro.textContent = "超出有效期，或依据来自未确认的 QQ 会话时，关系暂不生效。";
        } else {
          items = suggestions.filter((r) => matches(edgeText(r)));
          renderRow = suggestionRow;
          intro.textContent = "这些关系来自记忆里的线索。请核对原文和同名人物，确认后才会加入关系。";
        }
        rows.replaceChildren(...items.map(renderRow));
        if (!items.length)
          rows.append(
            term
              ? empty("search", "没有匹配结果", "换个关键词或清空筛选条件。")
              : peopleFilter === "relations"
                ? empty("pair", "还没有确认的关系", "添加人物，再选择记忆作为依据。")
                : empty("people", "没有待确认的关系", "有新线索时会显示在这里，也可以手动添加。"),
          );
      }
      input.oninput = fill;
      fill();
      content.append(row("cp-tools", choose, search), intro, rows);
    }

    const qqThreads = () => recent.filter((c) => c.channel === "qq");
    const visitorOnly = item => item.turn_count === 0 || (item.guestSlot && item.turn_count === 1);
    const threadName = item => visitorOnly(item) && item.id === snapshot?.identity?.thread_id
      ? "已确认的官方 QQ 私聊" : item.title || "QQ 私聊";
    function threadLabel(id) {
      const item = qqThreads().find((c) => c.id === id);
      return [
        item ? truncate(threadName(item), 28) : "QQ 私聊",
        item && date(item.updated_at, true),
        "…" + id.slice(-6),
      ]
        .filter(Boolean)
        .join(" · ");
    }
    function clearCode(leave = false) {
      clearTimeout(expireTimer);
      if (!tokenPanel) return;
      const token = tokenPanel;
      tokenPanel = null;
      token.node.textContent = "";
      token.copy.disabled = true;
      if (leave && sheet.open && token.seq === session.dialogSeq) close();
    }
    function finishCode(ok, line) {
      const active = tokenPanel && tokenPanel.seq === session.dialogSeq && sheet.open;
      clearCode();
      if (!active) return;
      dialog(
        ok ? "已确认本人会话" : "确认码已失效",
        [row("cp-banner", markIcon(ok ? "ok" : "history"), hint(line))],
        [action("知道了", close)],
      );
    }
    function reconcileCode() {
      if (!tokenPanel) return;
      const identity = snapshot.identity;
      // An incorrect attempt also advances the revision. The challenge itself is identified
      // by the pending thread and exact server expiry, including fractional seconds.
      if (
        identity.pending_thread_id === tokenPanel.id &&
        identity.expires_at === tokenPanel.expiresAt &&
        Date.now() < tokenPanel.expires
      ) {
        const left = identity.attempts_left;
        if (Number.isInteger(left) && left > 0 && left < 5)
          tokenPanel.hint.textContent = "确认码未匹配。请发送完整内容，还可尝试 " + left + " 次。";
        return;
      }
      if (
        !identity.pending_thread_id &&
        identity.thread_id === tokenPanel.id &&
        identity.confirmed_at !== tokenPanel.previous
      ) {
        finishCode(true, "这条官方 QQ 私聊已获准与网页共享个人记忆。其他私聊按访客单轮对话，不读写个人记忆。");
      } else {
        finishCode(false, "确认码已过期、被替换或取消。可在「跨端身份」中核对当前状态。");
      }
    }
    function schedulePoll() {
      clearTimeout(pollTimer);
      if (
        isHere() &&
        !document.hidden &&
        !loading &&
        !writing &&
        tab === "identity" &&
        (snapshot?.identity.pending_thread_id || tokenPanel)
      )
        pollTimer = setTimeout(checkIdentity, 2500);
    }
    async function checkIdentity() {
      clearTimeout(pollTimer);
      if (!isHere() || loading || writing || tab !== "identity" || !snapshot) return;
      const epoch = ++revisionEpoch;
      try {
        const next = await api("companion/identity");
        if (epoch !== revisionEpoch || !isHere() || !snapshot || tab !== "identity") return;
        if (tokenPanel) tokenPanel.hint.textContent = "等待 QQ 确认…";
        const old = snapshot.identity;
        const changed =
          old.revision !== next.revision ||
          old.pending_thread_id !== next.pending_thread_id ||
          old.thread_id !== next.thread_id;
        snapshot.identity = next;
        reconcileCode();
        if (changed) {
          render();
          await refresh();
        }
      } catch {
        if (epoch !== revisionEpoch) return;
        if (tokenPanel) tokenPanel.hint.textContent = "暂时无法核实，正在重新连接…";
        else setNotice("暂时无法核实 QQ 确认状态，正在重试。", true);
      } finally {
        schedulePoll();
      }
    }
    function showCode(id, result) {
      const expires = Date.parse(result.expires_at);
      if (
        !Number.isFinite(expires) ||
        expires <= Date.now() ||
        typeof result.code !== "string" ||
        !/^EVQ1-(?:[A-Z0-9]{6}-){4}1QVE$/.test(result.code)
      )
        throw new Error("未收到可用的确认码，请刷新后重试。");
      clearCode();
      const node = el("code", "cp-token", result.code);
      const check = hint("等待 QQ 确认…");
      check.setAttribute("role", "status");
      const copyButton = action(
        "复制确认码",
        () => {
          if (!tokenPanel || tokenPanel.node !== node) return;
          if (Date.now() >= expires) {
            finishCode(false, "确认码已过期，请重新获取。");
            return;
          }
          copy(node.textContent);
        },
        "copy",
      );
      const panel = row(
        "cp-form",
        el("p", "", "请用选定的 QQ 账号将整串确认码单独私聊发给官方机器人。确认后，该会话可读写你的个人记忆。"),
        el("p", "cp-thread", threadLabel(id)),
        node,
        hint("5 分钟内有效，最多尝试 5 次。不要转发、发到群里或粘贴进网页聊天。关闭后无法再次查看。"),
        hint("确认码不会进入聊天记录或发送给模型。QQ 不发回执，结果只在网页显示。"),
        check,
      );
      const seq = dialog("确认本人会话", [panel], [button("button", "关闭", close), copyButton]);
      tokenPanel = {
        seq,
        node,
        id,
        expires,
        copy: copyButton,
        hint: check,
        expiresAt: result.expires_at,
        previous: snapshot.identity.confirmed_at,
      };
      expireTimer = setTimeout(() => {
        if (tokenPanel?.seq !== seq) return;
        finishCode(false, "确认码已过期，请重新获取。");
        checkIdentity();
      }, expires - Date.now());
    }
    function drawIdentity() {
      const state = snapshot.identity;
      const linked = state.thread_id;
      const pending = state.pending_thread_id;
      const threads = qqThreads();
      threadsKey = JSON.stringify(threads);
      content.append(
        heading("确认本人会话", "只有已确认的本人私聊可通过官方机器人读写个人记忆。未确认的账号按访客单轮对话。小号授权请在「QQ 共享记忆」中单独确认。"),
      );
      const status = row("cp-card cp-identity");
      const confirmed = linked ? threadLabel(linked) : "尚未指定哪一个 QQ 私聊属于你。";
      const copy = row("cp-copy", el("h3", "", linked ? "已确认是本人" : "尚未确认"), hint(confirmed));
      if (linked) copy.append(hint("确认于 " + date(state.confirmed_at, true)));
      const block = row("cp-banner", markIcon(linked ? "ok" : "shield"), copy);
      if (linked || pending) {
        const title = linked ? "解除确认" : "取消确认";
        const warning = linked
          ? "该会话将恢复为访客，无法再通过官方机器人读写个人记忆。所有待确认码会失效，QQ 主动推送将关闭。已保存的聊天和记忆会保留。"
          : "当前确认码将立即失效。聊天和已有记忆会保留。";
        const revoke = button("text-btn danger", title, () =>
          confirm(title + "？", threadLabel(linked || pending), warning, title, () =>
            save(
              "identity/revoke",
              {revision: state.revision},
              linked ? "已解除本人身份确认" : "已取消当前确认码",
            ),
          ),
        );
        revoke.id = "identity-revoke";
        block.append(revoke);
      }
      status.append(block);
      if (pending) {
        const line = el("div", "cp-pending");
        line.append(
          el("strong", "", "正在等待 QQ 确认"),
          hint(threadLabel(pending)),
          hint(date(state.expires_at, true) + " 前有效。重新获取将使原确认码失效。"),
          button("text-btn cp-accent", "检查确认状态", checkIdentity, "refresh"),
        );
        status.append(line);
      }
      content.append(status);
      const pick = row("cp-card cp-form");
      pick.append(el("h3", "", linked ? "更换本人会话" : "选择你的 QQ 私聊"));
      if (linked) pick.append(hint("新会话确认成功后，原会话将恢复为访客。换号后需要重新授权 QQ 主动推送。"));
      if (threads.length) {
        const label = el("label", "field", "QQ 会话");
        const select = el("select");
        select.id = "identity-thread";
        select.add(new Option("请选择自己的 QQ 私聊", ""));
        for (const thread of threads) {
          const title = thread.id === linked ? "已确认本人" :
            visitorOnly(thread) ? "待确认访客" : truncate(threadName(thread), 7);
          const shortName = "#" + thread.id.slice(-6) + " · " + title;
          select.add(new Option(shortName, thread.id));
        }
        if (threads.some((thread) => thread.id === selectedQQ)) select.value = selectedQQ;
        label.append(select);
        const selected = row("cp-original");
        selected.id = "identity-selection";
        selected.setAttribute("role", "status");
        select.setAttribute("aria-describedby", selected.id);
        const begin = action(
          pending ? "重新获取确认码" : "获取确认码",
          () => {
            const id = select.value;
            if (!id || !qqThreads().some((thread) => thread.id === id))
              return toast("请先选择自己的 QQ 私聊。");
            save("identity/begin", {thread_id: id, revision: state.revision});
          },
          "shield",
        );
        begin.id = "identity-begin";
        const view = button("text-btn", "查看会话", () => chats.open(select.value, null, "qq"), "goto");
        const selectThread = () => {
          selectedQQ = select.value;
          const thread = threads.find((item) => item.id === selectedQQ);
          begin.disabled = view.disabled = selected.hidden = !thread;
          selected.replaceChildren();
          if (thread) {
            selected.append(el("strong", "", threadName(thread)));
            if (thread.updated_at) selected.append(hint("最近消息 " + date(thread.updated_at, true)));
            if (visitorOnly(thread)) selected.append(hint("仅保留会话条目用于身份确认，没有保存访客对话。"));
          }
        };
        select.onchange = selectThread;
        selectThread();
        pick.append(
          label,
          selected,
          hint("请核对会话，再获取一次性确认码。用对应 QQ 账号私聊发给官方机器人，结果在网页查看。"),
          row("cp-between", view, begin),
        );
      } else {
        pick.append(
          hint("请先给官方机器人私聊发送一条普通文字，再刷新此页，选择待确认的访客会话。访客对话内容不会保存。"),
          button("text-btn cp-accent", "查看官方机器人状态", qq.open, "pair"),
        );
      }
      content.append(
        pick,
        row(
          "privacy",
          icon("shield"),
          hint(
            "确认后，所选会话中的已有记录和新发言都会按本人处理。未保存的访客对话不会补录。",
          ),
        ),
      );
    }
    function history() {
      if (
        isHere() &&
        tab === "identity" &&
        snapshot &&
        !writing &&
        threadsKey !== JSON.stringify(qqThreads())
      )
        render();
    }
    tabs.forEach((btn) => {
      btn.onclick = () => open(btn.dataset.panel);
    });
    reload.onclick = () => {
      if (tab === "identity") chats.refreshHistory();
      refresh();
    };
    byId("care-due").onclick = () => {
      const here = isHere();
      careView = "live";
      careOffset = 0;
      open("care");
      if (here) refresh();
    };
    sheet.addEventListener("close", () => {
      if (!sheet.open || tokenPanel?.seq !== session.dialogSeq) clearCode();
    });
    document.addEventListener("visibilitychange", () => {
      if (document.hidden || !isHere()) {
        clearTimeout(pollTimer);
        return;
      }
      if (tokenPanel && Date.now() >= tokenPanel.expires) finishCode(false, "确认码已过期，请重新获取。");
      if (tab === "identity" && (tokenPanel || snapshot?.identity.pending_thread_id)) checkIdentity();
      else if (!sheet.open && !writing) refresh();
    });
    window.addEventListener("pagehide", () => {
      clearCode(true);
      clearTimeout(pollTimer);
    });
    function openIdentity(threadId = "") {
      selectedQQ = threadId;
      open("identity");
    }
    return {open, openIdentity, navigate, refresh, badge, history};
  })();

  function navigate(page, changed) {
    companion.navigate(page, changed);
    if (!refreshing && changed && page === "plugins") load();
  }
  document.addEventListener("visibilitychange", () => {
    if (
      session.page === "plugins" &&
      !document.hidden &&
      !sheet.open &&
      !refreshing &&
      Date.now() - lastLoad > 30000
    )
      load();
  });
  sheet.addEventListener("close", () => {
    if (!sheet.open) statusPanel = null;
  });
  if (session.info) {
    count(session.info.count);
    health(session.info);
  }
  navigate(session.page, true);
  return {
    navigate,
    companion,
    count,
    health,
    history: (items) => {
      recent = items;
      companion.history();
    },
  };
})();
