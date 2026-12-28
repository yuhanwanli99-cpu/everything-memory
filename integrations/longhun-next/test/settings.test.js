import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import vm from 'node:vm';
import { onSettingWindowCreated } from '../src/settings.js';
import { V2_DEFAULT } from '../src/social-v2.js';
import { DEFAULT_ACCESS, DEFAULT_ROLES } from '../src/profile-controls.js';
import { DEFAULT_V2_TOOLING } from '../src/v2-tooling.js';
import { DEFAULT_MEMORY_POLICY } from '../src/memory-policy.js';
import { builtinPersonasForSettings, WHALE_PERSONA_ID } from '../src/builtin-personas.js';

const load = async name => JSON.parse(await readFile(new URL('../' + name, import.meta.url), 'utf8'));

test('independent LiteLoader plugin has only the explicit settings, main and preload entries', async () => {
  const manifest = await load('manifest.json');
  const pkg = await load('package.json');
  assert.equal(manifest.manifest_version, 4);
  assert.equal(manifest.type, 'extension');
  assert.equal(manifest.slug, 'longhun_next');
  assert.notEqual(manifest.slug, 'gpt_reply');
  assert.equal(manifest.version, pkg.version);
  assert.deepEqual(manifest.platform, ['win32']);
  assert.deepEqual(manifest.injects, { renderer: './src/settings.js', main: './src/main.cjs', preload: './src/preload.js' });
  assert.ok(pkg.private);
  assert.equal(pkg.dependencies, undefined);
});

function fakeView(api) {
  const createElement = tag => ({
    tag, children: [], textContent: '', attrs: {}, listeners: {}, value: '',
    append(...nodes) { this.children.push(...nodes); },
    replaceChildren(...nodes) { this.children = nodes; },
    setAttribute(key, value) { this.attrs[key] = value; },
    addEventListener(name, fn) { this.listeners[name] = fn; },
    click() { if (!this.disabled) return this.listeners.click?.(); },
    showModal() { this.open = true; },
    close() { if (this.open) { this.open = false; this.listeners.close?.(); } },
    focus() {}
  });
  const view = createElement('div');
  view.ownerDocument = { createElement, defaultView: { longhunNext: api } };
  return view;
}

function byId(node, id) {
  if (node?.attrs?.['data-id'] === id) return node;
  for (const child of node?.children ?? []) { const hit = byId(child, id); if (hit) return hit; }
}

test('settings hook renders only inside its own view and can reopen without duplicate elements', () => {
  const view = fakeView();
  const second = fakeView();
  const protectedChild = {};
  second.append(protectedChild);
  onSettingWindowCreated(view);
  const firstPage = view.children[0];
  assert.equal(firstPage.children[1].children[0].textContent, '龙魂bot Next');
  assert.match(firstPage.children[1].children[1].textContent, /Pi Agent · 二代仿真/);
  assert.equal(byId(firstPage, 'import').textContent, '从旧版导入聊天配置');
  assert.equal(byId(firstPage, 'import').disabled, true);
  onSettingWindowCreated(view);
  assert.equal(view.children.length, 1);
  assert.notEqual(view.children[0], firstPage);
  assert.deepEqual(second.children, [protectedChild]);
});

test('renderer uses separate confirmation for import and the explicit model test', async () => {
  const calls = [];
  let configured = false;
  const v = fakeView({
    status: async () => ({ ok: true, ready: true, configured, testing: false, ticket: 'snapshot', accountLabel: 'UID …123456',
      modelId: 'fixture', endpointOrigin: 'https://fixture.invalid', encryptionAvailable: true }),
    importLegacy: async args => { calls.push(['import', args]); configured = true; return { ok: true }; },
    testConnection: async args => { calls.push(['test', args]); return { ok: true, matched: true }; }
  });
  onSettingWindowCreated(v);
  await Promise.resolve();
  const importButton = byId(v, 'import'), testButton = byId(v, 'test');
  const [message, no, , yes] = byId(v, 'consent').children;
  assert.equal(importButton.disabled, false);
  assert.equal(testButton.disabled, true);
  const cancelled = importButton.click(); assert.match(message.textContent, /不会请求模型/); no.click();
  await cancelled; assert.equal(calls.length, 0);
  const importing = importButton.click(); yes.click(); await importing;
  assert.equal(calls.length, 1);
  assert.equal(testButton.disabled, false);
  const probing = testButton.click(); assert.match(message.textContent, /可能计费/); yes.click(); await probing;
  assert.deepEqual(calls.map(([name, args]) => [name, args]), [
    ['import', { ticket: 'snapshot', confirm: true }], ['test', { ticket: 'snapshot', confirm: true }]
  ]);
  assert.match(byId(v, 'feedback').textContent, /测试通过/);
});

test('the calibration cue is selectable and its one-click copy stays visible only while waiting for calibration', async () => {
  let notify, phase = 'calibrating';
  const calls = [], calibration = '龙魂校准-abcdef123456';
  const v = fakeView({
    status: async () => ({ ok: true, ready: true, ticket: 'fixture', workbench: { phase, reviewMode: 'live', calibration, groupId: '9900009901', queueCount: 0 },
      access: DEFAULT_ACCESS, personas: DEFAULT_ROLES }),
    onWorkbenchChanged: fn => { notify = fn; },
    copyCalibrationCue: async arg => { calls.push(arg); return { ok: true, copied: true }; }
  });
  onSettingWindowCreated(v); await Promise.resolve();
  const at = id => byId(v, id);
  assert.equal(at('reception-cue').className, 'lh-selectable-cue');
  assert.match(v.children[0].children[0].textContent, /user-select:text!important/);
  assert.equal(at('copy-calibration').hidden, false);
  assert.equal(at('copy-calibration').disabled, false);
  await at('copy-calibration').click();
  assert.deepEqual(calls, [{ ticket: 'fixture', confirm: true, calibration }]);
  assert.equal(at('consent').open, undefined);
  assert.match(at('calibration-feedback').textContent, /已复制/);
  phase = 'waiting'; notify(); await Promise.resolve();
  assert.equal(at('copy-calibration').hidden, true);
  assert.equal(at('calibration-feedback').hidden, true);
  await at('copy-calibration').click();
  assert.equal(calls.length, 1);
});

test('V2 is the only chat behavior; policy, reception and model consent are separate', async () => {
  const calls = [];
  let bench = { phase: 'idle' }, policy = V2_DEFAULT, update;
  const state = () => ({ ok: true, ready: true, configured: true, ticket: 'fixture', socialV2: policy, workbench: bench,
    access: DEFAULT_ACCESS, personas: DEFAULT_ROLES });
  const v = fakeView({
    status: async () => state(), onWorkbenchChanged: cb => { update = cb; },
    saveSocialV2: async args => { calls.push(['save', args]); policy = args.policy; return state(); },
    startReception: async args => { calls.push(['start', args]); bench = { phase: 'calibrating', calibration: 'synthetic' }; return state(); },
    draftReception: async args => { calls.push(['draft', args]); bench = { ...bench, phase: 'ignored' }; return state(); },
    stopReception: async args => { calls.push(['stop', args]); bench = { phase: 'idle' }; return state(); }
  });
  onSettingWindowCreated(v);
  await Promise.resolve();
  const at = id => byId(v, id);
  const [message, no, , yes] = at('consent').children;
  assert.deepEqual(v.children[0].children[2].children.map(n => n.textContent),
    ['工作台', '表情包', '会话与审批', '人格与角色', '二代仿真', '记忆与黑话', '访问与安全', '连接设置', '审计日志', '刷新状态']);
  at('social-tab').click();
  assert.equal(at('chat-behavior').hidden, false);
  assert.equal(at('workbench').hidden, true);
  assert.equal(at('connection').hidden, true);
  assert.equal(at('v2-cooldown').value, '8');
  at('unaddressed').value = 'listen';
  at('v2-cooldown').value = '25';
  const saving = at('save-social').click();
  assert.match(message.textContent, /不请求模型/);
  yes.click(); await saving;
  assert.equal(calls[0][1].policy.minIntervalSeconds, 25);
  assert.equal(calls[0][1].policy.unaddressed, 'listen');
  at('bench-tab').click();
  const cancelled = at('start-reception').click(); no.click(); await cancelled;
  assert.equal(calls.length, 1);
  const start = at('start-reception').click(); yes.click(); await start;
  assert.equal(at('reception-cue').textContent, 'synthetic');
  bench = { phase: 'captured', text: '<fixture>', senderLabel: 'stub', directed: false, reviewId: 'ticket-2' };
  update(); await Promise.resolve();
  assert.match(at('captured').textContent, /<fixture>/);
  const decide = at('draft').click();
  assert.match(message.textContent, /不请求模型/);
  yes.click(); await decide;
  assert.equal(calls[2][1].allowModel, false);
  assert.equal(calls[2][1].reviewId, 'ticket-2');
  assert.match(at('reception-phase').textContent, /旁听/);
  await at('stop-reception').click();
  assert.equal(at('captured').hidden, true);
  assert.deepEqual(calls.map(([name]) => name), ['save', 'start', 'draft', 'stop']);
});

test('workbench reports why actions are unavailable and the keyword switch follows the start guard', async () => {
  let changed, status = { ok: true, ready: true, configured: true, ticket: 'fixture', runtimePaused: true,
    access: DEFAULT_ACCESS, workbench: { phase: 'idle' } };
  const v = fakeView({ status: async () => status, onWorkbenchChanged: cb => { changed = cb; } });
  onSettingWindowCreated(v); await Promise.resolve();
  const at = id => byId(v, id), reason = at('workbench-controls-note');
  const update = async patch => { status = { ...status, ...patch }; await changed(); };
  assert.equal(at('start-live-reception').disabled, true);
  assert.equal(at('live-keywords').disabled, true);
  assert.match(reason.textContent, /已暂停/);
  await update({ runtimePaused: false, access: { allowGroups: [], denyGroups: [] } });
  assert.match(reason.textContent, /没有允许的测试群/);
  await update({ access: DEFAULT_ACCESS });
  assert.equal(at('start-live-reception').disabled, false);
  at('live-keywords').click();
  assert.equal(at('live-keywords-state').textContent, '已开启');
  await update({ workbench: { phase: 'captured', voiceStatus: 'waiting_transcript' } });
  assert.equal(at('draft').disabled, true);
  assert.match(reason.textContent, /等待语音转写/);
  await update({ configured: false, workbench: { phase: 'captured' } });
  assert.match(reason.textContent, /尚未配置模型/);
  assert.equal(at('stop-reception').disabled, false);
});

test('group summary requires explicit approval and has an independent non-sending mode', async () => {
  let changed;
  const calls = [], groupId = '9900009901', ticket = 'summary-test';
  const state = { ok:true, ready:true, configured:false, ticket, workbench:{phase:'idle'}, groupSummarySupported:true,
    access:{allowGroups:[groupId],denyGroups:[]}, v2Tooling:DEFAULT_V2_TOOLING };
  const v = fakeView({ status:async()=>state, onWorkbenchChanged:cb=>{changed=cb;},
    startLiveReception:async options => { calls.push(options); return {ok:true}; },
    startAutoReception:()=>assert.fail('summary-only mode must not enable automatic replies') });
  onSettingWindowCreated(v); await Promise.resolve();
  const at = id => byId(v,id), start = at('start-group-summary'), toggle = at('group-summary-also');
  const [message, no,, yes] = at('consent').children;
  assert.equal(toggle.checked,false); assert.equal(start.disabled,false);
  assert.equal(at('start-auto-reception').disabled,true);
  let job = start.click(); assert.match(message.textContent,/未 @.*Everything/);
  no.click(); await job; assert.equal(calls.length,0);
  job = start.click(); yes.click(); await job;
  assert.deepEqual(calls.pop(),{ ticket, confirm:true, groupId, includeKeywords:false, groupSummary:'only' });
  toggle.click(); assert.equal(toggle.checked,true);
  job = at('start-live-reception').click(); assert.match(message.textContent,/同群同一发言人/);
  yes.click(); await job;
  assert.deepEqual(calls.pop(), { ticket, confirm:true, groupId, includeKeywords:false, groupSummary:'also' });
  state.workbench = { groupId, reviewMode:'live', phase:'waiting', queueCount:0, groupSummary:{ mode:'only', last:'replica',
    accepted:2, duplicate:0, queued:3, dropped:0, failed:1, replicaPending:1 } };
  await changed();
  assert.equal(toggle.checked,false);
  assert.match(at('group-summary-info').textContent,/已收件 2.*排队 3.*备机未确认 1/);
  assert.match(at('reception-phase').textContent,/仅后台收件/);
  assert.equal(at('stop-reception').disabled,false);
  assert.equal(at('start-live-reception').hidden,true);
});

test('automatic replies are off by default and require the fixed allowed group, saved mentions, a model and an idle host', async () => {
  let changed;
  const groupId = '9900009901', other = '1234567';
  let state = { ok: true, ready: true, configured: true, ticket: 'uid-ticket', access: { allowGroups: [other, groupId], denyGroups: [] },
    workbench: { phase: 'idle' }, v2Tooling: DEFAULT_V2_TOOLING };
  const v = fakeView({ status: async () => state, onWorkbenchChanged: cb => { changed = cb; },
    startAutoReception: () => assert.fail('must never arm automatically') });
  onSettingWindowCreated(v); await Promise.resolve();
  const at = id => byId(v, id), start = at('start-auto-reception'), group = at('test-group');
  const update = async patch => { state = { ...state, ...patch }; await changed(); };
  assert.match(at('auto-status').textContent, /已关闭/);
  assert.equal(start.disabled, true);
  assert.match(at('auto-note').textContent, /选择群 9900009901/);
  group.value = groupId; group.listeners.change(); assert.equal(start.disabled, false);
  group.value = other; group.listeners.change(); assert.equal(start.disabled, true);
  group.value = groupId; group.listeners.change();
  for (const [blocked, note] of [
    [{ ready: false }, /登录/], [{ workbench: null }, /状态未就绪/], [{ configured: false }, /配置模型/], [{ testing: true }, /正在处理/],
    [{ runtimePaused: true }, /恢复/], [{ workbench: { phase: 'waiting', groupId, reviewMode: 'live', queueCount: 0 } }, /停止当前/],
    [{ access: { allowGroups: [groupId], denyGroups: [groupId] } }, /未获允许/],
    [{ v2Tooling: { ...DEFAULT_V2_TOOLING, wakeOnMention: false } }, /允许真实 @/]
  ]) {
    const previous = state;
    await update(blocked);
    assert.equal(start.disabled, true); assert.match(at('auto-note').textContent, note);
    await start.click(); assert.notEqual(at('consent').open, true);
    state = previous; await changed(); group.value = groupId; group.listeners.change();
    assert.equal(start.disabled, false);
  }
});

test('continuous auto reply requires specific consent, shows calibration, direct sending and receipts, and leaves no manual approval path', async () => {
  const groupId = '9900009901', calibration = '龙魂校准-abcdef123456', calls = [];
  let notify, workbench = { phase: 'idle' }, autoSummary;
  const login = { ticket: 'fixture-auto', confirm: true };
  const automatic = (phase, lastCode, sent = 0) => ({ groupId, reviewMode: 'auto', phase,
    ...(phase === 'calibrating' ? { calibration, until: Date.now() + 60000 } : {}), auto: { sent, skipped: 1, lastCode } });
  const status = () => ({ ok: true, ready: true, configured: true, ticket: login.ticket, workbench, autoSummary,
    v2Tooling: DEFAULT_V2_TOOLING, access: DEFAULT_ACCESS });
  const v = fakeView({ status: async () => status(), onWorkbenchChanged: cb => { notify = cb; },
    startAutoReception: async args => { calls.push(['start', args]); workbench = automatic('calibrating', 'calibrating'); return status(); },
    copyCalibrationCue: async args => { calls.push(['copy', args]); return { ok: true, copied: true }; },
    stopReception: async args => { calls.push(['stop', args]); autoSummary = { ...workbench.auto, lastCode: 'unconfirmed' };
      workbench = { phase: 'idle' }; return status(); }
  });
  onSettingWindowCreated(v); await Promise.resolve();
  const at = id => byId(v, id), start = at('start-auto-reception'), stop = at('stop-reception');
  const [msg, no, , yes] = at('consent').children;
  assert.match(at('auto-note').textContent, /持续运行/);
  assert.match(at('start-live-reception').textContent, /10 分钟/); // Separate manual approval mode.
  const cancel = start.click();
  assert.doesNotMatch(msg.textContent, /10 分钟|3 条/);
  for (const expected of [/9900009901/, /校准口令/, /持续运行/, /真实 @/, /含仅 @/, /当前模型/, /联网工具/, /计费/, /自动向此群发送纯文字/, /不限总条数和运行时长/, /停止并清空/, /失败不重发/, /忙时跳过/, /不读写聊天记忆/]) {
    assert.match(msg.textContent, expected);
  }
  no.click(); await cancel;
  assert.deepEqual(calls, []); assert.match(at('auto-feedback').textContent, /取消/);
  const arm = start.click(); assert.deepEqual(calls, []); yes.click(); await arm;
  assert.deepEqual(calls, [['start', { ...login, groupId }]]);
  assert.equal(at('reception-cue').textContent, calibration);
  assert.match(at('auto-status').textContent, /等待本号校准/);
  assert.match(at('auto-report').textContent, /校准截止/);
  assert.equal(at('copy-calibration').disabled, false); await at('copy-calibration').click();
  assert.deepEqual(calls.at(-1), ['copy', { ...login, calibration }]);
  for (const [phase, code, text] of [['waiting', 'ready', /等待真实 @/], ['drafting', 'thinking', /模型处理中/], ['sending', 'sending', /等待 QQ 回执/]]) {
    workbench = automatic(phase, code, 4); await notify();
    assert.equal(start.hidden, true); assert.equal(start.disabled, true); assert.equal(stop.disabled, false);
    assert.equal(at('test-group').disabled, true);
    assert.equal(at('reception-cue').hidden, true); assert.equal(at('copy-calibration').hidden, true);
    assert.match(at('auto-status').textContent, text); assert.match(at('v2-runtime-state').textContent, text);
    assert.match(at('auto-report').textContent, /已确认 4 条 · 跳过 1 条/);
    assert.doesNotMatch(at('auto-report').textContent, /截止|到期|上限|\/3|undefined/);
    assert.equal(at('manual-intro').hidden, true);
    assert.equal(at('live-queue-info').hidden, true);
    assert.match(at('pending-status').textContent, /无需逐条审批/);
    for (const id of ['draft', 'approve-review', 'start-live-reception', 'start-reception', 'copy-draft', 'advance-reception', 'live-keywords']) {
      assert.equal(at(id).hidden, true, id); assert.equal(at(id).disabled, true, id);
    }
  }
  await stop.click();
  assert.deepEqual(calls.at(-1), ['stop', login]);
  assert.equal(stop.disabled, true); assert.equal(start.disabled, false); assert.equal(start.hidden, false);
  assert.match(at('auto-status').textContent, /已关闭/);
  assert.match(at('auto-report').textContent, /上轮已确认 4 条.*未确认是否发出/);
  assert.equal(at('manual-intro').hidden, false); assert.equal(at('start-reception').disabled, false);
});

test('a rejected auto reply start does not show as active, and logout drops its confirmation and status', async () => {
  let session, ticket = 'first', calls = 0;
  const v = fakeView({ status: async () => ({ ok: true, ready: true, ticket, configured: true, workbench: { phase: 'idle' },
    access: DEFAULT_ACCESS, v2Tooling: DEFAULT_V2_TOOLING }), onSessionChanged: cb => { session = cb; },
    startAutoReception: async () => { calls++; return { ok: false, code: 'AUTO_TRANSPORT_UNAVAILABLE' }; } });
  onSettingWindowCreated(v); await Promise.resolve();
  const at = id => byId(v, id);
  const attempt = at('start-auto-reception').click(); at('consent').children.at(-1).click(); await attempt;
  assert.equal(calls, 1); assert.match(at('auto-feedback').textContent, /发送通道不可用/);
  assert.match(at('auto-status').textContent, /已关闭/);
  const pending = at('start-auto-reception').click(); ticket = 'second'; session(); await pending;
  assert.equal(at('consent').open, false); assert.equal(calls, 1); assert.equal(at('auto-feedback').textContent, '');
});

test('model-only preflight needs explicit consent, is separate from live sending and reports only safe tool outcomes', async () => {
  const calls = [];
  let notify, session, ticket = 'first', workbench = { phase: 'idle' }, result;
  const v = fakeView({ status: async () => ({ ok: true, ready: true, ticket, configured: true, workbench,
    access: DEFAULT_ACCESS, v2Tooling: DEFAULT_V2_TOOLING }), onSessionChanged: f => { session = f; }, onWorkbenchChanged: f => { notify = f; },
    testAutoModel: async input => { calls.push(input); return result; },
    startAutoReception: () => assert.fail('model diagnostic must never start automatic sending') });
  onSettingWindowCreated(v); await Promise.resolve();
  const at = id => byId(v, id), button = at('test-auto-model'), output = at('auto-model-feedback');
  const [message, cancel, , confirm] = at('consent').children;
  assert.equal(button.textContent, '模型自检（不发群）');
  assert.equal(button.disabled, false); assert.equal(output.hidden, true);
  const dismissed = button.click();
  for (const phrase of [/AI 新闻/, /已启用的人格/, /联网工具/, /公开网页/, /最多 4 次模型请求/, /可能计费/, /不读取真实群消息/, /不保存记忆/, /不发送 QQ/, /不会开启自动回复/]) {
    assert.match(message.textContent, phrase);
  }
  assert.equal(at('start-auto-reception').disabled, true);
  cancel.click(); await dismissed;
  assert.equal(calls.length, 0); assert.match(output.textContent, /已取消/);
  const check = async next => {
    result = next;
    const n = calls.length, submit = button.click(); assert.equal(calls.length, n);
    confirm.click(); await submit;
    assert.deepEqual(calls.at(-1), { ticket, confirm: true });
    assert.equal(calls.length, n + 1); assert.equal(output.hidden, false);
    assert.equal(at('feedback').textContent, ''); assert.match(at('auto-status').textContent, /已关闭/);
  };
  for (const [toolTrail, expected] of [
    [[], /合规答复.*未调用联网工具/],
    [[{ tool: 'web_search', status: 'empty' }], /未找到结果/],
    [[{ tool: 'web_search', status: 'failed' }], /搜索失败/],
    [[{ tool: 'web_search', status: 'found', source: 'public_rss' }, { tool: 'web_fetch', status: 'read', source: 'public_https' }], /已找到结果.*固定新闻源 RSS.*已读取搜索结果网页.*公开 HTTPS/],
    [[{ tool: 'web_search', status: 'found', source: 'searxng' }, { tool: 'web_fetch', status: 'failed' }], /独立网页搜索.*网页读取失败/],
    [[{ tool: 'web_search', status: 'found', source: 'SYNTHETIC_PRIVATE' }], /已找到结果/],
    [[{ tool: 'SYNTHETIC_PRIVATE', status: 'SYNTHETIC_PRIVATE' }], /无法核验/]
  ]) {
    await check({ ok: true, replyReady: true, text: 'SYNTHETIC_PRIVATE', toolTrail });
    assert.match(output.textContent, expected); assert.doesNotMatch(output.textContent, /SYNTHETIC_PRIVATE/);
  }
  await check({ ok: true, replyReady: false, toolTrail: [] }); assert.match(output.textContent, /未获得合规答复/);
  ticket = 'new-login'; session(); await Promise.resolve();
  assert.equal(output.textContent, ''); assert.equal(output.hidden, true);
  await check({ ok: true, replyReady: true, toolTrail: [] });
  workbench = { phase: 'calibrating', reviewMode: 'auto', groupId: '9900009901', calibration: 'fixture', auto: { sent: 0, skipped: 0, lastCode: 'calibrating' } };
  await notify(); assert.equal(button.disabled, true); assert.equal(button.hidden, true);
  assert.equal(output.textContent, ''); assert.equal(output.hidden, true);
});

test('model preflight respects account, fixed group and busy guards, and discards late results after login rotation', async () => {
  const base = { ok: true, ready: true, ticket: 'fixture', configured: true, access: DEFAULT_ACCESS, workbench: { phase: 'idle' } };
  let state = base, changed, session, finish;
  const v = fakeView({ status: async () => state, onWorkbenchChanged: f => { changed = f; }, onSessionChanged: f => { session = f; },
    testAutoModel: () => new Promise(resolve => { finish = resolve; }) });
  onSettingWindowCreated(v); await Promise.resolve();
  const at = id => byId(v, id), button = at('test-auto-model');
  for (const patch of [{ ready: false }, { runtimePaused: true }, { configured: false }, { testing: true }, { workbench: null },
    { workbench: { phase: 'drafting' } }, { access: { allowGroups: ['9999999'], denyGroups: [] } },
    { access: { allowGroups: ['9900009901'], denyGroups: ['9900009901'] } }]) {
    state = { ...base, ...patch }; await changed(); assert.equal(button.disabled, true);
    await button.click(); assert.notEqual(at('consent').open, true);
  }
  state = base; await changed(); assert.equal(button.disabled, false);
  const start = button.click(); at('consent').children.at(-1).click(); await Promise.resolve();
  assert.match(at('auto-model-feedback').textContent, /正在检查/);
  state = { ...base, ticket: 'next' }; session(); await Promise.resolve();
  finish({ ok: false, code: 'MODEL_HTTP_401' }); await start;
  assert.equal(at('auto-model-feedback').textContent, ''); assert.equal(button.disabled, false);
});

test('provider failures are translated for the prior automatic turn, preflight and classic connection test, with no raw values', async () => {
  let code = 'MODEL_HTTP_429', refresh;
  const fail = async () => ({ ok: false, code, reason: 'SYNTHETIC_PRIVATE' });
  const v = fakeView({ status: async () => ({ ok: true, ready: true, ticket: 'fixture', configured: true, workbench: { phase: 'idle' },
    access: DEFAULT_ACCESS, autoSummary: { sent: 0, skipped: 0, lastCode: 'model_failed', detailCode: code } }),
    onWorkbenchChanged: fn => { refresh = fn; }, testAutoModel: fail, testConnection: fail });
  onSettingWindowCreated(v); await Promise.resolve();
  const at = id => byId(v, id);
  const check = async (target, output, pattern) => {
    const action = at(target).click(); at('consent').children.at(-1).click(); await action;
    assert.match(at(output).textContent, pattern);
    assert.doesNotMatch(at(output).textContent, /SYNTHETIC_PRIVATE|function Object|\[object Object\]/);
  };
  assert.match(at('auto-report').textContent, /HTTP 429.*配额/);
  await check('test', 'feedback', /HTTP 429.*配额/);
  for (const [reason, pattern] of [
    ['MODEL_HTTP_401', /HTTP 401.*密钥/], ['MODEL_HTTP_503', /HTTP 503.*服务端/], ['MODEL_HTTP_404', /HTTP 404.*地址/],
    ['MODEL_NETWORK_FAILED', /网络/], ['MODEL_KEY_UNAVAILABLE', /密钥/], ['MODEL_RESPONSE_LIMIT', /响应过大/],
    ['MODEL_RESPONSE_INVALID', /结构不兼容/], ['MODEL_RESPONSE_TRUNCATED', /截断/], ['MODEL_VISION_TRUNCATED', /识图请求.*截断/], ['MODEL_RESPONSE_FORMAT', /JSON/],
    ['MODEL_RESPONSE_EMPTY', /没有返回可用内容/], ['MODEL_TOOL_BATCH', /多个工具/], ['MODEL_TOOL_SHAPE', /工具调用格式/],
    ['AUTO_SEND_NO_ECHO', /未看到匹配的本号消息/], ['AUTO_SEND_ID_MISMATCH', /消息编号不同/],
    ['WEB_REPLY_FORMAT', /多段内容/], ['WEB_REPLY_FIELDS', /额外字段/], ['WEB_REPLY_ACTION', /单条回复动作/],
    ['WEB_REPLY_EMPTY', /摘要为空/], ['WEB_REPLY_LENGTH', /完整短句/], ['WEB_REPLY_UNSAFE', /敏感内容/],
    ['MODEL_REQUEST_INVALID', /请求格式/], ['V2_DECISION_INVALID', /控制内容/], ['AUTO_REPLY_UNSAFE', /拦截/]
  ]) {
    code = reason; await refresh(); assert.match(at('auto-report').textContent, pattern);
    await check('test-auto-model', 'auto-model-feedback', pattern);
  }
  for (const unknown of ['MODEL_HTTP_600', 'MODEL_HTTP_401_SYNTHETIC_PRIVATE', 'SYNTHETIC_PRIVATE', 'constructor', '__proto__']) {
    code = unknown; await refresh(); assert.doesNotMatch(at('auto-report').textContent, /HTTP|SYNTHETIC_PRIVATE|function Object|\[object Object\]/);
    await check('test-auto-model', 'auto-model-feedback', /操作未完成/);
  }
});

test('independent management panels save roles and access, and only approve the selected captured message', async () => {
  let personas = DEFAULT_ROLES, access = DEFAULT_ACCESS, changed;
  let workbench = { phase: 'captured', text: 'fixture test text', groupId: '9900009901', directed: true, reviewId: 'receipt-a' };
  const calls = [];
  const status = () => ({ ok: true, ready: true, configured: true, ticket: 'uid-ticket', socialV2: V2_DEFAULT, personas, access, workbench });
  const v = fakeView({
    status: async () => status(),
    onWorkbenchChanged: cb => { changed = cb; },
    saveRoles: async p => { calls.push(['roles', p]); personas = p.config; return status(); },
    saveAccess: async p => { calls.push(['access', p]); access = p.config; return status(); },
    draftReception: async p => { calls.push(['approve', p]); return status(); }
  });
  onSettingWindowCreated(v); await Promise.resolve();
  const at = id => byId(v, id);
  const [message, no, , yes] = at('consent').children;
  at('roles-tab').click(); assert.equal(at('roles').hidden, false);
  assert.equal(at('sessions').hidden, true);
  at('role-name').value = '龙魂'; at('role-content').value = '用短句回复';
  const save = at('store-role').click(); yes.click(); await save;
  assert.deepEqual(calls[0][1].config.roles, [{ name: '龙魂', content: '用短句回复' }]);
  at('pick-role').value = '龙魂'; at('pick-role').listeners.change();
  const enable = at('activate-role').click(); yes.click(); await enable;
  assert.match(at('active-role').textContent, /已启用：龙魂/);
  at('access-tab').click(); at('allowed-groups').value = '123456，123457'; at('blocked-groups').value = '123456';
  const scope = at('store-access').click(); yes.click(); await scope;
  assert.deepEqual(calls[2][1].config, { allowGroups: ['123456', '123457'], denyGroups: ['123456'] });
  at('sessions-tab').click(); assert.equal(at('sessions').hidden, false);
  assert.equal(at('pending-text').textContent, 'fixture test text');
  const abort = at('approve-review').click(); assert.match(message.textContent, /一次/); no.click(); await abort;
  assert.equal(calls.length, 3);
  const approve = at('approve-review').click(); yes.click(); await approve;
  assert.deepEqual(calls[3], ['approve', { ticket: 'uid-ticket', confirm: true, allowModel: true, reviewId: 'receipt-a' }]);
  workbench = { phase: 'idle' }; changed(); await Promise.resolve();
  assert.equal(at('pending-text').hidden, true);
  assert.equal(at('approve-review').disabled, true);
});

test('V2 page has one key-free web entry, optional search address, and opt-in tools', async () => {
  let saved;
  const status = () => ({ ok: true, ready: true, ticket: 'fixture', socialV2: V2_DEFAULT,
    v2Tooling: saved?.config ?? DEFAULT_V2_TOOLING, access: DEFAULT_ACCESS, personas: DEFAULT_ROLES });
  const v = fakeView({ status: async () => status(), saveV2Tooling: async args => { saved = args; return status(); } });
  onSettingWindowCreated(v); await Promise.resolve();
  const at = id => byId(v, id);
  at('social-tab').click();
  const sections = at('chat-behavior').children.filter(n => n.tag === 'details').map(n => n.children[0].textContent);
  assert.deepEqual(sections, ['参与与频率', '唤醒规则', '工具开关', '等待工具参数', '分条发送预览', '记忆与黑话工具', '本地会话与未读', '联网工具']);
  assert.equal(byId(at('v2-web-tools'), 'search-index').type, 'url');
  assert.equal(at('search-key'), undefined);
  assert.equal(byId(at('connection'), 'search-index'), undefined);
  assert.equal(at('tool-wait').checked, false);
  at('tool-wait').checked = true;
  at('wake-mode').value = 'rules';
  at('wake-keywords').value = '龙魂，模型';
  at('wait-seconds').value = '6';
  const submit = at('save-tooling').click();
  assert.equal(saved, undefined);
  at('consent').children.at(-1).click(); await submit;
  assert.deepEqual(saved.config, { ...DEFAULT_V2_TOOLING, wakeMode: 'rules', keywords: ['龙魂', '模型'], maxWaitSeconds: 6,
    tools: { ...DEFAULT_V2_TOOLING.tools, waitMessages: true } });
});

test('web switches are clickable buttons; local changes are explicit, independent and saved only after confirmation', async () => {
  let v2Tooling = DEFAULT_V2_TOOLING;
  const calls = [];
  const status = () => ({ ok: true, ready: true, ticket: 'web-ticket', v2Tooling });
  const v = fakeView({ status: async () => status(), saveV2Tooling: async value => {
    calls.push(value);
    v2Tooling = { ...v2Tooling, tools: { ...v2Tooling.tools, ...value.web } };
    return status();
  } });
  onSettingWindowCreated(v); await Promise.resolve();
  const at = id => byId(v, id);
  const link = at('tool-web-link'), search = at('tool-web-search'), fetchPage = at('tool-web-fetch');
  const save = at('save-web-toggles'), dialog = at('consent');
  assert.equal(link.tag, 'button');
  assert.equal(link.attrs.role, 'switch');
  assert.equal(link.attrs['aria-checked'], 'false');
  assert.equal(at('tool-web-link-state').textContent, '已关闭');
  assert.equal(fetchPage.disabled, true);
  await fetchPage.click(); assert.equal(fetchPage.checked, false);
  await search.click(); assert.equal(fetchPage.disabled, false);
  await fetchPage.click(); assert.equal(fetchPage.attrs['aria-checked'], 'true');
  await search.click(); assert.equal(fetchPage.checked, false); assert.equal(fetchPage.disabled, true);
  assert.equal(save.disabled, true);
  at('wake-keywords').value = '不应随联网设置保存';
  at('tool-wait').click();
  link.click();
  assert.equal(link.attrs['aria-checked'], 'true');
  assert.equal(at('tool-web-link-state').textContent, '已开启');
  assert.match(at('web-settings-state').textContent, /没保存/);
  const dismiss = save.click(); assert.equal(dialog.open, true); assert.equal(calls.length, 0);
  dialog.close(); await dismiss;
  assert.match(at('web-save-feedback').textContent, /已取消/);
  assert.equal(save.disabled, false);
  const apply = save.click(); assert.match(dialog.children[0].textContent, /仅保存当前账号的三个联网开关/);
  dialog.children.at(-1).click(); await apply;
  assert.deepEqual(calls, [{ ticket: 'web-ticket', confirm: true, web: { webSearch: false, webFetch: false, webReadLink: true } }]);
  assert.equal(at('wake-keywords').value, '不应随联网设置保存');
  assert.equal(at('tool-wait').checked, true);
  assert.equal(link.checked, true);
  assert.equal(save.disabled, true);
  assert.match(at('web-save-feedback').textContent, /已保存/);
  assert.match(at('web-settings-state').textContent, /设置一致/);
});

test('web controls recover from a failed dialog, a rejected save and a login change without changing the other account', async () => {
  let ticket = 'first-login', loginChanged;
  const calls = [];
  const v = fakeView({ status: async () => ({ ok: true, ready: true, ticket, v2Tooling: DEFAULT_V2_TOOLING }),
    onSessionChanged: cb => { loginChanged = cb; },
    saveV2Tooling: async args => { calls.push(args); return { ok: false, code: 'V2_TOOLING_INVALID' }; } });
  onSettingWindowCreated(v); await Promise.resolve();
  const at = id => byId(v, id);
  const save = at('save-web-toggles'), dialog = at('consent');
  at('tool-web-link').click();
  const show = dialog.showModal;
  dialog.showModal = () => { throw Error('fixture dialog unavailable'); };
  await save.click();
  assert.match(at('web-save-feedback').textContent, /无法打开确认窗口/);
  assert.equal(save.disabled, false);
  assert.equal(calls.length, 0);
  dialog.showModal = show;
  const failing = save.click(); dialog.children.at(-1).click(); await failing;
  assert.equal(calls.length, 1);
  assert.match(at('web-save-feedback').textContent, /请检查/);
  assert.match(at('web-settings-state').textContent, /没保存/);
  const stale = save.click();
  ticket = 'second-login'; loginChanged(); await stale;
  assert.equal(dialog.open, false);
  assert.equal(calls.length, 1);
  assert.equal(at('tool-web-link').checked, false);
  assert.equal(at('web-save-feedback').textContent, '');
  assert.equal(save.disabled, true);
  at('tool-web-link').click(); assert.equal(save.disabled, false);
});

test('memory panel preserves default isolation, sends exact budget and requires consent to enable archiving', async () => {
  let saved;
  const v = fakeView({ status: async () => ({ ok: true, ready: true, ticket: 'mem', memory: { available: true, policy: saved?.policy ?? DEFAULT_MEMORY_POLICY } }),
    viewMemory: async () => ({ ok: true, view: { scopes: [], selected: null } }),
    saveMemoryPolicy: async value => { saved = value; return { ok: true }; } });
  onSettingWindowCreated(v); await Promise.resolve();
  const at = id => byId(v, id);
  at('memory-tab').click(); await Promise.resolve();
  assert.equal(at('memory').hidden, false);
  assert.equal(at('memory-enabled').checked, false);
  assert.equal(at('memory-budget').value, '600000');
  assert.equal(at('save-memory-sharing').disabled, true);
  at('memory-enabled').checked = true;
  at('weight-task').value = '8';
  const wait = at('save-memory-policy').click();
  assert.equal(saved, undefined);
  at('consent').children.at(-1).click(); await wait;
  assert.deepEqual(saved, { ticket: 'mem', confirm: true, policy: { ...DEFAULT_MEMORY_POLICY, enabled: true,
    weights: { ...DEFAULT_MEMORY_POLICY.weights, task: 8 } } });
});

test('memory approval is explicitly confirmed and remains bound to the selected scope and candidate', async () => {
  const id = 'fixture-scope', candidateId = 'fixture-pending';
  let saved;
  const v = fakeView({
    status: async () => ({ ok: true, ready: true, ticket: 'mem', memory: { available: true, policy: DEFAULT_MEMORY_POLICY } }),
    viewMemory: async args => ({ ok: true, view: { scopes: [{ id, groupId: '12345678', senderLabel: 'UID …123456', pending: saved ? 0 : 1 }],
      selected: args.scopeId && { id, facts: [], episodeCount: 0, summaryEntries: 0, allowedGroups: ['12345678'], sharedGroups: [],
        pending: saved ? [] : [{ id: candidateId, op: 'upsert', lane: 'fact', key: '颜色', value: '<蓝色>' }] } } }),
    reviewMemory: async args => { saved = args; return { ok: true }; }
  });
  onSettingWindowCreated(v); await Promise.resolve();
  const at = id => byId(v, id);
  at('memory-tab').click(); await Promise.resolve();
  at('memory-scope').value = id; at('memory-scope').listeners.change(); await Promise.resolve();
  const entry = at('memory-pending').children[0];
  assert.match(entry.children[0].textContent, /<蓝色>/);
  const attempt = entry.children[1].children[0].click();
  assert.equal(saved, undefined);
  at('consent').children.at(-1).click(); await attempt;
  assert.deepEqual(saved, { ticket: 'mem', confirm: true, scopeId: id, candidateId, decision: 'approve' });
  assert.equal(at('memory-pending').children.length, 0);
});

async function sharingFixture() {
  let ticket = 'account-A', session, refresh;
  const calls = [], reads = [];
  const scopes = ['first', 'next'].map(id => ({ id, groupId: '123456', senderLabel: 'UID …' + id }));
  const facts = [{ lane: 'slang', key: '简称', value: '用语' },
    { lane: 'fact', key: '配色', value: '<蓝色>' }, { lane: 'fact', key: '喜好', value: '读书' }];
  const notes = new Map(), pin = id => ({ id, version: 2, digest: 'PRIVATE_DIGEST' });
  const api = {
    status: async () => ({ ok: true, ready: true, ticket, memory: { available: true, policy: { ...DEFAULT_MEMORY_POLICY, enabled: true } } }),
    onSessionChanged: cb => { session = cb; }, onWorkbenchChanged: cb => { refresh = cb; },
    viewMemory: async args => {
      reads.push(args);
      const rows = notes.get([args.ticket, args.archive, args.scopeId].join('/')) ?? [];
      return { ok: true, view: { scopes, selected: args.scopeId && { id: args.scopeId, facts, pins: rows.slice(),
        pending: [], episodeCount: 3, summaryEntries: 0, allowedGroups: ['123456'], sharedGroups: [] } } };
    },
    everythingMemory: async args => {
      calls.push(args);
      const key = [args.ticket, args.archive, args.scopeId].join('/'), rows = notes.get(key) ?? [];
      if (args.action === 'pin') notes.set(key, [...rows, pin(args.id)]);
      if (args.action === 'unpin') notes.set(key, rows.filter(row => row.id !== args.id));
      return { ok: true, id: args.id ?? 555, version: 2, replica: 'pending' };
    }
  };
  const root = fakeView(api), at = id => byId(root, id);
  onSettingWindowCreated(root); await Promise.resolve();
  at('memory-tab').click(); await Promise.resolve();
  const [message, no, , yes] = at('consent').children;
  function input(id) { at('everything-id').value = id; at('everything-id').listeners.input(); }
  async function choose(id, value) { at(id).value = value; at(id).listeners.change(); await Promise.resolve(); }
  async function accept(id) { const pending = at(id).click(); assert.ok(at('consent').open); yes.click(); await pending; }
  return { at, api, reads, calls, message, no, yes, input, accept, choose,
    refresh, switchLogin: async (id, notify = true) => { ticket = id; await (notify ? session() : refresh()); } };
}

test('Everything shares only positive integer note IDs in the selected scope, limits to three pins and supports removal', async () => {
  const { at, reads, calls, message, no, input, accept, choose } = await sharingFixture();
  assert.ok(at('everything-pin').disabled);
  assert.ok(at('everything-id').disabled);
  await choose('memory-scope', 'first');
  const copy = JSON.stringify(at('everything-sharing'));
  assert.match(copy, /Personal\.cmd.*龙魂共享.*600/);
  assert.match(copy, /真实 @.*纯文字.*工具.*独立记忆/);
  assert.match(copy, /自动失效.*全群/);
  for (const raw of ['', '0', '12.5', '1e2', '-1', '123a', '9007199254740992']) {
    input(raw); assert.ok(at('everything-pin').disabled); await at('everything-pin').click();
  }
  input(' 17 ');
  const cancelled = at('everything-pin').click();
  assert.match(message.textContent, /人工待审.*群 123456.*UID …first.*#17.*全群/s);
  no.click(); await cancelled; assert.equal(calls.length, 0);
  await accept('everything-pin');
  assert.deepEqual(calls, [{ ticket: 'account-A', confirm: true, scopeId: 'first', action: 'pin', id: 17 }]);
  assert.deepEqual(reads.at(-1), { ticket: 'account-A', scopeId: 'first' });
  assert.equal(at('everything-id').value, '');
  assert.match(at('everything-status').textContent, /已绑定.*#17.*版本 2/);
  assert.doesNotMatch(JSON.stringify(at('everything-pins')), /PRIVATE_DIGEST/);
  input('17'); assert.ok(at('everything-pin').disabled); assert.match(at('everything-hint').textContent, /已绑定/);
  for (const raw of ['21', '23']) { input(raw); await accept('everything-pin'); }
  assert.equal(at('everything-pins').children.length, 3);
  assert.ok(at('everything-id').disabled);
  assert.match(at('everything-count').textContent, /3 \/ 3/);
  await accept('everything-unpin-21');
  assert.deepEqual(calls.at(-1), { ticket: 'account-A', confirm: true, scopeId: 'first', action: 'unpin', id: 21 });
  assert.equal(at('everything-unpin-21'), undefined);
  assert.equal(at('everything-id').disabled, false);
});

test('Everything exports exactly the approved fact, isolates automatic archives, and distinguishes pending replica receipts', async () => {
  const { at, api, reads, calls, input, choose, accept, message, yes } = await sharingFixture();
  await choose('memory-scope', 'first');
  input('19'); await accept('everything-pin');
  const stale = at('everything-export-1');
  await choose('memory-archive', 'auto');
  assert.equal(at('everything-unpin-19'), undefined);
  assert.equal(at('everything-status').textContent, '');
  await choose('memory-scope', 'first');
  assert.equal(at('everything-export-0'), undefined);
  assert.equal(at('everything-export-1').textContent, '存入 Everything');
  assert.equal(at('everything-export-2').textContent, '存入 Everything');
  await stale.click(); assert.ok(!at('consent').open); assert.equal(calls.length, 1);
  const result = at('everything-export-1').click();
  assert.match(message.textContent, /自动回复.*他人笔记.*网页.*QQ 私聊.*MCP.*配色.*<蓝色>/s);
  assert.ok(at('everything-export-2').disabled);
  yes.click(); await result;
  const args = { ticket: 'account-A', confirm: true, scopeId: 'first', archive: 'auto' };
  assert.deepEqual(calls.at(-1), { ...args, action: 'export', key: '配色', value: '<蓝色>' });
  assert.deepEqual(reads.at(-1), { ticket: 'account-A', scopeId: 'first', archive: 'auto' });
  assert.match(at('everything-status').textContent, /#555.*备机同步待确认/);
  input('25'); await accept('everything-pin'); await accept('everything-unpin-25');
  assert.deepEqual(calls.slice(-2), [{ ...args, action: 'pin', id: 25 }, { ...args, action: 'unpin', id: 25 }]);
  api.everythingMemory = async () => ({ ok: true, id: 556, version: 1, replica: 'confirmed' });
  await accept('everything-export-2'); assert.match(at('everything-status').textContent, /#556.*备机同步已确认/);
  await choose('memory-archive', 'manual'); await choose('memory-scope', 'first');
  assert.ok(at('everything-unpin-19'));
});

test('Everything reports only known diagnostics and does not repeat a write on an ambiguous result', async () => {
  const { at, api, choose, accept } = await sharingFixture();
  await choose('memory-scope', 'first');
  let writes = 0;
  for (const [code, hint] of [['EVERYTHING_UNAVAILABLE', /Personal\.cmd/], ['EVERYTHING_INELIGIBLE', /来源、长度和反馈/],
    ['EVERYTHING_CHANGED', /变化.*网页核对/], ['EVERYTHING_CANCELLED', /取消/], ['EVERYTHING_UNKNOWN', /先在 Everything 网页核对/],
    ['PRIVATE_DIAGNOSTIC', /未完成/]]) {
    api.everythingMemory = async () => { writes++; return { ok: false, code, details: 'PRIVATE_DIAGNOSTIC' }; };
    await accept('everything-export-2');
    assert.match(at('everything-status').textContent, hint);
    assert.doesNotMatch(at('everything-status').textContent, /PRIVATE_DIAGNOSTIC/);
  }
  assert.equal(writes, 6);
});

test('Everything permits revoking a pin while memory is disabled or a model job is running', async () => {
  const { at, api, calls, input, choose, accept, refresh, message } = await sharingFixture();
  await choose('memory-scope', 'first');
  input('65'); await accept('everything-pin');
  assert.match(message.textContent, /停止本轮接收和自动回复/);
  const normal = await api.status();
  for (const state of [{ ...normal, workbench: { phase: 'drafting' } },
    { ...normal, memory: { available: true, policy: DEFAULT_MEMORY_POLICY } }]) {
    api.status = async () => state;
    await refresh();
    assert.ok(at('everything-id').disabled);
    assert.ok(at('everything-export-1').disabled);
    assert.equal(at('everything-unpin-65').disabled, false);
  }
  await accept('everything-unpin-65');
  assert.deepEqual(calls.map(x => x.action), ['pin', 'unpin']);
  assert.equal(at('everything-unpin-65'), undefined);
});

test('Everything drops stale confirmation, scope reads and late write receipts across scope and login changes', async () => {
  const { at, api, reads, calls, yes, input, choose, switchLogin } = await sharingFixture();
  await choose('memory-scope', 'first');
  input('18');
  const operation = at('everything-pin').click();
  await choose('memory-scope', 'next');
  yes.click(); await operation;
  assert.equal(calls.length, 0); assert.equal(at('everything-id').value, '');
  const original = api.viewMemory;
  let showFirst;
  api.viewMemory = args => args.scopeId === 'first' ? new Promise(resolve => { showFirst = () => resolve(original(args)); }) : original(args);
  await choose('memory-scope', 'first');
  assert.equal(at('everything-export-1'), undefined); assert.ok(at('everything-id').disabled);
  await choose('memory-scope', 'next');
  showFirst(); await new Promise(resolve => setImmediate(resolve));
  assert.match(at('everything-scope').textContent, /UID …next/);
  let finish;
  api.everythingMemory = () => new Promise(resolve => { finish = resolve; });
  const upload = at('everything-export-1').click(); yes.click(); await Promise.resolve();
  const total = reads.length;
  await switchLogin('account-B');
  finish({ ok: true, id: 712, version: 1 }); await upload;
  assert.equal(reads.length, total); assert.equal(at('everything-status').textContent, '');
  assert.equal(at('everything-export-1'), undefined);
  await choose('memory-scope', 'next'); input('202');
  await switchLogin('account-C', false);
  assert.equal(at('everything-id').value, ''); assert.ok(at('everything-id').disabled);
  assert.equal(at('memory-facts').children.length, 0);
});

test('built-in 小鲸鱼 is visibly read-only, activates by distinct ID, and can be copied without changing the original', async () => {
  const own = { name: '小鲸鱼', content: '我已有的自定义角色' };
  let profile = { ...DEFAULT_ROLES, active: '小鲸鱼', roles: [own] };
  const writes = [], builtInPersonas = builtinPersonasForSettings();
  const view = fakeView({ status: async () => ({ ok: true, ready: true, ticket: 'fixture', personas: profile, builtInPersonas }),
    saveRoles: async arg => { writes.push(arg); profile = arg.config; return { ok: true }; } });
  onSettingWindowCreated(view); await Promise.resolve();
  const at = id => byId(view, id);
  at('roles-tab').click();
  assert.equal(at('active-role').textContent, '已启用：小鲸鱼');
  assert.ok(at('pick-role').children.some(x => x.value === WHALE_PERSONA_ID && x.textContent === '小鲸鱼（内置）'));
  at('pick-role').value = WHALE_PERSONA_ID; at('pick-role').listeners.change();
  assert.equal(at('role-content').value, builtInPersonas[0].content);
  assert.equal(at('role-content').readOnly, true);
  assert.equal(at('store-role').disabled, true);
  assert.equal(at('delete-role').disabled, true);
  assert.equal(writes.length, 0);
  const activating = at('activate-role').click(); at('consent').children.at(-1).click(); await activating;
  assert.equal(profile.active, WHALE_PERSONA_ID);
  assert.equal(at('active-role').textContent, '已启用：小鲸鱼（内置）');
  const copying = at('copy-role').click(); at('consent').children.at(-1).click(); await copying;
  assert.deepEqual(profile.roles, [own, { name: '小鲸鱼-副本', content: builtInPersonas[0].content }]);
  assert.equal(profile.active, WHALE_PERSONA_ID);
});

test('preload exposes fixed commands only in the main frame and does not leak event objects', async () => {
  const body = await readFile(new URL('../src/preload.js', import.meta.url), 'utf8');
  const invoke = [], listeners = new Map();
  const readApi = isMainFrame => {
    let exposed;
    vm.runInNewContext(body, {
      process: { isMainFrame },
      require(name) {
        assert.equal(name, 'electron');
        return {
          contextBridge: { exposeInMainWorld(name, value) { assert.equal(name, 'longhunNext'); exposed = value; } },
          ipcRenderer: {
            invoke: (...args) => invoke.push(args),
            on: (name, handle) => listeners.set(name, handle),
            removeListener: name => listeners.delete(name)
          }
        };
      }
    });
    return exposed;
  };
  assert.equal(readApi(false), undefined);
  const api = readApi(true);
  assert.deepEqual(Object.keys(api).sort(), ['advanceReception', 'changeV2Runtime', 'copyCalibrationCue', 'copyDraftHandoff', 'draftReception', 'eraseMemory', 'everythingMemory', 'importLegacy',
    'observeWorkbenchVoice', 'onSessionChanged', 'onWorkbenchChanged',
    'readAudit', 'reviewMemory', 'saveAccess', 'saveConnection', 'saveMemoryPolicy', 'saveRoles', 'saveSearchIndex', 'saveSocialV2', 'saveV2Tooling', 'setMemorySharing',
    'stageWorkbenchImage', 'startAutoReception', 'startLiveReception', 'startReception', 'status', 'stickerAction', 'stopReception', 'testAutoModel', 'testConnection', 'viewMemory']);
  api.status();
  const auto = { ticket: 'fixture', confirm: true, groupId: '9900009901' };
  api.startAutoReception(auto);
  const probe = { ticket: auto.ticket, confirm: true };
  api.testAutoModel(probe);
  const pin = { ...probe, action: 'pin', scopeId: 'synthetic', id: 8 };
  api.everythingMemory(pin);
  const off = api.onSessionChanged((...args) => assert.deepEqual(args, []));
  listeners.get('longhun-next:sessionChanged')({ sender: 'not forwarded' }, 'not forwarded');
  off();
  const offBench = api.onWorkbenchChanged((...args) => assert.deepEqual(args, []));
  listeners.get('longhun-next:workbenchChanged')({ sender: 'not forwarded' }, 'not forwarded');
  offBench();
  assert.equal(listeners.size, 0);
  assert.deepEqual(invoke, [['longhun-next:status', undefined], ['longhun-next:startAutoReception', auto], ['longhun-next:testAutoModel', probe],
    ['longhun-next:everythingMemory', pin]]);
});

test('per-run controls require consent, show queue and usage, and never survive login changes',async()=>{
  let session, ticket='first', workbench={phase:'idle'}; const calls=[], reads=[];
  const status=()=>({ok:true,ready:true,configured:true,ticket,workbench,v2Tooling:{...DEFAULT_V2_TOOLING,tools:{...DEFAULT_V2_TOOLING.tools,waitMessages:true,ownDrafts:true}},access:DEFAULT_ACCESS,
    automaticPolicy:{version:'0.3.0',web:[],local:[],memory:['ownDrafts']},
    memory:{available:true,policy:{...DEFAULT_MEMORY_POLICY,enabled:true}}});
  const v=fakeView({status:async()=>status(), onSessionChanged:fn=>{session=fn;}, viewMemory:async args=>{
    reads.push(args); return {ok:true,view:{scopes:[],selected:null}};
  }, startAutoReception:async args=>{
    calls.push(args); workbench={reviewMode:'auto',phase:'waiting',groupId:args.groupId,options:args.options,
      auto:{queued:1,expired:0,overflow:1,sent:3,skipped:1,lastCode:'ready'},metrics:{requests:5,reported:3,failed:0,total:80,lastMs:1210}};
    return status();
  }});
  onSettingWindowCreated(v); await Promise.resolve(); const at=id=>byId(v,id);
  const ids=['auto-queue','auto-memory','auto-local-tools'];
  assert.match(at('auto-grants').textContent,/宿主 0.3.0.*0 项/);
  for(const id of ids) {assert.equal(at(id).checked,false); assert.equal(at(id).disabled,false); at(id).click();}
  assert.match(at('auto-grants').textContent,/2 项/);
  at('memory-archive').value='auto'; at('memory-archive').listeners.change(); await Promise.resolve();
  assert.deepEqual(reads.at(-1),{ticket,scopeId:null,archive:'auto'}); assert.equal(at('save-memory-sharing').hidden,true);
  const pending=at('start-auto-reception').click(); assert.equal(calls.length,0);
  assert.match(at('consent').children[0].textContent,/90 秒过期.*独立记忆库.*仍需审批/);
  at('consent').children.at(-1).click(); await pending;
  assert.deepEqual(calls[0].options,{queue:true,memory:true,tools:true});
  assert.match(at('auto-session-info').textContent,/排队 1\/8.*独立记忆已开启/);
  assert.match(at('auto-usage').textContent,/80 tokens.*3\/5.*1.21/);
  workbench={phase:'idle'}; ticket='second'; await session();
  assert.equal(at('memory-archive').value,'manual'); for(const id of ids) assert.equal(at(id).checked,false);
  assert.equal(at('auto-usage').textContent,'');
});

test('manual voice inventory only reads the approved 44-byte headers after consent; stale review cannot use the files',async()=>{
  let changed,read=0,reviewId='r1';const calls=[];
  const status=()=>({ok:true,ready:true,configured:true,ticket:'t1',socialV2:V2_DEFAULT,access:DEFAULT_ACCESS,
    workbench:{phase:'captured',groupId:'9900009901',reviewId,directed:true,text:'合成样本'}});
  const v=fakeView({status:async()=>status(),onWorkbenchChanged:fn=>{changed=fn;},draftReception:async args=>{calls.push(args);return status();}});
  onSettingWindowCreated(v); await Promise.resolve(); const at=id=>byId(v,id);
  const file={name:'测试.wav',size:16044,slice(a,b){assert.equal(a,0);assert.equal(b,44);read++;return {arrayBuffer:async()=>new ArrayBuffer(44)};}};
  at('voice-files').files=[file]; const [msg,no,,yes]=at('consent').children;
  const first=at('draft').click(); assert.match(msg.textContent,/1 个 WAV.*不上传音频/); no.click(); await first;
  assert.equal(read,0); assert.equal(calls.length,0);
  const second=at('draft').click(); yes.click(); await second;
  assert.equal(read,1); assert.deepEqual(calls[0].selectedVoices,[{name:'测试.wav',size:16044,header:new Uint8Array(44)}]);
  const third=at('draft').click(); reviewId='r2'; await changed(); yes.click(); await third;
  assert.equal(calls.length,1); assert.equal(read,1);
});

test('ordinary chat is visible and opt-in, respects saved agent/listen policy and shows received vs deliberately ignored',async()=>{
  let next,session,mode='listen',ticket='A',workbench={phase:'idle'};const calls=[];
  const status=()=>({ok:true,ready:true,ticket,workbench,configured:true,access:DEFAULT_ACCESS,v2Tooling:DEFAULT_V2_TOOLING,
    socialV2:{...V2_DEFAULT,unaddressed:mode},automaticPolicy:{version:'0.3.1',ordinary:true,web:[],local:[],memory:[]}});
  const v=fakeView({status:async()=>status(),onWorkbenchChanged:cb=>{next=cb;},onSessionChanged:cb=>{session=cb;},
    startAutoReception:async args=>{calls.push(args);workbench={phase:'waiting',reviewMode:'auto',options:args.options,
      groupId:args.groupId,auto:{sent:1,skipped:0,lastCode:'ordinary_ignore',ordinary:{received:3,ignored:2,sent:1}}};return status();}});
  onSettingWindowCreated(v); await Promise.resolve(); const at=id=>byId(v,id),toggle=at('auto-ordinary');
  assert.equal(toggle.disabled,true); assert.match(at('auto-ordinary-hint').textContent,/参与与频率/);
  mode='agent'; await next(); assert.equal(toggle.disabled,false); assert.equal(toggle.checked,false); toggle.click();
  assert.match(at('auto-ordinary-hint').textContent,/旁听也可能计费/);
  const [msg,no,,yes]=at('consent').children;
  let consent=at('start-auto-reception').click(); assert.match(msg.textContent,/未 @ 文字也会发给当前聊天模型/); no.click(); await consent;
  assert.equal(calls.length,0); consent=at('start-auto-reception').click(); yes.click(); await consent;
  assert.deepEqual(calls[0].options,{queue:false,memory:false,tools:false,ordinary:true});
  assert.match(at('auto-status').textContent,/接收 @ 和普通文字/);
  assert.match(at('auto-ordinary-counts').textContent,/收到 3 · 旁听 2 · 已确认回复 1/);
  ticket='B'; workbench={phase:'idle'}; await session(); assert.equal(toggle.checked,false);
  assert.equal(at('auto-ordinary-counts').textContent,'');
});

test('ordinary web toggle is separate, confirmed and cleared on account or ordinary grant change',async()=>{
  const calls=[]; let session,ticket='a',workbench={phase:'idle'};
  const status=()=>({ok:true,ready:true,ticket,configured:true,workbench,access:DEFAULT_ACCESS,socialV2:V2_DEFAULT,
    v2Tooling:{...DEFAULT_V2_TOOLING,tools:{...DEFAULT_V2_TOOLING.tools,webSearch:true,webFetch:true}},
    automaticPolicy:{version:'0.3.2',ordinary:true,ordinaryWeb:true,web:['webSearch','webFetch','webReadLink'],local:[],memory:[]}});
  const v=fakeView({status:async()=>status(),onSessionChanged:callback=>{session=callback;},startAutoReception:async args=>{
    calls.push(args);workbench={phase:'waiting',reviewMode:'auto',groupId:args.groupId,options:args.options,auto:{sent:0,skipped:0,lastCode:'ready'}};return status();}});
  onSettingWindowCreated(v);await Promise.resolve();const at=id=>byId(v,id),plain=at('auto-ordinary'),web=at('auto-ordinary-web');
  assert.equal(web.hidden,true);plain.click();assert.equal(web.hidden,false);assert.equal(web.checked,false);
  web.click();assert.equal(web.checked,true);assert.match(at('auto-ordinary-hint').textContent,/固定新闻源 RSS/);
  plain.click();assert.equal(web.checked,false);plain.click();web.click();
  const [msg,no,,yes]=at('consent').children;
  let arm=at('start-auto-reception').click(); assert.match(msg.textContent,/普通消息按已保存的联网开关.*固定新闻源 RSS.*最多 4 次/);
  no.click();await arm;assert.equal(calls.length,0);
  arm=at('start-auto-reception').click();yes.click();await arm;
  assert.deepEqual(calls[0].options,{queue:false,memory:false,tools:false,ordinary:true,ordinaryWeb:true});
  assert.match(at('auto-session-info').textContent,/普通消息可按需搜索/);
  ticket='b';workbench={phase:'idle'};await session();assert.equal(web.checked,false);assert.equal(web.hidden,true);
});

test('auto picture controls show the upload boundary, separate standalone approval and clear them on account rotation',async()=>{
  const calls=[];let next,session,ticket='one',workbench={phase:'idle'},getImages=false;
  const status=()=>({ok:true,ready:true,ticket,configured:true,workbench,access:DEFAULT_ACCESS,socialV2:V2_DEFAULT,
    v2Tooling:{...DEFAULT_V2_TOOLING,tools:{...DEFAULT_V2_TOOLING.tools,getImages}},
    automaticPolicy:{version:'0.3.3',ordinary:true,pictures:true,ordinaryWeb:true,web:[],local:[],memory:[]}});
  const v=fakeView({status:async()=>status(),onWorkbenchChanged:f=>{next=f;},onSessionChanged:f=>{session=f;},
    testAutoModel:async args=>{calls.push(args);return {ok:true,matched:true,visionCheck:true};},
    startAutoReception:async args=>{calls.push(args);workbench={phase:'waiting',reviewMode:'auto',groupId:args.groupId,options:args.options,
    auto:{sent:0,skipped:0,lastCode:'ready',pictures:{received:1,prepared:1,answered:1,failed:0,last:'model_returned'}}};return status();}});
  onSettingWindowCreated(v);await Promise.resolve();const at=id=>byId(v,id),plain=at('auto-ordinary'),picture=at('auto-pictures'),solo=at('auto-pictures-solo');
  assert.equal(picture.disabled,true);assert.equal(picture.checked,false);assert.equal(solo.hidden,true);
  const [msg,no,,yes]=at('consent').children;
  let run=at('test-vision-model').click();assert.match(msg.textContent,/色块图.*服务商默认输出额度/);assert.doesNotMatch(msg.textContent,/2048/);assert.equal(calls.length,0);yes.click();await run;
  assert.deepEqual(calls[0],{ticket:'one',confirm:true,vision:true});assert.match(at('auto-model-feedback').textContent,/识图自检通过/);
  getImages=true;await next();picture.click();assert.equal(solo.hidden,true);plain.click();assert.equal(solo.hidden,false);
  assert.equal(solo.checked,false);solo.click();run=at('start-auto-reception').click();assert.match(msg.textContent,/服务商默认输出额度.*90 秒.*6 秒/);no.click();await run;assert.equal(calls.length,1);
  plain.click();assert.equal(solo.checked,false);plain.click();solo.click();run=at('start-auto-reception').click();yes.click();await run;
  assert.deepEqual(calls[1].options,{ordinary:true,pictures:true,soloPictures:true,tools:false,memory:false,queue:false});
  assert.match(at('auto-pictures-status').textContent,/收到 1 条.*已取图 1.*模型返回 1/);
  ticket='two';workbench={phase:'idle'};await session();assert.equal(picture.checked,false);assert.equal(solo.checked,false);assert.equal(at('auto-pictures-status').textContent,'');
});

test('QQ voice self-test isolates approvals, shows the next action and never requests text mode, memory, queue or chat access',async()=>{
  let notify,workbench={phase:'idle'},autoSummary,enabled=false;const calls=[];
  const status=()=>({ok:true,ready:true,ticket:'voice-fixture',configured:false,access:DEFAULT_ACCESS,workbench,autoSummary,
    automaticPolicy:{version:'0.3.6',voice:true,ordinary:true,web:[],local:[],memory:[]},socialV2:V2_DEFAULT,
    v2Tooling:{...DEFAULT_V2_TOOLING,tools:{...DEFAULT_V2_TOOLING.tools,getVoiceText:enabled}}});
  const v=fakeView({status:async()=>status(),onWorkbenchChanged:fn=>{notify=fn;},
    startAutoReception:async args=>{calls.push(args);workbench={reviewMode:'auto',phase:'calibrating',options:args.options,groupId:args.groupId,
      calibration:'龙魂校准-abcdef123456',auto:{sent:0,skipped:0,lastCode:'calibrating'}};return status();},
    changeV2Runtime:async args=>{calls.push(args);workbench.voiceProof=undefined;workbench.auto.voice.phase='wait_trial';return status();}});
  onSettingWindowCreated(v);await Promise.resolve();const at=id=>byId(v,id),test=at('test-voice-native'),confirm=at('confirm-voice');
  assert.equal(test.disabled,true);enabled=true;await notify();assert.equal(test.disabled,false);assert.equal(at('auto-voice').checked,false);
  const [msg,no,,yes]=at('consent').children;let clicked=test.click();assert.match(msg.textContent,/苹果香蕉.*蓝天白云.*不调用模型/);no.click();await clicked;
  assert.equal(calls.length,0);clicked=test.click();yes.click();await clicked;
  assert.deepEqual(calls[0].options,{queue:false,memory:false,tools:false,voice:true,voiceTest:true});
  assert.match(at('auto-status').textContent,/语音自检/);assert.equal(at('copy-calibration').hidden,false);
  workbench.phase='waiting';workbench.auto.voice={received:0,submitted:0,converted:0,skipped:0,phase:'wait_sample'};
  await notify();assert.match(at('auto-voice-status').textContent,/苹果香蕉/);assert.equal(confirm.hidden,true);
  workbench.auto.voice.phase='confirm_sample';workbench.voiceProof='proof-for-this-window';await notify();assert.equal(confirm.disabled,false);
  clicked=confirm.click();assert.match(msg.textContent,/蓝天白云/);yes.click();await clicked;
  assert.deepEqual(calls[1],{ticket:'voice-fixture',confirm:true,action:'confirm_voice',proof:'proof-for-this-window'});
  assert.equal(confirm.hidden,true);assert.match(at('auto-voice-status').textContent,/不要手动转文字/);
  autoSummary={...workbench.auto,lastCode:'voice_passed',voice:{...workbench.auto.voice,phase:'passed',received:2,submitted:1,converted:1}};
  workbench={phase:'idle'};await notify();assert.match(at('auto-voice-status').textContent,/自动提交 1.*自检通过/);
});

test('native voice live switch is tied to ordinary participation, saved tooling and a visible consent explaining Tencent and model use',async()=>{
  const calls=[]; let session,ticket='one';const status=()=>({ok:true,ready:true,ticket,configured:true,access:DEFAULT_ACCESS,
    v2Tooling:{...DEFAULT_V2_TOOLING,tools:{...DEFAULT_V2_TOOLING.tools,getVoiceText:true}},socialV2:V2_DEFAULT,
    automaticPolicy:{voice:true,ordinary:true,version:'0.3.6',web:[],local:[],memory:[]},workbench:{phase:'idle'}});
  const v=fakeView({status:async()=>status(),onSessionChanged:cb=>{session=cb;},startAutoReception:async args=>{calls.push(args);return status();}});
  onSettingWindowCreated(v);await Promise.resolve();const at=id=>byId(v,id),voice=at('auto-voice');
  assert.equal(voice.disabled,true);at('auto-ordinary').click();voice.click();assert.equal(voice.checked,true);
  const pending=at('start-auto-reception').click();const [note,,,yes]=at('consent').children;
  assert.match(note.textContent,/两条语音校准.*腾讯.*转写文字.*模型.*不归档/);yes.click();await pending;
  assert.deepEqual(calls[0].options,{queue:false,memory:false,tools:false,ordinary:true,voice:true});
  ticket='two';await session();assert.equal(voice.checked,false);assert.equal(voice.disabled,true);
});

test('voice metadata diagnostics show observed vs submitted, precise errors and no arbitrary error details',async()=>{
  let notify,reason='ptt_uuid';const v=fakeView({status:async()=>({ok:true,ready:true,ticket:'one',configured:true,access:DEFAULT_ACCESS,
    workbench:{phase:'idle'},autoSummary:{lastCode:'voice_failed',sent:0,skipped:0,voice:{phase:'failed',reason,received:1,submitted:0,converted:0,skipped:0}}}),
    onWorkbenchChanged:fn=>{notify=fn;}});
  onSettingWindowCreated(v);await Promise.resolve();const msg=byId(v,'auto-voice-status');
  assert.match(msg.textContent,/收到 1.*自动提交 0.*语音文件标识.*ptt_uuid/);
  reason='cache_missing';await notify();assert.match(msg.textContent,/等待 QQ 语音文件超时，未提交转写/);
  reason='callback_unrecognized';await notify();assert.match(msg.textContent,/没有可核验的数字结果/);
  reason='native_exception';await notify();assert.match(msg.textContent,/QQ 原生转写接口返回异常.*没有重试/);
  reason='native_argument';await notify();assert.match(msg.textContent,/参数或类型异常/);
  reason='native_missing';await notify();assert.match(msg.textContent,/缺少转写参数或字段/);
  reason='native_file';await notify();assert.match(msg.textContent,/语音文件访问异常/);
  reason='native_metadata_changed';await notify();assert.match(msg.textContent,/扩展字段.*未提交转写/);
  reason='text_without_ack';await notify();assert.match(msg.textContent,/收到文字.*没有|收到文字.*未取得/);
  reason='PRIVATE_FILE.amr';await notify();assert.doesNotMatch(msg.textContent,/PRIVATE_FILE/);
});


test('native voice saved status explains group binding, direct reuse, manual recalibration and a failed voice-only channel',async()=>{
  let workbench={phase:'idle'},state='ready',notify;
  const status=()=>({ok:true,ready:true,ticket:'one',configured:true,access:DEFAULT_ACCESS,socialV2:V2_DEFAULT,
    v2Tooling:{...DEFAULT_V2_TOOLING,tools:{...DEFAULT_V2_TOOLING.tools,getVoiceText:true}},
    automaticPolicy:{version:'0.3.12',voice:true,voiceCalibration:state,ordinary:true,web:[],local:[],memory:[]},workbench});
  const v=fakeView({status:async()=>status(),onWorkbenchChanged:cb=>{notify=cb;},startAutoReception:async()=>status()});
  onSettingWindowCreated(v);await Promise.resolve();const at=id=>byId(v,id);
  assert.match(at('test-voice-native').textContent,/重新校准/);assert.match(at('auto-voice-hint').textContent,/本账号语音已校准/);
  at('auto-ordinary').click();at('auto-voice').click();const pending=at('start-auto-reception').click();
  const [note,no]=at('consent').children;assert.match(note.textContent,/群口令确认后直接接收新语音/);no.click();await pending;
  const voice={received:0,submitted:0,converted:0,skipped:0,restored:true,verified:true,phase:'active'};
  workbench={phase:'waiting',reviewMode:'auto',groupId:'9900009901',options:{ordinary:true,voice:true},auto:{sent:0,skipped:0,voice}};
  await notify();assert.match(at('auto-status').textContent,/文字和语音运行中/);assert.match(at('auto-voice-status').textContent,/已沿用本账号校准/);
  voice.phase='failed';voice.reason='native_missing';voice.needsCalibration=true;voice.verified=false;await notify();
  assert.match(at('auto-status').textContent,/语音已停止/);assert.match(at('auto-voice-status').textContent,/重新进行语音自检/);
  workbench={phase:'idle'};state='stale';await notify();assert.match(at('auto-voice-hint').textContent,/已失效/);
  state='unavailable';await notify();assert.match(at('auto-voice-hint').textContent,/未识别 QQ 完整版本/);
});

test('sticker UI separates opt-in, manual toolbox, preview selection and real send consent, clears on account switch',async()=>{
  const {stickerDefaults}=await import('../src/sticker-library.js');
  const calls=[];let notify,session,ticket='one',prefs={...stickerDefaults},workbench={phase:'idle'};
  const id='st_'+'a'.repeat(20);
  const status=()=>({ok:true,ready:true,configured:true,ticket,workbench,access:DEFAULT_ACCESS,v2Tooling:DEFAULT_V2_TOOLING,socialV2:V2_DEFAULT,stickerSettings:prefs,stickerSupported:true});
  const v=fakeView({status:async()=>status(),onSessionChanged:fn=>{session=fn;},onWorkbenchChanged:fn=>{notify=fn;},
    startAutoReception:async args=>{calls.push(args);return status();},stickerAction:async args=>{calls.push(args);if(args.action==='save')prefs=args.config;
      if(args.action==='gallery')return {ok:true,images:[{id,url:'data:image/jpeg;base64,AAAA'}]};return {ok:true,status:'sent_confirmed'};}});
  onSettingWindowCreated(v);await Promise.resolve();const at=k=>byId(v,k),[msg,no,,yes]=at('consent').children;
  at('tab-stickers').click();assert.equal(at('panel-stickers').hidden,false);assert.equal(at('sticker-start').disabled,true);
  at('sticker-enabled').click();let job=at('sticker-save').click();yes.click();await job;
  assert.equal(prefs.enabled,true);assert.equal(prefs.send,false);assert.equal(at('sticker-start').disabled,false);
  job=at('sticker-start').click();yes.click();await job;assert.equal(calls[1].options.stickerTest,true);
  workbench={phase:'waiting',reviewMode:'auto',options:calls[1].options,groupId:'9900009901',auto:{sent:0,skipped:0},stickers:{items:[{id,remark:'合成猫',available:true,note:'',used:0}],candidates:[],last:'synced'}};
  await notify();at('tab-stickers').click();job=at('sticker-load').click();yes.click();await job;
  assert.equal(at('sticker-gallery').children.length,1);at('sticker-gallery').children[0].click();assert.equal(at('sticker-draft').value,'合成猫');
  job=at('sticker-send').click();assert.match(msg.textContent,/9900009901/);no.click();await job;assert.equal(calls.length,3);
  job=at('sticker-send').click();yes.click();await job;assert.deepEqual(calls.at(-1),{ticket:'one',confirm:true,action:'send',id});
  ticket='two';prefs=stickerDefaults;workbench={phase:'idle'};await session();assert.equal(at('sticker-gallery').children.length,0);
  assert.equal(at('sticker-draft').value,'');assert.equal(at('sticker-send').disabled,true);
});
